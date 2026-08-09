"""What the Steam Flatpak sandbox must be able to reach for WinSteam to work,
derived entirely from the user's configuration and verified by doing the thing.

WHY THIS IS NOT A LIST OF PATHS
-------------------------------
Two earlier versions of this were wrong in instructive ways.

The first tested `[ -e path ]` inside the sandbox. That is meaningless under
Flatpak: the app gets a private home, so any path under $HOME "exists" whether
or not it is shared, and the sandbox simply shows its own empty directory at
the same location. Every home path read as reachable, including denied ones.

The second wrote a marker file and looked for it, which proved identity but
only for a directory. A directory can be shared while the file the sandbox
actually has to execute is missing, unreadable, or not executable.

So this checks REQUIREMENTS, not paths: for each thing WinSteam needs, the
exact operation it will perform, on the exact file it will touch.

  read   the file is opened and a byte is read out of it
  exec   the file is readable and executable
  write  a file is created inside the directory, then removed

Nothing is hardcoded. Every path comes from the env module, which reads the
user's config, so a relocated prefix, a separate compatibilitytools.d, a
different Proton build or a fifth library folder are all covered without
touching this file.

Several things people expect to need a permission do not, and are deliberately
absent: environment variables pass through `flatpak run` on their own, display
and HDR control runs on the host, and GPU selection is host-side environment
variables or the user's own profile script.
"""
import os
import shlex
import subprocess
import uuid
from pathlib import Path

TIMEOUT = 60


def _flatpak_app():
    return os.environ.get("WINSTEAM_FLATPAK_APP", "com.valvesoftware.Steam")


def is_flatpak_backend():
    return os.environ.get("WINSTEAM_FLATPAK", "0") == "1"


class Requirement:
    """One thing the sandbox must be able to do.

    grant_path is what a --filesystem= override should name, which is not
    always the file being tested: the sandbox needs the whole prefix, but the
    useful test is whether a file can be created inside it.
    """

    def __init__(self, label, target, mode, grant_path=None, why=""):
        self.label = label
        self.target = Path(target)
        self.mode = mode                      # read | exec | write
        self.grant_path = Path(grant_path or target)
        self.why = why
        self.ok = None                        # None means "could not ask"
        self.detail = ""

    def __repr__(self):
        return f"<{self.label} {self.mode} {self.target}>"


def _runtime_entry_points(steam_root):
    """Every Steam Linux Runtime entry point present.

    Proton is launched through one of these, and which one depends on the
    build, so all are required rather than guessing at a version number.
    """
    out = []
    common = Path(steam_root) / "steamapps" / "common"
    try:
        for d in sorted(common.glob("SteamLinuxRuntime*")):
            ep = d / "_v2-entry-point"
            if ep.is_file():
                out.append(ep)
    except OSError:
        pass
    return out


def _sample_file(directory, limit=400):
    """A real, non-empty file inside a directory, for proving readability.

    Bounded: a Steam library can hold hundreds of thousands of files, and the
    first readable one answers the question as well as the last would.
    """
    try:
        for i, (root, _dirs, files) in enumerate(os.walk(directory)):
            for f in files:
                p = Path(root) / f
                try:
                    if p.is_file() and p.stat().st_size > 0:
                        return p
                except OSError:
                    continue
            if i > limit:
                break
    except OSError:
        pass
    return None


def requirements(env):
    """Everything WinSteam needs from the sandbox, for this configuration."""
    reqs = []

    # The Steam installation, for the runtime that launches Proton.
    if getattr(env, "steam_root", None):
        eps = _runtime_entry_points(env.steam_root)
        if eps:
            for ep in eps:
                reqs.append(Requirement(
                    f"Steam Linux Runtime ({ep.parent.name})", ep, "exec",
                    grant_path=env.steam_root,
                    why="the sandbox executes this to start Proton"))
        else:
            reqs.append(Requirement(
                "Steam installation", Path(env.steam_root), "read",
                why="holds the Steam Linux Runtime"))

    # The Proton build. compatibilitytools.d is its own setting and need not
    # live under the Steam install, so it is checked in its own right.
    tool_dir = getattr(env, "tool_dir", None)
    if tool_dir:
        tool_dir = Path(tool_dir)
        grant = getattr(env, "compat_dir", None) or tool_dir
        proton = tool_dir / "proton"
        if proton.is_file():
            reqs.append(Requirement(
                f"Proton build ({tool_dir.name})", proton, "exec",
                grant_path=grant,
                why="the sandbox executes this script"))
            dist = tool_dir / "files"
            probe = _sample_file(dist) if dist.is_dir() else None
            if probe is not None:
                reqs.append(Requirement(
                    "Proton runtime files", probe, "read", grant_path=grant,
                    why="wine and the DLLs are loaded from here"))
        else:
            reqs.append(Requirement(
                "Proton build", tool_dir, "read", grant_path=grant,
                why="not installed yet"))

    # The wine prefix: written, not merely read.
    if getattr(env, "prefix_root", None):
        reqs.append(Requirement(
            "Wine prefix", Path(env.prefix_root), "write",
            why="Proton creates and writes the prefix here"))

    # Every library folder, each verified against a real file inside it.
    for lib in getattr(env, "library_roots", None) or []:
        lib = Path(lib)
        apps = lib / "steamapps"
        probe = _sample_file(apps) if apps.is_dir() else None
        if probe is not None:
            reqs.append(Requirement(
                f"Steam library ({lib.name})", probe, "read", grant_path=lib,
                why="game files are read from here"))
        reqs.append(Requirement(
            f"Steam library writable ({lib.name})",
            apps if apps.is_dir() else lib, "write", grant_path=lib,
            why="Steam writes app manifests and downloads here"))
    return reqs


