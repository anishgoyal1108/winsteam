#!/usr/bin/env python3
"""
winsteam-migrate.py: bring data across from a Linux Steam install into the
Windows Steam prefix.

WHY
---
Adopting the library makes games *appear*; it does not bring across anything
the player actually accumulated. That lives in four different places, none of
which the Windows client can see on its own:

  launch options   userdata/<id>/config/localconfig.vdf, per app
  saves            steamapps/compatdata/<appid>/pfx  (one wine prefix per game)
  controllers      userdata/<id>/241100/remote  and  config/
  non-Steam games  userdata/<id>/config/shortcuts.vdf

THE COMPATDATA MAPPING
----------------------
On Linux each Proton game gets its own prefix; under Windows Steam every game
shares one. A save therefore has to move from

    compatdata/<appid>/pfx/drive_c/users/steamuser/...
into
    <shared prefix>/drive_c/users/steamuser/...

Both are wine prefixes with identical internal layout, so the path *inside*
drive_c is already what the game expects and the mapping is the identity. That
is why this does not need a per-game save-location table: the location a game
looks in is a property of the game, not of which prefix it runs in. What a
per-game table (steamdb's UFS list) would add is knowing which subdirectories
are saves and which are caches -- so instead of guessing, this skips a
deny-list of known-regenerable directories and reports everything it moved.

LAUNCH OPTIONS
--------------
Linux launch options are usually `ENV=1 wrapper %command% -args`. Windows Steam
has no %command%: it only appends the trailing arguments. So this splits on
%command% and migrates the two halves to the two places that can honour them:

    trailing args  -> the Windows client's LaunchOptions (appended verbatim)
    leading env    -> reported for the per-game ENV= key, which the launcher
                      applies itself

Anything else in the leading half (a wrapper script such as gamemoderun) cannot
be represented and is reported as needing attention rather than dropped
silently.

Nothing is written unless --apply is given.

Usage:
    winsteam-migrate.py report                    what would move
    winsteam-migrate.py launchopts [--apply]
    winsteam-migrate.py saves [--apply] [--appid N]
    winsteam-migrate.py controllers [--apply]
    winsteam-migrate.py nonsteam [--apply]
    winsteam-migrate.py all [--apply]
"""
import re
import shutil
import filecmp
import shlex
import subprocess
import sys
from pathlib import Path

from winsteam_env import env

# Regenerable inside a game prefix; copying these wastes time and can resurrect
# stale shader caches that the game would rebuild anyway.
SKIP_DIRS = {
    "Temp", "Temporary Internet Files", "INetCache", "INetCookies", "History",
    "CrashDumps", "D3DSCache", "NVIDIA", "AMD", "Caches", "Cache",
    "DXCache", "GPUCache", "ShaderCache", "nvidia", "Crashes",
}


def linux_root():
    """The Linux Steam install to migrate from. Explicit override wins so the
    wizard can hand over a directory the user pointed at."""
    import os
    o = os.environ.get("WINSTEAM_MIGRATE_FROM")
    if o:
        return Path(o)
    return env.steam_root


def accounts(root: Path):
    ud = root / "userdata"
    try:
        return [d for d in ud.iterdir() if d.is_dir() and d.name.isdigit()]
    except OSError:
        return []


def client_running():
    try:
        return subprocess.run(["pgrep", "-x", "steam.exe"],
                              capture_output=True).returncode == 0
    except OSError:
        # Without pgrep there is no way to tell. Say yes: refusing to write is
        # recoverable, rewriting localconfig.vdf under a live client is not.
        return True


# ---------------------------------------------------------------------------
# a very small VDF reader -- enough for the text configs Steam writes
# ---------------------------------------------------------------------------
_VDF_ESCAPES = {'"': '"', "\\": "\\", "n": "\n", "t": "\t", "r": "\r"}


