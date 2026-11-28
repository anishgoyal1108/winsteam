#!/usr/bin/env python3
"""overlay-harness.py: launch one game under one declared renderer and return
a scripted verdict on whether the Steam overlay worked on that exact path.

WHY THIS EXISTS
---------------
"The overlay works" is six separate claims, and several of them fail silently:
a DirectDraw title that quietly fell back to wined3d, or a D3D7 title that took
the D3D9 path, produces a beautiful working overlay that proves nothing about
the tier under test. Each run therefore records every signal independently and
the verdict distinguishes a broken overlay from a run that never took the path
it claims to test:

  frame      the game reached a frame (visible window + hook log header for
             this GameID; never a bare process check -- a hung process exists)
  hook       gameoverlayrenderer.dll attached and hooked an API
             (logs/gameoverlay_renderer.txt, copied immediately: the file is
             per-process and the next process to attach overwrites it)
  ui         gameoverlayui.exe spawned (console_log.txt "GameOverlay: started")
  drew       Shift+Tab actually drew: renderer log "Showing overlay" after the
             injected hotkey, plus a screenshot taken while it is held
  d3d9_hash  syswow64/d3d9.dll is byte-identical to the tool's DXVK build
             before and after the run
  backend    the declared renderer's modules are what the game process really
             mapped (/proc/<pid>/maps, module files identified by sha256, not
             by name: D7VK's ddraw.dll and wined3d's ddraw.dll share a name)

Verdicts:
  PASS          frame + hook + ui + drew + d3d9_hash + backend all hold
  WRONG-PATH    overlay state irrelevant: the declared renderer's modules were
                never mapped, so the tier under test was not exercised
  FAIL          the path was taken but the overlay did not draw
  INCONCLUSIVE  a signal could not be measured (timeout, missing log)

USAGE
-----
    overlay-harness.py check   <appid> <renderer>   # static preconditions only
    overlay-harness.py run     <appid> <renderer>   # full launch + verdict
    overlay-harness.py install <appid>              # drive the client install
    overlay-harness.py validate <appid>             # steam://validate, waits ready

run flags:
    --stage=<NN>            results/evidence file prefix (default 04)
    --variant=<slug>        name this run variant; lands in the tag + record
    --dxvk-config=<a=b;...> per-run DXVK_CONFIG options (space-free ;-list)
    --args=<value>          override the TITLES ARGS= verbatim (empty clears)
    --reg=<a.reg,b.reg>     override the TITLES reg list for this run
    --swap=<TGT:SRC,...>    override the TITLES swap list for this run
    --ini=<FILE:SEC:KEY:VAL> append one ini edit for this run
    --env=<K=V,...>         merge extra ENV= entries for this run
    --require=<label>:<dll>[,...]  extra mapped-module assertions folded
                            into the backend signal (provider labels from
                            the reference hashes, e.g. dxvk-d3d9:d3d9.dll);
                            a dual-load run cannot PASS unless every named
                            backend was really mapped
    --d7vk-debug            raise D7VK_LOG_LEVEL to debug for this run
    --phase2                after the first overlay measurement, drive the
                            title's TITLES "phase2" click steps (a live
                            in-game renderer switch) and re-measure
                            modules, loaddll, D7VK logs, and the overlay
                            against the same process
    --phase2=<W|B|S;...>    inline phase2 steps instead: window|button|settle
                            fields, ;-separated steps (ydo@X,Y survives)
    --no-restart            launch into the running session via the
                            steam://rungameid hatch (no client restart; the
                            game inherits the session's renderer env)

Results append to <stage>-results.jsonl in the results folder (one JSON
object per run); evidence files land beside it as <stage>-<appid>-<renderer>-*.
The stage prefix defaults to 04 and is set per run with --stage=<NN>.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from winsteam.env import env                              # noqa: E402
from winsteam.games import READY, GamesConf, install_state, \
    installed_games, game_install_root, steam_game_metadata  # noqa: E402
from winsteam.renderer.options import ALL_RENDERERS       # noqa: E402

REPO = Path(__file__).resolve().parent
OUT_DIR = REPO / "plans" / "legacy-overlay" / "data"
STAGE = "04"


def results_file() -> Path:
    return OUT_DIR / f"{STAGE}-results.jsonl"

SIGNALS = ("frame", "hook", "ui", "drew", "d3d9_hash", "backend")
VERDICTS = ("PASS", "WRONG-PATH", "FAIL", "INCONCLUSIVE")


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def sha256(path: Path) -> str:
    """Digest of a file, or "" when it cannot be read."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


# --------------------------------------------------------------------------
# reference hashes: what a mapped module's file must be to count as evidence
# --------------------------------------------------------------------------
def reference_hashes() -> dict[str, str]:
    """sha256 -> provider label for every backend DLL a run may map.

    Computed fresh from the active tool each run, never pinned: the point is
    to identify what is on disk NOW, and a stale pin would misidentify a
    module after a tool update.
    """
    refs = {
        REPO / "patches" / "data" / "d7vk-steam-overlay" / "ddraw.dll":
            "d7vk-ddraw-payload",
    }
    if env.tool_dir is not None:    # None: no build configured
        tool = env.tool_dir / "files" / "lib" / "wine"
        refs = {
            tool / "dxvk" / "i386-windows" / "d3d9.dll": "dxvk-d3d9",
            tool / "dxvk" / "i386-windows" / "d3d8.dll": "dxvk-d3d8",
            # A 64-bit D3D9 game maps system32's copy, which is the tool's
            # x86_64 build: same backend, different bytes. Without these a
            # 64-bit title on DXVK reads as "unknown" and the run as
            # WRONG-PATH (Outlast's OLGame.exe).
            tool / "dxvk" / "x86_64-windows" / "d3d9.dll": "dxvk-d3d9",
            tool / "dxvk" / "x86_64-windows" / "d3d8.dll": "dxvk-d3d8",
            tool / "d7vk" / "i386-windows" / "ddraw.dll": "d7vk-ddraw",
            tool / "i386-windows" / "ddraw.dll": "wine-ddraw",
            tool / "i386-windows" / "d3d8.dll": "wine-d3d8",
        } | refs
    out = {}
    for path, label in refs.items():
        digest = sha256(path)
        if digest:
            # The patched payload and the installed D7VK ddraw are the same
            # bytes once patch 40 has applied; first label wins either way.
            out.setdefault(digest, label)
    for loader in sorted(
            env.cache.glob("vulkan-runtime/*/x86/vulkan-1.dll")):
        out.setdefault(sha256(loader), "lunarg-loader")
    return out


def dxvk_d3d9_hash() -> str:
    """The tool's 32-bit DXVK d3d9.dll digest; "" without a build."""
    if env.tool_dir is None:
        return ""
    return sha256(env.tool_dir / "files" / "lib" / "wine" / "dxvk"
                  / "i386-windows" / "d3d9.dll")


def prefix_d3d9_hash() -> str:
    return sha256(env.prefix / "drive_c" / "windows" / "syswow64"
                  / "d3d9.dll")


def prefix_legacy_hashes() -> dict[str, str]:
    """Provider labels of the prefix's own legacy DLL copies.

    The session-start rewrite is the whole coexistence mechanism, so every
    run records what Proton actually left in syswow64 -- labelled through
    the same reference table the backend verdict uses, with the raw digest
    kept for files no reference explains.
    """
    refs = reference_hashes()
    out = {}
    for base in ("d3d8.dll", "ddraw.dll"):
        digest = sha256(env.prefix / "drive_c" / "windows" / "syswow64"
                        / base)
        out[base] = refs.get(digest, digest[:16] or "missing")
    return out


# --------------------------------------------------------------------------
# static preconditions
# --------------------------------------------------------------------------
def run_quiet(cmd: list[str], timeout: int = 120) -> tuple[int, str]:
    """Run a command, return (rc, combined output)."""
    try:
        # errors="replace": Windows programs in the prefix print in the ANSI
        # code page, and one trademark sign in a window title (cp1252 0x99,
        # "Sekiro(TM)") is not UTF-8 -- strict decoding raises on it and
        # takes the whole hotkey injection down with it.
        p = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True,
                           errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def check(appid: str, renderer: str) -> int:
    """Everything that must hold before a launch is worth attempting."""
    fail = 0

    def report(ok: bool, what: str, detail: str = "") -> None:
        nonlocal fail
        print(("PASS: " if ok else "FAIL: ") + what)
        if detail:
            print("      " + detail)
        if not ok:
            fail = 1

    print(f"tool: {env.tool}")

    report(renderer in ALL_RENDERERS,
           f"renderer '{renderer}' is a valid spelling",
           "" if renderer in ALL_RENDERERS
           else "want: " + " ".join(sorted(ALL_RENDERERS)))

    # With the app cache, as the launcher judges an install: a Linux build
    # in a shared library can hold an .exe too.
    metadata = steam_game_metadata()
    games = installed_games(metadata)
    entry = games.get(appid)
    if entry is None:
        report(False, f"appid {appid} has an installed manifest")
        return 1
    name, installdir = entry
    state = install_state(installdir, metadata)
    report(state == READY, f"{name} ({appid}) install state", state)

    root = game_install_root(installdir)
    report(root is not None, "install tree located",
           str(root) if root else "")

    want = dxvk_d3d9_hash()
    have = prefix_d3d9_hash()
    report(bool(want) and want == have,
           "syswow64/d3d9.dll is byte-identical to the tool's DXVK build",
           have or "missing")

    if renderer == "d7vk":
        rc, out = run_quiet(["sh", "patches/40-d7vk-steam-overlay.sh",
                             "check", str(env.tool_dir)])
        report(rc == 0, "patch 40 (d7vk overlay loader order) is applied",
               "" if rc == 0 else out.strip().splitlines()[-1])

    rc, out = run_quiet([sys.executable, "winsteam_renderer.py",
                         "status", appid, renderer])
    report(rc == 0, f"winsteam_renderer.py status {appid} {renderer}",
           "" if rc == 0 else out.strip().splitlines()[-1])

    return fail


# --------------------------------------------------------------------------
# configuring the launch: games.conf is how winsteam-game.sh is told
# --------------------------------------------------------------------------
def configure_conf(appid: str, renderer: str, extra_env: dict[str, str],
                   extra_conf: dict[str, str] | None = None,
                   purge: set[str] | None = None) -> None:
    """Set RENDERER= (and merge ENV=) in the game's games.conf section.

    GamesConf preserves comments and unrelated keys, and save() writes the
    project's .bak beside the file first. ENV merging is by variable name so
    a harness run does not stack duplicates onto a user's existing value.
    extra_conf sets whole keys (ARGS= for launch switches, ...) verbatim.
    purge drops named ENV variables that are absent from extra_env, so a
    per-run value from an earlier run cannot leak into this one.
    """
    for key, val in extra_env.items():
        if " " in val or " " in key:
            # winsteam-game.sh exports $GAME_ENV unquoted; a space silently
            # truncates the value and exports garbage. Refuse here instead.
            raise ValueError(f"ENV value may not contain spaces: {key}={val}")
    conf = GamesConf(env.games_conf)
    vals = conf.get(appid) or {}
    vals["RENDERER"] = renderer
    tokens = [t for t in (vals.get("ENV") or "").split()
              if t.partition("=")[0] not in extra_env
              and t.partition("=")[0] not in (purge or ())]
    tokens += [f"{k}={v}" for k, v in extra_env.items()]
    vals["ENV"] = " ".join(tokens)
    vals.update(extra_conf or {})
    conf.put(appid, vals)
    conf.save()
    log(f"  games.conf: [{appid}] RENDERER={renderer}"
        + (f" ENV={vals['ENV']}" if vals["ENV"] else "")
        + "".join(f" {k}={v}" for k, v in (extra_conf or {}).items()))


# --------------------------------------------------------------------------
# preparing the title: the game's OWN renderer selection, not WinSteam's
# --------------------------------------------------------------------------
def set_ini_key(path: Path, section: str, key: str, value: str) -> str:
    """Set key=value inside [section] of a game ini, keeping line endings.

    Replaces the first assignment of the key inside that section only; a
    key that is not already present is a failure, not an append -- these
    engines ignore keys outside the positions they wrote themselves, and a
    silent append would report success while changing nothing.
    Returns a one-line description for the evidence record.
    """
    try:
        # newline="" keeps \r\n visible; read_text would translate it away
        # and the rewrite would silently convert the whole file to LF.
        with path.open("r", errors="replace", newline="") as f:
            raw = f.read()
    except OSError as e:
        return f"FAILED reading {path.name}: {e}"
    nl = "\r\n" if "\r\n" in raw else "\n"
    want = f"{key}={value}"
    out: list[str] = []
    old = ""
    in_section = replaced = False
    for ln in raw.splitlines():
        s = ln.strip()
        if s.startswith("[") and s.endswith("]"):
            in_section = s[1:-1].lower() == section.lower()
        elif (in_section and not replaced
                and s.split("=", 1)[0].strip().lower() == key.lower()):
            if s == want:
                return f"{path.name}: {want} (already set)"
            old = s
            out.append(want)
            replaced = True
            continue
        out.append(ln)
    if not replaced:
        return f"FAILED: [{section}] {key} not found in {path.name}"
    try:
        with path.open("w", newline="") as f:
            f.write(nl.join(out) + nl)
    except OSError as e:
        return f"FAILED writing {path.name}: {e}"
    return f"{path.name}: {want} (was: {old})"


def import_reg(path: Path) -> str:
    """Import a .reg file into the prefix registry with regedit /S.

    The path crosses into the prefix via the Z: drive; a generous timeout
    because runinprefix may cold-start the pressure-vessel container.
    Returns a one-line description for the evidence record.
    """
    if not path.is_file():
        return f"FAILED: {path} does not exist"
    zpath = "Z:" + str(path).replace("/", "\\")
    rc, out = run_in_prefix("C:\\windows\\syswow64\\regedit.exe", "/S",
                            zpath, timeout=600)
    if rc != 0:
        tail = out.strip().splitlines()[-1] if out.strip() else ""
        return f"FAILED regedit /S {path.name} (rc={rc}) {tail}"
    return f"imported {path.name}"


def swap_exe(game_root: Path, target: str, source: str) -> str:
    """Replace the Steam launch target with another exe from the game dir.

    Fallout Tactics' Play entry runs TacticsLauncher.exe, which exits after
    spawning the real game -- and this client only ever starts gameoverlayui
    for the process it launched itself, so the overlay stays dark for any
    child (measured: hook active in BOS_HR.exe, no UI spawn, no
    hot-key watcher). Making the launch target BE the game is the fix; the
    original is kept beside it as <target>.orig and a Steam validate also
    restores it. Idempotent across runs.
    """
    dst, src = game_root / target, game_root / source
    orig = game_root / (target + ".orig")
    try:
        if not src.is_file():
            return f"FAILED: {source} does not exist"
        if sha256(dst) == sha256(src):
            return f"{target} is already {source} (swapped earlier)"
        if not orig.exists():
            orig.write_bytes(dst.read_bytes())
        dst.write_bytes(src.read_bytes())
    except OSError as e:
        return f"FAILED swapping {target}: {e}"
    return f"{target} <- {source} (original kept as {orig.name})"


def hide_file(game_root: Path, rel: str) -> str:
    """Rename a game file aside so the prefix-staged one loads instead.

    Both Fallouts ship a ddraw.dll beside the exe (the res-patch/extender
    shim); the loader takes it before syswow64, so the D7VK payload is
    never mapped and every run is WRONG-PATH. Renamed to <name>.disabled,
    restored by renaming back or by a Steam validate. Idempotent.
    """
    src = game_root / rel
    dst = game_root / (rel + ".disabled")
    if not src.exists():
        return (f"{rel} already hidden" if dst.exists()
                else f"FAILED: {rel} does not exist")
    try:
        src.replace(dst)
    except OSError as e:
        return f"FAILED hiding {rel}: {e}"
    return f"hid {rel} (now {dst.name})"


