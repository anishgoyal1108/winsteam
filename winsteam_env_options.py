"""Curated environment switches offered by global and per-game settings."""

from dataclasses import dataclass
from collections.abc import Iterable


ALL_RENDERERS = frozenset({
    "d7vk", "dxwrapper", "d3d8", "d3d9", "opengl", "dxvk", "vkd3d",
    "vulkan",
})
ENV_CATEGORY_ORDER = (
    "Monitoring",
    "Compatibility",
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


@dataclass(frozen=True)
class EnvOption:
    pair: str
    description: str
    renderers: frozenset[str] = ALL_RENDERERS
    vendors: frozenset[str] = frozenset()
    category: str = "Compatibility"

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
) -> EnvOption:
    return EnvOption(
        pair,
        description,
        frozenset(renderers),
        frozenset(vendors),
        category,
    )


ENV_OPTIONS = (
    _option("MANGOHUD=1", "Show the MangoHud performance overlay", category="Monitoring"),
    _option("PROTON_LOG=1", "Write a Proton log for troubleshooting", category="Logging"),
    _option("WINEDEBUG=-all", "Silence Wine debug output", category="Logging"),
    _option("PROTON_LOCAL_SHADER_CACHE=1", "Keep a local shader cache", category="Performance and latency"),
    _option("PROTON_NO_ESYNC=1", "Disable esync for games that need it"),
    _option("PROTON_NO_FSYNC=1", "Disable fsync for games that need it"),
    _option("PROTON_NO_NTSYNC=1", "Disable ntsync for games that need it"),
    _option("PROTON_NO_STEAMINPUT=1", "Disable Proton Steam Input support"),
    _option("PROTON_ENABLE_WAYLAND=1", "Use the native Wine Wayland driver"),
    _option("PROTON_NO_WM_DECORATION=1", "Hide Wine window decorations"),
    _option("PROTON_FORCE_LARGE_ADDRESS_AWARE=1", "Allow 32-bit games to use more memory"),
    _option("PROTON_LIMIT_RESOLUTIONS=32", "Limit reported display modes to 32"),
    _option("PROTON_HEAP_DELAY_FREE=1", "Delay heap frees for games with use-after-free bugs"),
    _option("PROTON_CLOAK_OCCLUDERS=cover", "Keep covered Wineland windows updating"),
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
    ),
    _option("DXVK_LOG_LEVEL=none", "Silence DXVK logging", DXVK_RENDERERS, category="Logging"),
    _option("DXVK_HUD=fps", "Show the DXVK frame rate counter", DXVK_RENDERERS, category="Monitoring"),
    _option("DXVK_HDR=1", "Expose HDR color spaces", {"dxvk", "vkd3d"}, category="Display and scaling"),
    _option("DXVK_SHADER_CACHE=1", "Enable the DXVK shader cache", DXVK_RENDERERS, category="Performance and latency"),
    _option("DXVK_ASYNC=1", "Enable asynchronous DXVK shader compilation", DXVK_RENDERERS, category="Performance and latency"),
    _option("PROTON_DXVK_SAREK=1", "For older GPU hardware", DXVK_RENDERERS, category="Renderer selection"),
    _option("PROTON_DXVK_LOWLATENCY=1", "Use low latency DXVK", {"dxwrapper", "d3d8", "d3d9", "dxvk"}, category="Performance and latency"),
    _option("PROTON_DXVK_D3D8=1", "Use DXVK for Direct3D 8", {"d3d8"}, category="Renderer selection"),
    _option("D7VK_LOG_LEVEL=none", "Silence D7VK logging", {"d7vk"}, category="Logging"),
    _option("VKD3D_DEBUG=none", "Silence VKD3D logging", {"vkd3d"}, category="Logging"),
    _option("VKD3D_SHADER_DEBUG=none", "Silence VKD3D shader logging", {"vkd3d"}, category="Logging"),
    _option("PROTON_VKD3D_LOWLATENCY=1", "Use low latency VKD3D", {"vkd3d"}, category="Performance and latency"),
    _option("VKD3D_SWAPCHAIN_PRESENT_MODE=MAILBOX", "Prefer mailbox presentation", {"vkd3d"}, category="Performance and latency"),
    _option("LOW_LATENCY_LAYER=1", "Enable the native Vulkan low latency layer", {"vulkan"}, category="Performance and latency"),
    _option("ENABLE_VKBASALT=1", "Enable vkBasalt effects", {"vulkan"}, category="Display and scaling"),
    _option("ENABLE_HDR_WSI=1", "Enable the HDR WSI layer", {"vulkan"}, category="Display and scaling"),
    _option(
        "DXVK_NVAPI_VKREFLEX=1",
        "Enable NVIDIA Reflex support",
        {"d3d9", "dxvk", "vkd3d", "vulkan"},
        {"nvidia"},
        category="NVIDIA features",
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
        "PROTON_DLSS_UPGRADE=1",
        "Use the bundled DLSS upgrade",
        {"dxvk", "vkd3d"},
        {"nvidia"},
        category="NVIDIA features",
    ),
    _option(
        "PROTON_NATIVE_AGS=1",
        "Use native AMD AGS",
        DIRECTX_RENDERERS,
        {"amd"},
        category="AMD features",
    ),
)

OPTION_BY_PAIR = {option.pair: option for option in ENV_OPTIONS}
OPTION_BY_KEY = {option.key: option for option in ENV_OPTIONS}


def options_for_renderer(
    renderer: str,
    vendor: str = "",
    show_unsupported: bool = False,
) -> tuple[EnvOption, ...]:
    renderer = renderer or ""
    vendor = vendor.lower()
    return tuple(
        option for option in ENV_OPTIONS
        if show_unsupported
        or (
            (not renderer or renderer in option.renderers)
            and (not option.vendors or vendor in option.vendors)
        )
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
