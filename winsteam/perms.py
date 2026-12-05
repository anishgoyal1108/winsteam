"""What the Steam Flatpak sandbox must reach for WinSteam to work, verified by doing the thing."""
import hashlib
import os
import shlex
import subprocess
import uuid
from pathlib import Path
from typing import NamedTuple

from winsteam import hid
from winsteam.env import Env

TIMEOUT = 60


def _flatpak_app(env: Env) -> str:
    return env.flatpak_app


def is_flatpak_backend(env: Env) -> bool:
    """Whether checks should go through the sandbox, read off the env the caller asks about."""
    return env.flatpak


class Requirement:
    """One thing the sandbox must be able to do; grant_path is the folder an override names."""

    def __init__(self, label: str, target, mode: str, grant_path=None, why: str = "",
                 create: bool = False) -> None:
        self.label = label
        self.target = Path(target)
        self.mode = mode                      # read | exec | write
        self.grant_path = Path(grant_path or target)
        self.why = why
        # Only the prefix may be created: a library root on an unmounted drive must stay missing.
        self.create = create
        self.ok = None                        # None means "could not ask"
        self.detail = ""

    def __repr__(self) -> str:
        return f"<{self.label} {self.mode} {self.target}>"


def _runtime_entry_points(steam_root) -> list[Path]:
    """Every Steam Linux Runtime entry point present; which one Proton uses depends on the build."""
    out = []
    common = Path(steam_root) / "steamapps" / "common"
    try:
        for d in sorted(common.glob("SteamLinuxRuntime*")):
            ep = d / "_v2-entry-point"
            if ep.is_file():
                out.append(ep)
    except OSError:
        pass  # no readable common dir means no runtimes to report
    return out


def _sample_file(directory, limit: int = 400) -> Path | None:
    """A non-empty file in a directory, for proving readability; the walk is bounded and ordered."""
    seen = 0
    try:
        for root, dirs, files in os.walk(directory):
            dirs.sort()
            for f in sorted(files):
                if seen >= limit:
                    return None
                seen += 1
                p = Path(root) / f
                try:
                    if p.is_file() and p.stat().st_size > 0:
                        return p
                except OSError:
                    continue  # unreadable file, try the next one
    except OSError:
        pass  # unwalkable directory has no sample to offer
    return None


def requirements(env: Env) -> list["Requirement"]:
    """Everything WinSteam needs from the sandbox, for this configuration."""
    reqs = []
    reqs += _runtime_requirements(env)
    reqs += _proton_requirements(env)
    # The wine prefix is written, and may be created: a first install has not made it yet.
    if env.prefix_root:
        reqs.append(Requirement(
            "Wine prefix", Path(env.prefix_root), "write", create=True,
            why="Proton creates and writes the prefix here"))
    reqs += _library_requirements(env)
    return _deduplicated(reqs)


def _runtime_requirements(env: Env) -> list["Requirement"]:
    """The Steam installation, for the runtime that launches Proton."""
    steam_root = env.steam_root
    if not steam_root:
        return []
    eps = _runtime_entry_points(steam_root)
    # WinSteam's own runtime copy lives beside steamapps/, and it is the one a launch uses.
    private = env.runtime_dir
    if private:
        own = Path(private) / "_v2-entry-point"
        if own.is_file() and own not in eps:
            eps.insert(0, own)
    if not eps:
        return [Requirement(
            "Steam installation", Path(steam_root), "read",
            why="holds the Steam Linux Runtime")]
    return [Requirement(
        f"Steam Linux Runtime ({ep.parent.name})", ep, "exec",
        grant_path=steam_root,
        why="the sandbox executes this to start Proton") for ep in eps]


def _proton_requirements(env: Env) -> list["Requirement"]:
    """The Proton build; compatibilitytools.d need not live under the Steam install."""
    if not env.tool_dir:
        return []
    tool_dir = Path(env.tool_dir)
    grant = env.compat_dir or tool_dir
    proton = tool_dir / "proton"
    if not proton.is_file():
        # Nothing to execute yet, so the folder the build installs into is checked and may be made.
        return [Requirement(
            "Proton build", Path(grant), "read", grant_path=grant,
            why="not installed yet", create=True)]
    reqs = [Requirement(
        f"Proton build ({tool_dir.name})", proton, "exec",
        grant_path=grant,
        why="the sandbox executes this script")]
    dist = tool_dir / "files"
    probe = _sample_file(dist) if dist.is_dir() else None
    if probe is not None:
        reqs.append(Requirement(
            "Proton runtime files", probe, "read", grant_path=grant,
            why="wine and the DLLs are loaded from here"))
    return reqs


