#!/usr/bin/env python3
"""
winsteam-renderer.py: declare a game's rendering engine and apply whatever the
Steam overlay needs for it.

WHY THIS EXISTS
---------------
The overlay reaches a game through a different door for each engine, and each
door needed a different fix:

  d3d9   32-bit D3D9/D3D9Ex. Never touches DXGI. Always worked; nothing to do.

  d3d8   DXVK's D3D8 frontend feeds its D3D9 backend. Both DLLs are required,
         and the Steam overlay hooks the resulting D3D9 presentation path.

  dxwrapper  DirectDraw and Direct3D 1-7 are converted to D3D9 by dxwrapper,
         then passed to DXVK. The system D3D9 backend gives Steam a normal
         Direct3DCreate9 entry point to hook.

  d7vk   D7VK converts legacy DirectDraw and Direct3D 3-7 to D3D9. Its frontend
         and D3D9 backend must come from the same build so Steam can hook the
         shared Direct3DCreate9 entry point without crossing D7VK ABIs.

  dxvk   D3D10/11 via DXVK.
  vkd3d  D3D12 via vkd3d-proton.
         Both are hooked by GameOverlayRenderer64.dll inline-patching
         IDXGIFactory2::CreateSwapChainForHwnd in dxgi.dll. Valve's hot-patcher
         cannot length-decode DXVK's Clang prologue there, so the hook silently
         failed and nothing rendered. Fixed globally by steam-overlay-hookfix.py
         against the Proton dist, so these two need no per-game setup, only a
         check that it is applied.

  vulkan Native Vulkan. Completely different mechanism: the overlay does not
         hook Vulkan at all, it only *exports* VulkanSteamOverlayPresent() for
         Steam's implicit layer VK_LAYER_VALVE_steam_overlay to call. That layer
         is a Windows PE registered under HKLM\\Software\\Khronos\\Vulkan\\
         ImplicitLayers -- and wine's builtin vulkan-1.dll is a minimal loader
         that never reads that key, so the layer was never loaded.

         winevulkan.dll already exports the full ICD interface
         (vk_icdGetInstanceProcAddr, vk_icdNegotiateLoaderICDInterfaceVersion)
         and ships winevulkan.json, i.e. it is built to sit *under* a real
         loader. Steam ships a genuine 64-bit Khronos loader with CEF. WinSteam
         uses that when possible and downloads a pinned, verified LunarG runtime
         for the 32-bit loader that current Steam builds no longer ship.
         Dropping the matching loader next to the game's executable and setting
         WINEDLLOVERRIDES=vulkan-1=n,b makes wine prefer it. The real loader then
         reads the registry and loads the overlay layer, which is gated behind
         its own enable_environment key.

USAGE
-----
    winsteam-renderer.py detect  <appid>          # print the detected engine
    winsteam-renderer.py bitness <appid>          # print 32, 64, or unknown
    winsteam-renderer.py prepare <appid> [engine] # set it up; print env to export
    winsteam-renderer.py status  <appid> [engine] # human-readable report
    winsteam-renderer.py revert  <appid>          # remove what prepare installed

`prepare` writes `VAR=VALUE` lines to stdout and everything else to stderr, so a
shell can do:  eval "$(winsteam-renderer.py prepare 275850 vulkan)"
"""
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from winsteam_env import env
from winsteam_dxwrapper import (
    DxvkSelection,
    cleanup as cleanup_dxwrapper,
    conflicting_files as dxwrapper_conflicting_files,
    ensure_d3d8_backend,
    prepare as prepare_dxwrapper,
    runtime_ready as dxwrapper_runtime_ready,
)
from winsteam_vulkan_runtime import copy_loader, ensure_loader, loader_path

DIR = env.home
PFX_STEAM = env.steam_dir
HOOKFIX = DIR / "patches" / "data" / "steam-overlay-hookfix.py"
WINELAND = env.tool_dir

LIBRARIES = env.libraries

ENGINES = (
    "d7vk", "dxwrapper", "d3d8", "d3d9", "opengl", "dxvk", "vkd3d",
    "vulkan",
)

