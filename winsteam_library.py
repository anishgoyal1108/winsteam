#!/usr/bin/env python3
"""
winsteam_library.py: register a library folder with the Windows Steam client.

WHY
---
A freshly created wine prefix has only c: and z:, so the Steam library that
already exists on the Linux side is not reachable from inside it and every
installed game looks uninstalled. Mapping a drive fixes the path; this fixes
the other half, because Steam only scans folders listed in

    <Steam>/steamapps/libraryfolders.vdf

The games are not copied. A title installed under Proton on Linux already holds
the Windows depots, so both clients read the same files.

IMPORTANT: the client rewrites this file when it exits, so an edit made while
it is running is lost. This refuses to write in that case.

A registered folder needs TWO things that must agree, and writing only one of
them is why an earlier version of this silently failed:

  <library>/libraryfolder.vdf        a marker inside the folder, carrying a
                                     contentid (note: singular file name)
  libraryfolders.vdf entry           must repeat that same contentid

Steam validates the entry against the marker and prunes any entry it cannot
reconcile -- it does NOT fill in a missing contentid for you. An entry with
only "path" therefore survives exactly until the client next exits, which
looks like the library was never added at all.

Usage:
    winsteam_library.py list
    winsteam_library.py add "D:\\Steam"
"""
import hashlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

from winsteam.env import env, steam_client_running
from winsteam.atomicfile import atomic_write
from winsteam.steamfiles import vdf_escape, vdf_unescape

def _vdf() -> Path:
    """The client's libraryfolders.vdf, read live rather than snapshotted at
    import."""
    return env.steam_dir / "steamapps" / "libraryfolders.vdf"

EMPTY = '"libraryfolders"\n{\n}\n'


def win_to_host(winpath) -> Path | None:
    """Resolve a Windows path inside the prefix back to a host directory, via
    the prefix's dosdevices links."""
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", winpath.replace("\\\\", "\\"))
    if not m:
        return None
    drive = env.prefix / "dosdevices" / (m.group(1).lower() + ":")
    # A letter with no link in dosdevices is not mapped in this prefix.
    # resolve() is happy to hand back a path for it anyway, and the caller
    # then reports a directory that does not exist as one it cannot use.
    if not drive.is_symlink() and not drive.exists():
        return None
    try:
        base = drive.resolve()
    except OSError:
        return None
    # The rest is normalised here rather than handed to the filesystem: a
    # path such as D:\..\..\etc otherwise resolves outside the drive it
    # names.
    parts: list[str] = []
    for piece in m.group(2).replace("\\", "/").split("/"):
        if piece in ("", "."):
            continue
        if piece == "..":
            if not parts:
                return None
            parts.pop()
            continue
        parts.append(piece)
    return base.joinpath(*parts) if parts else base


def _recorded_contentid(host_dir: Path) -> str | None:
    """The contentid the owning Steam has already given this folder, if any.

    Inventing a different one makes the owning client disagree with its own
    marker, and it then prunes the library on exit: adopting a library would
    break the Steam it was adopted from. So a list that is there but cannot
    be read raises OSError instead of letting a derived id be written.
    """
    want = str(host_dir).rstrip("/").lower()
    candidates = [host_dir / "steamapps" / "libraryfolders.vdf",
                  host_dir / "config" / "libraryfolders.vdf"]
    src = env.steam_root
    if src is not None:
        candidates += [src / "steamapps" / "libraryfolders.vdf",
                       src / "config" / "libraryfolders.vdf"]
    for vdf in candidates:
        try:
            text = vdf.read_text(errors="replace")
        except FileNotFoundError:
            continue
        # Walk path/contentid pairs in order; they belong to the same block.
        path_now = None
        for m in re.finditer(r'"(path|contentid)"\s+"([^"]*)"', text):
            key, val = m.group(1), m.group(2)
            if key == "path":
                path_now = vdf_unescape(val).rstrip("\\/").lower()
            elif path_now == want:
                return val
    return None