def _unescape(value: str) -> str:
    """Resolve the backslash escapes Steam writes into text VDF values."""
    out = []
    i = 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            out.append(_VDF_ESCAPES.get(nxt, "\\" + nxt))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def vdf_apps_launchopts(path: Path):
    """{appid: launch options} from a localconfig.vdf."""
    out = {}
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return out
    depth = 0
    in_apps = False
    apps_depth = None
    cur = None
    for line in lines:
        s = line.strip()
        if s == "{":
            depth += 1
            continue
        if s == "}":
            depth -= 1
            # An app entry holds nested blocks of its own ("cloud" and friends,
            # which sort before "LaunchOptions"). Only leaving the app's own
            # block ends it; clearing on every brace drops the value.
            if apps_depth is not None and depth <= apps_depth:
                cur = None
            if in_apps and apps_depth is not None and depth < apps_depth:
                in_apps = False
            continue
        m = re.match(r'^"([^"]+)"$', s)
        if m:
            if m.group(1).lower() == "apps":
                in_apps, apps_depth = True, depth + 1
            elif in_apps and m.group(1).isdigit():
                cur = m.group(1)
            continue
        m = re.match(r'^"LaunchOptions"\s+"(.*)"$', s)
        if m and cur:
            v = _unescape(m.group(1))
            if v.strip():
                out[cur] = v
    return out


# Steam accepts the placeholder in any case.
COMMAND_RE = re.compile(r"%command%", re.IGNORECASE)


def split_command(opts: str):
    """('leading', 'trailing') around %command%."""
    parts = COMMAND_RE.split(opts)
    if len(parts) > 2:
        # Steam substitutes every occurrence, which a single LaunchOptions
        # string cannot express. Hand the whole value back as leading so the
        # caller reports it instead of writing half of it.
        return opts.strip(), ""
    if len(parts) == 2:
        return parts[0].strip(), parts[1].strip()
    # No %command%: Steam appends the whole thing, so it is all trailing.
    return "", opts.strip()


ENV_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')

# Shell metacharacters in the part after %command%. Steam appends that half to
# the game's command line verbatim, so a post-launch shell command (a common
# way to restore an HDR mode after the game exits) would be handed to the game
# as arguments. That is worse than not migrating it.
SHELL_META = (";", "&", "|", "`", "$(", ">", "<", "\n", "\r")


def is_shell_not_args(trailing: str) -> bool:
    t = trailing.strip()
    if not t:
        return False
    if any(m in t for m in SHELL_META):
        return True
    # Real game arguments start with a switch; a bare word here is a command.
    return not t.startswith(("-", "+", "/"))


def classify_leading(leading: str):
    """Split the pre-%command% half into env assignments and everything else."""
    envs, other = [], []
    try:
        # Shell quoting matters: a value with a space in it is one token.
        tokens = shlex.split(leading)
    except ValueError:
        tokens = leading.split()
    for tok in tokens:
        (envs if ENV_RE.match(tok) else other).append(tok)
    return envs, other


def one_row_per_app(rows):
    """(rows to write, disagreements) -- one row per appid.

    The Windows client keeps one set of launch options per game, so several
    accounts carrying different ones for the same appid cannot all be written.
    Handing every row to the writer meant the last account silently won.
    """
    kept = {}
    disagreements = []
    for row in rows:
        first = kept.get(row["appid"])
        if first is None:
            kept[row["appid"]] = row
            continue
        if (first["trailing"], first["env"]) != (row["trailing"], row["env"]):
            disagreements.append((row["appid"], first, row))
    return list(kept.values()), disagreements


