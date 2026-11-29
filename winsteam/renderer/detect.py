"""Work out what a game renders with and which executable is its process image."""
import json
import re
import urllib.parse
import urllib.request
from collections.abc import Iterable
from pathlib import Path

from winsteam.env import env
from winsteam.steamfiles import read_manifest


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
    """Which of `names` appear as a literal in the file, linked or loaded by name."""
    try:
        with open(path, "rb") as file:
            blob = file.read()
    except OSError:
        return set()
    low = blob.lower()
    # The needle is lowered too, so a mixed-case name still matches.
    return {n for n in names if n.lower().encode() in low}


def candidate_exes(root: Path) -> list[Path]:
    """The game's own executables, ranked by name similarity to the install dir, then size."""
    skip = re.compile(r"(crashhandler|crashpad|unitycrash|redist|vcredist|dxsetup|"
                      r"uninstall|unins\d*|launcher_|eac|battleye|touchup|dotnet|"
                      # Source/Source2 SDK tools that ship inside the game
                      r"vconsole|hammer|resourcecompiler|vpk|glview|shadercompile|"
                      r"steamerrorreporter|installscript|setup)", re.I)
    key = re.sub(r"[^a-z0-9]", "", root.name.lower())
    out = []
    # Not rglob("*.exe"): a case-sensitive glob misses uppercase names.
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



# PCGamingWiki lists the graphics APIs per Steam AppID, for games with no Windows binary here.
PCGW_API = "https://www.pcgamingwiki.com/w/api.php"
# The wiki's answer for one appid is a few hundred bytes; a longer body is not read.
PCGW_MAX_BYTES = 1 << 20


def _cache_file(appid: str) -> Path:
    return env.cache / "renderer" / f"{appid}.json"


def pcgw_apis(appid: str, timeout: int = 25) -> dict[str, str] | None:
    """The wiki's {page, d3d, gl, vk} for an appid, {} for no entry, None for no answer; cached."""
    cf = _cache_file(appid)
    try:
        cached = json.loads(cf.read_text())
        # Anything but a table is not a cached answer, so the wiki is asked again.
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
        # Anything not in the expected shape is no answer and is not cached.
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
    """Map the wiki's API versions onto an engine; Direct3D wins whenever it is listed."""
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
            # Everything below Direct3D 8, DirectDraw included, needs d7vk or dxwrapper.
            return "d7vk"
    if gl:
        return "opengl"
    if vk:
        return "vulkan"
    return None


NO_WINDOWS_BUILD = "no-windows-build"


def _classify_backend(
    found: "set[str]", *, trust_vulkan: bool, dxvk_before_vkd3d: bool
) -> str | None:
    """Map imported DLL names to a renderer; the flags tell a game exe from an engine DLL."""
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
    # OpenGL last: many Direct3D games import opengl32 as well.
    if "opengl32.dll" in found:
        return "opengl"
    return None


def detect(appid: str) -> tuple[str | None, Path | None]:
    """The engine a game renders with (or NO_WINDOWS_BUILD, or None) and the PE file showing it."""
    root = install_dir(appid)
    if root is None:
        # Not installed: the engine is a property of the game, so the wiki can still answer.
        eng = engine_from_apis(pcgw_apis(appid))
        return (eng, None) if eng else (None, None)

    # A native Linux install has no Windows binaries, so the wiki is asked about the Windows build.
    if not any(p.suffix.lower() == ".exe" for p in root.rglob("*")):
        eng = engine_from_apis(pcgw_apis(appid))
        if eng:
            return eng, None
        return NO_WINDOWS_BUILD, None

    # Source 2 names its backend in rendersystem modules; Windows takes DX11 when both ship.
    dlls = _dlls(root)
    rs = {name for name in (p.name.lower() for p in dlls)
          if name.startswith("rendersystem")}
    if rs:
        if "rendersystemvulkan.dll" in rs and "rendersystemdx11.dll" not in rs:
            return "vulkan", None
        if "rendersystemdx11.dll" in rs:
            return "dxvk", None

    # Source 1 names its backend in shaderapi modules; its exe imports no graphics library.
    sh = {name for name in (q.name.lower() for q in dlls)
          if name.startswith("shaderapi")}
    if sh:
        # Windows Source 1 defaults to D3D9, so shaderapivk.dll counts only with no D3D module.
        if "shaderapidx10.dll" in sh:
            return "dxvk", None
        if "shaderapidx9.dll" in sh:
            return "d3d9", None
        if "shaderapivk.dll" in sh:
            return "vulkan", None

    # FNA titles keep the renderer in FNA3D, which picks D3D11 on Windows; this outranks the wiki.
    if any(p.name.lower() in ("fna3d.dll", "fna.dll") for p in dlls):
        return "dxvk", None

    # An XNA title runs on wine-mono's FNA, which presents through Vulkan, so it is Vulkan here.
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
        # A game exe that references vulkan-1.dll renders in Vulkan itself, so it wins over dxgi.
        engine = _classify_backend(found, trust_vulkan=True, dxvk_before_vkd3d=False)
        if engine is not None:
            return engine, exe

    # A bundled ddraw.dll is evidence of DirectDraw even when the exe loads it dynamically.
    local_ddraw = next((p for p in dlls if p.name.lower() == "ddraw.dll"), None)
    if local_ddraw is not None:
        return "d7vk", local_ddraw

    # An engine runtime DLL names every backend it supports, so Vulkan is ignored and D3D11 leads.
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
    """Every DLL under root, whatever the case of its name."""
    return [p for p in root.rglob("*") if p.suffix.lower() == ".dll"]


def _runtime_dlls(dlls: list[Path]) -> list[Path]:
    """Big engine DLLs among dlls, biggest first, without DXVK or vkd3d copies a game ships."""
    # Also skips large DLLs that import a graphics API for their own UI, such as libcef.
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
    """The game exe beside a renderer module that loads vulkan-1.dll at runtime, or None."""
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