def ensure_marker_contentid(host_dir: Path, label="") -> tuple[str | None, bool]:
    """The folder's contentid, and whether a marker had to be created.

    Order matters: an existing marker is authoritative and is never rewritten,
    then whatever the owning client already recorded, and only then a derived
    value. Overwriting an existing marker is what corrupted a native library.

    The label defaults to empty on purpose. This file may live inside the
    user's own native Steam library, and a label is what that client displays
    as the folder's name -- adopting a library should not rename it.
    """
    f = host_dir / "libraryfolder.vdf"
    if f.exists():
        try:
            text = f.read_text(errors="replace")
        except OSError as e:
            print(f"warning: cannot read {f}: {e.strerror}", file=sys.stderr)
            return None, False
        m = re.search(r'"contentid"\s+"(\d+)"', text)
        if m:
            return m.group(1), False
        # A marker with no contentid still belongs to somebody: the label in
        # it is the folder's name in their client, and rewriting the file is
        # exactly what corrupted a native library before.
        print(f"warning: {f} exists but records no contentid; leaving it "
              "alone rather than overwriting it", file=sys.stderr)
        return None, False

    try:
        cid = _recorded_contentid(host_dir)
    except OSError as e:
        print(f"warning: cannot read {e.filename}: {e.strerror}", file=sys.stderr)
        return None, False
    derived = cid is None
    if derived:
        # Derive from the path so a re-run produces the same id.
        cid = str(int(hashlib.sha256(str(host_dir).encode()).hexdigest()[:15], 16))
    try:
        atomic_write(f, ('"libraryfolder"\n{\n'
                         f'\t"contentid"\t\t"{cid}"\n'
                         f'\t"label"\t\t"{label}"\n'
                         "}\n").encode())
    except OSError as e:
        # Reporting success here would write a libraryfolders.vdf entry whose
        # contentid has no marker to reconcile against.
        print(f"error: could not write {f}: {e.strerror}", file=sys.stderr)
        return None, False
    if not derived:
        print(f"reusing the contentid this folder already has: {cid}")
    return cid, True


def read() -> str:
    """The client's list, or EMPTY when it has none yet. A list that is
    there but cannot be read raises OSError."""
    try:
        return _vdf().read_text(errors="replace")
    except FileNotFoundError:
        return EMPTY


def entries(text) -> list[tuple[str, str]]:
    """[(index, path)] for every library folder already listed."""
    out = []
    idx = None
    for line in text.splitlines():
        m = re.match(r'^\s*"(\d+)"\s*$', line)
        if m:
            idx = m.group(1)
            continue
        m = re.match(r'^\s*"path"\s+"(.*)"\s*$', line)
        if m and idx is not None:
            out.append((idx, vdf_unescape(m.group(1))))
            idx = None
    return out


def used_indices(text):
    """Every slot number already spoken for, whether or not it names a path.

    entries() only sees a slot that is followed by a path line, so a block
    without one was invisible and its number was handed out a second time,
    leaving two records claiming one index.
    """
    return {m.group(1)
            for m in re.finditer(r'^\s*"(\d+)"\s*$', text, re.MULTILINE)}


def used_labels(text):
    """Labels already spoken for, so a new one can avoid colliding."""
    return {m.group(1) for m in re.finditer(r'"label"\s+"([^"]*)"', text)
            if m.group(1)}


def entry_label(host_dir: Path, text) -> str:
    """A name for this library that tells it apart from the others.

    Only this entry's label is set, never the marker inside the folder: that
    marker is shared with whatever client owns the folder, and writing a label
    there renames the library in the user's own Steam. Names collide because
    the conventional name for a second library is "SteamLibrary" on every
    drive, so a taken name is qualified by its parent folder, then a counter.
    """
    taken = used_labels(text)
    base = host_dir.name or "Library"
    if base not in taken:
        return base
    parent = host_dir.parent.name
    if parent:
        cand = f"{base} ({parent})"
        if cand not in taken:
            return cand
    n = 2
    while f"{base} ({n})" in taken:
        n += 1
    return f"{base} ({n})"




