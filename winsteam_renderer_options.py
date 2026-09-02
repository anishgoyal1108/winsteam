"""Renderer-specific compatibility options supported by the installed stack.

The keys come from the local D7VK, DXVK, VKD3D-Proton, and Wine-Wineland
sources.  WinSteam keeps them in separate per-game, per-renderer files and
adapts each family to the configuration mechanism that renderer reads.
"""

from dataclasses import dataclass
from typing import Literal


Renderer = Literal["d7vk", "d3d9", "opengl", "dxvk", "vkd3d", "vulkan"]
OptionKind = Literal["bool", "choice", "int", "float", "text"]
Adapter = Literal["dxvk", "vkd3d_flag", "wined3d", "env", "game"]


@dataclass(frozen=True)
class RendererOption:
    key: str
    label: str
    description: str
    renderers: frozenset[Renderer]
    kind: OptionKind = "bool"
    adapter: Adapter = "dxvk"
    choices: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    sarek_supported: bool = True
    advanced: bool = False


def _option(
    key: str,
    label: str,
    description: str,
    renderers: str,
    **kwargs,
) -> RendererOption:
    return RendererOption(
        key,
        label,
        description,
        frozenset(renderers.split()),
        **kwargs,
    )

RENDERER_OPTIONS = (
    # D7VK and its DXVK D3D9 backend
    _option("ddraw.forceLegacyPresent", "Use legacy presentation", "Fixes games that update the primary surface without a normal flip.", "d7vk"),
    _option("ddraw.emulateFrontBuffer", "Emulate the front buffer", "Keeps a readable front buffer for menus, pause screens, and mixed GDI drawing.", "d7vk"),
    _option("ddraw.legacyPresentGuard", "Legacy presentation guard", "Controls how strictly D7VK filters duplicate legacy presents.", "d7vk", kind="choice", choices=("Auto", "Strict", "Disabled")),
    _option("ddraw.forceRTFlip", "Flip render targets", "Treats primary-surface render targets as flip targets for unusual engines.", "d7vk", advanced=True),
    _option("ddraw.backBufferResize", "Resize back buffers", "Allows D7VK to resize back buffers when the display mode changes.", "d7vk"),
    _option("ddraw.forceMultiThreaded", "Use multithreaded D3D", "Enables the old multithreaded device behavior for games that require it.", "d7vk", advanced=True),
    _option("ddraw.forceSWVP", "Force software vertex processing", "Works around games that mishandle hardware vertex processing.", "d7vk", advanced=True),
    _option("ddraw.managedVertexBuffers", "Use managed vertex buffers", "Helps games with unsafe or inefficient vertex-buffer access.", "d7vk", advanced=True),
    _option("ddraw.robustTextureLifeCycle", "Keep textures alive longer", "Protects games that continue using released texture interfaces.", "d7vk", sarek_supported=False, advanced=True),
    _option("ddraw.colorKeyMasking", "Emulate color-key masking", "Fixes transparency in games that depend on legacy color keys.", "d7vk", sarek_supported=False),
    _option("ddraw.emulateFSAA", "Antialiasing behavior", "Enables or forces D7VK multisample antialiasing.", "d7vk", kind="choice", choices=("False", "True", "Forced")),
    _option("ddraw.mask8BitModes", "Hide 8-bit display modes", "Prevents games from choosing low-color modes that modern drivers handle poorly.", "d7vk"),
    _option("ddraw.supportR3G3B2", "Expose R3G3B2 color", "Adds an 8-bit format required by a small number of games.", "d7vk", sarek_supported=False, advanced=True),
    _option("ddraw.ignoreGammaRamp", "Ignore gamma changes", "Stops a game from changing the desktop gamma ramp.", "d7vk"),
    _option("ddraw.viewportZCorrection", "Correct viewport depth", "Works around incorrect depth ranges in a few early Direct3D games.", "d7vk", advanced=True),
    _option("ddraw.vertexOffset", "Vertex offset", "Shifts legacy vertices by a small amount to correct alignment artifacts.", "d7vk", kind="float", minimum=-1.0, maximum=1.0, advanced=True),

    # DXVK D3D9 options. D7VK reaches the same backend.
    _option("d3d9.deviceLossOnFocusLoss", "Lose the device on focus loss", "Matches old native D3D9 behavior for games that rebuild resources after Alt+Tab.", "d7vk d3d9"),
    _option("d3d9.modeCountCompatibility", "Limit display mode enumeration", "Uses compatibility mode for games that fail when too many resolutions are reported.", "d7vk d3d9"),
    _option("d3d9.extraFrontbuffer", "Keep an extra front buffer", "Helps games that read from the displayed image.", "d7vk d3d9"),
    _option("d3d9.deferSurfaceCreation", "Defer surface creation", "Works around initialization order bugs in some D3D9 games.", "d7vk d3d9"),
    _option("d3d9.lenientClear", "Use lenient clears", "Accepts invalid clear rectangles used by some games.", "d7vk d3d9"),
    _option("d3d9.forceAspectRatio", "Force aspect ratio", "Constrains the reported display modes to the selected aspect ratio.", "d7vk d3d9", kind="choice", choices=("4:3", "16:9", "16:10")),
    _option("d3d9.forceRefreshRate", "Force refresh rate", "Overrides the refresh rate reported to the game.", "d7vk d3d9", kind="int", minimum=1, maximum=1000),
    _option("d3d9.maxFrameRate", "Frame rate limit", "Caps the renderer to protect old timing and input code.", "d7vk d3d9", kind="int", minimum=-1000, maximum=1000),
    _option("d3d9.presentInterval", "Presentation interval", "Overrides VSync. Use 0 for immediate or 1 for one refresh per frame.", "d7vk d3d9", kind="choice", choices=("0", "1", "2", "3", "4")),
    _option("d3d9.samplerAnisotropy", "Anisotropic filtering", "Overrides texture filtering from 1x through 16x.", "d7vk d3d9", kind="choice", choices=("1", "2", "4", "8", "16")),
    _option("d3d9.shaderModel", "Reported shader model", "Limits the shader model exposed to compatibility-sensitive games.", "d3d9", kind="choice", choices=("1", "2", "3"), advanced=True),
    _option("d3d9.floatEmulation", "Floating-point emulation", "Changes how DXVK emulates legacy floating-point behavior.", "d7vk d3d9", kind="choice", choices=("auto", "strict", "false"), advanced=True),

    # DXVK D3D10 and D3D11 options
    _option("dxgi.deferSurfaceCreation", "Defer swapchain creation", "Works around games that create their window or swapchain in an unusual order.", "dxvk"),
    _option("dxgi.syncInterval", "DXGI presentation interval", "Overrides the game's DXGI VSync interval.", "dxvk", kind="choice", choices=("0", "1", "2", "3", "4")),
    _option("dxgi.maxFrameLatency", "Maximum queued frames", "Limits how many frames DXGI may queue.", "dxvk", kind="int", minimum=1, maximum=16),
    _option("dxgi.maxFrameRate", "DXGI frame rate limit", "Caps frame presentation in DXGI games.", "dxvk", kind="int", minimum=0, maximum=1000),
    _option("dxgi.enableHDR", "Expose HDR", "Exposes HDR color spaces to compatible DXGI games.", "dxvk"),
    _option("d3d11.disableMsaa", "Disable D3D11 MSAA", "Works around games with broken multisample rendering.", "dxvk"),
    _option("d3d11.maxFeatureLevel", "Maximum D3D11 feature level", "Limits the feature level reported to a game.", "dxvk", kind="choice", choices=("10_0", "10_1", "11_0", "11_1"), advanced=True),
    _option("d3d11.relaxedBarriers", "Relax resource barriers", "May improve performance in games with excessive synchronization.", "dxvk", advanced=True),
    _option("d3d11.samplerAnisotropy", "D3D11 anisotropic filtering", "Overrides texture filtering from 1x through 16x.", "dxvk", kind="choice", choices=("1", "2", "4", "8", "16")),
    _option("dxvk.tearFree", "Tear-free presentation", "Forces tear-free presentation when the game does not manage it correctly.", "dxvk", kind="choice", choices=("Auto", "True", "False")),
    _option("dxvk.allowFse", "Allow exclusive fullscreen", "Lets DXVK request exclusive fullscreen where the window system supports it.", "dxvk"),
    _option("dxvk.hideIntegratedGraphics", "Hide integrated graphics", "Hides integrated adapters from games that choose the wrong GPU.", "dxvk"),
    _option("dxvk.numCompilerThreads", "Shader compiler threads", "Overrides the number of background shader compiler threads.", "d7vk d3d9 dxvk", kind="int", minimum=0, maximum=256, advanced=True),

    # VKD3D-Proton reads a comma-separated VKD3D_CONFIG flag list.
    _option("vkd3d.single_queue", "Use one GPU queue", "Disables asynchronous compute and transfer queues for games with synchronization bugs.", "vkd3d", adapter="vkd3d_flag"),
    _option("vkd3d.no_upload_hvv", "Avoid host-visible VRAM uploads", "Reduces host-visible VRAM pressure at the cost of upload performance.", "vkd3d", adapter="vkd3d_flag"),
    _option("vkd3d.force_host_cached", "Force cached host memory", "Improves capture tools and some CPU reads but may reduce normal performance.", "vkd3d", adapter="vkd3d_flag", advanced=True),
    _option("vkd3d.no_invariant_position", "Disable invariant-position workaround", "Turns off VKD3D's default invariant-position workaround.", "vkd3d", adapter="vkd3d_flag", advanced=True),
    _option("vkd3d.nodxr", "Disable ray tracing", "Hides DirectX Raytracing from games that crash when it is available.", "vkd3d", adapter="vkd3d_flag"),
    _option("vkd3d.force_static_cbv", "Use static constant buffers", "Enables an unsafe NVIDIA optimization that helps a small number of games.", "vkd3d", adapter="vkd3d_flag", advanced=True),
    _option("VKD3D_SWAPCHAIN_PRESENT_MODE", "Swapchain presentation mode", "Forces a supported Vulkan presentation mode.", "vkd3d", kind="choice", adapter="env", choices=("IMMEDIATE", "MAILBOX", "FIFO", "FIFO_RELAXED", "FIFO_LATEST_READY")),
    _option("VKD3D_SWAPCHAIN_IMAGES", "Swapchain image count", "Overrides the number of swapchain images.", "vkd3d", kind="int", adapter="env", minimum=2, maximum=8, advanced=True),

    # WineD3D OpenGL settings read through WINE_D3D_CONFIG.
    _option("wined3d.csmt", "Multithread WineD3D", "Runs WineD3D's command stream on a worker thread.", "opengl", adapter="wined3d"),
    _option("wined3d.shader_backend", "Shader backend", "Selects WineD3D's OpenGL shader translator.", "opengl", kind="choice", adapter="wined3d", choices=("glsl", "glsl-vkd3d")),
    _option("wined3d.strict_shader_math", "Strict shader math", "Uses stricter legacy shader arithmetic for compatibility.", "opengl", adapter="wined3d", advanced=True),
    _option("wined3d.MultisampleTextures", "Multisample textures", "Enables multisampled textures in WineD3D.", "opengl", adapter="wined3d"),
    _option("wined3d.SampleCount", "Sample count", "Overrides the WineD3D multisample count.", "opengl", kind="choice", adapter="wined3d", choices=("2", "4", "8", "16")),
    _option("wined3d.MaxVersionGL", "Maximum OpenGL version", "Limits the OpenGL version exposed to WineD3D.", "opengl", kind="choice", adapter="wined3d", choices=("0x30002", "0x30003", "0x40000", "0x40001", "0x40002", "0x40003", "0x40004", "0x40005", "0x40006"), advanced=True),

    # Native Vulkan has no universal conf format, so these are adapted to env.
    _option("ENABLE_VKBASALT", "vkBasalt effects", "Enables the vkBasalt post-processing layer.", "vulkan", adapter="env"),
    _option("ENABLE_HDR_WSI", "HDR WSI layer", "Enables the HDR WSI compatibility layer when the driver needs it.", "vulkan", adapter="env"),
    _option("LOW_LATENCY_LAYER", "Low latency Vulkan layer", "Enables the installed Vulkan low-latency layer.", "vulkan", adapter="env"),
)


OPTION_BY_KEY = {option.key: option for option in RENDERER_OPTIONS}


def options_for_renderer(renderer: Renderer, sarek=False, advanced=True):
    return tuple(
        option for option in RENDERER_OPTIONS
        if renderer in option.renderers
        and (not sarek or option.sarek_supported)
        and (advanced or not option.advanced)
    )