# Steam currently ships only the 64-bit CEF loader. Keep the legacy 32-bit path
# as a fast local source for installations that still have it.
STEAM_KHRONOS_LOADER = {
    64: PFX_STEAM / "bin" / "cef" / "cef.win64" / "vulkan-1.dll",
    32: PFX_STEAM / "bin" / "cef" / "cef.win7" / "vulkan-1.dll",
}

# Marker so revert only ever removes a file we put there.
MARKER = ".winsteam-overlay-loader"


def log(*a):
    print(*a, file=sys.stderr)


# ---------------------------------------------------------------------------
# locating the game
# ---------------------------------------------------------------------------
def install_dir(appid):
    for lib in LIBRARIES:
        acf = lib / f"appmanifest_{appid}.acf"
        if not acf.exists():
            continue
        m = re.search(r'"installdir"\s+"(.*)"', acf.read_text(errors="replace"))
        if not m:
            continue
        d = lib / "common" / m.group(1)
        if d.is_dir():
            return d
    return None


def pe_bitness(path):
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


def exe_imports(path, names):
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


def candidate_exes(root):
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
    for p in root.rglob("*.exe"):
        if skip.search(p.name):
            continue
        try:
            sz = p.stat().st_size
        except OSError:
            continue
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


def _cache_file(appid):
    d = Path(os.environ.get("WINSTEAM_CACHE") or
             (Path.home() / ".cache" / "winsteam")) / "renderer"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{appid}.json"


def pcgw_apis(appid, timeout=25):
    """{'d3d': str, 'gl': str, 'vk': str} for an appid, or None.

    Cached on disk: this is stable metadata, and re-querying once per game per
    launch would be rude to a volunteer-run wiki.
    """
    cf = _cache_file(appid)
    try:
        return json.loads(cf.read_text())
    except Exception:
        pass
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
            rows = json.loads(r.read().decode("utf-8", "replace")).get("cargoquery", [])
    except Exception:
        return None
    out = {} if not rows else {
        "page": rows[0]["title"].get("page", ""),
        "d3d": rows[0]["title"].get("d3d") or "",
        "gl": rows[0]["title"].get("gl") or "",
        "vk": rows[0]["title"].get("vk") or "",
    }
    try:
        cf.write_text(json.dumps(out))
    except OSError:
        pass
    return out


def engine_from_apis(apis):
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


