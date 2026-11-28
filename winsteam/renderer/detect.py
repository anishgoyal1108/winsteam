"""Work out what a game renders with and which executable is its process image.

Shared by the winsteam_renderer.py CLI and imported directly by the launcher,
which previously reached this logic through a subprocess.
"""
import json
import re
import urllib.parse
import urllib.request
from collections.abc import Iterable
from pathlib import Path

from winsteam.env import env
from winsteam.steamfiles import read_manifest


# ---------------------------------------------------------------------------
# locating the game
# ---------------------------------------------------------------------------
def install_dir(appid: str) -> Path | None:
    for lib in env.libraries:
        fields = read_manifest(lib / f"appmanifest_{appid}.acf")
        if not fields or not fields["installdir"]:
            continue
        d = lib / "common" / fields["installdir"]
        if d.is_dir():
            return d
    return None


def pe_bitness(path: str | Path) -> int | None:
    """32 or 64 from the COFF machine field, or None if not a PE."""
    try:
        with open(path, "rb") as f:
            if f.read(2) != b"MZ":
                return None
            f.seek(0x3C)
            off = int.from_bytes(f.read(4), "little")
            f.seek(off)
            if f.read(4) != b"PE\0\0":
                return None
            machine = int.from_bytes(f.read(2), "little")
        return {0x8664: 64, 0x14C: 32}.get(machine)
    except OSError:
        return None


def exe_imports(path: str | Path, names: Iterable[str]) -> set[str]:
    """Cheap check: is any of `names` present as a literal in the file?

    Full import-table parsing would be tidier, but games load these by name
    through LoadLibrary as often as they link them, and the literal is present
    either way.
    """
    try:
        with open(path, "rb") as file:
            blob = file.read()
    except OSError:
        return set()
    low = blob.lower()
    # The needle is lowered too. Only the haystack was, so a caller passing
    # "Vulkan-1.dll" got a silent no rather than the match it asked for.
    return {n for n in names if n.lower().encode() in low}


def candidate_exes(root: Path) -> list[Path]:
    """The game's own executables, most likely first.

    Size alone is not enough: Deadlock ships Valve's vconsole2.exe, which
    references vulkan-1.dll and outweighs the launcher, so a purely
    biggest-first order classified the whole game as native Vulkan. Rank by
    name-similarity to the install directory first, then size, and drop the
    engine tools outright.
    """
    skip = re.compile(r"(crashhandler|crashpad|unitycrash|redist|vcredist|dxsetup|"
                      r"uninstall|unins\d*|launcher_|eac|battleye|touchup|dotnet|"
                      # Source/Source2 SDK tools that ship inside the game
                      r"vconsole|hammer|resourcecompiler|vpk|glview|shadercompile|"
                      r"steamerrorreporter|installscript|setup)", re.I)
    key = re.sub(r"[^a-z0-9]", "", root.name.lower())
    out = []
    # Not rglob("*.exe"): DOS-era installs ship THIEF.EXE and friends in
    # uppercase, and a case-sensitive glob returns nothing for the whole
    # game -- which silently disabled the Vulkan overlay staging.
    for p in root.rglob("*"):
        if p.suffix.lower() != ".exe":
            continue
        if skip.search(p.name):
            continue
        try:
            sz = p.stat().st_size
        except OSError:
            continue  # a file we cannot stat is one we cannot rank
        stem = re.sub(r"[^a-z0-9]", "", p.stem.lower())
        # 0 = name matches the install dir, 1 = otherwise; then bigger first
        rank = 0 if stem and (stem in key or key in stem) else 1
        out.append((rank, -sz, p))
    out.sort()
    return [p for _, _, p in out[:12]]



