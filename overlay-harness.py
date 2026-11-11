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
             before and after the run (the charter's criterion 2)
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
    overlay-harness.py check <appid> <renderer>   # static preconditions only
    overlay-harness.py run   <appid> <renderer>   # full launch + verdict

Results append to the results file, a .jsonl (one JSON object
per run); evidence files land beside it as 04-<appid>-<renderer>-*.
"""
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from winsteam.env import env                              # noqa: E402
from winsteam.games import GamesConf, install_state, installed_games, \
    game_install_root                                     # noqa: E402
from winsteam.renderer.options import ALL_RENDERERS       # noqa: E402

REPO = Path(__file__).resolve().parent
OUT_DIR = REPO / "plans" / "legacy-overlay" / "data"
RESULTS = OUT_DIR / "04-results.jsonl"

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
    module after a tool update (the defect the version gate exists to fix).
    """
    tool = env.tool_dir / "files" / "lib" / "wine"
    refs = {
        tool / "dxvk" / "i386-windows" / "d3d9.dll": "dxvk-d3d9",
        tool / "dxvk" / "i386-windows" / "d3d8.dll": "dxvk-d3d8",
        tool / "d7vk" / "i386-windows" / "ddraw.dll": "d7vk-ddraw",
        tool / "i386-windows" / "ddraw.dll": "wine-ddraw",
        REPO / "patches" / "data" / "d7vk-steam-overlay" / "ddraw.dll":
            "d7vk-ddraw-payload",
    }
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
    return sha256(env.tool_dir / "files" / "lib" / "wine" / "dxvk"
                  / "i386-windows" / "d3d9.dll")


def prefix_d3d9_hash() -> str:
    return sha256(env.prefix / "drive_c" / "windows" / "syswow64"
                  / "d3d9.dll")


# --------------------------------------------------------------------------
# static preconditions
# --------------------------------------------------------------------------
def run_quiet(cmd: list[str], timeout: int = 120) -> tuple[int, str]:
    """Run a command, return (rc, combined output)."""
    try:
        p = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True,
                           timeout=timeout)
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

    games = installed_games()
    entry = games.get(appid)
    if entry is None:
        report(False, f"appid {appid} has an installed manifest")
        return 1
    name, installdir = entry
    state = install_state(installdir)
    report(state == "ready", f"{name} ({appid}) install state", state)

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
# results
# --------------------------------------------------------------------------
def append_result(record: dict) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with RESULTS.open("a") as f:
        f.write(json.dumps(record, sort_keys=True) + "\n")


def new_record(appid: str, name: str, renderer: str) -> dict:
    return {
        "appid": appid,
        "name": name,
        "renderer": renderer,
        "tool": env.tool,
        "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "signals": {s: None for s in SIGNALS},
        "evidence": {},
        "verdict": "INCONCLUSIVE",
    }


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def main(argv: list[str]) -> int:
    if len(argv) < 4 or argv[1] not in ("check", "run"):
        print(__doc__)
        return 2
    cmd, appid, renderer = argv[1], argv[2], argv[3]
    if not appid.isdigit():
        log(f"not an appid: '{appid}'")
        return 2
    if cmd == "check":
        return check(appid, renderer)
    log("run: not implemented yet")
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
