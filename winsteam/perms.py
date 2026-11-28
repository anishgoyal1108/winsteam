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
import hashlib
import os
import shlex
import subprocess
import uuid
from pathlib import Path
from typing import NamedTuple

from winsteam.env import Env

TIMEOUT = 60


def _flatpak_app(env: Env) -> str:
    return env.flatpak_app


def is_flatpak_backend(env: Env) -> bool:
    """Whether checks should go through the sandbox.

    Read off the env object the caller is asking about, so a checker handed a
    Flatpak environment never degrades to a native check.
    """
    return env.flatpak


class Requirement:
    """One thing the sandbox must be able to do.

    grant_path is what a --filesystem= override should name, which is not
    always the file being tested: the sandbox needs the whole prefix, but the
    useful test is whether a file can be created inside it.
    """

    def __init__(self, label: str, target, mode: str, grant_path=None, why: str = "",
                 create: bool = False) -> None:
        self.label = label
        self.target = Path(target)
        self.mode = mode                      # read | exec | write
        self.grant_path = Path(grant_path or target)
        self.why = why
        # Whether the checker may create the target before testing it. Only
        # the wine prefix wants this; a library root that is missing because
        # its drive is not mounted must stay missing, or the check shadows the
        # mount point with an empty directory on the root filesystem.
        self.create = create
        self.ok = None                        # None means "could not ask"
        self.detail = ""

    def __repr__(self) -> str:
        return f"<{self.label} {self.mode} {self.target}>"


def _runtime_entry_points(steam_root) -> list[Path]:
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
        pass  # no readable common dir means no runtimes to report
    return out


def _sample_file(directory, limit: int = 400) -> Path | None:
    """A real, non-empty file inside a directory, for proving readability.

    Bounded by the number of files looked at: a Steam library can hold hundreds
    of thousands of them, and the first readable one answers the question as
    well as the last would.

    The walk is ordered so one directory always yields the same file. An
    unordered walk made a single unreadable file an intermittent DENIED.
    """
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
    # The wine prefix: written, not merely read. This is the one target the
    # check is allowed to create, because a first install has not made it yet
    # and the override the user is offered names that exact path.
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
    # WinSteam's own runtime copy lives beside steamapps/, not in it, so the
    # library scan above cannot see it -- and it is the one a launch uses.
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
    """The Proton build.

    compatibilitytools.d is its own setting and need not live under the Steam
    install, so it is checked in its own right.
    """
    if not env.tool_dir:
        return []
    tool_dir = Path(env.tool_dir)
    grant = env.compat_dir or tool_dir
    proton = tool_dir / "proton"
    if not proton.is_file():
        # Nothing to execute yet, so the question is about the folder the
        # build is going to be installed into. On a machine that never had a
        # build that folder is empty or missing, and neither could be
        # answered: a first-time setup under Flatpak stopped at "could not
        # verify sandbox access" with nothing to grant. So the folder may be
        # made here (the installer makes it anyway), and check() can tell an
        # empty one from the sandbox's stand-in.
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
    """One requirement per distinct operation.

    Listing the Steam root again in WINSTEAM_LIBRARIES is an easy thing to do
    and produces the same question twice, which reads as two problems.
    """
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
    """Checksum of a directory's entry names, as the host sees them.

    A directory has no bytes to compare, so this is how its identity is proved
    instead: the sandbox's private home shows an empty directory at the same
    location, which cannot match a real one. Empty or unreadable gives "",
    meaning the question cannot be answered rather than answered "no" - the
    sandbox's empty stand-in would otherwise match an empty real directory.

    check() puts a file of its own into an empty folder before it asks, so
    "empty" here is left for the folder nothing could be written into.

    Matches `ls -A | LC_ALL=C sort | md5sum`. UTF-8 sorts the same by byte as
    by code point, so the two orderings agree; a name containing a newline
    cannot be lined up at all and gives up instead of reporting a mismatch.
    """
    try:
        names = sorted(os.listdir(path))
    except OSError:
        return ""
    if not names or any("\n" in n for n in names):
        return ""
    blob = "".join(n + "\n" for n in names).encode("utf-8", "surrogateescape")
    return hashlib.md5(blob, usedforsecurity=False).hexdigest()


