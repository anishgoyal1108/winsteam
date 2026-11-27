#!/usr/bin/env python3
"""
winsteam_migrate.py: bring data across from a Linux Steam install into the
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
    winsteam_migrate.py report                    what would move
    winsteam_migrate.py launchopts [--apply]
    winsteam_migrate.py saves [--apply] [--appid N]
    winsteam_migrate.py controllers [--apply]
    winsteam_migrate.py nonsteam [--apply]
    winsteam_migrate.py all [--apply]
"""
import re
import shutil
import filecmp
import shlex
import subprocess
import sys
from pathlib import Path

from winsteam.env import env, steam_client_running
from winsteam.steamfiles import vdf_unescape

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


# ---------------------------------------------------------------------------
# a very small VDF reader -- enough for the text configs Steam writes
# ---------------------------------------------------------------------------


class _AppsWalker:
    """Track which app block a localconfig.vdf line sits inside.

    An app entry holds nested blocks of its own ("cloud" and friends, which
    sort before "LaunchOptions"), so leaving the app's own block ends it while
    clearing on every closing brace would drop the value.
    """

    def __init__(self):
        self.depth = 0
        self.in_apps = False
        self.apps_depth = None
        self.appid = None

    def feed(self, text):
        if text == "{":
            self.depth += 1
        elif text == "}":
            self.depth -= 1
            if self.apps_depth is not None and self.depth <= self.apps_depth:
                self.appid = None
            if self.in_apps and self.apps_depth is not None and self.depth < self.apps_depth:
                self.in_apps = False
        else:
            name = re.match(r'^"([^"]+)"$', text)
            if name and name.group(1).lower() == "apps":
                self.in_apps, self.apps_depth = True, self.depth + 1
            elif name and self.in_apps and name.group(1).isdigit():
                self.appid = name.group(1)


def vdf_apps_launchopts(path: Path):
    """{appid: launch options} from a localconfig.vdf."""
    out = {}
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return out
    walker = _AppsWalker()
    for line in lines:
        text = line.strip()
        walker.feed(text)
        opts = re.match(r'^"LaunchOptions"\s+"(.*)"$', text)
        if opts and walker.appid:
            value = vdf_unescape(opts.group(1))
            if value.strip():
                out[walker.appid] = value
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
def _gather_launchopts_rows(root):
    """One row per (account, app) carrying the split launch options."""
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
    return rows


def _report_launchopts(rows, disagreements):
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


def _launchopts_write_blocked():
    """A return code when the Windows client cannot be written to yet, else None."""
    # LaunchOptions live in the Windows client's own localconfig.vdf, which it
    # only writes after a successful login. Migrating before that has nowhere
    # to write to, and reporting "wrote 0" makes it look like there was
    # nothing to do rather than that it was too early.
    if not list((env.steam_dir / "userdata").glob("*/config/localconfig.vdf")):
        print("\nThe Windows client has not logged in yet, so it has no "
              "localconfig.vdf to write into.\nLog in once, quit the client, "
              "then re-run:  winsteam_migrate.py launchopts --apply",
              file=sys.stderr)
        return 1
    if steam_client_running():
        print("\nsteam.exe is running; it rewrites localconfig.vdf on exit. "
              "Stop it first.", file=sys.stderr)
        return 1
    return None


def _write_launchopts(chosen):
    tool = env.home / "winsteam_launchopts.py"
    ok = failed = 0
    for r in chosen:
        if not r["trailing"]:
            continue
        result = subprocess.run(
            ["python3", str(tool), "set", r["appid"], r["trailing"]],
            capture_output=True, text=True)
        if result.returncode == 0:
            ok += 1
        else:
            failed += 1
            print(f"  app {r['appid']}: {result.stderr.strip()}", file=sys.stderr)
    print(f"\nwrote LaunchOptions for {ok} game(s)")
    print("ENV= values are reported above; set them per game in the launcher.")
    return 1 if failed else 0


def migrate_launchopts(apply_):
    root = linux_root()
    if root is None:
        print("no Linux Steam install to migrate from "
              "(set WINSTEAM_MIGRATE_FROM)", file=sys.stderr)
        return 1
    rows = _gather_launchopts_rows(root)
    if not rows:
        print("no launch options found on the Linux side")
        return 0

    chosen, disagreements = one_row_per_app(rows)
    _report_launchopts(rows, disagreements)

    if not apply_:
        print("\n(dry run, pass --apply to write)")
        return 0
    blocked = _launchopts_write_blocked()
    if blocked is not None:
        return blocked
    return _write_launchopts(chosen)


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


def _gather_save_plan(apps, dest_user):
    """Size each prefix's save tree and note files that already differ."""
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
    return plan, conflicts, total_files, total_bytes


def migrate_saves(apply_, only_appid=None):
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

    plan, conflicts, total_files, total_bytes = _gather_save_plan(apps, dest_user)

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

    copied, skipped, already, blocked, failed = _copy_save_plan(plan, dest_user)
    print(f"copied {copied} file(s); {skipped} kept aside as .from-<appid>")
    if already:
        print(f"{already} file(s) were already migrated")
    if blocked:
        print(f"{blocked} file(s) not copied: a different copy set aside as "
              ".from-<appid> by an earlier run is in the way")
    if failed:
        print(f"{failed} file(s) could not be copied", file=sys.stderr)
    return 1 if failed else 0