def link_file(game_root: Path, name: str, target: str) -> str:
    """Symlink game_root/name -> target so a swapped-in exe finds its assets.

    Moto Racer's real game binaries live in per-game subdirectories; the
    swap puts game.exe at the collection root, where its relative data/
    lookups miss (measured: the per-game .NET launcher died
    writing <root>/data/config.txt). Wine resolves Linux symlinks, so one
    link beside the swapped exe repairs the layout. Idempotent; a Steam
    validate leaves the link alone (it is not depot content).
    """
    dst = game_root / name
    try:
        if dst.is_symlink():
            if os.readlink(dst) == target:
                return f"{name} already links {target}"
            dst.unlink()
        elif dst.exists():
            return f"FAILED: {name} exists and is not a symlink"
        dst.symlink_to(target)
    except OSError as e:
        return f"FAILED linking {name}: {e}"
    return f"linked {name} -> {target}"


def write_text_file(game_root: Path, rel: str, content: str) -> str:
    """Write a small game config file verbatim, keeping the first original.

    Moto Racer's game.exe takes its whole argument line from
    data/config.txt -- writing that file is the .NET launcher's entire
    launch step (measured), and its default line selects
    -NoD3D, the software path. The tier under test needs the -D3D line,
    so the harness takes over the launcher's job. Original kept once as
    <rel>.orig; idempotent.
    """
    dst = game_root / rel
    orig = game_root / (rel + ".orig")
    try:
        if dst.exists():
            if dst.read_text(errors="replace") == content:
                return f"{rel} already written"
            if not orig.exists():
                orig.write_bytes(dst.read_bytes())
        dst.write_text(content)
    except OSError as e:
        return f"FAILED writing {rel}: {e}"
    return f"wrote {rel}: {content!r}"


def prepare_title(info: dict, game_root: Path | None, rec: dict) -> None:
    """Apply the title's own renderer-forcing config before launch.

    configure_conf tells WinSteam which backend to stage; this tells the
    GAME which renderer to ask for -- the ini key or registry value the
    title itself reads. Both are needed: a game left on its stock choice
    (Deus Ex ships selecting Glide) never touches the staged backend.
    """
    notes: list[str] = []
    for rel, section, key, value in info.get("ini", ()):
        notes.append(set_ini_key(game_root / rel, section, key, value)
                     if game_root else "FAILED: no install root for ini edit")
    # write before reg: a written .reg (Thief's virtual desktop) must
    # exist before the import pass reaches it.
    for rel, content in info.get("write", ()):
        notes.append(write_text_file(game_root, rel, content)
                     if game_root else "FAILED: no install root for write")
    for rel in info.get("reg", ()):
        notes.append(import_reg(game_root / rel)
                     if game_root else "FAILED: no install root for reg import")
    for target, source in info.get("swap", ()):
        notes.append(swap_exe(game_root, target, source)
                     if game_root else "FAILED: no install root for exe swap")
    for rel in info.get("hide", ()):
        notes.append(hide_file(game_root, rel)
                     if game_root else "FAILED: no install root for hide")
    for name, target in info.get("link", ()):
        notes.append(link_file(game_root, name, target)
                     if game_root else "FAILED: no install root for link")
    if notes:
        rec["evidence"]["prepare"] = notes
        for n in notes:
            log("  prepare: " + n)


# --------------------------------------------------------------------------
# launch and process tracking
# --------------------------------------------------------------------------
def steam_logs() -> Path:
    return env.steam_dir / "logs"


def snapshot(path: Path) -> tuple[int, float]:
    """(size, mtime) of a log before launch, (0, 0.0) when absent."""
    try:
        st = path.stat()
        return st.st_size, st.st_mtime
    except OSError:
        return 0, 0.0


def launch_session(appid: str, launch_log: Path,
                   restart: bool = True) -> subprocess.Popen:
    """Start winsteam-game.sh in the background with a forced restart.

    The script blocks until the client exits, so it stays a background child
    for the whole run; FORCE_RESTART=1 because a renderer only takes effect
    at client start (games inherit steam.exe's environment).

    restart=False instead dispatches steam://rungameid into the running
    session -- the hatch winsteam-game.sh:186 documents. The game inherits
    the session's environment verbatim; nothing recomputes renderer env or
    prefix DLLs, which is exactly the property the coexistence test measures.
    """
    if not restart:
        out = launch_log.open("w")
        proc = subprocess.Popen(["sh", "./winsteam-url-handler.sh",
                                 f"steam://rungameid/{appid}"], cwd=REPO,
                                stdout=out, stderr=out,
                                start_new_session=True)
        out.close()
        log(f"  dispatched steam://rungameid/{appid} into the live session")
        return proc
    run_env = dict(os.environ, FORCE_RESTART="1")
    out = launch_log.open("w")
    proc = subprocess.Popen(["sh", "./winsteam-game.sh", appid], cwd=REPO,
                            env=run_env, stdout=out, stderr=out,
                            start_new_session=True)
    out.close()
    log(f"  launched winsteam-game.sh {appid} (pid {proc.pid})")
    return proc


def console_launch_line(appid: str, since_size: int) -> tuple[str, str]:
    """(exe, installdir) from the newest game-process client line.

    'Game process added' is logged at CreateProcess time and is the only
    line some titles get (Fallout Tactics' launcher never produces the
    'updated' line -- matching on that alone fails every scripted launch
    while the launcher sits waiting for its Play click).
    Only text appended after `since_size` counts, so a line from a previous
    session of the same game cannot satisfy this launch.
    """
    clog = steam_logs() / "console_log.txt"
    try:
        with clog.open("rb") as f:
            # Steam rotates this log on client restart -- which FORCE_RESTART
            # guarantees. A pre-launch snapshot larger than the fresh file
            # would seek past everything; a rotated log is read from 0.
            if clog.stat().st_size < since_size:
                since_size = 0
            f.seek(since_size)
            tail = f.read().decode(errors="replace")
    except OSError:
        return "", ""
    exe = gdir = ""
    for line in tail.splitlines():
        if (f"Game process updated : AppID {appid} " not in line
                and f"Game process added : AppID {appid} " not in line):
            continue
        # The logged path can carry arguments after the exe; take the last
        # .exe path component. Steam names the LAUNCHER here, which may not
        # be the process that renders -- the directory is the reliable part.
        parts = [p for p in line.replace('"', "\\").split("\\")
                 if p.lower().endswith(".exe")]
        if parts:
            exe = parts[-1].split()[0]
        if "steamapps\\common\\" in line:
            after = line.split("steamapps\\common\\", 1)[1]
            gdir = after.split("\\", 1)[0].strip('"')
    return exe, gdir


def resolve_game_pid(exe: str, installdir: str) -> int | None:
    """Host pid of the process rendering the game, newest match first.

    Directory match first: Steam logs the launcher, and the child that
    actually renders can be called anything. Never a bare pgrep -f -- the
    shell that ran this script would self-match.
    """
    needle = f"\\{installdir}\\".encode() if installdir else None
    exe15 = exe[:15].encode() if exe else None
    best: tuple[float, int] | None = None
    me = os.getpid()
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit() or int(entry.name) == me:
            continue
        pid = int(entry.name)
        try:
            cmdline = Path(entry.path, "cmdline").read_bytes()
            starttime = float(
                Path(entry.path, "stat").read_text().rsplit(") ", 1)[1]
                .split()[19])
        except (OSError, IndexError, ValueError):
            continue
        matched = bool(needle and needle in cmdline)
        if not matched and exe15:
            try:
                comm = Path(entry.path, "comm").read_bytes().strip()
            except OSError:
                continue
            matched = comm == exe15
        if not matched and installdir and session_pid(pid):
            # A launcher that starts the real game by a RELATIVE path
            # (Outlast: OutlastLauncher.exe -> Binaries\Win64\OLGame.exe)
            # leaves nothing to match by name, and the launcher itself is
            # gone by the time anyone looks. Measured on the running game:
            # comm is empty and the command line is
            # " -installed -seekfreeloadingpcconsole" -- argv[0] is EMPTY,
            # so there is no ".exe" in it either, and requiring one never
            # matches. What is left is that
            # the process belongs to the session and its working directory
            # is the game's install tree.
            try:
                cwd = os.readlink(Path(entry.path, "cwd"))
            except OSError:
                cwd = ""
            matched = f"/steamapps/common/{installdir}/" in cwd + "/"
        if matched and (best is None or starttime > best[0]):
            best = (starttime, pid)
    return best[1] if best else None