# ---------------------------------------------------------------------------
def do_launchopts(apply_):
    root = linux_root()
    if root is None:
        print("no Linux Steam install to migrate from "
              "(set WINSTEAM_MIGRATE_FROM)", file=sys.stderr)
        return 1
    rows = []
    for acc in sorted(accounts(root), key=lambda a: a.name):
        lc = acc / "config" / "localconfig.vdf"
        for appid, opts in vdf_apps_launchopts(lc).items():
            lead, trail = split_command(opts)
            envs, other = classify_leading(lead)
            if is_shell_not_args(trail):
                other = other + [trail]
                trail = ""
            rows.append({"appid": appid, "raw": opts, "trailing": trail,
                         "env": envs, "unrepresentable": other,
                         "account": acc.name})
    if not rows:
        print("no launch options found on the Linux side")
        return 0

    chosen, disagreements = one_row_per_app(rows)

    print(f"{len(rows)} game(s) have launch options:\n")
    for r in rows:
        print(f"  app {r['appid']}  (account {r['account']})")
        if r["trailing"]:
            print(f"    -> LaunchOptions : {r['trailing'][:100]}")
        if r["env"]:
            print(f"    -> ENV=          : {' '.join(r['env'])}")
        if r["unrepresentable"]:
            print(f"    !! needs attention (no %command% in Windows Steam): "
                  f"{' '.join(r['unrepresentable'])}")

    # Multi-account is a first-class case here, and one appid can carry
    # different options under each. There is one place to write them, so the
    # disagreement is named rather than resolved by whichever came last.
    for appid, kept, other in disagreements:
        print(f"\n  !! app {appid} has different launch options under "
              f"accounts {kept['account']} and {other['account']}:\n"
              f"       {kept['account']}: {kept['raw'][:80]}\n"
              f"       {other['account']}: {other['raw'][:80]}\n"
              f"     writing the {kept['account']} one; set the other by hand "
              "if it is the one you want.", file=sys.stderr)

    if not apply_:
        print("\n(dry run, pass --apply to write)")
        return 0
    # LaunchOptions live in the Windows client's own localconfig.vdf, which it
    # only writes after a successful login. Migrating before that has nowhere
    # to write to, and reporting "wrote 0" makes it look like there was
    # nothing to do rather than that it was too early.
    if not list((env.steam_dir / "userdata").glob("*/config/localconfig.vdf")):
        print("\nThe Windows client has not logged in yet, so it has no "
              "localconfig.vdf to write into.\nLog in once, quit the client, "
              "then re-run:  winsteam-migrate.py launchopts --apply",
              file=sys.stderr)
        return 1
    if client_running():
        print("\nsteam.exe is running; it rewrites localconfig.vdf on exit. "
              "Stop it first.", file=sys.stderr)
        return 1

    tool = env.home / "winsteam-launchopts.py"
    ok = failed = 0
    for r in chosen:
        if not r["trailing"]:
            continue
        p = subprocess.run(["python3", str(tool), "set", r["appid"], r["trailing"]],
                           capture_output=True, text=True)
        if p.returncode == 0:
            ok += 1
        else:
            failed += 1
            print(f"  app {r['appid']}: {p.stderr.strip()}", file=sys.stderr)
    print(f"\nwrote LaunchOptions for {ok} game(s)")
    print("ENV= values are reported above; set them per game in the launcher.")
    return 1 if failed else 0


# ---------------------------------------------------------------------------
def steamuser_dir(pfx: Path):
    u = pfx / "drive_c" / "users"
    if not u.is_dir():
        return None
    # Proton uses 'steamuser'; a hand-made prefix may use the login name.
    if (u / "steamuser").is_dir():
        return u / "steamuser"
    try:
        subs = [d for d in u.iterdir() if d.is_dir() and d.name != "Public"]
    except OSError:
        return None
    return subs[0] if len(subs) == 1 else None


def same_file(src: Path, dst: Path) -> bool:
    """True when dst already holds src. copy2 keeps size and mtime, so a file
    an earlier run migrated compares equal and is not copied a second time."""
    try:
        return filecmp.cmp(src, dst, shallow=True)
    except OSError:
        return False


def walk_files(base: Path):
    for p in base.rglob("*"):
        if p.is_dir():
            continue
        rel = p.relative_to(base)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        yield rel, p