def detect(appid):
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
    if not any(root.rglob("*.exe")):
        # No Windows binaries to inspect, but the wiki knows what the Windows
        # build uses -- and that is exactly what the client will download.
        eng = engine_from_apis(pcgw_apis(appid))
        if eng:
            return eng, None
        return NO_WINDOWS_BUILD, root

    # Source 2 picks its backend from separate rendersystem modules, and its
    # game exe is a thin launcher that names no renderer at all. Ship both and
    # Windows takes DX11 unless the game is started with -vulkan (put that in
    # ARGS= and declare RENDERER=vulkan yourself).
    rs = {p.name.lower() for p in root.rglob("rendersystem*.dll")}
    if rs:
        if "rendersystemvulkan.dll" in rs and "rendersystemdx11.dll" not in rs:
            return "vulkan", root
        if "rendersystemdx11.dll" in rs:
            return "dxvk", root

    # Source 1 names its backend the same way Source 2 does, one module per
    # renderer under bin/. The game exe is a thin launcher that imports no
    # graphics library at all, so without this the generic scan below falls
    # through to whatever large DLL happens to mention a GL symbol.
    sh = {q.name.lower() for q in root.rglob("shaderapi*.dll")}
    if sh:
        # Windows Source 1 takes D3D9 unless started with -vulkan, so the
        # presence of shaderapivk.dll does not make Vulkan the default. Put
        # -vulkan in ARGS= and declare RENDERER=vulkan to use it.
        if "shaderapidx10.dll" in sh:
            return "dxvk", root
        if "shaderapidx9.dll" in sh:
            return "d3d9", root
        if "shaderapivk.dll" in sh:
            return "vulkan", root

    # FNA/XNA titles keep the renderer in FNA3D, and their game assembly is
    # managed .NET that imports no graphics library, so the scans below find
    # nothing. FNA3D picks D3D11 on Windows by default. This is local, hard
    # evidence, so it outranks the wiki -- which still lists Terraria as 9.0c
    # from its XNA days.
    if any(root.rglob("FNA3D.dll")) or any(root.rglob("FNA.dll")):
        return "dxvk", root

    names = (
        "vulkan-1.dll", "d3d12.dll", "dxgi.dll", "d3d11.dll", "ddraw.dll",
        "d3d8.dll", "d3d9.dll", "opengl32.dll",
    )
    for exe in candidate_exes(root):
        found = exe_imports(exe, names)
        if not found:
            continue
        # A game exe that references vulkan-1.dll itself is a native Vulkan
        # renderer. DXVK/vkd3d titles never do -- the translation layer links
        # Vulkan, the game does not. NMS also pulls in dxgi for output
        # enumeration, so vulkan-1 has to win over dxgi here.
        if "vulkan-1.dll" in found:
            return "vulkan", exe
        if "d3d12.dll" in found:
            return "vkd3d", exe
        if "dxgi.dll" in found or "d3d11.dll" in found:
            return "dxvk", exe
        if "d3d8.dll" in found:
            return "d3d8", exe
        if "ddraw.dll" in found:
            return "d7vk", exe
        if "d3d9.dll" in found:
            return "d3d9", exe
        # OpenGL last among the exe imports. Source 1 and other titles of that
        # era ship a GL path but default to D3D9 on Windows and import both, so
        # ranking opengl32 above d3d9 would mislabel every one of them. A game
        # that imports opengl32 and no Direct3D really is a GL title.
        if "opengl32.dll" in found:
            return "opengl", exe

    # Some legacy launchers load DirectDraw dynamically and therefore do not
    # name it in the executable. A bundled ddraw.dll beside game files is still
    # direct local evidence of that rendering path.
    local_ddraw = next(root.rglob("ddraw.dll"), None)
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
    # distinction is cosmetic anyway -- dxvk and vkd3d both go through the same
    # dxgi.dll hookfix, so prepare() treats them identically and a mislabel
    # costs nothing. Declare RENDERER= if the label matters to you.
    for dll in _runtime_dlls(root):
        found = exe_imports(dll, names)
        if "dxgi.dll" in found or "d3d11.dll" in found:
            return "dxvk", dll
        if "d3d12.dll" in found:
            return "vkd3d", dll
        if "d3d8.dll" in found:
            return "d3d8", dll
        if "ddraw.dll" in found:
            return "d7vk", dll
        if "d3d9.dll" in found:
            return "d3d9", dll
        if "opengl32.dll" in found:
            return "opengl", dll

    # Nothing conclusive on disk: ask the wiki before giving up.
    eng = engine_from_apis(pcgw_apis(appid))
    if eng:
        return eng, None
    return None, None


def _runtime_dlls(root):
    """Big engine DLLs, biggest first. Skips DXVK/vkd3d themselves, which some
    games ship locally and which would otherwise answer for the game."""
    # Plus DLLs that are large and import a graphics API for their own UI, not
    # for the game. libcef is the worst offender: Chromium imports opengl32 for
    # its compositor, which made Left 4 Dead 2 -- whose game exe imports no
    # graphics library at all -- come back as an OpenGL title.
    skip = re.compile(r"^(dxgi|d3d9|d3d10|d3d11|d3d12|d3d12core|vulkan-1|"
                      r"nvngx|amd_fidelityfx|libcef|cef|chrome_elf|"
                      r"qt[0-9]?|steamwebhelper|openvr_api|libglesv2|"
                      r"libegl|swiftshader)", re.I)
    out = []
    for p in root.rglob("*.dll"):
        if skip.match(p.name):
            continue
        try:
            sz = p.stat().st_size
        except OSError:
            continue
        if sz > 2 << 20:              # engine runtimes are large
            out.append((sz, p))
    out.sort(reverse=True)
    return [p for _, p in out[:6]]