def wait_for_game(appid: str, clog_size: int, timeout: int) -> tuple[int, str]:
    """(host pid, installdir) once the game process exists, (0, '') on timeout."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        exe, gdir = console_launch_line(appid, clog_size)
        if exe or gdir:
            pid = resolve_game_pid(exe, gdir)
            if pid:
                log(f"  game process: pid {pid} ({exe or gdir})")
                return pid, gdir
        time.sleep(2)
    return 0, ""


# --------------------------------------------------------------------------
# running Windows probes beside the game
# --------------------------------------------------------------------------
# Deliberately NOT winsteam-run-in-prefix.sh: that uses proton's `run` verb,
# which re-runs update_prefix with the CURRENT environment -- measured
# rewriting syswow64/ddraw.dll mid-session because the probe shell lacked
# the game's PROTON_D7VK_DDRAW. `runinprefix` joins the wineserver
# without touching prefix state, which is the only safe verb while a session
# this harness did not configure is alive.
_INPREFIX_SCRIPT = r'''
  S="$1"; PREFIX="$2"; TOOL="$3"; WL="$4"; AID="$5"; RT="$6"; EXE="$7"; shift 7
  export STEAM_COMPAT_CLIENT_INSTALL_PATH="$S" STEAM_COMPAT_DATA_PATH="$PREFIX"
  export PROTON_NATIVE_STEAM=1 PROTON_ENABLE_WAYLAND="$WL"
  export SteamGameId="$AID" SteamAppId="$AID"
  "$RT/_v2-entry-point" --verb=run -- \
    "$TOOL/proton" runinprefix "$EXE" "$@"
'''


def run_in_prefix(exe: Path | str, *args: str,
                  timeout: int = 60) -> tuple[int, str]:
    """Run a Windows program as a sibling of whatever the prefix is running."""
    shell = ["sh", "-c",
             '. ./winsteam-env.sh >/dev/null 2>&1; '
             'script="$1"; shift; winsteam_run_shell "$script" "$@"',
             "_", _INPREFIX_SCRIPT,
             str(env.steam_root), str(env.prefix_root), str(env.tool_dir),
             "1" if env.cfg.get("WINSTEAM_WAYLAND", "1") == "1" else "0",
             env.appid, str(env.active_runtime_dir()), str(exe), *args]
    try:
        p = subprocess.run(shell, cwd=REPO, capture_output=True, text=True,
                           errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as e:
        return 1, str(e)
    except OSError as e:
        return 1, str(e)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def prefix_windows() -> list[str]:
    """Visible top-level windows in the prefix, one description per line."""
    rc, out = run_in_prefix(OUT_DIR / "list-windows.exe")
    return [ln for ln in out.splitlines() if ln.startswith("win pid=")]


# --------------------------------------------------------------------------
# overlay log capture
# --------------------------------------------------------------------------
def capture_overlay_logs(appid: str, tag: str,
                         renderer_snap: dict[str, tuple[int, float]]) -> dict:
    """Copy the per-process overlay logs the moment they are worth keeping.

    gameoverlay_renderer.txt belongs to whichever process attached LAST and
    is clobbered by crash handlers, so it is copied immediately and the copy
    is what every later assertion reads. A log identical to its pre-launch
    snapshot (same size and mtime) is stale and does not count.
    """
    out = {}
    src = renderer_log(appid, renderer_snap)
    if snapshot(src) == renderer_snap.get(src.name):
        log("  gameoverlay_renderer.txt unchanged since before launch")
        return out
    if src.name != "gameoverlay_renderer.txt":
        out["renderer_log_slot"] = src.name
        log(f"  this game's overlay log is {src.name}")
    for name, src in (("gameoverlay_renderer.txt", src),
                      ("gameoverlay_ui.txt",
                       steam_logs() / "gameoverlay_ui.txt")):
        dst = OUT_DIR / f"{STAGE}-{tag}-{name}"
        try:
            dst.write_bytes(src.read_bytes())
            out[name] = str(dst.relative_to(REPO))
        except OSError:
            pass
    text = read_text(OUT_DIR / f"{STAGE}-{tag}-gameoverlay_renderer.txt")
    if f"GameID = {appid}," not in text:
        log(f"  captured renderer log is not for GameID {appid}")
    return out


def read_text(path: Path) -> str:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def renderer_snapshots() -> dict[str, tuple[int, float]]:
    """(size, mtime) of every overlay log slot, taken before a launch.

    A slot still identical to this afterwards is a previous run's file --
    same GameID and all -- and must not be mistaken for the new process.
    """
    try:
        return {p.name: snapshot(p)
                for p in steam_logs().glob("gameoverlay_renderer*.txt")}
    except OSError:
        return {}


def renderer_log(appid: str,
                 stale: dict[str, tuple[int, float]] | None = None) -> Path:
    """The overlay renderer log this game is writing.

    The overlay keeps one log per attached process, in numbered slots:
    gameoverlay_renderer.txt, gameoverlay_renderer.1.txt, ... Slot 0 is
    simply whoever attached first, and that is not always the game. In a
    session whose environment enables Steam's Vulkan layer (every d7vk and
    vulkan launch), the client's own steamwebhelper.exe loads the layer too
    and takes slot 0 under the session's GameID, pushing the game to slot 1
    (measured on The Longest Journey, 6310: "Showing overlay" twice in
    slot 1, so a poll of slot 0 alone calls the run a failure).

    So: the newest slot whose header names this GameID, ignoring any slot
    unchanged since the pre-launch snapshots in `stale`. Falls back to slot
    0, which is where the game lands when nothing else attached, so callers
    always get a path worth polling.
    """
    logs = steam_logs()
    best: tuple[float, Path] | None = None
    try:
        slots = [p for p in logs.glob("gameoverlay_renderer*.txt")
                 if ".previous" not in p.name]
    except OSError:
        slots = []
    for path in slots:
        if stale and snapshot(path) == stale.get(path.name):
            continue
        try:
            with path.open(errors="replace") as handle:
                head = handle.read(2048)
            stamp = path.stat().st_mtime
        except OSError:
            continue
        if f"GameID = {appid}," in head and (best is None or stamp > best[0]):
            best = (stamp, path)
    return best[1] if best else logs / "gameoverlay_renderer.txt"


# --------------------------------------------------------------------------
# D7VK log capture: which options really applied, and how many presents
# --------------------------------------------------------------------------
def d7vk_log_dir() -> Path:
    # Matches the D7VK_LOG_PATH the harness sets (C:\windows\temp); the log
    # file is <exe>_ddraw.log and only exists when that variable is set.
    return env.prefix / "drive_c" / "windows" / "temp"


def clear_d7vk_logs() -> None:
    """Delete pre-run *_ddraw.log files so parsing cannot read a stale run."""
    for p in d7vk_log_dir().glob("*_ddraw.log"):
        try:
            p.unlink()
        except OSError:
            pass


def collect_d7vk_logs(appid: str, tag: str, rec: dict) -> None:
    """Copy this run's *_ddraw.log files and parse present evidence.

    The instrumented payload logs "PresentCount: <kind> <site> n=<N>" at
    debug on the first and every 256th present per site; the max n per site
    is that site's count so far, and the per-kind totals distinguish zero
    presents from suppressed ones. The echoed "ddraw.* = ..." option lines
    are the proof of which options D7VK actually applied. All fields stay
    empty against a payload without the instrumentation.

    The Direct3D frontend is proven from stock D7VK logs: the info-level
    "operating in D3DN compatibility mode" lines are cumulative-downgrade
    flags, so the LAST one per exe log is that exe's effective mode; the
    debug-level "D3DnDevice: Created a new device" lines prove the device
    (and thus the D3D9/Vulkan swapchain the overlay needs) was actually
    created -- compat/interface lines alone are not that proof (measured
    on Fallout Tactics: three D3D7Interface objects and zero devices).
    The frontend is attributed to the device-creating exe, so a
    launcher's probe cannot mislabel the game's tier.
    """
    sites: dict[str, int] = {}
    options: list[str] = []
    shadow = False
    copied = []
    compat_by_exe: dict[str, list[str]] = {}
    devices_by_exe: dict[str, dict[str, int]] = {}
    create_calls: dict[str, int] = {}
    mode_lines: list[str] = []
    for src in sorted(d7vk_log_dir().glob("*_ddraw.log")):
        dst = OUT_DIR / f"{STAGE}-{tag}-ddraw-{src.stem}.log"
        try:
            dst.write_bytes(src.read_bytes())
        except OSError:
            continue
        copied.append(str(dst.relative_to(REPO)))
        text = read_text(dst)
        if "Creating shadow surface" in text:
            shadow = True
        for ln in text.splitlines():
            if ln.startswith("info:    ddraw."):
                opt = ln[len("info:    "):]
                if opt not in options:
                    options.append(opt)
            elif "PresentCount: " in ln:
                rest = ln.split("PresentCount: ", 1)[1].split()
                if len(rest) != 3 or not rest[2].startswith("n="):
                    continue
                kind, site = rest[0], rest[1]
                try:
                    num = int(rest[2][2:])
                except ValueError:
                    continue
                key = f"{kind} {site}"
                sites[key] = max(sites.get(key, 0), num)
            elif "interface is now operating in D3D" in ln:
                ver = ln.split("operating in D3D", 1)[1][:1]
                if ver.isdigit():
                    compat_by_exe.setdefault(src.stem, []).append(f"d3d{ver}")
            elif "Device: Created a new device" in ln:
                for tok in ln.split():
                    if tok.startswith("D3D") and tok.endswith("Device:"):
                        ver = tok[3:4]
                        if ver.isdigit():
                            per = devices_by_exe.setdefault(src.stem, {})
                            key = f"d3d{ver}"
                            per[key] = per.get(key, 0) + 1
                        break
            elif ("Interface::CreateDevice:" in ln
                    or "DDrawSurface::CreateDeviceInternal:" in ln):
                caller = ln.split("::", 1)[0].split()[-1]
                create_calls[caller] = create_calls.get(caller, 0) + 1
            elif (("SetDisplayMode" in ln or "SetCooperativeLevel" in ln)
                    and ln not in mode_lines and len(mode_lines) < 24):
                mode_lines.append(ln)
    counts: dict[str, int] = {}
    for key, num in sites.items():
        kind = key.split()[0].replace("-", "_")
        counts[kind] = counts.get(kind, 0) + num
    devices: dict[str, int] = {}
    for per in devices_by_exe.values():
        for ver, num in per.items():
            devices[ver] = devices.get(ver, 0) + num
    frontend = None
    if devices_by_exe:
        best = max(devices_by_exe,
                   key=lambda s: sum(devices_by_exe[s].values()))
        if compat_by_exe.get(best):
            frontend = compat_by_exe[best][-1]
    if frontend is None:
        finals = {seq[-1] for seq in compat_by_exe.values() if seq}
        if len(finals) == 1:
            frontend = finals.pop()
    rec["present_counts"] = counts
    rec["shadow_created"] = shadow
    rec["d7vk_options"] = options
    rec["d3d_frontend"] = frontend
    rec["d3d_devices"] = devices
    rec["d3d_device_created"] = bool(devices) if copied else None
    if any("SetDisplayMode" in ln for ln in mode_lines) or "flip" in counts:
        rec["fullscreen"] = True
    elif counts and set(counts) <= {"windowed"}:
        rec["fullscreen"] = False
    rec["evidence"]["present_sites"] = sites
    rec["evidence"]["ddraw_logs"] = copied
    rec["evidence"]["d3d_compat_by_exe"] = compat_by_exe
    rec["evidence"]["d3d_devices_by_exe"] = devices_by_exe
    rec["evidence"]["create_device_calls"] = create_calls
    rec["evidence"]["mode_lines"] = mode_lines
    log(f"  d7vk: presents={counts or '{}'} shadow={shadow}"
        f" frontend={frontend} devices={devices or '{}'}")


def console_overlay_ui_started(clog_size: int) -> bool:
    """Did the client log 'GameOverlay: started ...gameoverlayui...' since launch?"""
    clog = steam_logs() / "console_log.txt"
    try:
        with clog.open("rb") as f:
            if clog.stat().st_size < clog_size:
                clog_size = 0    # rotated on the client restart; read all
            f.seek(clog_size)
            tail = f.read().decode(errors="replace")
    except OSError:
        return False
    return any("GameOverlay: started" in ln and "gameoverlayui" in ln.lower()
               for ln in tail.splitlines())


# --------------------------------------------------------------------------
# backend proof: what the game process actually mapped
# --------------------------------------------------------------------------
def mapped_files(pid: int) -> set[str]:
    """Unique file paths mapped into a process, from /proc/<pid>/maps."""
    out: set[str] = set()
    try:
        for line in Path(f"/proc/{pid}/maps").read_text().splitlines():
            parts = line.split(None, 5)
            if len(parts) == 6 and parts[5].startswith("/"):
                out.add(parts[5])
    except OSError:
        pass
    return out


def backend_verdict(pid: int, renderer: str,
                    game_root: Path | None) -> tuple[bool | None, list[str]]:
    """Did the process map the declared renderer's modules?

    Identified by content, not by name: D7VK's ddraw.dll and wined3d's
    ddraw.dll share a basename, and the only difference that matters is which
    bytes are in the file the process mapped. None means it could not be
    measured (process already gone).
    """
    paths = mapped_files(pid)
    if not paths:
        return None, ["process not readable; no module list"]
    refs = reference_hashes()

    def providers(basename: str) -> list[tuple[str, str]]:
        """Every (provider label, path) mapped under this basename.

        All of them, not the first: a D7VK game maps BOTH the payload
        ddraw.dll (syswow64) and wine's builtin (the proxy target for plain
        DirectDraw), and picking one by set order flips the verdict.
        """
        return [(refs.get(sha256(Path(p)), "unknown"), p)
                for p in sorted(paths)
                if p.lower().endswith("/" + basename)]

    def provider_any(basename: str, want: str) -> tuple[bool, str]:
        found = providers(basename)
        ok = any(label == want for label, _ in found)
        return ok, ", ".join(f"{label} {p}" for label, p in found) or "none"

    def in_game_dir(basename: str) -> bool:
        return bool(game_root) and any(
            p.lower().endswith("/" + basename)
            and str(game_root) in p for p in paths)

    notes: list[str] = []

    def need(ok: bool, what: str) -> bool:
        notes.append(("mapped: " if ok else "MISSING: ") + what)
        return ok

    if renderer == "d7vk":
        ok, found = provider_any("ddraw.dll", "d7vk-ddraw")
        return need(ok, f"D7VK ddraw.dll (found: {found})"), notes
    if renderer == "d3d8":
        ok8, found8 = provider_any("d3d8.dll", "dxvk-d3d8")
        ok = need(ok8, f"DXVK d3d8.dll (found: {found8})")
        ok9, found9 = provider_any("d3d9.dll", "dxvk-d3d9")
        ok &= need(ok9, f"DXVK d3d9.dll (found: {found9})")
        okd, foundd = provider_any("ddraw.dll", "d7vk-ddraw")
        if okd:
            ok = need(False, f"no D7VK ddraw.dll (found one: {foundd})") and ok
        return ok, notes
    if renderer == "d3d9":
        ok9, found9 = provider_any("d3d9.dll", "dxvk-d3d9")
        return need(ok9, f"DXVK d3d9.dll (found: {found9})"), notes
    if renderer == "opengl":
        return need(any(p.lower().endswith("/opengl32.dll") for p in paths),
                    "opengl32.dll"), notes
    if renderer == "vulkan":
        return need(any(p.lower().endswith("/vulkan-1.dll") for p in paths),
                    "vulkan-1.dll"), notes
    if renderer == "dxwrapper":
        ok = need(in_game_dir("ddraw.dll") or in_game_dir("d3d8.dll"),
                  "dxwrapper proxy DLL from the game directory")
        ok9, found9 = provider_any("d3d9.dll", "dxvk-d3d9")
        ok &= need(ok9, f"DXVK d3d9.dll (found: {found9})")
        return ok, notes
    # dxvk / vkd3d: the corpus never routes here; presence of dxgi is enough
    # to say the D3D10+ path was taken at all.
    return need(any(p.lower().endswith("/dxgi.dll") for p in paths),
                "dxgi.dll"), notes


LEGACY_DLLS = ("ddraw.dll", "d3d8.dll", "d3d9.dll", "opengl32.dll",
               "vulkan-1.dll")


def legacy_module_providers(pid: int) -> dict[str, list[str]]:
    """Provider label + path for every mapped legacy-tier module.

    Evidence, not verdict: backend_verdict answers only the declared
    renderer's question, but a coexistence diagnosis needs every provider of
    every legacy DLL the process mapped -- a wrong path shows up here as the
    module that should not be present, whatever renderer the run declared.
    """
    paths = mapped_files(pid)
    refs = reference_hashes()
    out: dict[str, list[str]] = {}
    for base in LEGACY_DLLS:
        found = [f"{refs.get(sha256(Path(p)), 'unknown')} {p}"
                 for p in sorted(paths)
                 if p.lower().endswith("/" + base)]
        if found:
            out[base] = found
    return out


def proton_log_path() -> Path:
    """Proton's per-session wine log (under PROTON_LOG=1): removed at
    session start, then appended for the client and every rungameid launch
    the session hosts.

    Proton writes to $PROTON_LOG_DIR or $HOME -- and the session's HOME is
    the flatpak app sandbox, not the user's (measured: a gate run's log
    appeared in ~/.var/app/com.valvesoftware.Steam). Prefer
    whichever candidate already holds the file so pre-run snapshots and
    post-run reads agree on the same path.
    """
    name = f"steam-{env.appid}.log"
    candidates = []
    if os.environ.get("PROTON_LOG_DIR"):
        candidates.append(Path(os.environ["PROTON_LOG_DIR"]))
    if env.steam_root and "/.var/app/" in str(env.steam_root):
        candidates.append(env.steam_root.parents[2])
    candidates.append(Path.home())
    for base in candidates:
        if (base / name).exists():
            return base / name
    return candidates[0] / name


LOADDLL_RE = re.compile(
    r'^([\d.]+):([0-9a-f]+):[0-9a-f]+:trace:loaddll:\w+ '
    r'Loaded L"(.+?)" at \S+: (\w+)')


def loaddll_events(installdir: str, since: int,
                   path: Path | None = None) -> dict:
    """Ordered first-loads of the legacy-tier DLLs for the newest game pid.

    /proc maps are unordered, so wine's +loaddll trace is the only place
    load ORDER exists. Reads the proton session log from byte `since`
    (from 0 if the file shrank -- proton removes it at session start;
    unlike the overlay's renderer log this one is append-only, so offsets
    are safe). The game's wine pid is the newest one that loaded a module
    from the title's install dir. Evidence only, never fatal: an empty
    dict means the session env carried no loaddll channel.
    """
    src = path or proton_log_path()
    try:
        if src.stat().st_size < since:
            since = 0
        with src.open("rb") as fh:
            fh.seek(since)
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return {}
    marker = f"\\steamapps\\common\\{installdir}\\".lower() \
        if installdir else ""
    per_pid: dict[str, list[tuple[str, str, str]]] = {}
    game_pid = ""
    for line in text.splitlines():
        m = LOADDLL_RE.match(line)
        if not m:
            continue
        ts, wpid, dll, kind = m.groups()
        dll = dll.replace("\\\\", "\\")
        per_pid.setdefault(wpid, []).append((ts, dll, kind))
        if marker and marker in dll.lower():
            game_pid = wpid
    if not game_pid:
        return {"lines": sum(len(v) for v in per_pid.values()),
                "note": "no game-dir module in loaddll trace"}
    order: list[str] = []
    seen: set[str] = set()
    for ts, dll, kind in per_pid[game_pid]:
        base = dll.rsplit("\\", 1)[-1].lower()
        if (base in LEGACY_DLLS or marker in dll.lower()) \
                and base not in seen:
            seen.add(base)
            order.append(f"{len(order) + 1} {ts} {base} {dll} {kind}")
    return {"order": order, "wine_pid": game_pid,
            "lines": len(per_pid[game_pid])}


class ModuleOrderSampler:
    """First-seen order of legacy-tier modules, polled from /proc maps.

    Wine's +loaddll channel cannot reach the harness here: PROTON_LOG
    captures only the client bootstrap (~48 lines, measured on a
    dual-load gate run) because the re-exec'd Steam client detaches its
    stderr and games inherit the detached handles. Polling maps is the
    honest fallback: a module loaded dynamically (a renderer picked from
    a menu, an HRP mode engaging) orders cleanly at the poll interval,
    while modules already present in a pid's first sample are static
    imports -- their relative order lives in the PE import table, and
    they are labeled INITIAL rather than given a fake ordering.

    Follows resolve_game_pid each tick, so a launcher chain (Max Payne's
    MFC frontend spawning the engine) yields one first-seen list per pid.
    """

    def __init__(self, installdir: str) -> None:
        self.installdir = installdir
        self.t0 = time.time()
        self.entries: list[str] = []
        self._seen: dict[int, set[str]] = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> "ModuleOrderSampler":
        self._thread.start()
        return self

    def elapsed(self) -> float:
        return round(time.time() - self.t0, 1)

    def _loop(self) -> None:
        while not self._stop.wait(0.2):
            pid = resolve_game_pid("", self.installdir)
            if not pid:
                continue
            first = pid not in self._seen
            seen = self._seen.setdefault(pid, set())
            for p in sorted(mapped_files(pid)):
                base = p.rsplit("/", 1)[-1].lower()
                if base not in seen and (base in LEGACY_DLLS
                                         or base.endswith(".exe")):
                    seen.add(base)
                    mark = "INITIAL" if first else f"t={self.elapsed()}s"
                    self.entries.append(f"pid {pid} {mark} {base} {p}")

    def stop(self) -> list[str]:
        self._stop.set()
        self._thread.join(timeout=5)
        return self.entries


def parse_require(spec: str | None) -> list[tuple[str, str]]:
    """--require=<label>:<basename>,... into (provider label, basename)."""
    out: list[tuple[str, str]] = []
    for part in (spec or "").split(","):
        if ":" in part:
            label, base = part.split(":", 1)
            out.append((label, base.lower()))
        elif part:
            log(f"  ignoring malformed --require part '{part}'")
    return out


def check_requirements(require: list[tuple[str, str]],
                       modules: dict[str, list[str]]) -> tuple[bool, list[str]]:
    """Evaluate --require assertions against the mapped-module providers.

    backend_verdict answers only the declared renderer's question; a
    dual-load claim needs the OTHER backend asserted too, or a run that
    quietly loaded just one records a PASS it did not earn.
    """
    ok = True
    notes: list[str] = []
    for label, base in require:
        hit = any(entry.startswith(label + " ")
                  for entry in modules.get(base, []))
        notes.append(f"require {'mapped' if hit else 'MISSING'}: "
                     f"{label} {base}")
        ok &= hit
    return ok, notes


def overlay_chain(pid: int, renderer: str,
                  game_root: Path | None) -> list[str]:
    """Diagnostic state of the overlay's own machinery in the game process.

    Separate from backend_verdict on purpose: a missing layer explains WHY
    the overlay stayed dark, but it does not change WHICH rendering path the
    game took -- conflating the two turns a plain FAIL into WRONG-PATH.
    """
    paths = mapped_files(pid)
    notes = []

    def note(ok: bool, what: str) -> None:
        notes.append(("chain: " if ok else "chain MISSING: ") + what)

    note(any(p.lower().endswith(("gameoverlayrenderer.dll",
                                 "gameoverlayrenderer64.dll"))
             for p in paths),
         "gameoverlayrenderer.dll / gameoverlayrenderer64.dll (the hook)")
    if renderer in ("d7vk", "vulkan"):
        # The Windows PE layer, never the bare name: the Linux
        # steamoverlayvulkanlayer.so also maps via the host loader and is
        # inert for the Windows client -- matching it is a false positive.
        note(any(p.lower().endswith("steamoverlayvulkanlayer.dll")
                 for p in paths), "SteamOverlayVulkanLayer.dll (PE)")
        note(bool(game_root) and any(
            p.lower().endswith("/vulkan-1.dll") and str(game_root) in p
            for p in paths), "staged vulkan-1.dll from the game directory")
    return notes


# --------------------------------------------------------------------------
# per-title knowledge the signals need
# --------------------------------------------------------------------------
# window:   substrings that identify the game's top-level window (default:
#           the manifest name). Case-insensitive.
# env:      extra per-run ENV= entries (no spaces in values).
# frame_timeout: seconds to allow between process start and a window.
TITLES: dict[str, dict] = {
    "6310": {"window": ["The Longest Journey"]},
    "6850": {"window": ["Hitman", "hitman"]},
    # The caption is "Hitman Contracts" -- no colon, so the manifest name
    # "Hitman: Contracts" never matches (measured).
    "247430": {"window": ["Hitman", "hitman"]},
    # Steam's target is a WinForms launcher choosing between the original
    # GameMaker build (D3D8, the tier subject) and the HotlineGL remaster;
    # the client never starts gameoverlayui for a launcher's child (the
    # Fallout Tactics rule), so the original build is swapped in directly.
    "219150": {"window": ["Hotline", "hotline"],
               "swap": [("HotlineMiami.exe", "HotlineMiami_Original.exe")]},
    # Every launch parks on the client's ShowCDKey dialog ("don't show me
    # this again" does not stick); the picker flag routes it to
    # dismiss_cdkey_dialog. The game then fronts its own config dialog:
    # OK pops a second, same-captioned "resolution has not been tested"
    # prompt whose only buttons are Yes/No -- both must be answered before
    # the engine starts, and nothing persists, so both steps run every
    # launch.
    # Windowed via the registry the config dialog persists to: fullscreen
    # acquires an exclusive DirectInput keyboard that swallows Shift+Tab
    # from every input path (in-prefix keybd_event AND a real compositor
    # hold, measured -- the Hitman C47 pattern), while ui and
    # the input hook stay healthy.
    "254060": {"window": ["KnightShift", "Knight"], "picker": True,
               "click": [("KnightShift Config", "OK", 3),
                         ("KnightShift Config", "Yes", 8)],
               "write": [("winsteam-ks-windowed.reg",
                          'REGEDIT4\n\n[HKEY_CURRENT_USER\\Software\\'
                          'Reality Pump\\KnightShift\\BaseGame\\Graphics\\'
                          'Default]\n"FullScreen"=dword:00000000\n')],
               "reg": ["winsteam-ks-windowed.reg"],
               "frame_timeout": 240},
    # Hitman.ini ships already selecting the Direct3D 7 renderer
    # (DrawDll RenderD3D.dll, verified) -- no config edit needed; the
    # sectionless ini is unreachable by set_ini_key anyway. No windowed
    # lever on this stack either (no native option; a wine virtual desktop
    # engages ui accounting but renders black) -- fullscreen, recorded as
    # such.
    "6900": {"window": ["Hitman", "hitman"], "frame_timeout": 240},
    # No "click" entry: Fallout Tactics' Play prompt is Steam's own multi-
    # launch-config picker, drawn in the client's CEF UI -- unreachable by
    # the Win32 clicker and pressed manually once per launch. The clicker
    # stays for titles with NATIVE pre-game dialogs.
    # TacticsLauncher.exe is a WinForms menu of textless image buttons
    # (child #4 = Play, spawns BOS_HR.exe) -- but this client never starts
    # gameoverlayui for a child process, so the launch target is swapped
    # for the game itself and the click spec only serves a restored install.
    # -window: exclusive-fullscreen FT presents via a flip chain the hook's
    # ddraw wrap never sees (no ValveGetScreenSize, input hook never set
    # up, overlay dark on a perfect chain); windowed mode presents via the
    # primary-blit path the wrap DOES see, and stops the game minimizing
    # itself the moment compositor focus is elsewhere.
    "38420": {"window": ["Fallout", "BOS"], "picker": True,
              "swap": [("TacticsLauncher.exe", "BOS.exe")],
              "conf": {"ARGS": "-window"},
              "click": ("Fallout Tactics", "#4")},
    # GoldSrc's D3D renderer is gone (hw.dll imports only OPENGL32.dll,
    # measured); -gl selects hw.dll explicitly, -soft would be
    # the DirectDraw software blit via sw.dll.
    "70": {"window": ["Half-Life"], "conf": {"ARGS": "-gl"}},
    # Both Fallouts ship the res-patch preset to GRAPHICS_MODE=2 (DirectX9)
    # -- the exact wrong-tier auto-route WRONG-PATH exists to catch. Mode 0
    # (basic) keeps the game's ORIGINAL DirectDraw path, which is the
    # charter's DDraw 3 tier; mode 1, the patch's own DD7 blitter, dies
    # with "QueryInterface Direct Draw 7 Failed" on this stack. UAC_AWARE=0
    # keeps the settings in the game dir instead of a roaming copy.
    # Fullscreen on purpose: the hook's DX7 wrap only sees the exclusive
    # flip path (windowed blits never fire its present accounting), and
    # the kwin focus-keeper handles the minimize-on-focus-loss trap.
    # Steam's launch target is a launcher, so it is swapped for the game
    # itself (same reason as Fallout Tactics).
    "38400": {"window": ["Fallout", "FALLOUT"], "picker": True,
              "swap": [("FalloutLauncher.exe", "falloutwHR.exe")],
              "hide": ["ddraw.dll"],
              "ini": [("f1_res.ini", "MAIN", "UAC_AWARE", "0"),
                      ("f1_res.ini", "MAIN", "GRAPHICS_MODE", "0"),
                      ("f1_res.ini", "MAIN", "WINDOWED", "0")]},
    "38410": {"window": ["Fallout", "FALLOUT"], "picker": True,
              "swap": [("Fallout2Launcher.exe", "fallout2HR.exe")],
              "hide": ["ddraw.dll"],
              "ini": [("f2_res.ini", "MAIN", "UAC_AWARE", "0"),
                      ("f2_res.ini", "MAIN", "GRAPHICS_MODE", "0"),
                      ("f2_res.ini", "MAIN", "WINDOWED", "0")]},
    # No windowed lever exists on this stack: DarkEngine 1.37 + ddfix
    # has no windowed mode, and a per-app wine virtual desktop is an
    # X11-era feature the wayland driver half-ignores (measured:
    # still exclusive, scaling mangled, user-confirmed).
    # Runs stay fullscreen, recorded as such.
    "211600": {"window": ["Thief", "THIEF"]},
    # Pure DirectDraw with no Direct3D anywhere (RCT2.EXE imports DDRAW.dll
    # and no d3d dll, measured): the tier's hard case. Steam
    # launches the exe directly and the main menu presents continuously, so
    # no swap and no click spec; the intro parade takes a while to a window.
    "285330": {"window": ["RollerCoaster", "Tycoon"],
               "frame_timeout": 240},
    # The Peasants Rebellion original ("Historical Version"): KM_TPR.exe
    # imports DDRAW.dll (a DirectDraw 5 title) and ships a game-dir
    # ddraw.dll compat shim that would shadow the syswow64 payload -- hide
    # it, exactly as both Fallouts. Steam launches the game exe directly.
    "253900": {"window": ["Knights", "KaM"],
               "hide": ["ddraw.dll"]},
    # Steam launches the hardware-Direct3D build directly (appinfo lists
    # D3DPopTB.exe and the D3DPopTBUW.exe expansion -- two launch options,
    # so the CEF picker fronts it; Enter takes the base game). No swap
    # needed. The install also ships a game-dir DDrawCompat ddraw.dll
    # that would shadow the syswow64 payload -- hide it, exactly as both
    # Fallouts and K&M.
    # The menu is DirectInput: only real compositor input works. The ydo
    # step pins the window flush-left (1920,0), so with the 640x480
    # surface scaled 2.25x the TUTORIAL row sits at a fixed 2632,409.
    # The first click lands on inert background art (skips a possible
    # intro, syncs the game cursor); the tutorial level that follows is
    # where the game finally creates its Direct3D device.
    "2616430": {"window": ["Populous"], "picker": True,
                "hide": ["ddraw.dll"],
                "click": [("Populous", "ydo@2100,112", 3),
                          ("Populous", "ydo@2632,409", 45)],
                "frame_timeout": 300},
    # The renderer lives in the registry (Options\Renderer); the game's own
    # Tweaks/*.reg are the documented import mechanism, so apply the shipped
    # file rather than a hand-written value (1=DirectDraw 32bit, 2=D3D7).
    # The frontend is MFC dialogs with real labelled Button children (no
    # ddraw match renderer until a round starts); two clicks reach a CPU
    # quick match, and the second needs a long settle for terrain
    # generation before the frame wait has anything to look at.
    "217200": {"window": ["Worms Armageddon"],
               "reg": ["Tweaks/Renderer_DirectDraw_32bit.reg"],
               "click": [("Worms Armageddon", "Quick against comp", 8),
                         ("Worms Armageddon", "Quick Game against the CPU",
                          30)],
               # Live renderer switch via the frontend's own options
               # (Advanced -> Graphics dropdown -> Direct3D 9 shader).
               # trigger_and_capture closes the overlay after drew, so
               # the walk starts on the title screen; Escape is never
               # sent blind because there it quits the game. Coordinates
               # are 640x480 client space, measured; every
               # warp@ step is drift-immune (in-prefix SetCursorPos).
               "phase2": [("Worms Armageddon", "ydokey:enter", 5),
                          ("Worms Armageddon", "warp@441,332", 4),
                          ("Worms Armageddon", "warp@548,381", 4),
                          ("Worms Armageddon", "warp@215,136", 2),
                          ("Worms Armageddon", "warp@158,216", 2),
                          ("Worms Armageddon", "warp@158,216", 2),
                          ("Worms Armageddon", "warp@548,428", 3),
                          ("Worms Armageddon", "warp@319,308", 3)]},
    # Steam's launch target is the collection launcher at the install root;
    # the real games live in subdirectories, and every MotoRacer*.exe in
    # them is another .NET config launcher (measured) -- the
    # actual Moto Racer 1 binary is game.exe (imports DDRAW.dll; Direct3D
    # 3 comes from IDirect3D QI on it). Swap it in and link its data/
    # beside the swapped exe so relative lookups resolve. MR2+ probes use
    # --swap= with the matching subdirectory exe.
    # game.exe dies on a real MCI CD-audio error without DotEmu's winmm
    # shim (data/delphine.err: "Class CD:MCI_PAUSE/MCI_PLAY error"); the
    # shim implements MCI over the NN.wav track dumps beside it, and
    # winmm is a builtin wine would otherwise win, hence the n,b
    # override (merge_dlloverrides folds it into the renderer's own).
    # The launcher hands the config.txt line to game.exe as command-line
    # arguments (writing the file is only its persistence); without them
    # the game exits right after creating its DDraw interfaces.
    "324110": {"window": ["Moto Racer", "MOTO RACER", "MotoRacer"],
               "conf": {"ARGS": "-us -D3D -CorrectRatioTextures "
                                "-fullscreen"},
               "env": {"WINEDLLOVERRIDES": "winmm=n,b"},
               "swap": [("MotoRacer.exe", "MotoRacer/game.exe")],
               "link": ([("data", "MotoRacer/data"),
                         ("winmm.dll", "MotoRacer/winmm.dll")]
                        + [(f"{n:02d}.wav", f"MotoRacer/{n:02d}.wav")
                           for n in range(2, 14)]),
               "write": [("MotoRacer/data/config.txt",
                          "-us -D3D -CorrectRatioTextures -fullscreen")],
               "frame_timeout": 240},
    # The MFC launcher persists its renderer pick in the registry; "CPU
    # Driver"=1 is the software path presented via DirectDraw blits
    # (measured: it never calls Direct3DCreate8). Forcing 0
    # selects the depot's only engine driver (e2driver/ ships nothing but
    # e2_d3d8_driver_mfc.dll -- no OpenGL build exists on Steam). The
    # DirectShow intro hangs headlessly until Escape; a second Escape
    # clears the graphic-novel splash.
    "12140": {"window": ["Max Payne"],
              "write": [("winsteam-mp-d3d8.reg",
                         'REGEDIT4\n\n[HKEY_CURRENT_USER\\Software\\'
                         'Remedy Entertainment\\Max Payne\\Video Settings]\n'
                         '"CPU Driver"=dword:00000000\n'),
                        ("winsteam-mp-sw.reg",
                         'REGEDIT4\n\n[HKEY_CURRENT_USER\\Software\\'
                         'Remedy Entertainment\\Max Payne\\Video Settings]\n'
                         '"CPU Driver"=dword:00000001\n')],
              "reg": ["winsteam-mp-d3d8.reg"],
              "click": [("Max Payne", "Play", 12),
                        ("Max Payne", "key:esc", 8),
                        ("Max Payne", "key:esc", 8),
                        ("Max Payne", "key:esc", 8),
                        ("Max Payne", "key:esc", 8),
                        ("ActiveMovie", "key:esc", 5)],
              "frame_timeout": 300},
    # Stock Steam install selects the Glide renderer (a charter non-goal
    # with no 3dfx present); force the D3D7 device the d7vk tier tests.
    # First prefix run pops a native "Deus Ex First-Time Configuration"
    # dialog (#32770) that blocks the engine until dismissed.
    # StartupFullscreen=False: windowed by user request (fullscreen
    # alt-tab glitches), and it doubles as the tier's windowed datum.
    # The 0.2.0 release matrix (modern renderers). Captions measured;
    # where the store name and the caption share a plain-ASCII
    # head, window_needle() would find it, and the entry is here only to
    # say that somebody looked.
    "814380": {"window": ["Sekiro"]},
    "1627720": {"window": ["Lies of P", "LiesofP"], "frame_timeout": 300},
    "3489700": {"window": ["Stellar", "SB"], "frame_timeout": 300},
    "1422450": {"window": ["Deadlock"], "frame_timeout": 300},
    "238320": {"window": ["Outlast"]},
    "10090": {"window": ["Call of Duty", "CoD"]},
    "6910": {"window": ["Deus Ex"],
             "click": ("First-Time Configuration", "OK"),
             "ini": [("System/DeusEx.ini", "Engine.Engine",
                      "GameRenderDevice", "D3DDrv.D3DRenderDevice"),
                     ("System/DeusEx.ini", "WinDrv.WindowsClient",
                      "StartupFullscreen", "False")]},
}


def window_needle(name: str) -> str:
    """A caption substring for a title that has no TITLES entry.

    The store name is not the window caption: "Sekiro(TM): Shadows Die
    Twice" runs in a window captioned "Sekiro". The leading run of plain
    ASCII up to the first symbol or subtitle separator is the part the two
    share, and it is also the only part that survives the trip through
    GetWindowTextA and the ANSI code page inside the prefix.
    """
    head = re.split(r"[^\x20-\x7e]|[:\u2013\u2014-] ", name, maxsplit=1)[0]
    return head.strip() or name


def title_info(appid: str, name: str) -> dict:
    info = dict(TITLES.get(appid, {}))
    info.setdefault("window", [window_needle(name)])
    info.setdefault("env", {})
    info.setdefault("conf", {})
    info.setdefault("frame_timeout", 180)
    return info


# --------------------------------------------------------------------------
# overlay trigger: hold Shift+Tab inside the prefix, screenshot outside it
# --------------------------------------------------------------------------
# Compiled on demand so the harness is self-contained; keybd_event because
# the overlay's hot-key watcher reads base input state, which PostMessage
# never touches (measured working: "Detected hot-key via base input" in the
# renderer log).
_HOTKEY_C = r"""
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static const char *needle;
static HWND target;
static BOOL CALLBACK find(HWND h, LPARAM lp) {
    char t[512] = {0};
    if (!IsWindowVisible(h)) return TRUE;
    GetWindowTextA(h, t, sizeof t - 1);
    if (!t[0] || (needle[0] && !strstr(t, needle))) return TRUE;
    target = h;
    return FALSE;
}
int main(int argc, char **argv) {
    if (argc < 2) { printf("usage: hotkey <title-substr> [hold-ms] [enter]\n"); return 2; }
    needle = argv[1];
    int hold = argc > 2 ? atoi(argv[2]) : 4000;
    EnumWindows(find, 0);
    if (!target) { printf("hotkey: no window matching '%s'\n", needle); return 1; }
    SetForegroundWindow(target);
    Sleep(300);
    if (argc > 3 && strcmp(argv[3], "enter") == 0) {
        keybd_event(VK_RETURN, 0, 0, 0);
        Sleep(60);
        keybd_event(VK_RETURN, 0, KEYEVENTF_KEYUP, 0);
        printf("hotkey: pressed Enter on '%s'\n", needle);
        return 0;
    }
    keybd_event(VK_SHIFT, 0, 0, 0);
    keybd_event(VK_TAB, 0, 0, 0);
    printf("hotkey: holding Shift+Tab on '%s'\n", needle);
    fflush(stdout);
    Sleep(hold);
    keybd_event(VK_TAB, 0, KEYEVENTF_KEYUP, 0);
    keybd_event(VK_SHIFT, 0, KEYEVENTF_KEYUP, 0);
    printf("hotkey: released\n");
    return 0;
}
"""


# Clicks a named button in a named window -- Steam's install-confirm dialogs
# and the native pre-game launchers several corpus titles front (Fallout
# Tactics asks for a "Play" click before the game starts). BM_CLICK only
# reaches native Win32 controls with real text; image buttons (WinForms
# PictureBox launchers carry no window text at all) are addressed as "#N"
# by enumeration index and clicked with a synthesized WM_LBUTTON pair,
# which needs no compositor focus -- keybd_event and real clicks do, and
# a Wayland surface the compositor never presented gets neither.
_CLICKER_C = r"""
#include <windows.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
static const char *wneedle, *bneedle;
static HWND wtarget, btarget;
static HWND wmatches[16];
static int nmatches = 0;
static int idx = 0, wantidx = -1;
/* GetWindowTextA, not SendMessageTimeout(WM_GETTEXT): cross-process reads
   return the cached caption without pumping the owner (the observed 60s
   hangs all traced to SendMessage CLICKS, now posted), while
   SMTO_ABORTIFHUNG reads a busy owner's caption as empty -- which made
   "Max Payne v1.05" unmatchable during its DirectShow intro. */