SAMPLE_BYTES = 4096


def _host_digest(path):
    """Checksum of the first bytes of a file, as the host sees it."""
    import hashlib
    try:
        with open(path, "rb") as f:
            return hashlib.md5(f.read(SAMPLE_BYTES)).hexdigest()
    except OSError:
        return ""


def _build_script(reqs, token):
    """One shell program performing every check inside the sandbox.

    Reads report a checksum rather than a yes/no, and writes create a file the
    HOST then looks for. Both exist because the sandbox has a private home: a
    plain success proves only that the sandbox did something somewhere, and an
    earlier version passed the prefix write test while writing into that
    private directory, where the host could never see it.

    Note there is no mkdir here. Creating the directory inside the sandbox is
    exactly how that false pass happened; the host creates it beforehand, so a
    missing directory here means it is genuinely not shared.
    """
    lines = []
    for i, r in enumerate(reqs):
        t = shlex.quote(str(r.target))
        if r.mode in ("read", "exec"):
            xtest = f'[ -x {t} ] && ' if r.mode == "exec" else ""
            lines.append(
                f'if {xtest}[ -r {t} ]; then '
                f'echo "{i} D $(head -c {SAMPLE_BYTES} {t} 2>/dev/null | md5sum | cut -d" " -f1)"; '
                f'else echo "{i} N"; fi')
        else:
            probe = shlex.quote(str(r.target / f".{token}-{i}"))
            lines.append(
                f'if [ -d {t} ] && : > {probe} 2>/dev/null; '
                f'then echo "{i} W"; else echo "{i} N"; fi')
    return "\n".join(lines)


def _check_native(reqs):
    """Verify the requirements as the current user, with no sandbox involved.

    Needed because the sandbox probe gives wrong answers on a native install:
    it runs `flatpak run` whatever the backend, so paths under $HOME resolve
    inside the sandbox's private home and report failures against a sandbox
    that is not in use.
    """
    for r in reqs:
        try:
            if r.mode == "write":
                r.target.mkdir(parents=True, exist_ok=True)
                probe = r.target / f".winsteam-probe-{uuid.uuid4().hex[:8]}"
                try:
                    probe.touch()
                    r.ok = True
                    probe.unlink()
                except OSError as e:
                    r.ok = False
                    r.detail = f"cannot write to {r.target} ({e.strerror})"
            elif r.mode == "exec":
                r.ok = os.access(r.target, os.R_OK | os.X_OK)
                r.detail = "" if r.ok else f"cannot execute {r.target}"
            else:
                r.ok = os.access(r.target, os.R_OK)
                r.detail = "" if r.ok else f"cannot read {r.target}"
        except OSError as e:
            r.ok = False
            r.detail = f"cannot reach {r.target} ({e.strerror})"
    return reqs