def do_saves(apply_, only_appid=None):
    root = linux_root()
    if root is None:
        print("no Linux Steam install to migrate from "
              "(set WINSTEAM_MIGRATE_FROM)", file=sys.stderr)
        return 1
    compat = root / "steamapps" / "compatdata"
    dest_user = steamuser_dir(env.prefix)
    if dest_user is None:
        print(f"no users/ directory in the target prefix {env.prefix}, create "
              "the prefix first", file=sys.stderr)
        return 1

    try:
        apps = sorted([d for d in compat.iterdir() if d.is_dir()],
                      key=lambda d: d.name)
    except OSError:
        print(f"no compatdata at {compat}")
        return 0
    if only_appid:
        apps = [d for d in apps if d.name == str(only_appid)]

    total_files = total_bytes = 0
    conflicts = []
    plan = []
    for app in apps:
        src_user = steamuser_dir(app / "pfx")
        if src_user is None:
            continue
        files = list(walk_files(src_user))
        if not files:
            continue
        n = b = 0
        for rel, p in files:
            try:
                sz = p.stat().st_size
            except OSError:
                continue
            n += 1
            b += sz
            d = dest_user / rel
            if d.exists() and not same_file(p, d):
                conflicts.append((app.name, rel))
        plan.append((app.name, src_user, files, n, b))
        total_files += n
        total_bytes += b

    print(f"{len(plan)} game prefix(es) hold data, {total_files} files, "
          f"{total_bytes/1e9:.2f} GB")
    for appid, _, _, n, b in plan[:20]:
        print(f"  app {appid:<10} {n:>6} files  {b/1e6:>9.1f} MB")
    if len(plan) > 20:
        print(f"  ... and {len(plan)-20} more")
    if conflicts:
        print(f"\n{len(conflicts)} file(s) already exist at the destination; "
              "existing files are kept and the incoming copy is written "
              "alongside with a .from-<appid> suffix.")

    if not apply_:
        print("\n(dry run, pass --apply to copy)")
        return 0

    copied = skipped = already = 0
    for appid, src_user, files, _, _ in plan:
        for rel, p in files:
            d = dest_user / rel
            try:
                d.parent.mkdir(parents=True, exist_ok=True)
                if d.exists():
                    # An earlier run already brought this file across; copying
                    # it again beside itself would just grow the prefix.
                    if same_file(p, d):
                        already += 1
                        continue
                    # Never clobber: the shared prefix may already hold a newer
                    # save written by the Windows client.
                    alt = d.with_name(d.name + f".from-{appid}")
                    if not alt.exists():
                        shutil.copy2(p, alt)
                    skipped += 1
                else:
                    shutil.copy2(p, d)
                    copied += 1
            except OSError as e:
                print(f"  {appid}/{rel}: {e.strerror}", file=sys.stderr)
    print(f"copied {copied} file(s); {skipped} kept aside as .from-<appid>")
    if already:
        print(f"{already} file(s) were already migrated")
    return 0


# ---------------------------------------------------------------------------
def do_controllers(apply_):
    root = linux_root()
    if root is None:
        print("no Linux Steam install to migrate from "
              "(set WINSTEAM_MIGRATE_FROM)", file=sys.stderr)
        return 1
    dest_steam = env.steam_dir
    pairs = []
    for acc in accounts(root):
        src = acc / "241100" / "remote"      # Steam Controller configs
        if src.is_dir():
            pairs.append((src, dest_steam / "userdata" / acc.name / "241100" / "remote"))
    cc = root / "config" / "controller_configs"
    if cc.is_dir():
        pairs.append((cc, dest_steam / "config" / "controller_configs"))

    if not pairs:
        print("no controller configuration found")
        return 0
    for s, d in pairs:
        n = sum(1 for _ in s.rglob("*") if _.is_file())
        print(f"  {n:>5} files  {s}\n           -> {d}")
    print("\nexisting files at the destination are kept; a binding edited on "
          "the Windows side is not replaced.")
    if not apply_:
        print("\n(dry run, pass --apply to copy)")
        return 0
    copied = kept = 0
    for s, d in pairs:
        for src in s.rglob("*"):
            if src.is_dir():
                continue
            dst = d / src.relative_to(s)
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    kept += 1
                    continue
                shutil.copy2(src, dst)
                copied += 1
            except OSError as e:
                print(f"  {src.name}: {e.strerror}", file=sys.stderr)
    print(f"copied {copied} controller file(s); {kept} left as they were")
    return 0