def _build_script(reqs, token: str) -> str:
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
        digest = (f'echo "{i} D $(head -c {SAMPLE_BYTES} {t} 2>/dev/null '
                  f'| md5sum | cut -d" " -f1)"')
        if r.mode == "read":
            # A directory answers with a listing: it has no bytes to compare,
            # and md5ing one gives the empty digest on both sides, which read
            # as "the sandbox has a different file" for every directory.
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
    """Verify the requirements as the current user, with no sandbox involved.

    Needed because the sandbox probe gives wrong answers on a native install:
    it runs `flatpak run` whatever the backend, so paths under $HOME resolve
    inside the sandbox's private home and report failures against a sandbox
    that is not in use.
    """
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
                    # Removing the probe is tidying up, not part of the
                    # question: a directory that can be written to but not
                    # unlinked from still satisfies the requirement.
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

        # flatpak's own complaint is the useful part when the run itself
        # failed, and dropping it leaves every requirement saying "no answer".
        complaint_lines = (proc.stderr or "").strip().splitlines()
        complaint = complaint_lines[-1].strip() if complaint_lines else ""

        # While the marks are still there: the host's side of a folder
        # comparison is read in here.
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
    """Make the targets the check may create, so their probes are exact.

    The prefix may not exist during a first install, and neither may the
    folder builds are installed into. Nothing else is created: this is a
    query, and a library root missing because its drive is not mounted must
    not gain a directory over the mount point.

    The prefix is made with its parents, as setup makes it. The folder for
    builds is made only inside a Steam installation that is there: a path
    that names no installation must not grow one.
    """
    for r in reqs:
        if not r.create:
            continue
        try:
            r.target.mkdir(parents=(r.mode == "write"), exist_ok=True)
        except OSError:
            pass  # unmakeable path fails the probe below instead


def _mark_empty_folders(reqs, token: str) -> list[Path]:
    """Put a file named for this run into every empty folder to be read.

    A folder is recognised by what it holds, and an empty one holds what the
    sandbox's private stand-in holds: nothing. With one file in it whose name
    nobody could guess, the two differ. The caller removes the files again.
    A folder that cannot be written into gets none and stays unanswered.
    """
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
        # A directory, compared by what it holds. An empty or unreadable one on
        # the host cannot be told apart from the sandbox's private stand-in, so
        # it stays unknown rather than becoming a denial no override can clear.
        host = _host_listing(r.target)
        if not host:
            r.detail = (f"cannot tell whether the sandbox sees the host's "
                        f"{r.target}")
        else:
            r.ok = (a[1] if len(a) > 1 else "") == host
            r.detail = "" if r.ok else (
                f"reads a different folder than the host at {r.target}")
    elif kind == "D":
        # Identity, not readability: the sandbox must have read the same bytes
        # the host sees, not a same-named file in its private home.
        sandbox_digest = a[1] if len(a) > 1 else ""
        host = _host_digest(r.target)
        r.ok = bool(host) and sandbox_digest == host
        r.detail = "" if r.ok else (
            f"reads a different file than the host at {r.target}")
    elif kind == "W":
        # The sandbox says it wrote; only the host can confirm it landed in the
        # real directory.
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
    """One command per distinct folder that needs sharing.

    Deduplicated on the grant path: several requirements can live under one
    directory, and asking someone to run the same override three times reads
    like three separate problems.
    """
    app = app or _flatpak_app(env)
    seen, out = set(), []
    if not is_flatpak_backend(env):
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


class ProbeUnavailable(RuntimeError):
    """The sandbox could not be asked, so there is no answer either way.

    Raised rather than returned because the empty list means "nothing is
    missing", and a caller that treats a probe which never ran as a probe that
    passed is exactly the failure this exists to prevent.
    """


def missing_capabilities(*, app: str | None = None,
                         env: Env) -> list[tuple[str, str]]:
    """Capabilities the sandbox is missing. Empty on a native install, where
    there is no sandbox for them to describe.

    Raises ProbeUnavailable when the question could not be put to the sandbox.
    """
    if not is_flatpak_backend(env):
        return []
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
    """The text of a check: each requirement check() returned, its state,
    its target, and why it matters when it was denied."""
    lines = []
    for r in reqs:
        state = {True: "ok", False: "DENIED", None: "unknown"}[r.ok]
        lines.append(f"  {state:<8} {r.mode:<6} {r.label}")
        lines.append(f"           {r.target}")
        if r.ok is False:
            lines.append(f"           {r.why}")
    return "\n".join(lines)


class SandboxVerdict(NamedTuple):
    """What the sandbox check found for one configuration.

    reqs is what check() returned ([] when it raised), failed the ones the
    sandbox denied, caps the missing capabilities as (label, fix), and
    notes what could not be asked. The verdict is clean only when failed,
    caps and notes are all empty.
    """
    reqs: list[Requirement]
    failed: list[Requirement]
    caps: list[tuple[str, str]]
    notes: list[str]


def sandbox_verdict(env: Env) -> SandboxVerdict:
    """check() and the capability probe for ENV, the way every caller asks.

    A check that cannot run must never look like a check that passed: an
    error from check() is a note that names it, and the probe is then not
    asked. A capability probe that could not be run, for any reason,
    arrives as ProbeUnavailable and is a note like the others; any other
    exception is a bug and is raised. The requirements the sandbox did not
    answer are the first note.
    """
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
    # The shared environment as it is when main runs: a caller (and the
    # tests) can replace winsteam.env.env before calling it.
    from winsteam.env import env
    if not is_flatpak_backend(env):
        print("Steam is not a Flatpak here; no overrides are needed.")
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