# ---------------------------------------------------------------------------
# online fallback: PCGamingWiki
# ---------------------------------------------------------------------------
# Local detection needs Windows binaries on disk. That fails for two whole
# classes of game: anything installed as a native Linux build (no PE files at
# all) and launcher-stub executables that load their renderer dynamically
# (Brawlhalla imports only kernel32/shell32/user32).
#
# ProtonDB cannot answer this -- its API returns tier/confidence/score from
# user reports and carries no rendering information. Steam's own appdetails
# gives free-text system requirements that frequently omit the API entirely.
# PCGamingWiki maintains an explicit API table (Direct3D / OpenGL / Vulkan
# versions per title) and exposes it through a cargo query keyed by Steam
# AppID, which is what this uses.
PCGW_API = "https://www.pcgamingwiki.com/w/api.php"
# The wiki's answer for one appid is a few hundred bytes. A longer body is
# not one, and is read no further.
PCGW_MAX_BYTES = 1 << 20


def _cache_file(appid: str) -> Path:
    return env.cache / "renderer" / f"{appid}.json"


def pcgw_apis(appid: str, timeout: int = 25) -> dict[str, str] | None:
    """What the wiki lists for an appid: {page, d3d, gl, vk} for a wiki
    entry, {} when the wiki has no entry, and None when it could not be
    asked or gave no answer of that shape.

    Cached on disk: this is stable metadata, and re-querying once per game per
    launch would be rude to a volunteer-run wiki.
    """
    cf = _cache_file(appid)
    try:
        cached = json.loads(cf.read_text())
        # Anything but a table is not an answer this wrote: asked again,
        # and the answer replaces it.
        if isinstance(cached, dict):
            return cached
    except (OSError, ValueError):
        pass  # no usable cache; fall through and query the wiki
    params = {
        "action": "cargoquery", "format": "json",
        "tables": "Infobox_game,API",
        "join_on": "Infobox_game._pageID=API._pageID",
        "fields": ("Infobox_game._pageName=page,API.Direct3D_versions=d3d,"
                   "API.OpenGL_versions=gl,API.Vulkan_versions=vk"),
        "where": f"Infobox_game.Steam_AppID HOLDS '{appid}'",
    }
    url = PCGW_API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "winsteam-detect/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(PCGW_MAX_BYTES + 1)
        if len(body) > PCGW_MAX_BYTES:
            return None
        rows = json.loads(body.decode("utf-8", "replace")).get("cargoquery", [])
        # The wiki's answer, in the shape it has had: anything else is no
        # answer, and is not cached.
        out = {} if not rows else {
            "page": rows[0]["title"].get("page", ""),
            "d3d": rows[0]["title"].get("d3d") or "",
            "gl": rows[0]["title"].get("gl") or "",
            "vk": rows[0]["title"].get("vk") or "",
        }
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return None
    try:
        cf.parent.mkdir(parents=True, exist_ok=True)
        cf.write_text(json.dumps(out))
    except OSError:
        pass  # an uncacheable answer is still a usable one
    return out


def engine_from_apis(apis: dict[str, str] | None) -> str | None:
    """Map the wiki's API versions onto an engine.

    Direct3D wins whenever it is listed, because that is what a Windows build
    runs by default -- several titles here (Team Fortress 2, Left 4 Dead 2)
    list Vulkan and OpenGL as well, but only reach them with an explicit
    switch. The highest Direct3D version present decides which of our three
    D3D paths applies.
    """
    if not apis:
        return None
    d3d, gl, vk = apis.get("d3d", ""), apis.get("gl", ""), apis.get("vk", "")
    if d3d:
        vers = [float(m) for m in re.findall(r"(\d+(?:\.\d+)?)", d3d)]
        top = max(vers) if vers else 0
        if top >= 12:
            return "vkd3d"
        if top >= 10:
            return "dxvk"
        if top >= 9:
            return "d3d9"
        if top >= 8:
            return "d3d8"
        if vers:
            # Everything below Direct3D 8, DirectDraw included. These are the
            # titles that need d7vk or dxwrapper; falling through to OpenGL
            # here picked the one renderer that cannot run them.
            return "d7vk"
    if gl:
        return "opengl"
    if vk:
        return "vulkan"
    return None


# ---------------------------------------------------------------------------
# detection
# ---------------------------------------------------------------------------
NO_WINDOWS_BUILD = "no-windows-build"