def dynamic_vulkan_exe(root):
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
    for pat in ("rendersystemvulkan.dll", "shaderapivk.dll"):
        for dll in root.rglob(pat):
            for e in candidate_exes(root):
                if e.parent == dll.parent:
                    return e
    return None


def vulkan_exe(appid):
    """The executable next to which the loader must sit."""
    engine, exe = detect(appid)
    # is_file: the Source/Source 2 branches of detect() return the install ROOT
    # as their second value, not an executable. Taking that at face value made
    # prepare_vulkan() write the loader to root.parent -- outside the game.
    if exe is not None and exe.is_file() and engine == "vulkan":
        return exe
    root = install_dir(appid)
    if root is None:
        return None
    for e in candidate_exes(root):
        if exe_imports(e, ("vulkan-1.dll",)):
            return e
    return dynamic_vulkan_exe(root)


# ---------------------------------------------------------------------------
# preparation
# ---------------------------------------------------------------------------
def dxgi_overlay_ready():
    """Is the selected DXVK build's DXGI overlay entry ready to hook?"""
    build = (
        "dxvk-sarek"
        if effective_option_enabled("PROTON_DXVK_SAREK")
        else "dxvk"
    )
    dll = WINELAND / f"files/lib/wine/{build}/x86_64-windows/dxgi.dll"
    if not dll.exists():
        return None
    try:
        result = subprocess.run(
            [sys.executable, str(HOOKFIX), "--check", str(dll)],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.returncode == 0 and "to patch: 0" in result.stdout


def effective_option_enabled(key):
    """Apply global-then-game ordering to one environment switch."""
    value = None
    for variable in ("WINSTEAM_GLOBAL_ENV", "WINSTEAM_GAME_ENV"):
        for assignment in os.environ.get(variable, "").split():
            name, separator, candidate = assignment.partition("=")
            if separator and name == key:
                value = candidate
    return value is not None and value.strip().lower() not in {
        "", "0", "false", "no", "off", "disable", "disabled", "none",
    }


def effective_option_value(key):
    """Return the last global or per-game value for one assignment."""
    value = None
    for variable in ("WINSTEAM_GLOBAL_ENV", "WINSTEAM_GAME_ENV"):
        for assignment in os.environ.get(variable, "").split():
            name, separator, candidate = assignment.partition("=")
            if separator and name == key:
                value = candidate
    return value


def effective_environment_options():
    """Return the final global-then-game environment assignment mapping."""
    values = {}
    for variable in ("WINSTEAM_GLOBAL_ENV", "WINSTEAM_GAME_ENV"):
        for assignment in os.environ.get(variable, "").split():
            name, separator, value = assignment.partition("=")
            if separator:
                values[name] = value
    return values


def merge_list_option(existing, configured):
    """Merge comma-separated renderer flags without changing their order."""
    merged = []
    for value in (existing or "", configured or ""):
        for item in re.split(r"[,;]", value):
            item = item.strip()
            if item and item not in merged:
                merged.append(item)
    return ",".join(merged)


def d7vk_components_present():
    """Check the paired DDraw/D3D9 build and Steam's 32-bit injection DLL."""
    build = (
        "dxvk-sarek"
        if effective_option_enabled("PROTON_DXVK_SAREK")
        else "d7vk"
    )
    ddraw = WINELAND / f"files/lib/wine/{build}/i386-windows/ddraw.dll"
    d3d9 = WINELAND / f"files/lib/wine/{build}/i386-windows/d3d9.dll"
    overlay = PFX_STEAM / "GameOverlayRenderer.dll"
    return ddraw.exists() and d3d9.exists() and overlay.exists()


def detected_game_executable(appid):
    """Return the best detected process image for a game."""
    _engine, detected_path = detect(appid)
    if detected_path is not None and detected_path.suffix.lower() == ".exe":
        return detected_path
    root = install_dir(appid)
    executables = candidate_exes(root) if root is not None else ()
    return executables[0] if executables else None


def legacy_vulkan_exe(appid):
    """Return the process image for a Vulkan-backed legacy renderer."""
    return detected_game_executable(appid)


def _khronos_loader(bits, apply):
    steam_loader = STEAM_KHRONOS_LOADER.get(bits)
    if steam_loader is not None and steam_loader.is_file():
        return steam_loader
    cached_loader = loader_path(bits)
    if cached_loader.is_file() or not apply:
        return cached_loader
    return ensure_loader(bits)


def prepare_vulkan_overlay(exe, apply=True, renderer="vulkan"):
    """Stage a real loader so Steam's implicit Vulkan layer can render."""
    if exe is None:
        log(f"  {renderer}: no game executable found for the Vulkan overlay")
        return {}
    bits = pe_bitness(exe)
    if bits not in (32, 64):
        log(f"  {renderer}: cannot determine the bitness of {exe.name}")
        return {}
    dst = exe.parent / "vulkan-1.dll"
    marker = exe.parent / MARKER
    environment = {
        "WINEDLLOVERRIDES": "vulkan-1=n,b",
        "ENABLE_VK_LAYER_VALVE_steam_overlay_1": "1",
    }
    if dst.is_file():
        try:
            is_wine_builtin = b"Wine builtin DLL" in dst.read_bytes()
        except OSError:
            is_wine_builtin = False
        if is_wine_builtin:
            log(
                f"  {renderer}: the Wine Vulkan loader at {dst} cannot load "
                "Steam's overlay layer"
            )
            return {}
        ownership = "WinSteam" if marker.exists() else "the game"
        log(f"  {renderer}: using {ownership}'s {bits}-bit Vulkan loader at {dst}")
        return environment
    try:
        src = _khronos_loader(bits, apply)
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        log(f"  {renderer}: could not install the {bits}-bit Vulkan loader: {error}")
        return {}
    if not src.is_file():
        log(f"  {renderer}: {bits}-bit Vulkan loader is not installed")
        return {}
    if not apply:
        log(f"  {renderer}: {bits}-bit target {exe.name}")
        log(f"  {renderer}: Khronos loader NOT installed at {dst}")
        return environment
    try:
        copy_loader(src, dst)
        marker.write_text(
            "vulkan-1.dll placed by winsteam-renderer.py so Steam's "
            "Vulkan overlay layer can load.\n"
        )
        log(f"  {renderer}: installed {bits}-bit Khronos loader -> {dst}")
    except OSError as error:
        log(f"  {renderer}: could not install the Vulkan loader: {error}")
        return {}
    return environment


def remove_managed_vulkan_loader(exe, apply=True, renderer="renderer"):
    """Remove only a Vulkan loader previously staged by WinSteam."""
    if exe is None:
        return
    marker = exe.parent / MARKER
    loader = exe.parent / "vulkan-1.dll"
    if not marker.is_file():
        return
    if not apply:
        log(
            f"  {renderer}: WinSteam Vulkan loader would be removed from "
            f"{exe.parent}"
        )
        return
    loader.unlink(missing_ok=True)
    marker.unlink(missing_ok=True)
    log(f"  {renderer}: removed the unneeded WinSteam Vulkan loader")


def prepare_vulkan(appid, apply=True):
    environment = prepare_vulkan_overlay(vulkan_exe(appid), apply)
    if "WINEDLLOVERRIDES" in environment:
        environment["WINEDLLOVERRIDES"] = merge_dlloverrides(
            environment["WINEDLLOVERRIDES"]
        )
    return environment


def merge_dlloverrides(ours):
    """Combine with any WINEDLLOVERRIDES the game's own ENV= already sets.

    Overriding wholesale would drop a game's existing entry (Black Ops III sets
    dsound=n,b). Proton itself merges with ';', so we keep unrelated clauses
    and replace only DLL names managed by the selected renderer.
    """
    existing = effective_option_value("WINEDLLOVERRIDES") or ""
    replacements = [clause.strip() for clause in ours.split(";") if clause.strip()]
    names = {clause.partition("=")[0].strip().lower() for clause in replacements}
    keep = [
        clause for clause in existing.split(";")
        if clause.strip()
        and clause.partition("=")[0].strip().lower() not in names
    ]
    return ";".join(keep + replacements)


def dxwrapper_target(appid):
    root = install_dir(appid)
    if root is None:
        return None
    executables = candidate_exes(root)
    return executables[0].parent if executables else root


def prepare_d7vk(appid, config_environment, apply):
    if not d7vk_components_present():
        log(
            "  WARNING: the paired D7VK DDraw and D3D9 libraries or Steam's "
            "32-bit overlay DLL is missing"
        )
    elif effective_option_enabled("PROTON_DXVK_SAREK"):
        log("  renderer: enabling D7VK through the bundled Sarek build")
    else:
        log("  renderer: enabling the bundled D7VK Direct3D 3-7 path")
    remove_managed_vulkan_loader(
        legacy_vulkan_exe(appid), apply, "d7vk overlay"
    )
    return config_environment | {"PROTON_D7VK_DDRAW": "1"}


def prepare_dxwrapper_renderer(appid, config_environment, apply):
    detected, detected_path = detect(appid)
    target = (
        detected_path.parent
        if detected_path is not None and detected_path.suffix.lower() == ".exe"
        else dxwrapper_target(appid)
    )
    if target is None:
        log("  dxwrapper: no game executable directory found")
        return config_environment
    mode = "d3d8" if detected == "d3d8" else "ddraw"
    stub = "d3d8" if mode == "d3d8" else "ddraw"
    if not apply:
        conflicts = dxwrapper_conflicting_files(target, mode)
        log(f"  dxwrapper: target {target}")
        state = "ready" if dxwrapper_runtime_ready() else "downloads on first use"
        log(f"  dxwrapper: runtime {state}")
        if conflicts:
            log(
                "  WARNING: game-owned files block dxwrapper: "
                + ", ".join(path.name for path in conflicts)
            )
        remove_managed_vulkan_loader(
            legacy_vulkan_exe(appid), False, "dxwrapper overlay"
        )
        return config_environment | {
            "WINEDLLOVERRIDES": f"{stub}=n,b;d3d9=n,b"
        }
    try:
        from winsteam_renderer_config import read_renderer_config

        overrides = prepare_dxwrapper(
            target,
            read_renderer_config(appid, "dxwrapper"),
            DxvkSelection(
                WINELAND,
                sarek=effective_option_enabled("PROTON_DXVK_SAREK"),
                low_latency=effective_option_enabled("PROTON_DXVK_LOWLATENCY"),
            ),
            mode=mode,
        )
    except (OSError, ValueError) as error:
        log(f"  WARNING: dxwrapper could not be prepared: {error}")
        return config_environment
    log(f"  renderer: dxwrapper {mode} conversion with the DXVK D3D9 backend")
    remove_managed_vulkan_loader(
        legacy_vulkan_exe(appid), apply, "dxwrapper overlay"
    )
    return config_environment | {
        "WINEDLLOVERRIDES": merge_dlloverrides(overrides)
    }


def prepare(appid, engine=None, apply=True):
    if not engine or engine == "auto":
        engine, _ = detect(appid)
        log(f"  renderer: detected '{engine or 'unknown'}'")
    else:
        log(f"  renderer: declared '{engine}'")

    config_environment = prepare_renderer_config(appid, engine, apply)
    root = install_dir(appid)

    if apply and engine != "dxwrapper" and root is not None:
        preserved = cleanup_dxwrapper(root)
        if preserved:
            log(
                "  dxwrapper: preserved modified files while leaving the "
                "dxwrapper renderer"
            )

    if engine == "vulkan":
        return config_environment | prepare_vulkan(appid, apply)

    if engine == "d7vk":
        return prepare_d7vk(appid, config_environment, apply)

    if engine == "dxwrapper":
        return prepare_dxwrapper_renderer(appid, config_environment, apply)

    if engine == "d3d8":
        if apply:
            try:
                installed = ensure_d3d8_backend(
                    DxvkSelection(
                        WINELAND,
                        sarek=effective_option_enabled("PROTON_DXVK_SAREK"),
                        low_latency=effective_option_enabled(
                            "PROTON_DXVK_LOWLATENCY"
                        ),
                    ),
                    env.prefix,
                )
                if installed:
                    log("  renderer: restored missing DXVK D3D8 and D3D9 DLLs")
            except OSError as error:
                log(f"  WARNING: the DXVK D3D8 backend is incomplete: {error}")
        log("  renderer: enabling DXVK's D3D8 frontend and D3D9 backend")
        return config_environment | {"PROTON_DXVK_D3D8": "1"}

    if engine in ("dxvk", "vkd3d"):
        st = dxgi_overlay_ready()
        if st is False:
            log("  WARNING: the DXVK dxgi.dll overlay hookfix is NOT applied: the "
                "overlay will not render. Run ./reapply-wineland-patches.sh")
        elif st is None:
            log("  renderer: could not check the DXVK dxgi.dll hookfix")
        else:
            log("  renderer: dxgi.dll overlay hookfix present")
        return config_environment

    if engine == "d3d9":
        log("  renderer: D3D9 needs nothing: the overlay always worked here")
        return config_environment

    if engine == "opengl":
        # Steam's overlay reaches an OpenGL game by hooking wglSwapBuffers from
        # gameoverlayrenderer64.dll, the same injection used for D3D9. It does
        # not go anywhere near DXGI, so the dxgi.dll hookfix is irrelevant here
        # and there is nothing to place next to the executable the way native
        # Vulkan needs its loader. Nothing to set up.
        log("  renderer: OpenGL; the overlay hooks wglSwapBuffers, nothing to set up")
        return config_environment

    log("  renderer: unknown engine, applying nothing")
    return {}


def prepare_renderer_config(appid, engine, apply=True):
    """Activate only the selected renderer's per-game compatibility file."""
    if engine not in set(ENGINES):
        return {}
    try:
        from winsteam_renderer_config import activation_environment

        root = install_dir(appid)
        if not apply:
            # Verification must not write an active file. The saved source
            # file can still be inspected separately by the launcher.
            return {}
        environment = activation_environment(
            appid,
            engine,
            root,
            sarek=effective_option_enabled("PROTON_DXVK_SAREK"),
            selected_environment=effective_environment_options(),
        )
    except (ImportError, OSError, ValueError) as error:
        log(f"  renderer config: could not activate settings: {error}")
        return {}
    if environment:
        for key in ("VKD3D_CONFIG", "WINE_D3D_CONFIG"):
            if key in environment:
                environment[key] = merge_list_option(
                    effective_option_value(key), environment[key]
                )
        log(f"  renderer config: activated {engine} settings")
    return environment


def revert(appid):
    root = install_dir(appid)
    if root is None:
        log("no install dir")
        return 1
    n = 0
    for marker in root.rglob(MARKER):
        dll = marker.parent / "vulkan-1.dll"
        if dll.exists():
            dll.unlink()
            log(f"  removed {dll}")
            n += 1
        marker.unlink()
    preserved = cleanup_dxwrapper(root)
    if preserved:
        log(
            "preserved modified dxwrapper files: "
            + ", ".join(str(path) for path in preserved)
        )
    log(f"reverted {n} file(s)")
    return 0


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    cmd, appid = sys.argv[1], sys.argv[2]
    engine = sys.argv[3] if len(sys.argv) > 3 else None
    if engine and engine not in ENGINES and engine != "auto":
        log(f"unknown engine '{engine}' (want: {', '.join(ENGINES)}, auto)")
        return 2

    if cmd == "detect":
        eng, exe = detect(appid)
        print(eng or "unknown")
        if exe:
            log(f"  from {exe}")
        return 0
    if cmd == "bitness":
        executable = detected_game_executable(appid)
        bits = pe_bitness(executable) if executable is not None else None
        print(bits if bits is not None else "unknown")
        return 0
    if cmd == "prepare":
        for k, v in prepare(appid, engine, apply=True).items():
            print(f"{k}={v}")
        return 0
    if cmd == "status":
        prepare(appid, engine, apply=False)
        return 0
    if cmd == "revert":
        return revert(appid)
    log(f"unknown command '{cmd}'")
    return 2


if __name__ == "__main__":
    sys.exit(main())
