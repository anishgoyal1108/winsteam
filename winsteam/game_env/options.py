"""Curated environment switches offered by global and per-game settings."""

from dataclasses import dataclass
from collections.abc import Iterable


from winsteam.renderer.options import ALL_RENDERERS

# The NVIDIA driver release that presents HDR on Wayland by itself; older ones
# need vk-hdr-layer and ENABLE_HDR_WSI=1. winsteam.ui.display compares the
# installed driver with it and the two option texts below say it, so the
# number is written here once: display imports from this module and this one
# cannot import display (display -> validation -> options).
NVIDIA_HDR_NATIVE = (595, 58, 3)
_NVIDIA_HDR_NATIVE_TEXT = ".".join(str(part) for part in NVIDIA_HDR_NATIVE)

ENV_CATEGORY_ORDER = (
    "Monitoring",
    "Compatibility",
    "Audio",
    "Display and scaling",
    "Performance and latency",
    "Renderer selection",
    "NVIDIA features",
    "AMD features",
    "Logging",
)
DXVK_RENDERERS = frozenset({"d7vk", "dxwrapper", "d3d8", "d3d9", "dxvk"})
DIRECTX_RENDERERS = frozenset({
    "d7vk", "dxwrapper", "d3d8", "d3d9", "dxvk", "vkd3d"
})
# The upscaler and frame-generation libraries are swapped into a game's DXGI
# path, so they only reach DirectX 10 and newer titles.
MODERN_DIRECTX = frozenset({"dxvk", "vkd3d"})
# The same libraries also serve a Windows game that renders in Vulkan itself:
# nvngx and the FidelityFX DLLs are loaded by the game, not by the translation
# layer, and OptiScaler carries a VulkanUpscaler setting of its own.
UPSCALER_RENDERERS = MODERN_DIRECTX | frozenset({"vulkan"})
# Implicit Vulkan layers declare "type": "GLOBAL" and are switched on by an
# environment variable, so they load for any Vulkan application. DXVK and
# VKD3D both render through Vulkan, which leaves only the OpenGL path out.
VULKAN_BACKED = ALL_RENDERERS - frozenset({"opengl"})


@dataclass(frozen=True)
class EnvOption:
    pair: str
    description: str
    renderers: frozenset[str] = ALL_RENDERERS
    vendors: frozenset[str] = frozenset()
    category: str = "Compatibility"
    # The part of the upstream documentation a player actually needs and that
    # does not fit on a checkbox: what the option costs, when it is already on,
    # and what it must not be combined with.
    detail: str = ""
    # A non-empty label means the value is editable rather than fixed, so the
    # option is offered as a checkbox plus a small field.
    value_label: str = ""

    @property
    def key(self):
        return self.pair.partition("=")[0]

    @property
    def value(self):
        return self.pair.partition("=")[2]


def _option(
    pair: str,
    description: str,
    renderers: Iterable[str] = ALL_RENDERERS,
    vendors: Iterable[str] = (),
    category: str = "Compatibility",
    detail: str = "",
    value_label: str = "",
) -> EnvOption:
    return EnvOption(
        pair,
        description,
        frozenset(renderers),
        frozenset(vendors),
        category,
        detail,
        value_label,
    )


VERSION_FIELD = "version"

# What the editor says about salkim's own per-game store. Proton applies that
# file with setdefault (proton_config.py:74-81), so it can only fill in what
# the environment built here leaves unset. It picks the per-game section from
# SteamAppId, and run-winsteam-safe.sh exports WINSTEAM_APPID there for every
# game, which is why the per-game sections do not line up with this list.
PROTON_CONFIG_NOTE = (
    "proton-salkim also reads variables from "
    "$XDG_CONFIG_HOME/proton/config.ini, which under the Steam Flatpak is "
    "~/.var/app/com.valvesoftware.Steam/config/proton/config.ini: a [global] "
    "section plus per-game [steam:<appid>] sections, and anything set here "
    "wins over it. WinSteam does not read or write that file yet, and it "
    "starts every game under its own app ID, so only [global] reaches the "
    "games in this list."
)