def _copy_save_plan(plan, dest_user):
    """Copy each planned save file, keeping any the client already wrote."""
    copied = skipped = already = blocked = failed = 0
    for appid, _src_user, files, _n, _b in plan:
        for rel, p in files:
            d = dest_user / rel
            try:
                d.parent.mkdir(parents=True, exist_ok=True)
                if not d.exists():
                    shutil.copy2(p, d)
                    copied += 1
                elif same_file(p, d):
                    # An earlier run already brought this file across; copying
                    # it again beside itself would just grow the prefix.
                    already += 1
                else:
                    # Never clobber: the shared prefix may already hold a newer
                    # save written by the Windows client.
                    alt = d.with_name(d.name + f".from-{appid}")
                    if not alt.exists():
                        shutil.copy2(p, alt)
                        skipped += 1
                    elif same_file(p, alt):
                        # Set aside by an earlier run already. Counting it
                        # as kept aside again said "1 kept aside" at every
                        # run, as if something new had been put there.
                        already += 1
                    else:
                        blocked += 1
            except OSError as e:
                failed += 1
                print(f"  {appid}/{rel}: {e.strerror}", file=sys.stderr)
    return copied, skipped, already, blocked, failed


# ---------------------------------------------------------------------------
# Controller layouts and non-Steam games are kept per account, and they are
# copied under the Linux account's id: the Windows client uses them only
# when the same account signs in there.
ACCOUNT_NOTE = ("the {what} go under the same account id as on Linux: the "
                "Windows client uses them only when that account signs in.")


def migrate_controllers(apply_):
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
    print(ACCOUNT_NOTE.format(what="controller layouts"))
    if not apply_:
        print("\n(dry run, pass --apply to copy)")
        return 0
    copied, kept, failed = _copy_pairs_keeping_existing(pairs)
    print(f"copied {copied} controller file(s); {kept} left as they were")
    if failed:
        print(f"{failed} file(s) could not be copied", file=sys.stderr)
    return 1 if failed else 0


def _copy_pairs_keeping_existing(pairs):
    """Copy every file under each (src, dst) root, never overwriting."""
    copied = kept = failed = 0
    for src_root, dst_root in pairs:
        for src in src_root.rglob("*"):
            if src.is_dir():
                continue
            dst = dst_root / src.relative_to(src_root)
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    kept += 1
                    continue
                shutil.copy2(src, dst)
                copied += 1
            except OSError as e:
                failed += 1
                print(f"  {src.name}: {e.strerror}", file=sys.stderr)
    return copied, kept, failed


# ---------------------------------------------------------------------------
def migrate_nonsteam(apply_):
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
        print(f"  {len(names)} non-Steam entries in {s}"
              f" (account {s.parent.parent.name})")
        for n in names[:15]:
            print(f"    - {n}")
        if len(names) > 15:
            print(f"    ... and {len(names)-15} more")
    print("\nNOTE: each entry points at a Linux executable path. After copying, "
          "repoint them at a Windows path (or the D: mapping) in the client, "
          "a Linux path cannot resolve inside the prefix.")
    print(ACCOUNT_NOTE.format(what="non-Steam games"))
    if not apply_:
        print("\n(dry run, pass --apply to copy)")
        return 0
    copied = 0
    for s, d, _ in found:
        if d.is_file() and same_file(s, d):
            # A copy an earlier run made. Backing it up made a .bak of
            # WinSteam's own copy, which is not the client's file the backup
            # exists to keep (seen 2026-11-26, a second --apply).
            print(f"shortcuts.vdf of account {s.parent.parent.name} was "
                  "copied already")
            continue
        d.parent.mkdir(parents=True, exist_ok=True)
        bak = d.with_name(d.name + ".bak")
        # Only the client's own file is preserved, once: a later backup would
        # overwrite it with what an earlier run wrote.
        if d.exists() and not bak.exists():
            shutil.copy2(d, bak)
        shutil.copy2(s, d)
        copied += 1
    if copied:
        print("shortcuts.vdf copied")
    return 0


# ---------------------------------------------------------------------------
def report_all():
    root = linux_root()
    print(f"migrating from: {root}")
    print(f"           to : {env.prefix}\n")
    rc = 0
    for title, fn in (("LAUNCH OPTIONS", lambda: migrate_launchopts(False)),
                      ("SAVES / COMPATDATA", lambda: migrate_saves(False)),
                      ("CONTROLLERS", lambda: migrate_controllers(False)),
                      ("NON-STEAM GAMES", lambda: migrate_nonsteam(False))):
        print(f"--- {title} " + "-" * (56 - len(title)))
        rc |= fn()
        print()
    return rc


def _appid_arg(argv):
    """The value after --appid, or None; raises ValueError when it is missing."""
    if "--appid" not in argv:
        return None
    i = argv.index("--appid")
    if i + 1 >= len(argv) or argv[i + 1].startswith("-"):
        raise ValueError("--appid needs an app id")
    return argv[i + 1]


def _migrate_all(apply_):
    rc = 0
    for fn in (lambda: migrate_launchopts(apply_), lambda: migrate_saves(apply_),
               lambda: migrate_controllers(apply_), lambda: migrate_nonsteam(apply_)):
        rc |= fn()
        print()
    return rc


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd = argv[1]
    apply_ = "--apply" in argv
    try:
        appid = _appid_arg(argv)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2

    if linux_root() is None:
        print("no Linux Steam install to migrate from "
              "(set WINSTEAM_MIGRATE_FROM)", file=sys.stderr)
        return 1

    commands = {
        "report": report_all,
        "launchopts": lambda: migrate_launchopts(apply_),
        "saves": lambda: migrate_saves(apply_, appid),
        "controllers": lambda: migrate_controllers(apply_),
        "nonsteam": lambda: migrate_nonsteam(apply_),
        "all": lambda: _migrate_all(apply_),
    }
    handler = commands.get(cmd)
    if handler is None:
        print(__doc__)
        return 2
    return handler()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