def entry_block(index, win_path, cid, total, label="") -> str:
    """One libraryfolders.vdf record. VDF escapes the path separators."""
    esc = vdf_escape(win_path)
    label = vdf_escape(label)
    return (f'\t"{index}"\n'
            f'\t{{\n'
            f'\t\t"path"\t\t"{esc}"\n'
            f'\t\t"label"\t\t"{label}"\n'
            f'\t\t"contentid"\t\t"{cid}"\n'
            f'\t\t"totalsize"\t\t"{total}"\n'
            f'\t}}\n')


def add(path) -> int:
    try:
        text = read()
    except OSError as e:
        print(f"cannot read {_vdf()}: {e.strerror or e}; left unchanged",
              file=sys.stderr)
        return 1
    existing = entries(text)
    # VDF stores a Windows path with escaped separators; compare normalised.
    def norm(p):
        return p.replace("\\\\", "\\").rstrip("\\").lower()

    if any(norm(p) == norm(path) for _, p in existing):
        print(f"already registered: {path}")
        return 0

    # Slot 0 is the client's own installation. Steam rewrites that slot to
    # point at itself on first run, keeping whatever contentid was there, so an
    # adopted library written into slot 0 is silently turned into an entry for
    # the client's own directory rather than dropped. Adopted entries start at 1.
    used = used_indices(text)
    nxt = 1
    while str(nxt) in used:
        nxt += 1

    # Where the new record will go, worked out before anything is written.
    # Finding out only at the end that this file cannot be edited left the
    # folder marker, and the seeded slot-0 marker, behind on a run that then
    # refused to do anything.
    lines = text.splitlines(keepends=True)
    insert_at = next(
        (i for i in range(len(lines) - 1, -1, -1) if lines[i].strip() == "}"),
        None)
    if insert_at is None:
        print("libraryfolders.vdf has no closing brace; refusing to guess",
              file=sys.stderr)
        return 1

    # The entry must carry the same contentid as the folder's own marker, or
    # the client drops it the next time it writes this file.
    host = win_to_host(path)
    if host is None or not host.is_dir():
        print(f"cannot resolve {path} to a directory inside the prefix "
              f"(is the drive mapped?)", file=sys.stderr)
        return 1
    cid, created = ensure_marker_contentid(host)
    if cid is None:
        print("refusing to register a folder whose marker could not be "
              "established", file=sys.stderr)
        return 1
    if created:
        print(f"wrote marker {host}/libraryfolder.vdf (contentid {cid})")
    try:
        total = shutil.disk_usage(host).total
    except OSError:
        total = 0

    block = entry_block(nxt, path, cid, total, entry_label(host, text))

    # Seed slot 0 with the client's own install when nothing holds it yet, so
    # the client has no reason to reclaim the slot from someone else.
    blocks = []
    if "0" not in used:
        self_win = "C:\\Program Files (x86)\\Steam"
        self_host = win_to_host(self_win)
        if self_host is not None and self_host.is_dir():
            scid, _ = ensure_marker_contentid(self_host, label="")
            if scid is not None:
                try:
                    stotal = shutil.disk_usage(self_host).total
                except OSError:
                    stotal = 0
                blocks.append(entry_block("0", self_win, scid, stotal))
                print("seeded index 0 with the client's own install")
    blocks.append(block)
    lines.insert(insert_at, "".join(blocks))

    vdf = _vdf()
    vdf.parent.mkdir(parents=True, exist_ok=True)
    if vdf.exists():
        try:
            shutil.copy2(vdf, str(vdf) + ".bak")
        except OSError as e:
            print(f"note: could not back up ({e.strerror}); continuing",
                  file=sys.stderr)
    atomic_write(vdf, "".join(lines).encode())
    print(f"registered as index {nxt}: {path}")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    cmd = argv[1]
    if cmd == "list":
        try:
            text = read()
        except OSError:
            text = EMPTY    # list writes nothing; it shows what it can read
        for i, p in entries(text):
            print(f"  {i}: {p}")
        return 0
    if cmd == "add":
        if len(argv) < 3:
            print(__doc__, file=sys.stderr)
            return 2
        if steam_client_running():
            print("steam.exe is running: it rewrites libraryfolders.vdf on "
                  "exit, so this edit would be lost. Stop the client first.",
                  file=sys.stderr)
            return 1
        return add(argv[2])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