def _classify_backend(
    found: "set[str]", *, trust_vulkan: bool, dxvk_before_vkd3d: bool
) -> str | None:
    """Map the DLL names a binary imports to a renderer, most specific first.

    The two call sites share this ladder and differ only in two documented
    ways. An engine runtime lists every backend it can compile against, so its
    mention of Vulkan proves nothing (trust_vulkan=False) and D3D11 is the
    default that Unity/UE runtime builds actually use (dxvk_before_vkd3d=True);
    a game executable naming vulkan-1.dll is strong evidence and vkd3d wins
    there. The distinction is cosmetic anyway: dxvk and vkd3d are both hooked
    through dxgi.dll and need no setup, so prepare() treats them identically.
    """
    if trust_vulkan and "vulkan-1.dll" in found:
        return "vulkan"
    dxvk = "dxgi.dll" in found or "d3d11.dll" in found
    vkd3d = "d3d12.dll" in found
    for engine, present in (
        ("dxvk", dxvk) if dxvk_before_vkd3d else ("vkd3d", vkd3d),
        ("vkd3d", vkd3d) if dxvk_before_vkd3d else ("dxvk", dxvk),
    ):
        if present:
            return engine
    if "d3d8.dll" in found:
        return "d3d8"
    if "ddraw.dll" in found:
        return "d7vk"
    if "d3d9.dll" in found:
        return "d3d9"
    # OpenGL last: Source 1 and its contemporaries ship a GL path but default
    # to D3D9 on Windows and import both, so a game reaches this only when it
    # imports opengl32 and no Direct3D at all.
    if "opengl32.dll" in found:
        return "opengl"
    return None


