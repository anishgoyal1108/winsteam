#!/usr/bin/env python3
"""
winsteam_renderer.py: declare a game's rendering engine and apply whatever the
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

  d7vk   D7VK converts legacy DirectDraw and Direct3D 3-7 to D3D9 internally
         and presents through Vulkan, so the overlay composites in that Vulkan
         present path exactly as it does for a native-Vulkan title: the real
         Khronos loader staged as vulkan-1.dll next to the executable inserts
         Steam's implicit layer. Stock D7VK would load winevulkan.dll before
         vulkan-1.dll, so patch 40 installs a ddraw.dll built with that order
         swapped. The loader must never be staged as winevulkan.dll instead:
         wined3d loads winevulkan.dll by name in the same process (adapter_vk.c)
         and deadlocks inside DirectDrawCreate when it gets a foreign loader.
         The prefix's d3d9.dll is never replaced; it stays DXVK's on every
         launch, so no D7VK ABI ever crosses into another title.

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
    winsteam_renderer.py detect  <appid>          # print the detected engine
    winsteam_renderer.py bitness <appid>          # print 32, 64, or unknown
    winsteam_renderer.py prepare <appid> [engine] # set it up; print env to export
    winsteam_renderer.py status  <appid> [engine] # human-readable report
    winsteam_renderer.py revert  <appid>          # remove what prepare installed

`prepare` writes `VAR=VALUE` lines to stdout and everything else to stderr, so a
shell can do:  eval "$(winsteam_renderer.py prepare 275850 vulkan)"
"""
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

from winsteam.env import env
from winsteam.renderer.dxwrapper import (
    DxvkSelection,
    cleanup as cleanup_dxwrapper,
    conflicting_files as dxwrapper_conflicting_files,
    ensure_d3d8_backend,
    prepare as prepare_dxwrapper,
    runtime_ready as dxwrapper_runtime_ready,
)
from typing import get_args

from winsteam.renderer.options import Renderer
from winsteam.renderer.detect import (
    NO_WINDOWS_BUILD,
    candidate_exes,
    detect,
    detected_game_executable,
    dynamic_vulkan_exe,
    engine_from_apis,
    exe_imports,
    install_dir,
    pcgw_apis,
    pe_bitness,
    vulkan_exe,
)
from winsteam.vulkan_runtime import copy_loader, ensure_loader, loader_path

def _pfx_steam() -> Path:
    """The Windows Steam directory, read live rather than snapshotted at
    import."""
    return env.steam_dir


def _wineland() -> Path:
    """The compat tool directory, read live rather than snapshotted at
    import."""
    return env.tool_dir


def _hookfix() -> Path:
    return env.home / "patches" / "data" / "steam-overlay-hookfix.py"


def _steam_khronos_loader() -> dict[int, Path]:
    """CEF Vulkan loaders shipped with Steam, keyed by bitness.

    Steam currently ships only the 64-bit CEF loader. The legacy 32-bit path
    is kept as a fast local source for installations that still have it.
    """
    steam = _pfx_steam()
    return {
        64: steam / "bin" / "cef" / "cef.win64" / "vulkan-1.dll",
        32: steam / "bin" / "cef" / "cef.win7" / "vulkan-1.dll",
    }


ENGINES = get_args(Renderer)

# Marker so revert only ever removes a file we put there.
MARKER = ".winsteam-overlay-loader"

# Filenames revert must clean up next to a marker. Only vulkan-1.dll is staged
# today; winevulkan.dll is listed because an earlier revision of the D7VK seam
# staged the loader under that name, which deadlocked wined3d (it loads
# winevulkan.dll by name in-process) and was withdrawn.
LOADER_NAMES = ("vulkan-1.dll", "winevulkan.dll")