static void wtext(HWND h, char *buf, int n) {
    buf[0] = 0;
    GetWindowTextA(h, buf, n);
}
static BOOL CALLBACK findbtn(HWND h, LPARAM lp) {
    char t[512] = {0}, cls[64] = {0};
    RECT r = {0};
    GetClassNameA(h, cls, sizeof cls - 1);
    wtext(h, t, sizeof t - 1);
    GetWindowRect(h, &r);
    printf("  child #%d class='%s' text='%s' rect=%ld,%ld-%ld,%ld\n",
           idx, cls, t, r.left, r.top, r.right, r.bottom);
    if (wantidx == idx || (wantidx < 0 && t[0] && strstr(t, bneedle))) {
        btarget = h;
        return FALSE;
    }
    idx++;
    return TRUE;
}
static BOOL CALLBACK findwin(HWND h, LPARAM lp) {
    char t[512] = {0};
    if (!IsWindowVisible(h)) return TRUE;
    wtext(h, t, sizeof t - 1);
    if (!t[0] || !strstr(t, wneedle)) return TRUE;
    /* Collect EVERY caption match: KnightShift fronts two visible windows
       both titled "KnightShift Config", and the Z-topmost one has no
       buttons -- stopping at the first match clicked into the void. */
    if (nmatches < 16) wmatches[nmatches++] = h;
    return TRUE;
}
int main(int argc, char **argv) {
    int i;
    if (argc < 3) { printf("usage: clicker <title-substr> <button-substr|#N|list>\n"); return 2; }
    wneedle = argv[1];
    bneedle = argv[2];
    if (bneedle[0] == '#') wantidx = atoi(bneedle + 1);
    EnumWindows(findwin, 0);
    if (!nmatches) { printf("no window matching '%s'\n", wneedle); return 1; }
    if (strcmp(bneedle, "list") == 0) {
        char t[512];
        for (i = 0; i < nmatches; i++) {
            wtext(wmatches[i], t, sizeof t - 1);
            printf("window: '%s'\n", t);
            idx = 0;
            EnumChildWindows(wmatches[i], findbtn, 0);
        }
        return 0;
    }
    /* Window-level actions act on the first match; button searches below
       walk all of them. */
    wtarget = wmatches[0];
    {
        char t[512] = {0};
        wtext(wtarget, t, sizeof t - 1);
        printf("window: '%s'\n", t);
    }
    if (bneedle[0] == '@') {
        /* Click the window itself at client x,y: bitmap menus (DarkEngine,
           frontends) have no child controls to address. */
        int x = 0, y = 0;
        sscanf(bneedle + 1, "%d,%d", &x, &y);
        LPARAM pos = MAKELPARAM(x, y);
        SetForegroundWindow(wtarget);
        Sleep(200);
        /* Post, never send: a busy target (config autodetect, benchmark)
           blocks SendMessage past the caller's timeout, killing the tool
           with its buffered output; the queued messages land whenever the
           app pumps again. */
        PostMessageA(wtarget, WM_MOUSEMOVE, 0, pos);
        PostMessageA(wtarget, WM_LBUTTONDOWN, MK_LBUTTON, pos);
        Sleep(80);
        PostMessageA(wtarget, WM_LBUTTONUP, 0, pos);
        printf("clicked '@%d,%d'\n", x, y);
        return 0;
    }
    if (strncmp(bneedle, "key:", 4) == 0) {
        /* A plain key, not a button: DirectShow intros and menu confirms
           advance on WM_KEY messages (send-esc.c precedent). The 'clicked'
           output keeps the driving loop's success detection unchanged. */
        const char *k = bneedle + 4;
        int vk = 0;
        if (strcmp(k, "esc") == 0) vk = VK_ESCAPE;
        else if (strcmp(k, "enter") == 0) vk = VK_RETURN;
        else if (strcmp(k, "space") == 0) vk = VK_SPACE;
        else if (strcmp(k, "up") == 0) vk = VK_UP;
        else if (strcmp(k, "down") == 0) vk = VK_DOWN;
        else { printf("unknown key '%s'\n", k); return 2; }
        SetForegroundWindow(wtarget);
        Sleep(200);
        PostMessageA(wtarget, WM_KEYDOWN, vk, 1);
        Sleep(80);
        PostMessageA(wtarget, WM_KEYUP, vk, (LPARAM)0xC0000001);
        printf("clicked 'key:%s'\n", k);
        return 0;
    }
    for (i = 0; i < nmatches && !btarget; i++) {
        idx = 0;
        EnumChildWindows(wmatches[i], findbtn, 0);
        if (btarget) wtarget = wmatches[i];
    }
    if (!btarget) { printf("no button matching '%s'\n", bneedle); return 1; }
    SetForegroundWindow(wtarget);
    Sleep(200);
    if (wantidx >= 0) {
        RECT r;
        GetWindowRect(btarget, &r);
        LPARAM pos = MAKELPARAM((r.right - r.left) / 2,
                                (r.bottom - r.top) / 2);
        PostMessageA(btarget, WM_MOUSEMOVE, 0, pos);
        PostMessageA(btarget, WM_LBUTTONDOWN, MK_LBUTTON, pos);
        Sleep(80);
        PostMessageA(btarget, WM_LBUTTONUP, 0, pos);
        printf("clicked '#%d'\n", wantidx);
    } else {
        PostMessageA(btarget, BM_CLICK, 0, 0);
        printf("clicked '%s'\n", bneedle);
    }
    return 0;
}
"""


_WARPCLICK_C = r"""
#include <windows.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
static const char *wneedle;
static HWND wtarget;
static void wtext(HWND h, char *buf, int n) { buf[0]=0; GetWindowTextA(h, buf, n); }
static BOOL CALLBACK findwin(HWND h, LPARAM lp) {
    char t[512] = {0};
    if (!IsWindowVisible(h)) return TRUE;
    wtext(h, t, sizeof t - 1);
    if (!t[0] || !strstr(t, wneedle)) return TRUE;
    wtarget = h;
    return FALSE;
}
int main(int argc, char **argv) {
    int x = 0, y = 0, hold = 120;
    POINT p;
    if (argc < 3) { printf("usage: warpclick <title-substr> <clientX,clientY>|pos [hold_ms]\n"); return 2; }
    wneedle = argv[1];
    EnumWindows(findwin, 0);
    if (!wtarget) { printf("no window matching '%s'\n", wneedle); return 1; }
    { char t[512] = {0}; wtext(wtarget, t, sizeof t - 1); printf("window: '%s'\n", t); }
    if (strcmp(argv[2], "pos") == 0) {
        POINT c;
        GetCursorPos(&p);
        c = p;
        ScreenToClient(wtarget, &c);
        printf("cursor screen=%ld,%ld client=%ld,%ld\n", p.x, p.y, c.x, c.y);
        return 0;
    }
    sscanf(argv[2], "%d,%d", &x, &y);
    if (argc > 3) hold = atoi(argv[3]);
    p.x = x; p.y = y;
    ClientToScreen(wtarget, &p);
    SetForegroundWindow(wtarget);
    Sleep(300);
    /* SetCursorPos + mouse_event, never PostMessage: a polled frontend
       (WA reads GetCursorPos + GetAsyncKeyState per frame) ignores queued
       window messages, and real compositor clicks land wherever the
       game's DirectInput cursor drifted to -- warping the Win32 cursor
       and injecting through the real input path is exact in the game's
       own coordinate space. */
    SetCursorPos(p.x, p.y);
    Sleep(200);
    mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0);
    Sleep(hold);
    mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0);
    Sleep(100);
    GetCursorPos(&p);
    printf("warpclicked '%d,%d' cursor-now=%ld,%ld\n", x, y, p.x, p.y);
    return 0;
}
"""


def _build_tool(name: str, source: str) -> Path | None:
    """Build (once) a 32-bit in-prefix helper from its embedded source."""
    src = OUT_DIR / f"{name}.c"
    exe = OUT_DIR / f"{name}.exe"
    if not src.exists() or src.read_text() != source:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        src.write_text(source)
    if not exe.exists() or exe.stat().st_mtime < src.stat().st_mtime:
        rc, out = run_quiet(["i686-w64-mingw32-gcc", "-O2", "-static",
                             "-o", str(exe), str(src), "-luser32"])
        if rc != 0:
            log(f"  {name} build failed: " + out.strip())
            return None
    return exe


def hotkey_exe() -> Path | None:
    return _build_tool("04-hotkey", _HOTKEY_C)


def clicker_exe() -> Path | None:
    return _build_tool("04-clicker", _CLICKER_C)


def warpclick_exe() -> Path | None:
    return _build_tool("08-warpclick", _WARPCLICK_C)


def screenshot(dest: Path) -> bool:
    """Capture the focused window, and only when it is a WinSteam one.

    A desktop capture on a machine somebody is using shows their windows
    stacked over the game (or just the focused terminal), which is neither
    evidence nor ours to save.
    """
    ok, what, _win = input_focus()
    if not ok:
        log(f"  screenshot skipped: {what}")
        return False
    rc, _out = run_quiet(["spectacle", "-b", "-n", "-a", "-o", str(dest)],
                         timeout=30)
    return rc == 0 and dest.exists() and dest.stat().st_size > 0


# --------------------------------------------------------------------------
# host-side input: focus and picker driving via ydotool
# --------------------------------------------------------------------------
# The ShowCDKey dialog is a fixed-size client popup centered on the client's
# monitor (the left one here); the two points are its "don't show me this
# again" checkbox and its Close button. Machine-specific and not
# discoverable on Wayland, hence the override hatch.
CDKEY_CLICKS = tuple(
    tuple(int(v) for v in p.split(","))
    for p in os.environ.get("HARNESS_CDKEY_CLICKS",
                            "864,603 956,645").split())


# ydotool is a uinput device: its keys and clicks go to whatever window the
# compositor has focused, exactly like a real keyboard. The harness runs on a
# desktop somebody is using, and a KWin activation can lose the race against
# their next click (measured: a Shift+Tab meant for a game landed
# in the user's terminal). So every key press and every click first asks the
# compositor which window holds focus, and goes out only when that window
# belongs to the WinSteam Wine session. Ownership is decided by the window's
# process, never by its caption: a browser tab or a terminal can be titled
# anything, "Steam" included.
def session_pid(pid: int) -> bool:
    """True when pid is a process of this WinSteam Wine session."""
    try:
        data = Path(f"/proc/{int(pid)}/environ").read_bytes()
    except (OSError, ValueError, TypeError):
        return False
    want = os.fsencode(str(env.prefix)).rstrip(b"/")
    return any(item[11:].rstrip(b"/") == want
               for item in data.split(b"\0")
               if item.startswith(b"WINEPREFIX="))


def session_pids() -> list[int]:
    """Every process of the session this user can see."""
    try:
        names = os.listdir("/proc")
    except OSError:
        return []
    return [int(n) for n in names if n.isdigit() and session_pid(int(n))]


def kwin_active_window() -> dict | None:
    """Caption, pid and frame geometry of the focused window.

    {} when nothing holds focus, None when the compositor could not be
    asked. Same print-to-journal channel as kwin_geometry.
    """
    nonce = f"WSACT{os.getpid()}x{time.monotonic_ns() % 10**10}"
    js = ("var w = workspace.activeWindow;"
          "var g = w ? w.frameGeometry : null;"
          f"print('{nonce} ' + JSON.stringify(w ? {{"
          "caption: String(w.caption || ''), pid: w.pid,"
          " x: g.x, y: g.y, w: g.width, h: g.height} : {}));")
    path = OUT_DIR / f"{STAGE}-kwin-active.js"
    try:
        path.write_text(js)
    except OSError:
        return None
    rc, sid = run_quiet(["qdbus6", "org.kde.KWin", "/Scripting",
                         "org.kde.kwin.Scripting.loadScript", str(path)],
                        timeout=15)
    sid = sid.strip()
    if rc != 0 or not sid.lstrip("-").isdigit():
        return None
    run_quiet(["qdbus6", "org.kde.KWin", f"/Scripting/Script{sid}",
               "org.kde.kwin.Script.run"], timeout=15)
    run_quiet(["qdbus6", "org.kde.KWin", f"/Scripting/Script{sid}",
               "org.kde.kwin.Script.stop"], timeout=15)
    for _ in range(4):
        time.sleep(0.2)
        rc, out = run_quiet(["journalctl", "-n", "200", "--no-pager",
                             "-o", "cat"], timeout=15)
        if rc != 0:
            return None
        for line in reversed(out.splitlines()):
            if nonce in line:
                try:
                    win = json.loads(line.split(nonce, 1)[1])
                except ValueError:
                    return None
                return win if isinstance(win, dict) else None
    return None


def input_focus() -> tuple[bool, str, dict]:
    """(a WinSteam window holds focus, what does, that window)."""
    win = kwin_active_window()
    if win is None:
        return False, "the focused window could not be read", {}
    if not win:
        return False, "no window has focus", {}
    if not session_pid(win.get("pid") or 0):
        # Named by process only: its caption is somebody's own window.
        return (False, "focus is on a window outside the session "
                f"(pid {win.get('pid')})", win)
    return True, str(win.get("caption", "")), win


def ydotool(*args: str) -> bool:
    """Send host input, to a WinSteam window or not at all.

    Pointer moves and key releases pass unchecked: a refused release would
    leave the key held down in whatever window took the focus.
    """
    press = (args[:1] == ("key",)
             and any(not a.endswith(":0") for a in args[1:]))
    click = args[:1] == ("click",)
    if press or click:
        ok, what, win = input_focus()
        if not ok:
            log(f"  input guard: {what}; {args[0]} not sent")
            return False
        if click:
            cur = kwin_cursor_pos()
            inside = (cur is not None
                      and win["x"] <= cur[0] < win["x"] + win["w"]
                      and win["y"] <= cur[1] < win["y"] + win["h"])
            if not inside:
                log(f"  input guard: pointer at {cur} is outside "
                    f"'{what}'; click not sent")
                return False
    rc, _out = run_quiet(["ydotool", *args], timeout=15)
    return rc == 0


def kwin_activate(matches: list[str], pin: tuple[int, int] | None = None) -> bool:
    """Give the game's window compositor focus via KWin scripting.

    A fullscreen DirectDraw game minimizes the moment it loses focus
    (measured: ValveGetOutputBounds(-32000,...) while the user's browser
    held focus, and the overlay stayed dark on a fully working chain), so
    the injector needs the game focused BEFORE the hotkey. Activation by
    caption needs no screen coordinates and no stray click into the game
    world, and unminimizes a window a lost race already hid.

    pin=(x,y) also moves the matched window there: the compositor places
    a scaled game window centered on one session and flush-left on the
    next (both observed), so an absolute-coordinate ydo click
    spec is only meaningful once the window's origin is deterministic.
    """
    needles = json.dumps([m.lower() for m in matches])
    # Captions are matched by substring, and "steam" also matches a browser
    # tab about Steam: only the session's own windows are candidates.
    pids = json.dumps(session_pids())
    move = ""
    if pin is not None:
        move = (f"      var g = w.frameGeometry;"
                f"      g.x = {pin[0]}; g.y = {pin[1]};"
                f"      w.frameGeometry = g;")
    js = ("var L = workspace.windowList ? workspace.windowList()"
          " : workspace.clientList();"
          f"var needles = {needles};"
          f"var pids = {pids};"
          "for (var i = 0; i < L.length; ++i) {"
          "  var w = L[i];"
          "  if (pids.indexOf(w.pid) === -1) continue;"
          "  var t = (w.caption || '').toLowerCase();"
          "  for (var j = 0; j < needles.length; ++j) {"
          "    if (t.indexOf(needles[j]) !== -1) {"
          "      if (w.minimized) w.minimized = false;"
          + move +
          "      if (workspace.activateClient) workspace.activateClient(w);"
          "      else workspace.activeWindow = w;"
          "    }"
          "  }"
          "}")
    path = OUT_DIR / "04-kwin-activate.js"
    try:
        path.write_text(js)
    except OSError:
        return False
    rc, sid = run_quiet(["qdbus6", "org.kde.KWin", "/Scripting",
                         "org.kde.kwin.Scripting.loadScript", str(path)],
                        timeout=15)
    sid = sid.strip()
    if rc != 0 or not sid.lstrip("-").isdigit():
        return False
    ok, _out = run_quiet(["qdbus6", "org.kde.KWin", f"/Scripting/Script{sid}",
                          "org.kde.kwin.Script.run"], timeout=15)
    run_quiet(["qdbus6", "org.kde.KWin", f"/Scripting/Script{sid}",
               "org.kde.kwin.Script.stop"], timeout=15)
    return ok == 0


def kwin_geometry(matches: list[str]) -> tuple[int, int, int, int] | None:
    """Compositor frame geometry of the first caption-matched window.

    KWin scripts cannot return values; print() lands in the journal, so a
    nonce keyed to this call is echoed and grepped back out. Needed
    because a frameGeometry WRITE is not honored for every Wayland client
    (measured: Worms Armageddon ignores the pin while Populous
    obeys it), and the compositor places windows differently per session
    -- so window-relative click coordinates must be resolved at click
    time from where the window actually is.
    """
    nonce = f"WSGEOM{os.getpid()}{int(time.time()) % 100000}"
    needles = json.dumps([m.lower() for m in matches])
    js = ("var L = workspace.windowList ? workspace.windowList()"
          " : workspace.clientList();"
          f"var needles = {needles};"
          "for (var i = 0; i < L.length; ++i) {"
          "  var w = L[i];"
          "  var t = (w.caption || '').toLowerCase();"
          "  for (var j = 0; j < needles.length; ++j) {"
          "    if (t.indexOf(needles[j]) !== -1) {"
          "      var g = w.frameGeometry;"
          f"      print('{nonce} ' + g.x + ' ' + g.y + ' '"
          " + g.width + ' ' + g.height);"
          "    }"
          "  }"
          "}")
    path = OUT_DIR / f"{STAGE}-kwin-geometry.js"
    try:
        path.write_text(js)
    except OSError:
        return None
    rc, sid = run_quiet(["qdbus6", "org.kde.KWin", "/Scripting",
                         "org.kde.kwin.Scripting.loadScript", str(path)],
                        timeout=15)
    sid = sid.strip()
    if rc != 0 or not sid.lstrip("-").isdigit():
        return None
    run_quiet(["qdbus6", "org.kde.KWin", f"/Scripting/Script{sid}",
               "org.kde.kwin.Script.run"], timeout=15)
    run_quiet(["qdbus6", "org.kde.KWin", f"/Scripting/Script{sid}",
               "org.kde.kwin.Script.stop"], timeout=15)
    time.sleep(0.5)
    rc, out = run_quiet(["journalctl", "-n", "80", "--no-pager"],
                        timeout=15)
    if rc != 0:
        return None
    for line in reversed(out.splitlines()):
        if nonce in line:
            try:
                x, y, w, hgt = line.split(nonce, 1)[1].split()[:4]
                return (int(float(x)), int(float(y)),
                        int(float(w)), int(float(hgt)))
            except (ValueError, IndexError):
                return None
    return None


# ydotool speaks kernel input codes; the names cover what game menus need.
YDO_KEYS = {"enter": 28, "esc": 1, "space": 57, "tab": 15,
            "up": 103, "down": 108, "left": 105, "right": 106}


def kwin_cursor_pos() -> tuple[int, int] | None:
    """Where the compositor really put the pointer, via the same
    KWin-script-print/journal channel as kwin_geometry."""
    nonce = f"WSCUR{os.getpid()}{int(time.time() * 1000) % 1000000}"
    js = (f"print('{nonce} ' + workspace.cursorPos.x"
          " + ' ' + workspace.cursorPos.y);")
    path = OUT_DIR / f"{STAGE}-kwin-cursor.js"
    try:
        path.write_text(js)
    except OSError:
        return None
    rc, sid = run_quiet(["qdbus6", "org.kde.KWin", "/Scripting",
                         "org.kde.kwin.Scripting.loadScript", str(path)],
                        timeout=15)
    sid = sid.strip()
    if rc != 0 or not sid.lstrip("-").isdigit():
        return None
    run_quiet(["qdbus6", "org.kde.KWin", f"/Scripting/Script{sid}",
               "org.kde.kwin.Script.run"], timeout=15)
    run_quiet(["qdbus6", "org.kde.KWin", f"/Scripting/Script{sid}",
               "org.kde.kwin.Script.stop"], timeout=15)
    time.sleep(0.3)
    rc, out = run_quiet(["journalctl", "-n", "40", "--no-pager"],
                        timeout=15)
    if rc != 0:
        return None
    for line in reversed(out.splitlines()):
        if nonce in line:
            try:
                x, y = line.split(nonce, 1)[1].split()[:2]
                return int(float(x)), int(float(y))
            except (ValueError, IndexError):
                return None
    return None


def ydotool_move_to(x: int, y: int) -> bool:
    """Closed-loop pointer positioning: ydotool's -a absolute move is not
    absolute under this compositor (measured: -a to 3001,644
    left the cursor at 1921,1), so aim with relative moves and read the
    real position back from KWin until it converges. Pointer acceleration
    makes any single relative move inexact; the loop absorbs it."""
    gain = 1.0
    for _ in range(10):
        cur = kwin_cursor_pos()
        if cur is None:
            return False
        dx, dy = x - cur[0], y - cur[1]
        if abs(dx) <= 2 and abs(dy) <= 2:
            return True
        # The compositor applies heavy pointer deceleration to uinput
        # moves (measured gain ~0.04 for large deltas); estimate it from
        # each move's observed effect and compensate on the next.
        req_x, req_y = int(dx / gain), int(dy / gain)
        req_x = max(-8000, min(8000, req_x))
        req_y = max(-8000, min(8000, req_y))
        ydotool("mousemove", "-x", str(req_x), "-y", str(req_y))
        time.sleep(0.3)
        after = kwin_cursor_pos()
        if after is None:
            return False
        moved = max(abs(after[0] - cur[0]), abs(after[1] - cur[1]))
        wanted = max(abs(req_x), abs(req_y))
        if wanted > 0 and moved > 0:
            gain = max(0.01, min(2.0, moved / wanted))
    cur = kwin_cursor_pos()
    return cur is not None and abs(x - cur[0]) <= 4 and abs(y - cur[1]) <= 4


def focus_client_dialog() -> None:
    """Give a client dialog compositor focus before a key is sent to it.

    The dialog is activated last so it wins over the main client window.
    """
    kwin_activate(["steam"])
    kwin_activate(["steam dialog"])
    time.sleep(1)


def console_appended(since_size: int) -> str:
    """Console-log text appended since the pre-launch snapshot."""
    clog = steam_logs() / "console_log.txt"
    try:
        with clog.open("rb") as f:
            if clog.stat().st_size < since_size:
                since_size = 0
            f.seek(since_size)
            return f.read().decode(errors="replace")
    except OSError:
        return ""


def dismiss_cdkey_dialog() -> bool:
    """Close the client's ShowCDKey dialog blocking a first launch.

    It is the client's own popup on the client's monitor: the CEF Enter
    flow aimed at the game screen never reaches it, and plain warped
    clicks bounce off unless the client window is activated first
    (measured on KnightShift). The jiggle mirrors click_phase's
    ydo steps; the first point ticks "don't show me this again", though
    the client shows the dialog again on the next launch regardless.
    """
    if not kwin_activate(["Steam"]):
        return False
    time.sleep(2)
    ok = True
    for x, y in CDKEY_CLICKS:
        ok = ydotool("mousemove", "-a", "-x", str(x), "-y", str(y)) and ok
        for d in ("3", "-3", "2", "-2"):
            ok = ydotool("mousemove", "-x", d, "-y", d) and ok
            time.sleep(0.3)
        ok = ydotool("click", "0xC0") and ok
        time.sleep(1.5)
    return ok


def dismiss_launch_picker(appid: str, clog_size: int) -> bool:
    """Try to answer Steam's CEF launch-option picker with its default.

    The picker is drawn inside the client's CEF UI: invisible to Win32
    enumeration and deaf to in-prefix synthetic input. Real input works:
    focus the client's screen, press Enter (the default is Play). True when
    a game process shows up afterwards. A launch parked on the ShowCDKey
    dialog instead gets that dialog closed -- same CEF blindness, but the
    dialog sits on the client's monitor, not the game's.
    """
    for _ in range(3):
        if console_launch_line(appid, clog_size) != ("", ""):
            return True
        if "ShowCDKey" in console_appended(clog_size):
            if not dismiss_cdkey_dialog():
                return False
            time.sleep(8)
            continue
        focus_client_dialog()
        if not ydotool("key", "28:1", "28:0"):
            return False
        time.sleep(8)
    return console_launch_line(appid, clog_size) != ("", "")


# --------------------------------------------------------------------------
# pre-game launcher driving
# --------------------------------------------------------------------------
def click_steps(info: dict, steps: list, dest: dict, key: str) -> bool:
    """Walk one click-step list; append attempt evidence into dest[key].

    Buttons are named by text (BM_CLICK), by child index '#N' with a
    synthesized WM_LBUTTON pair for image buttons that carry no text and
    no compositor focus, by client coordinates '@X,Y' for owner-drawn
    bitmap menus with no children, or 'ydo@X,Y' for real compositor input.
    Each step is (window, button, settle_seconds); settle gives each new
    screen time to draw before the next step looks for it. A step that
    never lands stops the walk -- later steps would click blind on the
    wrong screen -- and the return value says whether every step landed.

    Shared by click_phase (launcher/frontend walk) and the phase-2
    live-switch: same grammar, different evidence slot.
    """
    clicker = clicker_exe()
    if clicker is None:
        return False
    attempts = dest.setdefault(key, [])
    for step_no, (win_sub, btn_sub, settle) in enumerate(steps, 1):
        mark = f"[{step_no}] " if len(steps) > 1 else ""
        if btn_sub.startswith("ydokey:"):
            # A real compositor keypress: WA's frontend title screen sits
            # forever on posted WM_KEYDOWN but advances on real input
            # (measured), the same DirectInput lesson as ydo@.
            # "a+b" is a chord: press in order, release in reverse.
            codes = [YDO_KEYS.get(k) for k in btn_sub[7:].split("+")]
            kwin_activate(info["window"])
            time.sleep(2)
            ok = None not in codes
            if ok:
                seq = [f"{c}:1" for c in codes] \
                    + [f"{c}:0" for c in reversed(codes)]
                ok = ydotool("key", *seq)
                if not ok:
                    # One retry: the daemon call flakes transiently
                    # (measured: rc!=0 mid-run, rc==0 on the
                    # same invocation moments later).
                    time.sleep(2)
                    ok = ydotool("key", *seq)
            attempts.append(f"{mark}ydotool key {btn_sub[7:]} "
                            + ("sent" if ok else "FAILED"))
            if not ok:
                return False
            if settle:
                time.sleep(settle)
            continue
        if btn_sub.startswith("warp@"):
            # In-prefix SetCursorPos + mouse_event at window CLIENT
            # coords: exact in the game's own coordinate space, immune to
            # the DirectInput cursor drift that makes real-input clicks
            # miss small controls (measured: WA's renderer
            # dropdown opens only this way).
            tool = warpclick_exe()
            rc_w, out_w = (run_in_prefix(tool, win_sub, btn_sub[5:],
                                         timeout=90)
                           if tool else (1, ""))
            hits = [ln for ln in out_w.splitlines()
                    if ln.startswith(("window:", "warpclicked",
                                      "no window"))]
            attempts.extend(mark + hh for hh in hits[-2:])
            if not any(hh.startswith("warpclicked") for hh in hits):
                return False
            if settle:
                time.sleep(settle)
            continue
        if btn_sub.startswith("ydo%"):
            # Window-relative real click, resolved at click time: some
            # Wayland clients ignore the pin move and the compositor
            # places them differently per session, so absolute coords
            # cannot be baked into a recipe for them.
            geom = kwin_geometry(info["window"])
            if geom is None:
                attempts.append(f"{mark}ydotool%: geometry unresolved")
                return False
            dx, dy = btn_sub[4:].split(",", 1)
            x, y = geom[0] + int(dx), geom[1] + int(dy)
            kwin_activate(info["window"])
            time.sleep(2)
            ok = ydotool_move_to(x, y)
            ok = ok and ydotool("click", "0xC0")
            attempts.append(f"{mark}ydotool%{dx},{dy} -> @{x},{y} "
                            + ("clicked" if ok else "FAILED"))
            if not ok:
                return False
            if settle:
                time.sleep(settle)
            continue
        if btn_sub.startswith("ydo@"):
            # Real compositor-level input at absolute screen coords, for
            # DirectInput engines whose own cursor tracks the hardware
            # pointer: synthesized window messages fire wherever the REAL
            # cursor is (measured: Populous clicked its own
            # QUIT). Warp, then jiggle so motion events resync the game's
            # cursor before the button goes down.
            x, y = btn_sub[4:].split(",", 1)
            kwin_activate(info["window"], pin=(1920, 0))
            time.sleep(2)
            ok = ydotool("mousemove", "-a", "-x", x, "-y", y)
            for d in ("3", "-3", "2", "-2"):
                ok = ydotool("mousemove", "-x", d, "-y", d) and ok
                time.sleep(0.3)
            ok = ok and ydotool("click", "0xC0")
            attempts.append(f"{mark}ydotool@{x},{y} "
                            + ("clicked" if ok else "FAILED"))
            if not ok:
                return False
            if settle:
                time.sleep(settle)
            continue
        misses = 0
        clicked = False
        deadline = time.time() + 150
        while time.time() < deadline:
            rc, out = run_in_prefix(clicker, win_sub, btn_sub, timeout=60)
            hits = [ln for ln in out.splitlines()
                    if ln.startswith(("window:", "clicked", "no window",
                                      "no button"))]
            attempts.extend(mark + h for h in hits[-2:])
            if not hits:
                # An invisible failure is undiagnosable from the record;
                # keep whatever the tool DID say (timeout, proton error).
                attempts.append(f"{mark}clicker rc={rc}: "
                                + " ".join(out.split())[:160])
            if any(h.startswith("clicked") for h in hits):
                clicked = True
                break
            # A launcher that never appears (already dismissed, or Steam
            # went straight to the game) should not eat the whole deadline.
            misses = misses + 1 if any(
                h.startswith("no window") for h in hits) else 0
            if misses >= 4:
                attempts.append(mark
                                + "launcher never appeared; giving up")
                break
            time.sleep(6)
        if not clicked:
            return False
        if settle:
            time.sleep(settle)
    return True


def click_phase(appid: str, info: dict, rec: dict) -> None:
    """Drive a title's pre-game launcher or in-game frontend menu.

    Runs after the game-pid wait: 'Game process added' is logged at
    CreateProcess time, so the pid exists while the launcher UI is still
    blocking, and starting the click deadline there avoids racing a
    minutes-long cold client start. A click spec is (window, button), or
    a list of (window, button, settle_seconds) steps clicked in order for
    frontends that need several menu hops before the renderer under test
    even loads (Worms Armageddon's match screen).
    """
    spec = info.get("click")
    if not spec:
        return
    steps = spec if isinstance(spec, list) else [(*spec, 0)]
    scratch: dict = {}
    click_steps(info, steps, scratch, "attempts")
    attempts = scratch.get("attempts", [])
    rec["evidence"]["launcher"] = attempts[-12:]
    for a in attempts[-4:]:
        log("    launcher: " + a)


# --------------------------------------------------------------------------
# frame evidence
# --------------------------------------------------------------------------
# What proves the game got past loading its API and actually presented:
# these renderer-log lines fire on the present/screen path, not merely at
# DLL attach. ("hooking" alone fires at LoadLibrary time and proves less.)
_ACTIVITY_MARKERS = ("ValveGetScreenSize", "SetCooperativeLevel",
                     "Creating IWrap", "Showing overlay")


def wait_for_frame(appid: str, matches: list[str], timeout: int,
                   stale_snap: dict[str, tuple[int, float]]) -> tuple[bool, str,
                                                           list[str]]:
    """This GameID plus present-path activity in the live renderer log.

    Polled host-side, because an in-prefix window probe costs a pressure-
    vessel container start (measured minutes on a cold cache) and polling
    through it wedges whole runs. Never a bare process check either: a hung
    process still exists (a wedged one sits at 0% CPU, no window). One
    window probe runs at the end, as evidence, win or lose.
    """
    deadline = time.time() + timeout
    ok = False
    polls = 0
    while time.time() < deadline:
        # Keep the game compositor-focused while it starts: a fullscreen
        # DirectDraw title that loses focus minimizes WITHOUT presenting a
        # single frame, and until it presents the client never spawns
        # gameoverlayui -- the overlay then stays dark on a perfect chain.
        # Every 5th poll (~15s), so an attended user is not fought for
        # focus more than necessary.
        if polls % 5 == 0:
            kwin_activate(matches)
        polls += 1
        # A log identical to its pre-launch snapshot is the PREVIOUS run's
        # (same GameID and all) -- matching it would declare a frame while
        # the new process is still starting, or already dead.
        # Resolved on every poll: which slot the game writes is only known
        # once it has attached.
        rlog = renderer_log(appid, stale_snap)
        if snapshot(rlog) != stale_snap.get(rlog.name):
            text = read_text(rlog)
            if (f"GameID = {appid}," in text
                    and any(m in text for m in _ACTIVITY_MARKERS)):
                ok = True
                break
        time.sleep(3)
    windows = prefix_windows()
    win = next((w for w in windows
                if any(m.lower() in w.lower() for m in matches)), "")
    return ok, win, windows


# --------------------------------------------------------------------------
# session teardown
# --------------------------------------------------------------------------
def stop_session() -> None:
    run_quiet(["sh", "./winsteam-url-handler.sh", "steam://exit"])
    for _ in range(30):
        rc, _out = run_quiet(["sh", "./winsteam-stop.sh", "--status"])
        if rc != 0:
            return
        time.sleep(2)
    run_quiet(["sh", "./winsteam-stop.sh"])


# --------------------------------------------------------------------------
# installing a title through the Windows client
# --------------------------------------------------------------------------
def install_one(appid: str, verb: str = "install") -> int:
    """Drive the client's install (or validate) flow for one appid, headlessly.

    steam://install/<appid> (cold-starting the client if needed) opens a
    confirm dialog drawn in the client's CEF UI -- invisible to Win32
    enumeration and deaf to in-prefix synthetic input, exactly like the
    launch picker. Real input works: focus the client's screen, press Enter
    (the default is the Install/Next button). Pressing stops the moment the
    download manifest exists, because an Enter into the plain library view
    could launch whatever is selected.

    verb="validate" dispatches steam://validate/<appid> instead, for a
    manifest stuck on StateFlags 6 (update-required residue; seen on Thief
    Gold and Moto Racer). It always dispatches --
    a stale manifest can read as ready -- and it restores any .orig-swapped
    or .disabled-hidden game files, so validate before a stage's runs,
    never between them.

    Afterwards the SteamLinuxRuntime entry point is re-checked: a client
    that "validates" a shared library platform-mismatched can delete the
    Linux runtime depots, and that breakage is invisible until the next
    launch hangs.
    """
    metadata = steam_game_metadata()
    entry = installed_games(metadata).get(appid)
    if verb == "install" and entry and install_state(entry[1], metadata) == READY:
        print(f"{appid} already installed: {entry[0]}")
        return 0
    # The runtime a launch actually goes through. WinSteam keeps its own
    # copy outside steamapps/, so it should not vanish; the check is the
    # tripwire for the day that stops being true.
    runtime = env.active_runtime_dir() / "_v2-entry-point"
    had_runtime = runtime.is_file()

    rc, _out = run_quiet(["sh", "./winsteam-url-handler.sh",
                          f"steam://{verb}/{appid}"], timeout=600)
    log(f"  dispatched steam://{verb}/{appid} (rc={rc})")
    if rc != 0:
        return 1

    presses = 0
    deadline = time.time() + 2400
    time.sleep(10)                     # let the confirm dialog come up
    while time.time() < deadline:
        entry = installed_games(metadata).get(appid)
        state = install_state(entry[1], metadata) if entry else "no manifest"
        if state == READY:
            print(f"installed: {entry[0]} ({appid})")
            if had_runtime and not runtime.is_file():
                print("WARNING: SteamLinuxRuntime entry point vanished "
                      "during install -- repair via Linux-client validate "
                      "before any launch (dual-client-library-hazard)")
                return 1
            return 0
        if entry is None and presses < 8:
            # No manifest yet: the confirm dialog is (still) up. Answer it.
            focus_client_dialog()
            sent = ydotool("key", "28:1", "28:0")
            presses += 1
            log(f"  no manifest yet; Enter {'pressed' if sent else 'withheld'}"
                f" ({presses})")
            time.sleep(12)
        else:
            log(f"  waiting: {state}")
            time.sleep(20)
    print(f"TIMEOUT: {appid} still '{state}' after 40 minutes")
    return 1


# --------------------------------------------------------------------------
# results
# --------------------------------------------------------------------------
def append_result(record: dict) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with results_file().open("a") as f:
        f.write(json.dumps(record, sort_keys=True) + "\n")


def new_record(appid: str, name: str, renderer: str) -> dict:
    return {
        "appid": appid,
        "name": name,
        "renderer": renderer,
        "stage": STAGE,
        "tool": env.tool,
        "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "signals": {s: None for s in SIGNALS},
        "evidence": {},
        "verdict": "INCONCLUSIVE",
        # Direct3D frontend evidence, filled by collect_d7vk_logs (d7vk
        # runs only): the effective compat mode, per-version device-object
        # counts, whether any device (= D3D9/Vulkan swapchain) existed at
        # all, and fullscreen/windowed as measured from the D7VK log.
        "d3d_frontend": None,
        "d3d_devices": {},
        "d3d_device_created": None,
        "fullscreen": None,
    }


# --------------------------------------------------------------------------
# the run itself
# --------------------------------------------------------------------------
def run_one(appid: str, renderer: str, keep_session: bool,
            force: bool, variant: str = "", dxvk_config: str = "",
            args_conf: str | None = None, d7vk_debug: bool = False,
            reg_conf: str | None = None, swap_conf: str | None = None,
            ini_conf: str | None = None,
            env_conf: str | None = None,
            require_conf: str | None = None,
            phase2_conf: str | None = None,
            no_restart: bool = False) -> int:
    if check(appid, renderer) != 0:
        if not force:
            log("preconditions failed; use --force to run anyway")
            return 2
        log("preconditions failed, continuing under --force")
    if no_restart:
        # The hatch joins a session; it cannot start one. Refusing here
        # keeps the url handler from cold-starting a client that would
        # inherit this shell's environment instead of a game's.
        rc, _out = run_quiet(["sh", "./winsteam-stop.sh", "--status"])
        if rc != 0:
            log("no-restart: no running session to launch into")
            return 2
        log("no-restart: games.conf writes and renderer prepare do not "
            "affect the running session; the game inherits its env")

    name, installdir = installed_games().get(appid, (appid, ""))
    game_root = game_install_root(installdir)
    info = title_info(appid, name)
    mid = f"-{variant}" if variant else ""
    tag = f"{appid}-{renderer}{mid}-{time.strftime('%H%M%S')}"
    rec = new_record(appid, name, renderer)
    rec["tag"] = tag
    rec["variant"] = variant or "base"
    require = parse_require(require_conf)
    if require:
        rec["require"] = require_conf
    phase2_steps: list = []
    if phase2_conf is not None:
        if phase2_conf:
            for stepstr in phase2_conf.split(";"):
                f = stepstr.split("|")
                if len(f) in (2, 3):
                    settle = float(f[2]) if len(f) == 3 else 0
                    phase2_steps.append((f[0], f[1], settle))
                elif stepstr:
                    log(f"  ignoring malformed --phase2 step '{stepstr}'")
        else:
            phase2_steps = list(info.get("phase2") or [])
        if not phase2_steps:
            log("  --phase2 given but no steps resolved; phase2 skipped")
    if no_restart:
        rec["no_restart"] = True
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # Per-run recipe overrides, mirroring --args: a variant run (Worms via
    # its D3D7 registry file, Moto Racer 2 instead of 1) must not edit the
    # base TITLES entry, whose next base run also self-heals whatever the
    # override left behind (registry values, swapped exes).
    overrides: dict[str, list] = {}
    if reg_conf is not None:
        info["reg"] = overrides["reg"] = [r for r in reg_conf.split(",") if r]
    if swap_conf is not None:
        info["swap"] = overrides["swap"] = [
            tuple(s.split(":", 1)) for s in swap_conf.split(",") if ":" in s]
    if ini_conf is not None:
        # ;-separated edits: a variant often needs two keys at once
        # (Fallout HRP: GRAPHICS_MODE=2 plus WINDOWED=1).
        good: list[tuple] = []
        for edit in ini_conf.split(";"):
            parts = edit.split(":", 3)
            if len(parts) == 4:
                good.append(tuple(parts))
            elif edit:
                log(f"  ignoring malformed --ini edit '{edit}'")
        if good:
            info["ini"] = list(info.get("ini", [])) + good
            overrides["ini"] = [list(g) for g in good]
    if env_conf is not None:
        pairs = [p.split("=", 1) for p in env_conf.split(",") if "=" in p]
        info["env"] = {**info["env"], **dict(pairs)}
        overrides["env"] = [f"{k}={v}" for k, v in pairs]
    if overrides:
        rec["evidence"]["overrides"] = overrides

    extra_env = dict(info["env"])
    purge: set[str] = set()
    if renderer == "d7vk":
        extra_env.setdefault("D7VK_LOG_LEVEL", "info")
        extra_env.setdefault("D7VK_LOG_PATH", "C:\\windows\\temp")
        if d7vk_debug:
            extra_env["D7VK_LOG_LEVEL"] = "debug"
        if dxvk_config:
            # Inline option list; D7VK parses DXVK_CONFIG after the
            # materialized DXVK_CONFIG_FILE, so per-run options win.
            extra_env["DXVK_CONFIG"] = dxvk_config
            rec["sweep"] = {"DXVK_CONFIG": dxvk_config}
        else:
            # A previous sweep's value would persist in games.conf and
            # silently turn a baseline run into that sweep again.
            purge.add("DXVK_CONFIG")
    extra_conf = dict(info["conf"])
    if args_conf is not None:
        extra_conf["ARGS"] = args_conf
    configure_conf(appid, renderer, extra_env, extra_conf, purge=purge)
    prepare_title(info, game_root, rec)
    if no_restart and renderer in ("d7vk", "vulkan"):
        # Session teardown unstages the marker-owned vulkan-1.dll, so an
        # in-session launch re-runs the renderer prepare for its FILE
        # half (the staged loader). The env half it prints is
        # session-fixed and must ride in the first title's ENV= instead
        # (vulkan-1 override + the layer's enable_environment key).
        rc_p, out_p = run_quiet(["./winsteam_renderer.py", "prepare",
                                 appid, renderer])
        rec["evidence"]["prepare_in_session"] = (
            out_p.strip().splitlines()[-6:])
        if rc_p != 0:
            log("  WARNING: in-session renderer prepare failed")
    if renderer == "d7vk":
        clear_d7vk_logs()

    rec["d3d9_before"] = prefix_d3d9_hash()
    rec["legacy_before"] = prefix_legacy_hashes()
    renderer_snap = renderer_snapshots()
    clog_size = snapshot(steam_logs() / "console_log.txt")[0]
    pl_snap = snapshot(proton_log_path())[0]

    launch_log = OUT_DIR / f"{STAGE}-{tag}-launch.log"
    proc = launch_session(appid, launch_log, restart=not no_restart)
    rec["evidence"]["launch_log"] = str(launch_log.relative_to(REPO))
    sampler = ModuleOrderSampler(installdir).start() if installdir else None
    try:
        pid, _gdir = wait_for_game(appid, clog_size,
                                   timeout=90 if info.get("picker") else 600)
        if not pid and info.get("picker"):
            log("  no game process yet; answering the launch picker")
            rec["evidence"]["picker"] = dismiss_launch_picker(appid,
                                                             clog_size)
            pid, _gdir = wait_for_game(appid, clog_size, timeout=510)
        if not pid:
            # No return here: the record is saved, and the session stopped,
            # by the one finish() below, after the finally has added what
            # the run gathered.
            rec["notes"] = ["game process never resolved from console_log"]
            log("  FAIL to launch: no game process")
        else:
            rec["pid"] = pid
            click_phase(appid, info, rec)

            ok, win, windows = wait_for_frame(appid, info["window"],
                                              info["frame_timeout"],
                                              renderer_snap)
            # The pid Steam reported may be a pre-game launcher whose Play
            # click spawned the real renderer; the newest process in the game
            # directory is the one whose modules prove the backend.
            pid = resolve_game_pid("", _gdir) or pid
            rec["pid"] = pid
            rec["signals"]["frame"] = ok
            rec["evidence"]["window"] = win
            if not ok:
                rec["evidence"]["windows_at_timeout"] = windows
                for w in windows:
                    log("    saw: " + w)
            log(f"  frame: {ok}" + (f" ({win})" if win else ""))

            # The renderer log is per-process and clobbered by the next attach;
            # copy it the moment the frame question is settled, pass or fail.
            rec["evidence"].update(capture_overlay_logs(appid, tag,
                                                        renderer_snap))
            captured = read_text(OUT_DIR / f"{STAGE}-{tag}-gameoverlay_renderer.txt")
            rec["signals"]["hook"] = (f"GameID = {appid}," in captured
                                      and ("hooking" in captured
                                           or "preparing to hook" in captured))
            rec["signals"]["ui"] = console_overlay_ui_started(clog_size)

            backend, notes = backend_verdict(pid, renderer, game_root)
            rec["evidence"]["modules"] = legacy_module_providers(pid)
            if require:
                req_ok, req_notes = check_requirements(
                    require, rec["evidence"]["modules"])
                notes += req_notes
                if backend is not None:
                    backend = backend and req_ok
            rec["signals"]["backend"] = backend
            rec["evidence"]["backend"] = notes
            rec["evidence"]["chain"] = overlay_chain(pid, renderer, game_root)
            for n in notes + rec["evidence"]["chain"]:
                log("    " + n)
            rec["evidence"]["loaddll"] = loaddll_events(installdir, pl_snap)
            for ln in rec["evidence"]["loaddll"].get("order", []):
                log("    loaddll: " + ln)

            if rec["signals"]["frame"]:
                rec["signals"]["drew"] = trigger_and_capture(appid, tag, info,
                                                             rec)
                if not rec["signals"]["ui"]:
                    # gameoverlayui spawns on the game's first present, which
                    # can trail the early ui check; ask again now that the
                    # draw phase gave it every chance to appear.
                    rec["signals"]["ui"] = console_overlay_ui_started(clog_size)
                if phase2_steps:
                    phase2_live_switch(appid, tag, info, rec, pid, renderer,
                                       installdir, game_root, phase2_steps,
                                       require, sampler)
    finally:
        if sampler is not None:
            rec["evidence"]["module_order"] = sampler.stop()
            for ln in rec["evidence"]["module_order"]:
                log("    order: " + ln)
        if renderer == "d7vk":
            collect_d7vk_logs(appid, tag, rec)
        rec["d3d9_after"] = prefix_d3d9_hash()
        rec["legacy_after"] = prefix_legacy_hashes()
        rec["signals"]["d3d9_hash"] = (
            bool(rec["d3d9_before"])
            and rec["d3d9_before"] == rec["d3d9_after"] == dxvk_d3d9_hash())
    return finish(rec, keep_session)


def trigger_and_capture(appid: str, tag: str, info: dict,
                        rec: dict) -> bool | None:
    """Hold Shift+Tab in-prefix, screenshot mid-hold, confirm in the log.

    Two attempts: keybd_event lands on whatever the compositor focused, so
    a user typing elsewhere swallows attempt one -- attempt two clicks the
    game's screen first to bring the game back into focus. Unattended runs
    succeed on the first attempt and never generate the stray click.
    """
    exe = hotkey_exe()
    if exe is None:
        return None
    rlog = renderer_log(appid)
    match = info["window"][0]
    shot = OUT_DIR / f"{STAGE}-{tag}-overlay.png"
    drew = False
    lines: list[str] = []

    def shown_lines() -> set[str] | None:
        """This game's timestamped "Showing overlay" lines, None if the log
        is not this game's.

        Never a byte-offset delta: the overlay rewrites the log IN PLACE
        without truncating, so after a longer previous log the stat size
        stays stale and a seek past it skips every new line (measured on
        an in-session Hitman 2: the overlay showed twice at offsets below
        the previous game's log size while the poll read nothing). New
        lines carry fresh timestamps, so a set difference survives both
        the stale tail and the in-place overwrite.
        """
        try:
            text = rlog.read_text(errors="replace")
        except OSError:
            return None
        if f"GameID = {appid}," not in text:
            return None
        return {ln for ln in text.splitlines() if "Showing overlay" in ln}
    for attempt in (1, 2):
        # Focus BEFORE every attempt: without compositor focus a fullscreen
        # DirectDraw title minimizes and the hotkey has nothing to land on.
        if not kwin_activate(info["window"]):
            log("  kwin activation failed")
        if attempt == 2:
            log("  overlay never showed; re-activating the game, retrying")
            kwin_activate(info["window"])
            time.sleep(1)
        base = shown_lines() or set()
        injector = subprocess.Popen(
            ["python3", __file__, "inprefix", str(exe), match, "8000"],
            cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace")
        # The injector holds the hotkey for 8s once its container spins up
        # (a cold pressure-vessel start can take minutes); screenshot the
        # moment the log says the overlay is up, not on a fixed sleep.
        deadline = time.time() + 240
        while time.time() < deadline:
            cur = shown_lines()
            if cur and cur - base:
                drew = True
                if screenshot(shot):
                    rec["evidence"]["screenshot"] = str(
                        shot.relative_to(REPO))
                break
            if injector.poll() is not None:
                break
            time.sleep(0.5)
        try:
            out, _ = injector.communicate(timeout=300)
        except subprocess.TimeoutExpired:
            injector.kill()
            out = "(injector timeout)"
        # The in-prefix runner's stdout is mostly proton/protonfixes
        # chatter; only the injector's own lines are evidence.
        lines += ([ln for ln in out.splitlines()
                   if ln.startswith("hotkey:")]
                  or out.strip().splitlines()[-2:])
        if drew:
            break
    if not drew:
        # A DirectInput-exclusive engine never surfaces keybd_event state
        # (KnightShift's EARTH2150 engine, measured: input hook
        # set, injector held the keys, "Showing overlay" never came). Real
        # compositor input is the one path such an engine cannot ignore --
        # the same lesson click_phase's ydo steps encode for clicks.
        log("  injector never registered; holding a real Shift+Tab")
        kwin_activate(info["window"])
        time.sleep(1)
        base = shown_lines() or set()
        if ydotool("key", "42:1", "15:1"):
            lines.append("hotkey: real Shift+Tab held (ydotool)")
            deadline = time.time() + 20
            while time.time() < deadline:
                cur = shown_lines()
                if cur and cur - base:
                    drew = True
                    if screenshot(shot):
                        rec["evidence"]["screenshot"] = str(
                            shot.relative_to(REPO))
                    break
                if not input_focus()[0]:
                    lines.append("hotkey: focus left the game mid-hold")
                    break
                time.sleep(0.5)
            ydotool("key", "15:0", "42:0")
            lines.append("hotkey: released"
                         + (" (drew)" if drew else " (no draw)"))
    if drew:
        # Leave the overlay CLOSED: the hold that proved drew leaves it
        # up, where it swallows every input path -- including the
        # in-prefix injection phase 2 drives the game's own UI with. A
        # real compositor tap toggles it regardless of the game's input
        # model (it is the superset path); if the tap is lost the overlay
        # merely stays up.
        kwin_activate(info["window"])
        time.sleep(1)
        if ydotool("key", "42:1", "15:1"):
            time.sleep(0.3)
            ydotool("key", "15:0", "42:0")
            lines.append("hotkey: overlay closed again (real tap)")
        time.sleep(1.5)
    rec["evidence"]["injector"] = lines
    log(f"  drew: {drew}")
    # Refresh the captured copy so the drew lines are in the evidence too.
    dst = OUT_DIR / f"{STAGE}-{tag}-gameoverlay_renderer.txt"
    try:
        dst.write_bytes(rlog.read_bytes())
    except OSError:
        pass
    return drew


def phase2_live_switch(appid: str, tag: str, info: dict, rec: dict,
                       pid: int, renderer: str, installdir: str,
                       game_root: Path | None, steps: list,
                       require: list[tuple[str, str]],
                       sampler: "ModuleOrderSampler | None" = None) -> None:
    """Drive an in-game renderer switch, then re-measure everything.

    The dual-load acceptance test's live half: after the first overlay
    measurement, walk the game's own options screens (real ydotool steps
    -- a D3D frontend exposes no native Win32 buttons), then answer the
    same questions again against the SAME process: which modules are
    mapped now, what loaded during the switch (loaddll delta), does the
    overlay still draw. A pid change is recorded, not hidden: a process
    restart on switch kills the in-one-process claim and must show as
    exactly that. When --require is set, the post-switch state is
    authoritative for the backend signal (a dual claim proven only after
    the switch is still proven in this process), and the drew signal
    demands the overlay both before AND after the switch.
    """
    p2: dict = {"steps_spec": [list(s) for s in steps], "evidence": {}}
    rec["phase2"] = p2
    p2["modules_before"] = legacy_module_providers(pid)
    if sampler is not None:
        # Entries after this mark in evidence.module_order are what the
        # switch itself loaded.
        p2["switch_at"] = f"t={sampler.elapsed()}s"
    pl_mark = snapshot(proton_log_path())[0]
    p2["completed"] = click_steps(info, steps, p2, "steps")
    for a in p2.get("steps", [])[-4:]:
        log("    phase2 step: " + a)
    time.sleep(5)
    new_pid = resolve_game_pid("", installdir) or pid
    p2["pid_before"], p2["pid_after"] = pid, new_pid
    if new_pid != pid:
        log(f"  phase2: pid changed {pid} -> {new_pid} (process restart)")
    p2["modules_after"] = legacy_module_providers(new_pid)
    p2["loaddll"] = loaddll_events(installdir, pl_mark)
    for ln in p2["loaddll"].get("order", []):
        log("    phase2 loaddll: " + ln)
    if renderer == "d7vk":
        collect_d7vk_logs(appid, f"{tag}-p2", p2)
    p2["drew"] = trigger_and_capture(appid, f"{tag}-p2", info, p2)
    log(f"  phase2: drew={p2['drew']}")
    if p2["drew"] is not None and rec["signals"]["drew"] is not None:
        rec["signals"]["drew"] = rec["signals"]["drew"] and p2["drew"]
    if require:
        backend, notes = backend_verdict(new_pid, renderer, game_root)
        req_ok, req_notes = check_requirements(require, p2["modules_after"])
        p2["backend_notes"] = notes + req_notes
        for n in p2["backend_notes"]:
            log("    phase2 " + n)
        if backend is not None:
            rec["signals"]["backend"] = backend and req_ok


def finish(rec: dict, keep_session: bool) -> int:
    s = rec["signals"]
    if s["backend"] is False:
        rec["verdict"] = "WRONG-PATH"
    elif s["frame"] and s["backend"] and s["hook"] and s["ui"] \
            and s["drew"] and s["d3d9_hash"]:
        rec["verdict"] = "PASS"
    elif s["frame"] is None or s["backend"] is None:
        rec["verdict"] = "INCONCLUSIVE"
    else:
        rec["verdict"] = "FAIL"
    append_result(rec)
    print(f"verdict: {rec['verdict']}")
    for k in SIGNALS:
        print(f"  {k}: {s[k]}")
    if not keep_session:
        log("  stopping session")
        stop_session()
    return 0 if rec["verdict"] == "PASS" else 1


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def main(argv: list[str]) -> int:
    global STAGE
    args = [a for a in argv[1:] if not a.startswith("--")]
    flags: dict[str, str] = {}
    for a in argv[1:]:
        if a.startswith("--"):
            key, _, val = a[2:].partition("=")
            flags[key] = val
    if flags.get("stage"):
        STAGE = flags["stage"]
    if len(args) < 2 or args[0] not in ("check", "run", "install",
                                        "validate", "inprefix"):
        print(__doc__)
        return 2
    cmd = args[0]
    if cmd == "inprefix":
        # Internal re-entry point so trigger_and_capture can background the
        # injector without a second quoting layer.
        rc, out = run_in_prefix(args[1], *args[2:], timeout=120)
        print(out)
        return rc
    appid, renderer = args[1], args[2] if len(args) > 2 else ""
    if not appid.isdigit():
        log(f"not an appid: '{appid}'")
        return 2
    if cmd == "install":
        return install_one(appid)
    if cmd == "validate":
        return install_one(appid, verb="validate")
    if renderer == "":
        log("renderer required")
        return 2
    if cmd == "check":
        return check(appid, renderer)
    return run_one(appid, renderer, keep_session="keep-session" in flags,
                   force="force" in flags,
                   variant=flags.get("variant", ""),
                   dxvk_config=flags.get("dxvk-config", ""),
                   args_conf=flags.get("args") if "args" in flags else None,
                   d7vk_debug="d7vk-debug" in flags,
                   reg_conf=flags.get("reg") if "reg" in flags else None,
                   swap_conf=flags.get("swap") if "swap" in flags else None,
                   ini_conf=flags.get("ini") if "ini" in flags else None,
                   env_conf=flags.get("env") if "env" in flags else None,
                   require_conf=flags.get("require")
                   if "require" in flags else None,
                   phase2_conf=flags.get("phase2")
                   if "phase2" in flags else None,
                   no_restart="no-restart" in flags)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