def detect(appid: str) -> tuple[str | None, Path | None]:
    """The engine a game renders with, and the file that showed it.

    The first element is an engine, NO_WINDOWS_BUILD, or None when nothing
    decided it. The second is the PE file the engine was read from (the game
    executable, a bundled ddraw.dll or an engine runtime DLL), or None when
    the answer came from which modules are present, from the wiki, or from
    there being no Windows build.
    """
    root = install_dir(appid)
    if root is None:
        # Not installed, so there is nothing local to inspect -- but the engine
        # is a property of the game, not of whether it happens to be on this
        # disk. The wiki can answer it either way.
        eng = engine_from_apis(pcgw_apis(appid))
        return (eng, None) if eng else (None, None)

    # A game installed as a native Linux build has no Windows binaries to
    # inspect. That is not an inconclusive detection, it is a different
    # situation entirely: the Windows client cannot run these files at all and
    # has to fetch the Windows depot first. Saying "unknown" would suggest the
    # detector failed, when there is simply nothing of ours on disk yet.
    if not any(p.suffix.lower() == ".exe" for p in root.rglob("*")):
        # No Windows binaries to inspect, but the wiki knows what the Windows
        # build uses -- and that is exactly what the client will download.
        eng = engine_from_apis(pcgw_apis(appid))
        if eng:
            return eng, None
        return NO_WINDOWS_BUILD, None

    # Source 2 picks its backend from separate rendersystem modules, and its
    # game exe is a thin launcher that names no renderer at all. Ship both and
    # Windows takes DX11 unless the game is started with -vulkan (put that in
    # ARGS= and declare RENDERER=vulkan yourself).
    dlls = _dlls(root)
    rs = {name for name in (p.name.lower() for p in dlls)
          if name.startswith("rendersystem")}
    if rs:
        if "rendersystemvulkan.dll" in rs and "rendersystemdx11.dll" not in rs:
            return "vulkan", None
        if "rendersystemdx11.dll" in rs:
            return "dxvk", None

    # Source 1 names its backend the same way Source 2 does, one module per
    # renderer under bin/. The game exe is a thin launcher that imports no
    # graphics library at all, so without this the generic scan below falls
    # through to whatever large DLL happens to mention a GL symbol.
    sh = {name for name in (q.name.lower() for q in dlls)
          if name.startswith("shaderapi")}
    if sh:
        # Windows Source 1 takes D3D9 unless started with -vulkan, so the
        # presence of shaderapivk.dll does not make Vulkan the default. Put
        # -vulkan in ARGS= and declare RENDERER=vulkan to use it.
        if "shaderapidx10.dll" in sh:
            return "dxvk", None
        if "shaderapidx9.dll" in sh:
            return "d3d9", None
        if "shaderapivk.dll" in sh:
            return "vulkan", None

    # FNA/XNA titles keep the renderer in FNA3D, and their game assembly is
    # managed .NET that imports no graphics library, so the scans below find
    # nothing. FNA3D picks D3D11 on Windows by default. This is local, hard
    # evidence, so it outranks the wiki -- which still lists Terraria as 9.0c
    # from its XNA days.
    if any(p.name.lower() in ("fna3d.dll", "fna.dll") for p in dlls):
        return "dxvk", None

    # A real XNA title ships no renderer at all: its assembly references
    # Microsoft.Xna.Framework and expects the system to have it. Under Proton
    # that reference is satisfied by wine-mono's own FNA, and wine-mono's
    # FNA3D presents through Vulkan, using Wine's builtin vulkan-1.dll --
    # which never loads Steam's overlay layer. Measured on Terraria with
    # wineland-11.0-20261124 (wine-mono 11.3.0): the process maps FNA3D.dll,
    # SDL3.dll and vulkan-1.dll and no d3d11.dll, the overlay hooks DXGI
    # factory creation and never sees a swap chain, and nothing draws. The
    # wiki's "Direct3D 9" for these games describes Windows, not this.
    # So it is a Vulkan title here, and the executable is where the staged
    # loader has to go.
    for exe in candidate_exes(root):
        if exe_imports(exe, ("Microsoft.Xna.Framework",)):
            return "vulkan", exe

    names = (
        "vulkan-1.dll", "d3d12.dll", "dxgi.dll", "d3d11.dll", "ddraw.dll",
        "d3d8.dll", "d3d9.dll", "opengl32.dll",
    )
    for exe in candidate_exes(root):
        found = exe_imports(exe, names)
        if not found:
            continue
        # A game exe that references vulkan-1.dll itself is a native Vulkan
        # renderer, and vkd3d(d3d12) is trusted over dxvk(dxgi) here: DXVK/vkd3d
        # titles never link Vulkan themselves, and NMS pulls in dxgi for output
        # enumeration, so vulkan-1 must win over dxgi.
        engine = _classify_backend(found, trust_vulkan=True, dxvk_before_vkd3d=False)
        if engine is not None:
            return engine, exe

    # Some legacy launchers load DirectDraw dynamically and therefore do not
    # name it in the executable. A bundled ddraw.dll beside game files is still
    # direct local evidence of that rendering path.
    local_ddraw = next((p for p in dlls if p.name.lower() == "ddraw.dll"), None)
    if local_ddraw is not None:
        return "d7vk", local_ddraw

    # Fallback: engines like Unity keep the renderer in a runtime DLL
    # (UnityPlayer.dll), not in the .exe. Priority is inverted here on purpose:
    # such a DLL lists *every* backend it can compile against, including
    # vulkan-1.dll, so its mention of Vulkan proves nothing about what the game
    # actually runs. Only a game *executable* naming vulkan-1.dll is strong
    # evidence. Declare RENDERER= explicitly to override.
    # D3D11 before D3D12 here: an engine runtime mentions both, and D3D11 is the
    # default backend for the Unity/UE builds that land in this branch. The
    # distinction is cosmetic anyway -- dxvk and vkd3d are both hooked through
    # dxgi.dll and need no setup, so prepare() treats them identically and a mislabel
    # costs nothing. Declare RENDERER= if the label matters to you.
    for dll in _runtime_dlls(dlls):
        found = exe_imports(dll, names)
        engine = _classify_backend(found, trust_vulkan=False, dxvk_before_vkd3d=True)
        if engine is not None:
            return engine, dll

    # Nothing conclusive on disk: ask the wiki before giving up.
    eng = engine_from_apis(pcgw_apis(appid))
    if eng:
        return eng, None
    return None, None