def _library_requirements(env: Env) -> list["Requirement"]:
    """Every library folder, each verified against a real file inside it."""
    reqs = []
    for lib in env.library_roots:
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


def _deduplicated(reqs) -> list["Requirement"]:
    """One requirement per distinct operation, so a folder listed twice is asked about once."""
    seen, out = set(), []
    for r in reqs:
        key = (r.mode, str(r.target), str(r.grant_path))
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


SAMPLE_BYTES = 4096


def _host_digest(path) -> str:
    """Checksum of the first bytes of a file, as the host sees it."""
    try:
        with open(path, "rb") as f:
            return hashlib.md5(f.read(SAMPLE_BYTES), usedforsecurity=False).hexdigest()
    except OSError:
        return ""


def _host_listing(path) -> str:
    """Checksum of a directory's entry names as the host sees them; "" when empty or unreadable."""
    try:
        names = sorted(os.listdir(path))
    except OSError:
        return ""
    if not names or any("\n" in n for n in names):
        return ""
    blob = "".join(n + "\n" for n in names).encode("utf-8", "surrogateescape")
    return hashlib.md5(blob, usedforsecurity=False).hexdigest()


def _build_script(reqs, token: str) -> str:
    """One shell program for all checks: reads print a checksum, writes leave the host a file."""
    lines = []
    for i, r in enumerate(reqs):
        t = shlex.quote(str(r.target))
        digest = (f'echo "{i} D $(head -c {SAMPLE_BYTES} {t} 2>/dev/null '
                  f'| md5sum | cut -d" " -f1)"')
        if r.mode == "read":
            # A directory answers with a listing, as it has no bytes to compare.
            lines.append(
                f'if [ -d {t} ]; then '
                f'echo "{i} L $(ls -A {t} 2>/dev/null | LC_ALL=C sort '
                f'| md5sum | cut -d" " -f1)"; '
                f'elif [ -r {t} ]; then {digest}; '
                f'else echo "{i} N"; fi')
        elif r.mode == "exec":
            lines.append(
                f'if [ -x {t} ] && [ -r {t} ]; then {digest}; '
                f'else echo "{i} N"; fi')
        else:
            probe = shlex.quote(str(r.target / f".{token}-{i}"))
            lines.append(
                f'if [ -d {t} ] && : > {probe} 2>/dev/null; '
                f'then echo "{i} W"; else echo "{i} N"; fi')
    return "\n".join(lines)


def _check_native(reqs) -> list["Requirement"]:
    """Verify the requirements as the current user, with no sandbox involved."""
    for r in reqs:
        try:
            if r.mode == "write":
                if r.create:
                    r.target.mkdir(parents=True, exist_ok=True)
                probe = r.target / f".winsteam-probe-{uuid.uuid4().hex[:8]}"
                try:
                    probe.touch()
                    r.ok = True
                except OSError as e:
                    r.ok = False
                    r.detail = f"cannot write to {r.target} ({e.strerror})"
                else:
                    # Removing the probe is tidying up, not part of the question.
                    try:
                        probe.unlink()
                    except OSError:
                        pass  # a probe left behind is harmless
            elif r.mode == "exec":
                r.ok = os.access(r.target, os.R_OK | os.X_OK)
                r.detail = "" if r.ok else f"cannot execute {r.target}"
            else:
                if r.create:
                    _create_targets([r])
                r.ok = os.access(r.target, os.R_OK)
                r.detail = "" if r.ok else f"cannot read {r.target}"
        except OSError as e:
            r.ok = False
            r.detail = f"cannot reach {r.target} ({e.strerror})"
    return reqs


def check(env: Env, app: str | None = None) -> list["Requirement"]:
    """Verify every requirement against the backend in use; ok stays None if it cannot be asked."""
    reqs = requirements(env)
    if not reqs:
        return reqs
    # The backend in the caller's environment decides how the question is answered.
    if not is_flatpak_backend(env):
        return _check_native(reqs)
    app = app or _flatpak_app(env)

    _create_targets(reqs)

    token = "winsteam-probe-" + uuid.uuid4().hex[:12]
    marks = _mark_empty_folders(reqs, token)
    try:
        try:
            proc = subprocess.run(
                ["flatpak", "run", "--command=sh", app, "-c",
                 _build_script(reqs, token)],
                capture_output=True, text=True, timeout=TIMEOUT)
        except Exception as e:
            for r in reqs:
                r.detail = f"could not ask the sandbox ({e})"
            return reqs

        # flatpak's own complaint is the useful part when the run itself failed.
        complaint_lines = (proc.stderr or "").strip().splitlines()
        complaint = complaint_lines[-1].strip() if complaint_lines else ""

        # The host's side of a folder comparison is read while the marks are still there.
        answers = _parse_answers(proc.stdout or "")
        for i, r in enumerate(reqs):
            _apply_sandbox_answer(r, i, answers.get(i), token, complaint)
    finally:
        for mark in marks:
            try:
                mark.unlink()
            except OSError:
                pass  # a mark left behind is an empty dot file
    return reqs