def check(env, app=None):
    """Verify every requirement against the backend actually in use.

    A failure to ask at all leaves ok as None rather than False: an unreachable
    sandbox is not the same as a denied path, and reporting it as one sends the
    user chasing an override they do not need.
    """
    reqs = requirements(env)
    if not reqs:
        return reqs
    # Which backend is in use decides how "can Steam reach this?" is answered.
    # Keyed off the environment the caller set up rather than assuming Flatpak,
    # which is what this tool was originally written for.
    if not is_flatpak_backend():
        return _check_native(reqs)
    app = app or _flatpak_app()

    # The prefix may not exist during a first install. Creating it makes the
    # test exact, and the path tested is then the same one the override names.
    for r in reqs:
        if r.mode == "write":
            try:
                r.target.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass

    token = "winsteam-probe-" + uuid.uuid4().hex[:12]
    try:
        proc = subprocess.run(
            ["flatpak", "run", "--command=sh", app, "-c",
             _build_script(reqs, token)],
            capture_output=True, text=True, timeout=TIMEOUT)
    except Exception as e:
        for r in reqs:
            r.detail = f"could not ask the sandbox ({e})"
        return reqs

    answers = {}
    for line in (proc.stdout or "").splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[0].isdigit():
            answers[int(parts[0])] = parts[1:]
    for i, r in enumerate(reqs):
        a = answers.get(i)
        if a is None:
            r.detail = "no answer from the sandbox"
            continue
        kind = a[0]
        if kind == "N":
            r.ok = False
            r.detail = f"cannot {r.mode} {r.target}"
        elif kind == "D":
            # Identity, not readability: the sandbox must have read the same
            # bytes the host sees, not a same-named file in its private home.
            sandbox_digest = a[1] if len(a) > 1 else ""
            host = _host_digest(r.target)
            r.ok = bool(host) and sandbox_digest == host
            r.detail = "" if r.ok else (
                f"reads a different file than the host at {r.target}")
        elif kind == "W":
            # The sandbox says it wrote; only the host can confirm it landed in
            # the real directory.
            probe = r.target / f".{token}-{i}"
            r.ok = probe.exists()
            r.detail = "" if r.ok else (
                f"writes went to the sandbox private home, not {r.target}")
            try:
                probe.unlink()
            except OSError:
                pass
        else:
            r.detail = "unrecognised answer from the sandbox"
    return reqs


def failures(env, app=None):
    """Requirements that were asked and came back denied."""
    return [r for r in check(env, app) if r.ok is False]


def override_commands(failed, app=None):
    """One command per distinct folder that needs sharing.

    Deduplicated on the grant path: several requirements can live under one
    directory, and asking someone to run the same override three times reads
    like three separate problems.
    """
    app = app or _flatpak_app()
    seen, out = set(), []
    if not is_flatpak_backend():
        # There are no overrides to suggest without a sandbox. A native failure
        # is an ordinary permission or missing-path problem, and printing a
        # flatpak command for it would send the user somewhere with no fix.
        return []
    for r in failed:
        key = str(r.grant_path)
        if key in seen:
            continue
        seen.add(key)
        out.append("flatpak override --user --filesystem="
                   + shlex.quote(key) + " " + app)
    return out


# Capabilities beyond the filesystem. All ship in the Steam Flatpak manifest,
# so these are less things to grant than things to notice when someone has
# revoked them: raw HID is how Steam Input reads a controller.
CAPABILITY_PROBES = [
    ("Controllers (raw HID)", "ls /dev/hidraw* >/dev/null 2>&1",
     "flatpak override --user --device=all {app}"),
    ("Device enumeration (udev)", "[ -d /run/udev ]",
     "flatpak override --user --filesystem=/run/udev:ro {app}"),
    ("GPU access", "[ -e /dev/dri ]",
     "flatpak override --user --device=dri {app}"),
]


def missing_capabilities(app=None):
    """Capabilities the sandbox is missing. Empty on a native install, where
    there is no sandbox for them to describe."""
    if not is_flatpak_backend():
        return []
    app = app or _flatpak_app()
    script = "\n".join(f'if {t}; then echo Y; else echo N; fi'
                       for _l, t, _f in CAPABILITY_PROBES)
    try:
        r = subprocess.run(["flatpak", "run", "--command=sh", app, "-c", script],
                           capture_output=True, text=True, timeout=TIMEOUT)
    except Exception:
        return []
    v = [l.strip() for l in (r.stdout or "").splitlines()
         if l.strip() in ("Y", "N")]
    if len(v) != len(CAPABILITY_PROBES):
        return []
    return [(label, fix.format(app=app))
            for (label, _t, fix), verdict in zip(CAPABILITY_PROBES, v)
            if verdict == "N"]


def report(env, app=None):
    reqs = check(env, app)
    lines = []
    for r in reqs:
        state = {True: "ok", False: "DENIED", None: "unknown"}[r.ok]
        lines.append(f"  {state:<8} {r.mode:<6} {r.label}")
        lines.append(f"           {r.target}")
        if r.ok is False:
            lines.append(f"           {r.why}")
    return "\n".join(lines), [r for r in reqs if r.ok is False]


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from winsteam_env import env
    os.environ.setdefault("WINSTEAM_FLATPAK", "1" if env.flatpak else "0")
    os.environ.setdefault("WINSTEAM_FLATPAK_APP", env.flatpak_app)
    if not is_flatpak_backend():
        print("Steam is not a Flatpak here; no overrides are needed.")
        raise SystemExit(0)
    text, failed = report(env)
    print(text)
    caps = missing_capabilities()
    if not failed and not caps:
        print("\nEverything WinSteam needs is reachable.")
        raise SystemExit(0)
    if failed:
        print("\nRun:")
        for c in override_commands(failed):
            print("  " + c)
    for label, fix in caps:
        print(f"\n{label} is unavailable:\n  {fix}")
    raise SystemExit(1)