ENV_OPTIONS = (
    _option("MANGOHUD=1", "Show the MangoHud performance overlay", category="Monitoring"),
    _option("MANGOHUD_CONFIG=fps,frametime,gpu_stats,cpu_stats", "Choose what MangoHud shows", category="Monitoring",
            detail="Comma-separated MangoHud parameters, the same ones its config file takes, such as fps, frametime, gpu_stats, cpu_stats, vram, ram or position=top-right. This replaces the config file rather than adding to it, so list everything you want. Needs MANGOHUD=1.",
            value_label="settings"),
    _option("MANGOHUD_FPS_LIMIT=60", "Cap the frame rate through MangoHud", category="Monitoring",
            detail="One limit, or several separated by commas to cycle between them with MangoHud's toggle key. 0 removes the cap. This is MangoHud's own limiter and is separate from the renderer's.",
            value_label="fps"),
    _option("MANGOHUD_CONFIGFILE=/path/to/MangoHud.conf", "Read MangoHud settings from a specific file", category="Monitoring",
            detail="The games run inside the Steam Flatpak, so this has to name a file the sandbox can open. A path under your home directory is not readable there unless you have granted it with flatpak override, and MangoHud falls back to its own defaults without saying so.",
            value_label="path"),
    _option("MANGOHUD_PRESETSFILE=/path/to/presets.conf", "Read MangoHud presets from a specific file", category="Monitoring",
            detail="Presets are the layouts MangoHud's toggle key cycles through. The same sandbox rule as the config file applies: the Steam Flatpak has to be able to open the path.",
            value_label="path"),
    _option("MANGOHUD_LOG_LEVEL=debug", "Raise the MangoHud log level", category="Logging",
            detail="One of trace, debug, info, warn or error. Only useful when MangoHud is not appearing and you want to know why.",
            value_label="level"),
    _option("MANGOHUD_USE_LOGFILE=1", "Send MangoHud's own messages to a file", category="Logging",
            detail="Separate from MangoHud's benchmark logging, which is configured with the output_folder and log_duration parameters in MANGOHUD_CONFIG."),
    _option("MANGOHUD_DEBUG_DLSYM=1", "Trace MangoHud's symbol interception", category="Logging",
            detail="Diagnostic for a game where MangoHud loads but draws nothing. Replaces MANGOHUD_DLSYM, which the installed MangoHud no longer reads."),
    _option("PROTON_HUD=1", "Show the salkim performance HUD at a preset level", DIRECTX_RENDERERS, category="Monitoring",
            detail="A level from 1 to 5 that Proton expands into a DXVK_HUD layout: 1 is frame rate with 1% and 0.1% lows, 2 adds basic GPU and CPU telemetry, 3 adds clocks and VRAM, 4 adds presentation latency and 5 is the complete diagnostics. More HUD items can follow the level after a comma, as in 3,scale=1.25,-gpu.temp, and 3,hide starts with the HUD hidden until Ctrl+Shift+O. It works for DirectX 12 as well, where VKD3D draws what DXVK lays out. Proton only writes DXVK_HUD when it is not already set, so DXVK_HUD below wins over this.",
            value_label="level"),
    _option("DXVK_HUD=1", "Show the DXVK overlay", DXVK_RENDERERS, category="Monitoring",
            detail="By default DXVK_HUD=1 only enables fps and devinfo, but if you apply any of the DXVK HUD settings in the renderer's Advanced tab, WinSteam will use the appropriate comma-separated values instead. The Advanced settings only appear once this is on, and DXVK reads this variable in place of any dxvk.hud line in a configuration file."),
    _option("PROTON_LOG=1", "Write a Proton log for troubleshooting", category="Logging",
            detail="The log is written to $PROTON_LOG_DIR/steam-<appid>.log, or your home directory when that is unset. A value other than 1 is appended to the default WINEDEBUG channels, so PROTON_LOG=+mfplat,+quartz is how you chase a video problem."),
    _option("PROTON_LOCAL_SHADER_CACHE=1", "Keep a local shader cache", category="Performance and latency",
            detail="Turns on a per-game shader cache even when Steam's Shader Pre-Caching is off, under <steamlibrary>/shadercache/<appid>. It writes the NVIDIA __GL_SHADER_DISK_CACHE_*, Mesa, AMDVLK, DXVK and VKD3D cache variables for you, but only where you have not set them yourself."),
    _option("PROTON_NO_ESYNC=1", "Disable esync for games that need it"),
    _option("PROTON_NO_FSYNC=1", "Disable fsync for games that need it",
            detail="Turns off the futex-based in-process synchronization primitives. Proton already disables them on kernels without FUTEX_WAIT_MULTIPLE, so this only matters when the kernel supports fsync and the game still misbehaves."),
    _option("PROTON_NO_NTSYNC=1", "Disable ntsync for games that need it"),
    # Proton's default became 0 under native Wayland too in
    # cachyos-wineland-11.0-20260713.3; before that it was 1 there.
    _option("PROTON_NO_STEAMINPUT=1", "Turn Steam Input off for this game",
            detail="Proton's own switch, and off (0) by default under both Display backends, so 0 changes nothing and 1 is what turns Steam Input off for the game. It does not decide whether Windows Steam can read the controller in the first place: that is Settings, Controllers (raw HID), which passes Steam Input controllers automatically. Under native Wayland Proton then also deletes SDL_GAMECONTROLLER_IGNORE_DEVICES, SteamVirtualGamepadInfo and SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD, so the controllers Steam was hiding from the game come back."),
    _option("PROTON_NO_WM_DECORATION=1", "Use Wine's window decorations instead of the window manager's",
            detail="This does not remove the title bar. It stops the window manager from drawing decorations so that Wine draws its own, which is what some games expect when they position their window themselves."),
    _option("PROTON_FORCE_LARGE_ADDRESS_AWARE=0", "Stop forcing the large address space on 32-bit games",
            detail="This Proton sets LARGE_ADDRESS_AWARE on every executable by default, so the useful setting is turning it off. Try it for a 32-bit game that crashes or corrupts saves once it can address more than 2 GB."),
    _option("PROTON_LIMIT_RESOLUTIONS=32", "Limit reported display modes to 32"),
    _option("PROTON_HEAP_DELAY_FREE=1", "Delay heap frees for games with use-after-free bugs"),
    _option("WINE_HIDE_AMD_CPU=1", "Report an Intel processor to a game on an AMD CPU",
            detail="Makes CPUID answer GenuineIntel instead of AuthenticAMD, for a game that takes a broken code path on AMD processors. It does nothing on a CPU that is not AMD, and only the exact value 1 turns it on. Proton already sets it for Crysis and Crysis Warhead."),
    _option("PROTON_USE_WOW64=1", "Run 32-bit code through the WoW64 path instead of a 32-bit Wine",
            detail="Drops the separate 32-bit Wine build. The alternative NVIDIA libraries are incompatible with it, so Proton silently disables PROTON_NVIDIA_LIBS and friends when this is on."),
    _option("PROTON_SET_GAME_DRIVE=0", "Stop mapping the game's Steam library to drive S:",
            detail="Proton creates the S: drive for every game by default. Turn it off for a game that walks its drive list and trips over the extra letter."),
    _option("PROTON_OLD_GL_STRING=1", "Shorten the OpenGL extension string",
            detail="For old games that crash on a very long GL extension string. It works by setting MESA_EXTENSION_MAX_YEAR for you."),
    _option("PROTON_MEDIA_FORCE_GST=1", "Force GStreamer for video and audio playback",
            detail="Fixes cutscene video or audio that plays silently, shows SMPTE colour bars, or does not play at all."),

    _option("PROTON_USE_PIPEWIRE=0", "Turn the PipeWire audio driver off and fall back to PulseAudio",
            category="Audio",
            detail="winepipewire.drv is enabled by default, so this checkbox is the off switch, not the on switch. Most people should leave it alone. Use it only when a game has audio problems that go away under winepulse.drv."),
    _option("WINE_AUDIO_DRIVER=alsa", "Pin Wine to one audio driver", category="Audio",
            detail="mmdevapi walks this comma-separated list in order and keeps the first driver that starts. The default is pipewire,pulse,alsa, so alsa is never reached unless you name it first. This build ships winealsa, winepipewire and winepulse.",
            value_label="drivers"),
    _option("WINEALSA_CHANNELS=6", "Select the speaker count for the ALSA driver", category="Audio",
            detail="Only reaches games running on winealsa.drv, so WINE_AUDIO_DRIVER has to include alsa. Use 2 to disable spatial audio, 4 for two front and two rear, 6 for 5.1, or 8 for 7.1. Worth trying when dialogue comes out of one speaker.",
            value_label="channels"),
    _option("WINEALSA_SPATIAL=1", "Downmix spatial audio with the height channels", category="Audio",
            detail="Only useful when WINEALSA_CHANNELS on its own leaves spatial audio wrong. Off by default."),

    _option("WINE_FULLSCREEN_FSR=1", "Enable Wine fullscreen upscaling", category="Display and scaling"),
    _option("WINE_FULLSCREEN_INTEGER_SCALING=1", "Use integer fullscreen scaling", category="Display and scaling"),
    _option("WINE_CENTER_DISPLAY_MODES=1", "Center lower display modes", category="Display and scaling"),
    _option("WINE_DISABLE_FULLSCREEN_HACK=1", "Disable Wine virtual fullscreen handling", category="Display and scaling"),
    _option("WINE_DISABLE_GAMESCOPE_MAX_SIZE_HACK=1", "Disable the gamescope maximum-size workaround", category="Display and scaling"),
    _option("WINE_DISABLE_HARDWARE_SCHEDULING=1", "Disable Wine hardware scheduling"),
    _option("WINE_ENABLE_HARDWARE_SCHEDULING=1", "Enable Wine hardware scheduling"),
    _option("WINE_SIMULATE_ASYNC_READ=1", "Simulate asynchronous file reads"),
    _option(
        "PROTON_USE_WINED3D=1",
        "Use WineD3D for Direct3D over OpenGL",
        {"opengl"},
        category="Renderer selection",
        detail="Replaces the Vulkan-based DXVK with the OpenGL-based WineD3D for Direct3D 9, 10 and 11.",
    ),
    _option("DXVK_HDR=1", "Force HDR on regardless of the desktop's HDR state", MODERN_DIRECTX, category="Display and scaling",
            detail="HDR is automatic on this build and normally needs no variable: under the native Wayland backend DXVK and VKD3D follow the desktop HDR state of the monitor the game is on, so switch HDR on for that monitor with the launcher's HDR setting. DXVK_HDR=1 is the override that reports HDR as supported and enabled even when the desktop says otherwise, and DXVK_NO_HDR=1 is the opposite override that keeps one game in SDR on an HDR monitor. "
                   f"ENABLE_HDR_WSI=1 is only needed alongside HDR on NVIDIA drivers older than {_NVIDIA_HDR_NATIVE_TEXT}; newer drivers present HDR themselves. The Sarek DXVK build has no HDR support at all."),
    _option("DXVK_SHADER_CACHE=0", "Disable the DXVK shader cache", DXVK_RENDERERS - {"d7vk"}, category="Performance and latency",
            detail="DXVK keeps its shader cache on by default, so the only thing this variable can do is turn it off. Worth trying when a driver update leaves a stale cache behind. The Sarek DXVK build does not read this name at all; its equivalent is DXVK_STATE_CACHE."),
    _option("PROTON_DXVK_SAREK=1", "Use the Sarek DXVK fork for GPUs without Vulkan 1.3", DXVK_RENDERERS, category="Renderer selection",
            detail="Sarek replaces DXVK for GPUs that only support Vulkan 1.1 or 1.2. It is built from the async branch, so it SHOULD NOT be used with games that run anti-cheat, or with multiplayer games in general - you have been warned. It also disables DXVK-NVAPI, so DLSS and Reflex cannot work while it is on, and it reads a different set of DXVK variables from the shipped DXVK."),
    _option("PROTON_DXVK_LOWLATENCY=1", "Use the low latency DXVK fork", {"dxwrapper", "d3d8", "d3d9", "dxvk"}, category="Performance and latency",
            detail="The dxvk-low-latency fork adds low-latency frame pacing, which lowers input lag and keeps latency steadier over time. DXVK_FRAME_PACE is its pacing control and only exists on this build and on Sarek. It forces async pipeline compilation off."),
    _option("D7VK_LOG_LEVEL=none", "Silence D7VK logging", {"d7vk"}, category="Logging"),
    # Migrated out of the renderer's Advanced tab: every one of these is an
    # environment variable, and the Advanced tab is for the configuration
    # files and config strings a renderer reads instead.
    _option("ENABLE_VKBASALT=1", "Enable the vkBasalt post-processing layer", VULKAN_BACKED, category="Display and scaling",
            detail="Turns on the vkBasalt Vulkan layer. What it actually does is set in the renderer's Advanced tab, which writes a per-game vkBasalt.conf and points the layer at it."),
    _option("ENABLE_VKSUMI=1", "Enable the vkSumi colour grading layer", VULKAN_BACKED, category="Display and scaling",
            detail="Runtime colour grading, the Linux answer to the driver-level controls in NVIDIA Freestyle or AMD Adrenalin: brightness, contrast, saturation, temperature and a 3-band lift. It is not bundled with Proton, so the layer has to be installed somewhere the Steam Flatpak can load it. Settings live in the renderer's Advanced tab."),
    _option("ENABLE_HDR_WSI=1", "Enable the HDR WSI layer", VULKAN_BACKED, category="Display and scaling",
            detail=f"Only needed on NVIDIA drivers older than {_NVIDIA_HDR_NATIVE_TEXT}, and only when the vk-hdr-layer package is installed. Newer NVIDIA drivers and Mesa present HDR without it. WinSteam checks the installed driver and offers to add this for you when HDR is switched on for a display."),
    _option("PROTON_WAYLAND_CURSOR_SCALE=2", "Scale the mouse cursor Wine draws", category="Display and scaling",
            detail="A factor from 0.25 to 8, fractions included, applied to Wine's bitmap cursors without changing the game's resolution or mouse sensitivity. It does not resize a cursor the game draws into its own picture or one the desktop controls. Only the native Wayland driver reads it, so it does nothing under the XWayland Display backend.",
            value_label="scale"),
    _option("VKD3D_SWAPCHAIN_PRESENT_MODE=MAILBOX", "Force a Vulkan presentation mode", {"vkd3d"}, category="Performance and latency",
            detail="Overrides the presentation mode VKD3D asks for. Use IMMEDIATE, MAILBOX, FIFO, FIFO_RELAXED or FIFO_LATEST_READY.",
            value_label="mode"),
    _option("VKD3D_SWAPCHAIN_IMAGES=3", "Override the swapchain image count", {"vkd3d"}, category="Performance and latency",
            detail="Number of images VKD3D asks the driver for, from 2 to 8. Fewer images lowers latency and raises the risk of stalls.",
            value_label="images"),
    _option("VKD3D_SWAPCHAIN_LATENCY_FRAMES=2", "Queued swapchain frames", {"vkd3d"}, category="Performance and latency",
            detail="How many frames VKD3D lets queue up in its swapchain, from 1 to 16. Fewer frames lowers latency. The installed VKD3D reads it directly; the separate low latency build it used to belong to is gone.",
            value_label="frames"),

    _option(
        "PROTON_USE_OPTISCALER=1",
        "Inject OptiScaler so the game's upscaler can be swapped",
        UPSCALER_RENDERERS,
        category="Display and scaling",
        detail="Downloads and injects OptiScaler, which lets a game's DLSS, FSR or XeSS entry points be redirected to another upscaler from an in-game menu. It sets up the FidelityFX, DLSS and XeSS libraries OptiScaler needs as well. Set a version such as 0.9.4 instead of 1 to pin a stable release, nightly for the latest official nightly, or nightly-YYYYMMDD to pin one. PROTON_OPTISCALER_NAME chooses which DLL it is injected as (dxgi.dll, d3d12.dll or dbghelp.dll) and PROTON_OPTISCALER_CONFIG writes OptiScaler.ini entries. It is work-in-progress and will not work with every game.",
        value_label=VERSION_FIELD,
    ),
    _option(
        "PROTON_UPSCALER_UPGRADE=1",
        "Upgrade the game's FSR, DLSS and XeSS libraries",
        UPSCALER_RENDERERS,
        category="Display and scaling",
        detail="One switch for every vendor, in place of the separate DLSS, FSR, FidelityFX and XeSS upgrade variables. Nothing is bundled: Proton downloads the versions this build pins when they are missing, keeps them under proton/components in its data directory where every game shares them, and lets Wine substitute them for a game's own libraries when they are compatible. The FSR provider is only fetched for a supported AMD GPU and DLSS only for an NVIDIA one. Only the exact value 1 turns it on and a version can no longer be chosen. It reaches 64-bit games only, and the game still has to support the upscaler itself. WINE_FSR4_LITE=1 asks for the lighter FSR 4 model.",
    ),
    _option(
        "PROTON_UPSCALER_INFO=1",
        "Show the FSR and DLSS upscaler indicators",
        UPSCALER_RENDERERS,
        category="Display and scaling",
        detail="Turns on whichever of the vendors' own indicators apply, for upscaling and for frame generation, in place of the separate FSR 4 and DLSS indicator variables. Proton sets FSR_WATERMARK=1, FSR_FG_WATERMARK=1 and DXVK_NVAPI_SET_NGX_DEBUG_OPTIONS for you, so there is no need to set those as well. Useful for confirming which upscaler a game is actually running.",
    ),
    _option(
        "DXVK_NVAPI_VKREFLEX=1",
        "Enable NVIDIA Reflex support",
        {"d3d9", "dxvk", "vkd3d", "vulkan"},
        {"nvidia"},
        category="NVIDIA features",
        detail="Provides DXVK-NVAPI's Vulkan Reflex layer for games that ask for Reflex through Vulkan, such as Portal RTX, Path of Exile 1 and 2, and Doom: The Dark Ages.",
    ),
    _option(
        "PROTON_FORCE_NVAPI=1",
        "Report an NVIDIA card to games on a non-NVIDIA GPU",
        {"d3d9", "dxvk", "vkd3d"},
        category="Compatibility",
        detail="Proton normally keeps DXVK-NVAPI off on a non-NVIDIA driver. This forces it on and, in one step, sets DXVK_NVAPI_ALLOW_OTHER_DRIVERS=1, DXVK_NVAPI_DRIVER_VERSION=99999 and WINE_HIDE_AMD_GPU=1, so a game that gates DLSS or Reflex on seeing an NVIDIA card exposes those paths. The features themselves still have to be emulated by something, so a game may enable a menu entry that then does nothing.",
    ),
    _option(
        "DXVK_NVAPI_ALLOW_OTHER_DRIVERS=1",
        "Let DXVK-NVAPI answer on a non-NVIDIA driver",
        {"d3d9", "dxvk", "vkd3d"},
        category="Compatibility",
        detail="The single piece of PROTON_FORCE_NVAPI, without the spoofed driver version or the hidden AMD GPU. Use it when a game only needs NVAPI to answer at all.",
    ),
    _option(
        "DXVK_NVAPI_DRIVER_VERSION=99999",
        "Report a specific NVIDIA driver version",
        {"d3d9", "dxvk", "vkd3d"},
        category="Compatibility",
        detail="What DXVK-NVAPI reports when a game asks the driver version, as the number without the dot: 56542 for 565.42. Games that refuse a feature below some version can be talked past with a high value. PROTON_FORCE_NVAPI already sets 99999.",
        value_label="version",
    ),
    _option(
        "DXVK_NVAPI_GPU_ARCH=AD100",
        "Report a specific NVIDIA GPU architecture",
        {"d3d9", "dxvk", "vkd3d"},
        category="Compatibility",
        detail="Overrides the architecture string DXVK-NVAPI reports, such as GA102 for Ampere or AD102 for Ada. Only useful for a game that gates a feature on the generation rather than the driver version.",
        value_label="architecture",
    ),
    _option(
        "DXVK_NVAPI_FAKE_VKREFLEX=1",
        "Report Reflex support without the Reflex layer",
        {"d3d9", "dxvk", "vkd3d"},
        category="Compatibility",
        detail="Makes DXVK-NVAPI claim the Vulkan Reflex extension so a game exposes its Reflex option even where the real layer is not loaded. Nothing paces the frames, so this changes what the menu offers rather than the latency. Try DXVK_NVAPI_VKREFLEX first on NVIDIA.",
    ),
    _option(
        "DXVK_NVAPI_DISABLE_ENTRYPOINTS=NvAPI_GPU_GetArchInfo",
        "Turn off individual NVAPI entry points",
        {"d3d9", "dxvk", "vkd3d"},
        category="Compatibility",
        detail="Comma-separated NVAPI function names that DXVK-NVAPI should report as unavailable. The narrow tool for a game that crashes inside one specific call rather than one that needs NVAPI switched off entirely.",
        value_label="entry points",
    ),
    _option(
        "NVPRESENT_ENABLE_SMOOTH_MOTION=1",
        "Enable NVIDIA Smooth Motion",
        {"dxvk", "vkd3d", "vulkan"},
        {"nvidia"},
        category="NVIDIA features",
    ),
    _option(
        "NVPRESENT_QUEUE_FAMILY=1",
        "Improve Smooth Motion compatibility with third-party overlays",
        {"dxvk", "vkd3d", "vulkan"},
        {"nvidia"},
        category="NVIDIA features",
    ),
    _option(
        "PROTON_DISABLE_NVAPI=1",
        "Disable the NVIDIA NVAPI support library",
        detail="A fallback for games that detect NVAPI and then misbehave. It also removes DLSS, Reflex and every other NVAPI-backed feature. It is untagged rather than NVIDIA-only because turning NVAPI off is harmless on a GPU that never had it.",
    ),
    _option(
        "PROTON_NVIDIA_LIBS=1",
        "Use the alternative NVIDIA libraries",
        vendors={"nvidia"},
        category="NVIDIA features",
        detail="Adds community implementations of the NVIDIA libraries Proton leaves out, enabling things like hardware-accelerated PhysX. Turn it on only when a game needs it. It covers nvcuda, nvenc, nvml and nvoptix at once, and it is incompatible with PROTON_USE_WOW64=1, which disables it silently.",
    ),
    _option(
        "PROTON_NVIDIA_LIBS_NO_32BIT=1",
        "Load only the 64-bit alternative NVIDIA libraries",
        vendors={"nvidia"},
        category="NVIDIA features",
        detail="Use alongside the NVIDIA libraries above. On RTX 4000 and 5000 cards the 32-bit copies have caused crashes and poor performance in 32-bit games.",
    ),
    _option(
        "PROTON_NVIDIA_NVCUDA=1",
        "Use the alternative nvcuda library only",
        vendors={"nvidia"},
        category="NVIDIA features",
    ),
    _option(
        "PROTON_NVIDIA_NVENC=1",
        "Use the alternative NVENC encoder library only",
        vendors={"nvidia"},
        category="NVIDIA features",
    ),
    _option(
        "PROTON_NVIDIA_NVOPTIX=1",
        "Use the alternative nvoptix ray tracing library only",
        vendors={"nvidia"},
        category="NVIDIA features",
    ),
    _option(
        "PROTON_NATIVE_AGS=1",
        "Use native AMD AGS",
        DIRECTX_RENDERERS,
        {"amd"},
        category="AMD features",
    ),
    _option(
        "PROTON_MLFG_UPGRADE=1",
        "Use the FSR machine-learning frame generation",
        UPSCALER_RENDERERS,
        {"amd"},
        category="AMD features",
        detail="Only takes effect together with the FSR provider, which is what PROTON_UPSCALER_UPGRADE=1 fetches on a supported AMD GPU and what WINE_FSR4_PROVIDER names by hand. Proton then passes it on to Wine as MLFG_UPGRADE.",
    ),
    _option(
        "PROTON_RADV=1",
        "Use the RADV driver bundled with Proton",
        vendors={"amd"},
        category="AMD features",
        detail="Swaps the system's RADV for the Mesa development snapshot this build ships. It may be less stable than your system driver. Only the exact value 1 turns it on, and Proton leaves the drivers alone when VK_ADD_DRIVER_FILES is set or a Vulkan driver has been picked by hand. Its newer optimisations need a matching Salkim kernel.",
    ),
    _option(
        "AMD_USERQ=0",
        "Choose whether RADV submits through AMD user queues",
        vendors={"amd"},
        category="AMD features",
        detail="User queues let the driver submit GPU work without going through the kernel. They are experimental: GPU hangs and system crashes are possible, and they need hardware, firmware and a kernel that support them. The RADV bundled with Proton, PROTON_RADV=1, turns them on by itself where they are supported, so 0 is the off switch there and 1 asks for them explicitly.",
        value_label="0 or 1",
    ),
    _option(
        "ENABLE_LAYER_MESA_ANTI_LAG=1",
        "Enable the Mesa anti-lag layer",
        {"vulkan"},
        category="Performance and latency",
        detail="Turns on Mesa's open implementation of VK_AMD_anti_lag. Something still has to ask for the extension. The low latency layer that used to do that for native Vulkan games is no longer bundled with Proton, so on its own this only helps a game that uses the extension itself.",
    ),
    _option(
        "MESA_VK_WSI_PRESENT_MODE=mailbox",
        "Override the Vulkan present mode",
        vendors={"amd"},
        category="Performance and latency",
        detail="Forces a present mode on Mesa drivers regardless of what the game asks for. Use immediate, mailbox, fifo or relaxed.",
        value_label="mode",
    ),
    _option(
        "RADV_TEX_ANISO=16",
        "Force anisotropic texture filtering",
        vendors={"amd"},
        category="Display and scaling",
        detail="Overrides the game's anisotropic filtering on RADV. Use 1, 2, 4, 8 or 16.",
        value_label="samples",
    ),
)

OPTION_BY_PAIR = {option.pair: option for option in ENV_OPTIONS}
OPTION_BY_KEY = {option.key: option for option in ENV_OPTIONS}
# Options whose value the user may replace. Their identity is the key, because
# the pair changes as soon as the field is edited.
VALUED_KEYS = frozenset(
    option.key for option in ENV_OPTIONS if option.value_label
)


def is_curated(key: str, pair: str) -> bool:
    """Whether an assignment is one of the offered switches.

    A fixed switch is recognised by its whole KEY=VALUE pair, because the value
    is part of what the checkbox means. An editable one is recognised by its
    key alone, or every edit would fall through into the custom box.
    """
    return pair in OPTION_BY_PAIR or key in VALUED_KEYS


def env_options_for_renderer(
    renderer: str,
    vendor: str = "",
    show_unsupported: bool = False,
) -> tuple[EnvOption, ...]:
    return tuple(
        option for option in ENV_OPTIONS
        if show_unsupported or option_supported(option, renderer or "", vendor)
    )


def option_supported(
    option: EnvOption,
    renderer: str,
    vendor: str = "",
) -> bool:
    return (
        (not renderer or renderer in option.renderers)
        and (not option.vendors or vendor.lower() in option.vendors)
    )