def _dlls(root: Path) -> list[Path]:
    """Every DLL under root, whatever the case of its name (GAME.EXE and
    DDRAW.DLL are as common as their lower-case spellings)."""
    return [p for p in root.rglob("*") if p.suffix.lower() == ".dll"]


def _runtime_dlls(dlls: list[Path]) -> list[Path]:
    """Big engine DLLs among dlls, biggest first. Skips DXVK/vkd3d
    themselves, which some games ship locally and which would otherwise
    answer for the game."""
    # Plus DLLs that are large and import a graphics API for their own UI, not
    # for the game. libcef is the worst offender: Chromium imports opengl32 for
    # its compositor, which made Left 4 Dead 2 -- whose game exe imports no
    # graphics library at all -- come back as an OpenGL title.
    skip = re.compile(r"^(dxgi|d3d9|d3d10|d3d11|d3d12|d3d12core|vulkan-1|"
                      r"nvngx|amd_fidelityfx|libcef|cef|chrome_elf|"
                      r"qt[0-9]?|steamwebhelper|openvr_api|libglesv2|"
                      r"libegl|swiftshader)", re.I)
    out = []
    for p in dlls:
        if skip.match(p.name):
            continue
        try:
            sz = p.stat().st_size
        except OSError:
            continue  # a file we cannot stat is one we cannot weigh
        if sz > 2 << 20:              # engine runtimes are large
            out.append((sz, p))
    out.sort(reverse=True)
    return [p for _, p in out[:6]]


def dynamic_vulkan_exe(root: Path) -> Path | None:
    """The process image for a game whose renderer MODULE loads vulkan-1.dll.

    Source 2 and Source 1 keep the Vulkan backend in a separate module --
    rendersystemvulkan.dll, shaderapivk.dll -- which calls
    LoadLibrary("vulkan-1.dll") at runtime. The name is a plain string in that
    DLL, not an import-table entry, so exe_imports() cannot see it, and the game
    executable itself references nothing at all. Deadlock is the case in point:
    deadlock.exe names no graphics library, and the only binary in the tree that
    *does* import vulkan-1.dll is vconsole2.exe, which candidate_exes()
    deliberately skips as an SDK tool.

    Without this, vulkan_exe() returned None for every Source game, prepare_vulkan()
    gave up before placing the loader, and -- because it returns {} on that path --
    it also never exported ENABLE_VK_LAYER_VALVE_steam_overlay_1. So the overlay
    was missing under Vulkan with nothing to show for it but one log line.

    A bare LoadLibrary resolves from the directory of the EXECUTABLE image first,
    not the directory of the DLL that calls it -- and for these engines they are
    the same directory anyway -- so the loader belongs beside the game exe that
    sits next to the renderer module. candidate_exes() is reused for the choice
    so the SDK tools stay excluded and the name-matching rank still applies.
    """
    dlls = _dlls(root)
    for name in ("rendersystemvulkan.dll", "shaderapivk.dll"):
        for dll in (p for p in dlls if p.name.lower() == name):
            for e in candidate_exes(root):
                if e.parent == dll.parent:
                    return e
    return None


def vulkan_exe(appid: str) -> Path | None:
    """The executable next to which the loader must sit."""
    engine, exe = detect(appid)
    if exe is not None and engine == "vulkan":
        return exe
    root = install_dir(appid)
    if root is None:
        return None
    for e in candidate_exes(root):
        if exe_imports(e, ("vulkan-1.dll",)):
            return e
    return dynamic_vulkan_exe(root)


def detected_game_executable(appid: str) -> Path | None:
    """Return the best detected process image for a game."""
    _engine, detected_path = detect(appid)
    if detected_path is not None and detected_path.suffix.lower() == ".exe":
        return detected_path
    root = install_dir(appid)
    executables = candidate_exes(root) if root is not None else ()
    return executables[0] if executables else None