def _create_targets(reqs) -> None:
    """Make the targets the check may create, so their probes are exact; nothing else is created."""
    for r in reqs:
        if not r.create:
            continue
        try:
            r.target.mkdir(parents=(r.mode == "write"), exist_ok=True)
        except OSError:
            pass  # unmakeable path fails the probe below instead


def _mark_empty_folders(reqs, token: str) -> list[Path]:
    """Put a file named for this run into every empty folder to be read; the caller removes them."""
    made = []
    for i, r in enumerate(reqs):
        if r.mode != "read":
            continue
        try:
            if not r.target.is_dir() or os.listdir(r.target):
                continue
            mark = r.target / f".{token}-{i}"
            mark.touch()
        except OSError:
            continue
        made.append(mark)
    return made


def _parse_answers(stdout: str) -> dict[int, list[str]]:
    answers = {}
    for line in stdout.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[0].isdigit():
            answers[int(parts[0])] = parts[1:]
    return answers


def _apply_sandbox_answer(r, i: int, a, token: str, complaint: str) -> None:
    """Set one requirement's ok/detail from the sandbox's probe answer."""
    if a is None:
        r.detail = ("could not ask the sandbox (" + complaint + ")"
                    if complaint else "no answer from the sandbox")
        return
    kind = a[0]
    if kind == "N":
        r.ok = False
        r.detail = f"cannot {r.mode} {r.target}"
    elif kind == "L":
        # An empty or unreadable host directory matches the sandbox's stand-in, so it stays unknown.
        host = _host_listing(r.target)
        if not host:
            r.detail = (f"cannot tell whether the sandbox sees the host's "
                        f"{r.target}")
        else:
            r.ok = (a[1] if len(a) > 1 else "") == host
            r.detail = "" if r.ok else (
                f"reads a different folder than the host at {r.target}")
    elif kind == "D":
        # Identity, not readability: the sandbox must read the same bytes the host sees.
        sandbox_digest = a[1] if len(a) > 1 else ""
        host = _host_digest(r.target)
        r.ok = bool(host) and sandbox_digest == host
        r.detail = "" if r.ok else (
            f"reads a different file than the host at {r.target}")
    elif kind == "W":
        # The sandbox says it wrote; only the host can confirm it landed in the real directory.
        probe = r.target / f".{token}-{i}"
        r.ok = probe.exists()
        r.detail = "" if r.ok else (
            f"writes went to the sandbox private home, not {r.target}")
        try:
            probe.unlink()
        except OSError:
            pass  # a probe left behind is harmless
    else:
        r.detail = "unrecognised answer from the sandbox"


def failures(env: Env, app: str | None = None) -> list["Requirement"]:
    """Requirements that were asked and came back denied."""
    return [r for r in check(env, app) if r.ok is False]


def override_commands(failed, *, app: str | None = None,
                      env: Env) -> list[str]:
    """One flatpak override command per distinct folder that needs sharing."""
    app = app or _flatpak_app(env)
    seen, out = set(), []
    if not is_flatpak_backend(env):
        # Without a sandbox there are no overrides to suggest.
        return []
    for r in failed:
        key = str(r.grant_path)
        if key in seen:
            continue
        seen.add(key)
        out.append("flatpak override --user --filesystem="
                   + shlex.quote(key) + " " + app)
    return out


RAW_HID = "Controllers (raw HID)"
# What to do about a controller node this user cannot open; no sandbox is involved.
RAW_HID_ADVICE = (
    "this user cannot open {nodes}, so that controller does not reach Windows Steam as raw "
    "HID. The udev rules for game controllers are missing: they come with Steam's own "
    "package, or with one named steam-devices. Install them and plug the controller in again.")