# ---------------------------------------------------------------------------
def do_nonsteam(apply_):
    """shortcuts.vdf holds non-Steam games. It is binary VDF and its entries
    carry Linux paths, which mean nothing inside the prefix -- so this copies
    the file and reports that the exe paths need repointing, rather than
    pretending a Linux path will resolve."""
    root = linux_root()
    if root is None:
        print("no Linux Steam install to migrate from "
              "(set WINSTEAM_MIGRATE_FROM)", file=sys.stderr)
        return 1
    found = []
    for acc in accounts(root):
        s = acc / "config" / "shortcuts.vdf"
        if s.is_file():
            d = env.steam_dir / "userdata" / acc.name / "config" / "shortcuts.vdf"
            names = re.findall(rb"AppName\x00([^\x00]{1,80})", s.read_bytes())
            found.append((s, d, [n.decode("utf-8", "replace") for n in names]))
    if not found:
        print("no non-Steam shortcuts found")
        return 0
    for s, d, names in found:
        print(f"  {len(names)} non-Steam entries in {s}")
        for n in names[:15]:
            print(f"    - {n}")
        if len(names) > 15:
            print(f"    ... and {len(names)-15} more")
    print("\nNOTE: each entry points at a Linux executable path. After copying, "
          "repoint them at a Windows path (or the D: mapping) in the client, "
          "a Linux path cannot resolve inside the prefix.")
    if not apply_:
        print("\n(dry run, pass --apply to copy)")
        return 0
    for s, d, _ in found:
        d.parent.mkdir(parents=True, exist_ok=True)
        bak = d.with_name(d.name + ".bak")
        # Only the first run has the client's own file to preserve. Backing up
        # again would overwrite it with what the previous run wrote.
        if d.exists() and not bak.exists():
            shutil.copy2(d, bak)
        shutil.copy2(s, d)
    print("shortcuts.vdf copied")
    return 0


# ---------------------------------------------------------------------------
def do_report():
    root = linux_root()
    print(f"migrating from: {root}")
    print(f"           to : {env.prefix}\n")
    rc = 0
    for title, fn in (("LAUNCH OPTIONS", lambda: do_launchopts(False)),
                      ("SAVES / COMPATDATA", lambda: do_saves(False)),
                      ("CONTROLLERS", lambda: do_controllers(False)),
                      ("NON-STEAM GAMES", lambda: do_nonsteam(False))):
        print(f"--- {title} " + "-" * (56 - len(title)))
        rc |= fn()
        print()
    return rc


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    cmd = sys.argv[1]
    apply_ = "--apply" in sys.argv
    appid = None
    if "--appid" in sys.argv:
        i = sys.argv.index("--appid")
        if i + 1 >= len(sys.argv) or sys.argv[i + 1].startswith("-"):
            print("--appid needs an app id", file=sys.stderr)
            return 2
        appid = sys.argv[i + 1]

    if linux_root() is None:
        print("no Linux Steam install to migrate from "
              "(set WINSTEAM_MIGRATE_FROM)", file=sys.stderr)
        return 1

    if cmd == "report":
        return do_report()
    if cmd == "launchopts":
        return do_launchopts(apply_)
    if cmd == "saves":
        return do_saves(apply_, appid)
    if cmd == "controllers":
        return do_controllers(apply_)
    if cmd == "nonsteam":
        return do_nonsteam(apply_)
    if cmd == "all":
        rc = 0
        for fn in (lambda: do_launchopts(apply_), lambda: do_saves(apply_),
                   lambda: do_controllers(apply_), lambda: do_nonsteam(apply_)):
            rc |= fn()
            print()
        return rc
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