def log(*a):
    print(*a, file=sys.stderr)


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
    dll = _wineland() / f"files/lib/wine/{build}/x86_64-windows/dxgi.dll"
    if not dll.exists():
        return None
    try:
        result = subprocess.run(
            [sys.executable, str(_hookfix()), "--check", str(dll)],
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
    """Check D7VK's DirectDraw DLL and Steam's 32-bit Vulkan overlay layer."""
    build = (
        "dxvk-sarek"
        if effective_option_enabled("PROTON_DXVK_SAREK")
        else "d7vk"
    )
    ddraw = _wineland() / f"files/lib/wine/{build}/i386-windows/ddraw.dll"
    layer = _pfx_steam() / "SteamOverlayVulkanLayer.dll"
    overlay = _pfx_steam() / "GameOverlayRenderer.dll"
    return ddraw.exists() and layer.exists() and overlay.exists()


def _khronos_loader(bits, apply):
    steam_loader = _steam_khronos_loader().get(bits)
    if steam_loader is not None and steam_loader.is_file():
        return steam_loader
    cached_loader = loader_path(bits)
    if cached_loader.is_file() or not apply:
        return cached_loader
    return ensure_loader(bits)


def prepare_vulkan_overlay(exe, apply=True, renderer="vulkan"):
    """Stage a real loader so Steam's implicit Vulkan layer can render.

    The loader is always staged as vulkan-1.dll. Never stage it under
    winevulkan.dll to catch a renderer that asks for that name first:
    wined3d also loads winevulkan.dll by name in the same process and
    deadlocks on a foreign loader. Patch the renderer's load order instead,
    as patch 40 does for D7VK.
    """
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
            "vulkan-1.dll placed by winsteam_renderer.py so Steam's "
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
    if not marker.is_file():
        return
    if not apply:
        log(
            f"  {renderer}: WinSteam Vulkan loader would be removed from "
            f"{exe.parent}"
        )
        return
    for name in LOADER_NAMES:
        (exe.parent / name).unlink(missing_ok=True)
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


def prepare_d7vk(appid, config_environment, apply=True):
    if not d7vk_components_present():
        log(
            "  WARNING: D7VK's DirectDraw DLL or Steam's Vulkan overlay "
            "layer is missing"
        )
    elif effective_option_enabled("PROTON_DXVK_SAREK"):
        log("  renderer: enabling D7VK through the bundled Sarek build")
    else:
        log("  renderer: enabling the bundled D7VK Direct3D 3-7 path")
    # The patch-40 D7VK build tries vulkan-1.dll before winevulkan.dll, so the
    # real Khronos loader staged under that name inserts Steam's overlay layer
    # and D7VK's frames composite exactly like a native-Vulkan title's.
    environment = prepare_vulkan_overlay(
        detected_game_executable(appid), apply, "d7vk overlay"
    )
    if "WINEDLLOVERRIDES" in environment:
        environment["WINEDLLOVERRIDES"] = merge_dlloverrides(
            environment["WINEDLLOVERRIDES"]
        )
    return config_environment | environment | {"PROTON_D7VK_DDRAW": "1"}


def prepare_dxwrapper_renderer(appid, config_environment, apply=True):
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
            detected_game_executable(appid), False, "dxwrapper overlay"
        )
        return config_environment | {
            "WINEDLLOVERRIDES": f"{stub}=n,b;d3d9=n,b"
        }
    try:
        from winsteam.renderer.config import read_renderer_config

        overrides = prepare_dxwrapper(
            target,
            read_renderer_config(appid, "dxwrapper"),
            DxvkSelection(
                _wineland(),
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
        detected_game_executable(appid), apply, "dxwrapper overlay"
    )
    return config_environment | {
        "WINEDLLOVERRIDES": merge_dlloverrides(overrides)
    }


def _prepare_d3d8(apply):
    """Restore the DXVK D3D8 frontend and D3D9 backend, and switch it on."""
    if apply:
        try:
            installed = ensure_d3d8_backend(
                DxvkSelection(
                    _wineland(),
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
    return {"PROTON_DXVK_D3D8": "1"}


def _log_dxgi_overlay_state():
    st = dxgi_overlay_ready()
    if st is False:
        log("  WARNING: the DXVK dxgi.dll overlay hookfix is NOT applied: the "
            "overlay will not render. Run ./reapply-wineland-patches.sh")
    elif st is None:
        log("  renderer: could not check the DXVK dxgi.dll hookfix")
    else:
        log("  renderer: dxgi.dll overlay hookfix present")


def prepare(appid, engine=None, apply=True):
    """Set an engine up and return the environment to export.

    apply=False reports without writing, so the result omits the
    renderer-config values that only exist once the active file is written.
    """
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
        return config_environment | _prepare_d3d8(apply)

    if engine in ("dxvk", "vkd3d"):
        _log_dxgi_overlay_state()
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
    """Activate only the selected renderer's per-game compatibility file.

    apply=False returns {} rather than the environment it would set, because
    computing it is inseparable from writing the active file.
    """
    if engine not in set(ENGINES):
        return {}
    try:
        from winsteam.renderer.config import ConfigRoots, activation_environment

        root = install_dir(appid)
        if not apply:
            # Verification must not write an active file. The saved source
            # file can still be inspected separately by the launcher.
            return {}
        environment = activation_environment(
            appid,
            engine,
            ConfigRoots(game=root),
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
    """Remove what prepare installed. None when the game is not on disk."""
    root = install_dir(appid)
    if root is None:
        log("no install dir")
        return None
    n = 0
    for marker in root.rglob(MARKER):
        for name in LOADER_NAMES:
            dll = marker.parent / name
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
    return n


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    cmd, appid = argv[1], argv[2]
    engine = argv[3] if len(argv) > 3 else None
    if engine and engine not in ENGINES and engine != "auto":
        log(f"unknown engine '{engine}' (want: {', '.join(ENGINES)}, auto)")
        return 2

    handler = {
        "detect": _cmd_detect,
        "bitness": _cmd_bitness,
        "prepare": _cmd_prepare,
        "status": _cmd_status,
        "revert": _cmd_revert,
    }.get(cmd)
    if handler is None:
        log(f"unknown command '{cmd}'")
        return 2
    return handler(appid, engine)


def _cmd_detect(appid, engine):
    eng, exe = detect(appid)
    print(eng or "unknown")
    if exe:
        log(f"  from {exe}")
    return 0


def _cmd_bitness(appid, engine):
    executable = detected_game_executable(appid)
    bits = pe_bitness(executable) if executable is not None else None
    print(bits if bits is not None else "unknown")
    return 0


def _cmd_prepare(appid, engine):
    for k, v in prepare(appid, engine, apply=True).items():
        print(f"{k}={v}")
    return 0


def _cmd_status(appid, engine):
    prepare(appid, engine, apply=False)
    return 0


def _cmd_revert(appid, engine):
    return 0 if revert(appid) is not None else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