# Capabilities the Steam Flatpak ships with; a missing one has been revoked.
CAPABILITY_PROBES = [
    (RAW_HID, "ls /dev/hidraw* >/dev/null 2>&1",
     "flatpak override --user --device=all {app}"),
    ("Device enumeration (udev)", "[ -d /run/udev ]",
     "flatpak override --user --filesystem=/run/udev:ro {app}"),
    ("GPU access", "[ -e /dev/dri ]",
     "flatpak override --user --device=dri {app}"),
]


class ProbeUnavailable(RuntimeError):
    """The sandbox could not be asked, so there is no answer either way."""


def missing_capabilities(*, app: str | None = None,
                         env: Env) -> list[tuple[str, str]]:
    """Capabilities Steam lacks, with what to do; ProbeUnavailable when the sandbox cannot be asked."""
    if not is_flatpak_backend(env):
        # Natively the one thing in the way is a controller node this user may not open.
        nodes = hid.unopenable_nodes(hid.session_answer())
        return [(RAW_HID, RAW_HID_ADVICE.format(nodes=", ".join(nodes)))] if nodes else []
    app = app or _flatpak_app(env)
    script = "\n".join(f'if {t}; then echo Y; else echo N; fi'
                       for _l, t, _f in CAPABILITY_PROBES)
    try:
        r = subprocess.run(["flatpak", "run", "--command=sh", app, "-c", script],
                           capture_output=True, text=True, timeout=TIMEOUT)
    except Exception as e:
        raise ProbeUnavailable(
            f"could not ask the sandbox about its capabilities ({e})") from e
    v = [l.strip() for l in (r.stdout or "").splitlines()
         if l.strip() in ("Y", "N")]
    if len(v) != len(CAPABILITY_PROBES):
        complaint = (r.stderr or "").strip().splitlines()
        raise ProbeUnavailable(
            "the sandbox did not answer the capability probe"
            + (": " + complaint[-1].strip() if complaint else ""))
    return [(label, fix.format(app=app))
            for (label, _t, fix), verdict in zip(CAPABILITY_PROBES, v)
            if verdict == "N"]


def report(reqs: list["Requirement"]) -> str:
    """The text of a check: each requirement's state and target, and why it matters when denied."""
    lines = []
    for r in reqs:
        state = {True: "ok", False: "DENIED", None: "unknown"}[r.ok]
        lines.append(f"  {state:<8} {r.mode:<6} {r.label}")
        lines.append(f"           {r.target}")
        if r.ok is False:
            lines.append(f"           {r.why}")
    return "\n".join(lines)


class SandboxVerdict(NamedTuple):
    """What the sandbox check found; clean only when failed, caps and notes are all empty."""
    reqs: list[Requirement]
    failed: list[Requirement]
    caps: list[tuple[str, str]]
    notes: list[str]


def sandbox_verdict(env: Env) -> SandboxVerdict:
    """check() and the capability probe for one env; a check that cannot run becomes a note."""
    try:
        reqs = check(env)
    except Exception as e:
        return SandboxVerdict([], [], [], [f"{type(e).__name__}: {e}"])
    notes = []
    unknown = [r for r in reqs if r.ok is None]
    if unknown:
        notes.append(f"{len(unknown)} check(s) could not be run: "
                     + (unknown[0].detail or "no answer from the sandbox"))
    try:
        caps = missing_capabilities(env=env)
    except ProbeUnavailable as e:
        caps = []
        notes.append(f"Capabilities could not be checked: {e}")
    return SandboxVerdict(reqs, [r for r in reqs if r.ok is False], caps,
                          notes)


def main(argv: list[str]) -> int:
    # Imported here so a caller can replace winsteam.env.env before calling main.
    from winsteam.env import env
    if not is_flatpak_backend(env):
        print("Steam is not a Flatpak here; no overrides are needed.")
        # Said, not counted against the install: a controller is not part of it.
        for label, advice in missing_capabilities(env=env):
            print(f"\n{label}: {advice}")
        return 0
    verdict = sandbox_verdict(env)
    print(report(verdict.reqs))
    if not verdict.failed and not verdict.caps and not verdict.notes:
        print("\nEverything WinSteam needs is reachable.")
        return 0
    if verdict.failed:
        print("\nRun:")
        for c in override_commands(verdict.failed, env=env):
            print("  " + c)
    for label, fix in verdict.caps:
        print(f"\n{label} is unavailable:\n  {fix}")
    for note in verdict.notes:
        print(f"\n{note}")
    return 1


if __name__ == "__main__":
    import sys
    raise SystemExit(main(sys.argv))
