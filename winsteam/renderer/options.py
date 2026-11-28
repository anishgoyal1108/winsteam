"""Renderer-specific compatibility options supported by the installed stack.

The keys come from the local D7VK, DXVK, VKD3D-Proton, and Wine-Wineland
sources.  WinSteam keeps them in separate per-game, per-renderer files and
adapts each family to the configuration mechanism that renderer reads.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import re
from typing import Literal, cast, get_args


Renderer = Literal[
    "d7vk", "dxwrapper", "d3d8", "d3d9", "opengl", "dxvk", "vkd3d",
    "vulkan",
]
# The one renderer vocabulary. Everything else derives from the Literal.
ALL_RENDERERS: frozenset[str] = frozenset(get_args(Renderer))
OptionKind = Literal["bool", "choice", "int", "float", "text"]
Adapter = Literal[
    "dxvk", "dxvk_hud", "dxwrapper", "vkd3d_flag", "wined3d", "vkbasalt",
    "optiscaler", "vksumi",
]
MAX_RATE = 1000

# A Vulkan layer runs under anything that ends up producing Vulkan frames, so
# its settings have to be reachable from every renderer whose enable switch is
# offered. Scoping them to native Vulkan alone let a DirectX game switch the
# layer on and then gave it nowhere to configure the effect chain.
VULKAN_LAYER_RENDERERS = "d7vk dxwrapper d3d8 d3d9 dxvk vkd3d vulkan"

# Engine names as a player would recognise them. The label is the API and
# nothing else -- what it implies belongs in the note underneath, not in a
# dropdown entry people have to read twice.
RENDERER_LABELS = {
    "d7vk": "DirectX 3-7",
    "dxwrapper": "DirectX 1-7 through dxwrapper",
    "d3d8": "DirectX 8",
    "d3d9": "DirectX 9",
    "opengl": "OpenGL",
    "dxvk": "DirectX 10/11",
    "vkd3d": "DirectX 12",
    "vulkan": "Vulkan",
}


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
    sarek_only: bool = False
    requires_any_environment: frozenset[str] = frozenset()
    blocked_by_environment: frozenset[str] = frozenset()


def _option(
    key: str,
    label: str,
    description: str,
    renderers: str,
    *,
    kind: OptionKind = "bool",
    adapter: Adapter = "dxvk",
    choices: tuple[str, ...] = (),
    minimum: float | None = None,
    maximum: float | None = None,
    sarek_supported: bool = True,
    sarek_only: bool = False,
    requires_any_environment: frozenset[str] = frozenset(),
    blocked_by_environment: frozenset[str] = frozenset(),
) -> RendererOption:
    return RendererOption(
        key,
        label,
        description,
        frozenset(cast("list[Renderer]", renderers.split())),
        kind=kind,
        adapter=adapter,
        choices=choices,
        minimum=minimum,
        maximum=maximum,
        sarek_supported=sarek_supported,
        sarek_only=sarek_only,
        requires_any_environment=requires_any_environment,
        blocked_by_environment=blocked_by_environment,
    )

RENDERER_OPTIONS: tuple[RendererOption, ...] = (
    # D7VK and its DXVK D3D9 backend
    _option("ddraw.forceLegacyPresent", "Use legacy presentation", "Fixes games that update the primary surface without a normal flip.", "d7vk"),
    _option("ddraw.emulateFrontBuffer", "Emulate the front buffer", "Keeps a readable front buffer for menus, pause screens, and mixed GDI drawing.", "d7vk"),
    _option("ddraw.legacyPresentGuard", "Legacy presentation guard", "Controls how strictly D7VK filters duplicate legacy presents.", "d7vk", kind="choice", choices=("Auto", "Strict", "Disabled")),
    _option("ddraw.forceRTFlip", "Flip render targets", "Treats primary-surface render targets as flip targets for unusual engines.", "d7vk"),
    _option("ddraw.backBufferResize", "Resize back buffers", "Allows D7VK to resize back buffers when the display mode changes.", "d7vk"),
    _option("ddraw.forceMultiThreaded", "Use multithreaded D3D", "Enables the old multithreaded device behavior for games that require it.", "d7vk"),
    _option("ddraw.forceSWVP", "Force software vertex processing", "Works around games that mishandle hardware vertex processing.", "d7vk"),
    _option("ddraw.managedVertexBuffers", "Use managed vertex buffers", "Helps games with unsafe or inefficient vertex-buffer access.", "d7vk"),
    _option("ddraw.robustTextureLifeCycle", "Keep textures alive longer", "Protects games that continue using released texture interfaces.", "d7vk", sarek_supported=False),
    _option("ddraw.colorKeyMasking", "Emulate color-key masking", "Fixes transparency in games that depend on legacy color keys.", "d7vk", sarek_supported=False),
    _option("ddraw.emulateFSAA", "Antialiasing behavior", "Enables or forces D7VK multisample antialiasing.", "d7vk", kind="choice", choices=("False", "True", "Forced")),
    _option("ddraw.mask8BitModes", "Hide 8-bit display modes", "Prevents games from choosing low-color modes that modern drivers handle poorly.", "d7vk"),
    _option("ddraw.supportR3G3B2", "Expose R3G3B2 color", "Adds an 8-bit format required by a small number of games.", "d7vk", sarek_supported=False),
    _option("ddraw.ignoreGammaRamp", "Ignore gamma changes", "Stops a game from changing the desktop gamma ramp.", "d7vk"),
    _option("ddraw.viewportZCorrection", "Correct viewport depth", "Works around incorrect depth ranges in a few early Direct3D games.", "d7vk"),
    _option("ddraw.vertexOffset", "Vertex offset", "Shifts legacy vertices by a small amount to correct alignment artifacts.", "d7vk", kind="float", minimum=-1.0, maximum=1.0),
    # DXVK D3D9 options. D7VK reaches the same backend.
    _option("d3d9.deviceLossOnFocusLoss", "Lose the device on focus loss", "Matches old native D3D9 behavior for games that rebuild resources after Alt+Tab.", "d7vk d3d9 dxwrapper"),
    _option("d3d9.modeCountCompatibility", "Limit display mode enumeration", "Uses compatibility mode for games that fail when too many resolutions are reported.", "d7vk d3d8 d3d9 dxwrapper"),
    _option("d3d9.extraFrontbuffer", "Keep an extra front buffer", "Helps games that read from the displayed image.", "d7vk d3d9 dxwrapper"),
    _option("d3d9.deferSurfaceCreation", "Defer surface creation", "Works around initialization order bugs in some D3D9 games.", "d7vk d3d9 dxwrapper"),
    _option("d3d9.lenientClear", "Use lenient clears", "Accepts invalid clear rectangles used by some games.", "d7vk d3d9 dxwrapper"),
    _option("d3d9.forceAspectRatio", "Force aspect ratio", "Constrains the reported display modes to the selected aspect ratio.", "d7vk d3d8 d3d9 dxwrapper", kind="choice", choices=("4:3", "16:9", "16:10")),
    _option("d3d9.forceRefreshRate", "Force refresh rate", "Overrides the refresh rate reported to the game.", "d7vk d3d8 d3d9 dxwrapper", kind="int", minimum=1, maximum=MAX_RATE),
    _option("d3d9.maxFrameRate", "Frame rate limit", "Caps the renderer to protect old timing and input code.", "d7vk d3d8 d3d9 dxwrapper", kind="int", minimum=-MAX_RATE, maximum=MAX_RATE),
    _option("d3d9.presentInterval", "Presentation interval", "Overrides VSync. Use 0 for immediate or 1 for one refresh per frame.", "d7vk d3d8 d3d9 dxwrapper", kind="choice", choices=("0", "1", "2", "3", "4")),
    _option("d3d9.samplerAnisotropy", "Anisotropic filtering", "Overrides texture filtering from 1x through 16x.", "d7vk d3d8 d3d9 dxwrapper", kind="choice", choices=("1", "2", "4", "8", "16")),
    _option("d3d9.shaderModel", "Reported shader model", "Limits the shader model exposed to compatibility-sensitive games.", "d3d9", kind="choice", choices=("1", "2", "3")),
    _option("d3d9.floatEmulation", "Floating-point emulation", "Changes how DXVK emulates legacy floating-point behavior.", "d7vk d3d9", kind="choice", choices=("auto", "strict", "false")),

    # DXVK D3D10 and D3D11 options
    _option("dxgi.deferSurfaceCreation", "Defer swapchain creation", "Works around games that create their window or swapchain in an unusual order.", "dxvk"),
    _option("dxgi.syncInterval", "DXGI presentation interval", "Overrides the game's DXGI VSync interval.", "dxvk", kind="choice", choices=("0", "1", "2", "3", "4")),
    _option("dxgi.maxFrameLatency", "Maximum queued frames", "Limits how many frames DXGI may queue.", "dxvk", kind="int", minimum=1, maximum=16),
    _option("dxgi.maxFrameRate", "DXGI frame rate limit", "Caps frame presentation in DXGI games.", "dxvk", kind="int", minimum=0, maximum=MAX_RATE),
    _option("dxgi.enableHDR", "Expose HDR", "Exposes HDR color spaces to compatible DXGI games.", "dxvk"),
    _option("d3d11.disableMsaa", "Disable D3D11 MSAA", "Works around games with broken multisample rendering.", "dxvk"),
    _option("d3d11.maxFeatureLevel", "Maximum D3D11 feature level", "Limits the feature level reported to a game.", "dxvk", kind="choice", choices=("10_0", "10_1", "11_0", "11_1", "12_0", "12_1")),
    _option("d3d11.relaxedBarriers", "Relax resource barriers", "May improve performance in games with excessive synchronization.", "dxvk"),
    _option("d3d11.samplerAnisotropy", "D3D11 anisotropic filtering", "Overrides texture filtering from 1x through 16x.", "dxvk", kind="choice", choices=("1", "2", "4", "8", "16")),
    _option("dxvk.tearFree", "Tear-free presentation", "Forces tear-free presentation when the game does not manage it correctly.", "dxvk", kind="choice", choices=("Auto", "True", "False")),
    _option("dxvk.allowFse", "Allow exclusive fullscreen", "Lets DXVK request exclusive fullscreen where the window system supports it.", "dxvk"),
    _option("dxvk.hideIntegratedGraphics", "Hide integrated graphics", "Hides integrated adapters from games that choose the wrong GPU.", "dxvk"),
    _option("dxvk.numCompilerThreads", "Shader compiler threads", "Overrides the number of background shader compiler threads.", "d7vk dxwrapper d3d8 d3d9 dxvk", kind="int", minimum=0, maximum=256),

    # VKD3D-Proton reads a comma-separated VKD3D_CONFIG flag list.
    _option("vkd3d.single_queue", "Use one GPU queue", "Disables asynchronous compute and transfer queues for games with synchronization bugs.", "vkd3d", adapter="vkd3d_flag"),
    _option("vkd3d.no_upload_hvv", "Avoid host-visible VRAM uploads", "Reduces host-visible VRAM pressure at the cost of upload performance.", "vkd3d", adapter="vkd3d_flag"),
    _option("vkd3d.force_host_cached", "Force cached host memory", "Improves capture tools and some CPU reads but may reduce normal performance.", "vkd3d", adapter="vkd3d_flag"),
    _option("vkd3d.no_invariant_position", "Disable invariant-position workaround", "Turns off VKD3D's default invariant-position workaround.", "vkd3d", adapter="vkd3d_flag"),
    _option("vkd3d.nodxr", "Disable ray tracing", "Hides DirectX Raytracing from games that crash when it is available.", "vkd3d", adapter="vkd3d_flag"),
    _option("vkd3d.force_static_cbv", "Use static constant buffers", "Enables an unsafe NVIDIA optimization that helps a small number of games.", "vkd3d", adapter="vkd3d_flag"),

    # WineD3D OpenGL settings read through WINE_D3D_CONFIG.
    _option("wined3d.csmt", "Multithread WineD3D", "Runs WineD3D's command stream on a worker thread.", "opengl", adapter="wined3d"),
    _option("wined3d.shader_backend", "Shader backend", "Selects WineD3D's OpenGL shader translator.", "opengl", kind="choice", adapter="wined3d", choices=("glsl", "glsl-vkd3d")),
    _option("wined3d.strict_shader_math", "Strict shader math", "Uses stricter legacy shader arithmetic for compatibility.", "opengl", adapter="wined3d"),
    _option("wined3d.MultisampleTextures", "Multisample textures", "Enables multisampled textures in WineD3D.", "opengl", adapter="wined3d"),
    _option("wined3d.SampleCount", "Sample count", "Overrides the WineD3D multisample count.", "opengl", kind="choice", adapter="wined3d", choices=("2", "4", "8", "16")),
    _option("wined3d.MaxVersionGL", "Maximum OpenGL version", "Limits the OpenGL version exposed to WineD3D.", "opengl", kind="choice", adapter="wined3d", choices=("0x30002", "0x30003", "0x40000", "0x40001", "0x40002", "0x40003", "0x40004", "0x40005", "0x40006")),
    _option("wined3d.VideoMemorySize", "Reported video memory", "Overrides the video memory size reported to the game in megabytes.", "opengl", kind="int", adapter="wined3d", minimum=1),
    _option("wined3d.CheckFloatConstants", "Check float constants", "Checks shader float constants more strictly for older games.", "opengl", adapter="wined3d"),
    _option("wined3d.cb_access_map_w", "Map constant buffers for writing", "Uses mapped writes for WineD3D constant buffers.", "opengl", adapter="wined3d"),
    _option("wined3d.ffp_hlsl", "Use HLSL for fixed function shaders", "Uses WineD3D's HLSL path for fixed-function pipeline emulation.", "opengl", adapter="wined3d"),
    _option("wined3d.MaxShaderModelVS", "Maximum vertex shader model", "Limits the vertex shader model exposed to the game.", "opengl", kind="int", adapter="wined3d", minimum=0, maximum=6),
    _option("wined3d.MaxShaderModelHS", "Maximum hull shader model", "Limits the hull shader model exposed to the game.", "opengl", kind="int", adapter="wined3d", minimum=0, maximum=6),
    _option("wined3d.MaxShaderModelDS", "Maximum domain shader model", "Limits the domain shader model exposed to the game.", "opengl", kind="int", adapter="wined3d", minimum=0, maximum=6),
    _option("wined3d.MaxShaderModelGS", "Maximum geometry shader model", "Limits the geometry shader model exposed to the game.", "opengl", kind="int", adapter="wined3d", minimum=0, maximum=6),
    _option("wined3d.MaxShaderModelPS", "Maximum pixel shader model", "Limits the pixel shader model exposed to the game.", "opengl", kind="int", adapter="wined3d", minimum=0, maximum=6),
    _option("wined3d.MaxShaderModelCS", "Maximum compute shader model", "Limits the compute shader model exposed to the game.", "opengl", kind="int", adapter="wined3d", minimum=0, maximum=6),

    # DXVK's HUD. DXVK reads DXVK_HUD in place of any dxvk.hud line in a
    # configuration file, so these compose into that variable rather than into
    # dxvk.conf: WinSteam overrides the plain DXVK_HUD=1 with the elements
    # chosen here, and only when some were chosen. One output, no precedence
    # to lose. They appear once the DXVK_HUD switch is on, which is what makes
    # the override something the user asked for.
    _option("dxvk.hud.fps", "Frame rate", "Shows the current frame rate.", "d7vk dxwrapper d3d8 d3d9 dxvk", adapter="dxvk_hud", requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.frametimes", "Frame time graph", "Shows a frame time graph.", "d7vk dxwrapper d3d8 d3d9 dxvk", adapter="dxvk_hud", requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.gpuload", "GPU load", "Shows estimated GPU load. May be inaccurate.", "d7vk dxwrapper d3d8 d3d9 dxvk", adapter="dxvk_hud", requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.devinfo", "Device and driver", "Shows the name of the GPU and the driver version.", "d7vk dxwrapper d3d8 d3d9 dxvk", adapter="dxvk_hud", requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.version", "DXVK version", "Shows the DXVK version.", "d7vk dxwrapper d3d8 d3d9 dxvk", adapter="dxvk_hud", requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.api", "Feature level", "Shows the Direct3D feature level the game is using.", "d7vk dxwrapper d3d8 d3d9 dxvk", adapter="dxvk_hud", requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.compiler", "Shader compiler activity", "Shows shader compiler activity, which is what stutter during loading looks like.", "d7vk dxwrapper d3d8 d3d9 dxvk", adapter="dxvk_hud", requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.memory", "Video memory", "Shows the amount of device memory allocated and used.", "d7vk dxwrapper d3d8 d3d9 dxvk", adapter="dxvk_hud", requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.allocations", "Memory suballocation", "Shows detailed memory chunk suballocation info.", "d7vk dxwrapper d3d8 d3d9 dxvk", adapter="dxvk_hud", sarek_supported=False, requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.drawcalls", "Draw calls", "Shows the number of draw calls and render passes per frame.", "d7vk dxwrapper d3d8 d3d9 dxvk", adapter="dxvk_hud", requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.submissions", "Command buffer submissions", "Shows the number of command buffers submitted per frame.", "d7vk dxwrapper d3d8 d3d9 dxvk", adapter="dxvk_hud", requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.pipelines", "Pipeline count", "Shows the total number of graphics and compute pipelines.", "d7vk dxwrapper d3d8 d3d9 dxvk", adapter="dxvk_hud", requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.descriptors", "Descriptor pools", "Shows the number of descriptor pools and descriptor sets.", "d7vk dxwrapper d3d8 d3d9 dxvk", adapter="dxvk_hud", sarek_supported=False, requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.cs", "Worker thread statistics", "Shows DXVK's command stream worker thread statistics.", "d7vk dxwrapper d3d8 d3d9 dxvk", adapter="dxvk_hud", requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.samplers", "Sampler pairs", "Shows the current number of sampler pairs in use. DirectX 9 only.", "d7vk dxwrapper d3d8 d3d9", adapter="dxvk_hud", requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.swvp", "Software vertex processing", "Shows the vertex processing mode and the number of software vertex processing shaders. DirectX 9 only.", "d7vk dxwrapper d3d8 d3d9", adapter="dxvk_hud", sarek_supported=False, requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.scale", "HUD scale", "Scales the overlay by this factor.", "d7vk dxwrapper d3d8 d3d9 dxvk", kind="float", adapter="dxvk_hud", minimum=0.25, maximum=4.0, requires_any_environment=frozenset({"DXVK_HUD"})),
    _option("dxvk.hud.opacity", "HUD opacity", "Overlay opacity, with 1.0 fully opaque.", "d7vk dxwrapper d3d8 d3d9 dxvk", kind="float", adapter="dxvk_hud", minimum=0.1, maximum=1.0, requires_any_environment=frozenset({"DXVK_HUD"})),

    # vkBasalt reads its own vkBasalt.conf, so these are real configuration
    # rather than environment variables. Keys and accepted values were read
    # out of the shipped libvkbasalt.so.
    _option("vkbasalt.effects", "Effect chain", "Colon-separated effects to run, in order: cas, fxaa, smaa, dls, deband, lut.", VULKAN_LAYER_RENDERERS, kind="text", adapter="vkbasalt", requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.enableOnLaunch", "Start with effects on", "Applies the effect chain from the first frame instead of waiting for the toggle key.", VULKAN_LAYER_RENDERERS, adapter="vkbasalt", requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.toggleKey", "Toggle key", "Key that turns the effect chain on and off in game. vkBasalt uses Home when this is unset.", VULKAN_LAYER_RENDERERS, kind="text", adapter="vkbasalt", requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.casSharpness", "CAS sharpness", "Contrast Adaptive Sharpening strength, from 0 for none to 1 for maximum.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vkbasalt", minimum=0, maximum=1, requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.dlsSharpness", "Denoised luma sharpness", "Sharpening strength of the denoised luma sharpener.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vkbasalt", minimum=0, maximum=1, requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.dlsDenoise", "Denoised luma denoising", "Denoising strength paired with the luma sharpener.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vkbasalt", minimum=0, maximum=1, requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.fxaaQualitySubpix", "FXAA subpixel quality", "How much subpixel aliasing FXAA removes. Higher values soften the image.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vkbasalt", minimum=0, maximum=1, requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.fxaaQualityEdgeThreshold", "FXAA edge threshold", "Minimum local contrast before FXAA treats a pixel as an edge.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vkbasalt", minimum=0, maximum=1, requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.smaaEdgeDetection", "SMAA edge detection", "Whether SMAA finds edges by luminance or by colour.", VULKAN_LAYER_RENDERERS, kind="choice", adapter="vkbasalt", choices=("luma", "color"), requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.smaaThreshold", "SMAA threshold", "Contrast an edge needs before SMAA smooths it.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vkbasalt", minimum=0, maximum=1, requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.fxaaQualityEdgeThresholdMin", "FXAA dark-region floor", "Luminance below which FXAA ignores an edge entirely, which keeps it off very dark areas.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vkbasalt", minimum=0, maximum=1, requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.smaaMaxSearchSteps", "SMAA search steps", "How far SMAA follows an edge when building its blend weights.", VULKAN_LAYER_RENDERERS, kind="int", adapter="vkbasalt", minimum=0, maximum=112, requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.smaaMaxSearchStepsDiag", "SMAA diagonal search steps", "How far SMAA follows a diagonal edge. Separate from the straight-edge search and usually set lower.", VULKAN_LAYER_RENDERERS, kind="int", adapter="vkbasalt", minimum=0, maximum=20, requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.smaaCornerRounding", "SMAA corner rounding", "How strongly SMAA rounds sharp corners.", VULKAN_LAYER_RENDERERS, kind="int", adapter="vkbasalt", minimum=0, maximum=100, requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.debandIterations", "Deband iterations", "Number of debanding passes over each frame.", VULKAN_LAYER_RENDERERS, kind="int", adapter="vkbasalt", minimum=1, maximum=16, requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.debandAvgdiff", "Deband average difference", "Average difference threshold that counts as banding.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vkbasalt", minimum=0, requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.debandMaxdiff", "Deband maximum difference", "Largest difference the debander will smooth.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vkbasalt", minimum=0, requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.debandMiddiff", "Deband middle difference", "Midpoint difference threshold used by the debander.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vkbasalt", minimum=0, requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.lutFile", "Colour lookup table", "Path inside the prefix to a .png or .CUBE lookup table for the lut effect.", VULKAN_LAYER_RENDERERS, kind="text", adapter="vkbasalt", requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.lutSize", "Lookup table size", "Edge length of a cubic lookup table, when it cannot be derived from the file.", VULKAN_LAYER_RENDERERS, kind="int", adapter="vkbasalt", minimum=2, maximum=256, requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.depthCapture", "Capture depth buffer", "Exposes the depth buffer to ReShade effects that need it.", VULKAN_LAYER_RENDERERS, adapter="vkbasalt", requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.reshadeTexturePath", "ReShade texture path", "Directory vkBasalt searches for ReShade textures.", VULKAN_LAYER_RENDERERS, kind="text", adapter="vkbasalt", requires_any_environment=frozenset({"ENABLE_VKBASALT"})),
    _option("vkbasalt.reshadeIncludePath", "ReShade include path", "Directory vkBasalt searches for ReShade includes.", VULKAN_LAYER_RENDERERS, kind="text", adapter="vkbasalt", requires_any_environment=frozenset({"ENABLE_VKBASALT"})),

    # OptiScaler keeps its settings in OptiScaler.ini inside the prefix.
    # protonfixes rewrites that file from PROTON_OPTISCALER_CONFIG and ignores
    # any option the shipped ini does not already contain, so these are the
    # curated few rather than the whole file.
    _option("optiscaler.Upscalers.Dx11Upscaler", "DirectX 11 upscaler", "Upscaler OptiScaler substitutes for a DirectX 11 game.", "dxvk", kind="choice", adapter="optiscaler", choices=("auto", "fsr22", "fsr31", "xess", "xess_12", "fsr21_12", "fsr22_12", "ffx_12", "dlss"), requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),
    _option("optiscaler.Upscalers.Dx12Upscaler", "DirectX 12 upscaler", "Upscaler OptiScaler substitutes for a DirectX 12 game.", "vkd3d", kind="choice", adapter="optiscaler", choices=("auto", "xess", "fsr21", "fsr22", "ffx", "dlss"), requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),
    _option("optiscaler.Upscalers.VulkanUpscaler", "Vulkan upscaler", "Upscaler OptiScaler substitutes for a native Vulkan game.", "vulkan", kind="choice", adapter="optiscaler", choices=("auto", "fsr21", "fsr22", "ffx", "xess", "fsr21_12", "ffx_12", "dlss"), requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),
    _option("optiscaler.FrameGen.Enabled", "Frame generation", "Turns OptiScaler's frame generation on.", "dxvk vkd3d", adapter="optiscaler", requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),
    _option("optiscaler.FrameGen.FGInput", "Frame generation input", "Which frame generation interface the game is allowed to call.", "dxvk vkd3d", kind="choice", adapter="optiscaler", choices=("auto", "nofg", "dlssg", "nvngxfg", "fsrfg", "upscaler", "fsrfg30"), requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),
    _option("optiscaler.FrameGen.FGOutput", "Frame generation output", "Which frame generator actually produces the extra frames.", "dxvk vkd3d", kind="choice", adapter="optiscaler", choices=("auto", "nofg", "fsrfg", "xefg", "dlssg"), requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),
    _option("optiscaler.FrameGen.FGNvngxReplacement", "Frame generation backend for NVNGX", "Which implementation answers a game that asks for DLSS frame generation through NVNGX. Nukems and Arturs are community backends, FFX is AMD's, and Combo picks per call.", "dxvk vkd3d", kind="choice", adapter="optiscaler", choices=("auto", "None", "Nukems", "Arturs", "FFX", "Combo"), requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),
    _option("optiscaler.Sharpness.Shader", "Sharpening filter", "Which sharpening shader runs after upscaling. rcas is AMD's contrast-adaptive filter, da and lcda are the directional variants.", "dxvk vkd3d vulkan", kind="choice", adapter="optiscaler", choices=("auto", "rcas", "da", "lcda"), requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),
    _option("optiscaler.OutputScaling.Downscaler", "Downscaling filter", "Filter used to bring the oversampled image back to the output resolution: 0 FSR1, 1 bicubic, 2 Catmull-Rom, 3 Lanczos2, 4 Lanczos3, 5 Kaiser2, 6 Kaiser3, 7 MAGIC.", "dxvk vkd3d vulkan", kind="choice", adapter="optiscaler", choices=("auto", "0", "1", "2", "3", "4", "5", "6", "7"), requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),
    _option("optiscaler.Menu.Scale", "Menu scale", "Size of OptiScaler's own overlay, from 0.5 to 2. It drops below 1 by itself under 900p.", "dxvk vkd3d vulkan", kind="float", adapter="optiscaler", minimum=0.5, maximum=2.0, requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),
    _option("optiscaler.Sharpness.OverrideSharpness", "Override sharpness", "Ignores the game's sharpness setting and uses the value below.", "dxvk vkd3d", adapter="optiscaler", requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),
    _option("optiscaler.Sharpness.Sharpness", "Sharpness", "Sharpening applied after upscaling.", "dxvk vkd3d", kind="float", adapter="optiscaler", minimum=0, maximum=1.3, requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),
    _option("optiscaler.OutputScaling.Enabled", "Output scaling", "Renders above the game's output resolution and scales back down.", "dxvk vkd3d", adapter="optiscaler", requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),
    _option("optiscaler.OutputScaling.Multiplier", "Output scaling factor", "How far above the output resolution OptiScaler renders.", "dxvk vkd3d", kind="float", adapter="optiscaler", minimum=0.5, maximum=3.0, requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),
    _option("optiscaler.Menu.OverlayMenu", "In-game menu", "Draws OptiScaler's own settings overlay.", "dxvk vkd3d", adapter="optiscaler", requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),
    _option("optiscaler.Menu.ShortcutKey", "Menu shortcut key", "Virtual key code that opens the overlay, such as 0x2D for Insert.", "dxvk vkd3d", kind="text", adapter="optiscaler", requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),
    _option("optiscaler.Menu.ShowFps", "Show frame rate", "Draws OptiScaler's frame rate counter.", "dxvk vkd3d", adapter="optiscaler", requires_any_environment=frozenset({"PROTON_USE_OPTISCALER"})),


    # vkSumi, a Vulkan colour grading layer configured only through its own file.
    _option("vksumi.enabled", "Apply the colour grading", "Turns the grade itself on. vkSumi stays loaded either way, so this is the in-file on switch rather than the layer switch.", VULKAN_LAYER_RENDERERS, adapter="vksumi", requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.toggle_keys", "Toggle key combination", "X11 keysym names joined with +, such as Shift_R+F9, pressed while the game window has focus. X11 and XWayland only: a game on the native Wayland driver cannot receive it, so use the display backend setting or a compositor keybind instead.", VULKAN_LAYER_RENDERERS, kind="text", adapter="vksumi", requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.brightness", "Brightness", "Overall lightness, from -1 for darkest to 1 for brightest. 0 leaves it alone.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vksumi", minimum=-1, maximum=1, requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.contrast", "Contrast", "Separation between light and dark, from -1 to 1. 0 leaves it alone.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vksumi", minimum=-1, maximum=1, requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.exposure", "Exposure", "Stops of exposure, so the multiplier is 2 to this power. Roughly -3 to 3.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vksumi", minimum=-3, maximum=3, requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.gamma", "Gamma", "Midtone weighting from -1 to 1. Positive brightens the midtones without moving black or white.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vksumi", minimum=-1, maximum=1, requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.saturation", "Saturation", "Colour intensity from -1 to 1, where -1 is greyscale.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vksumi", minimum=-1, maximum=1, requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.vibrance", "Vibrance", "Saturation that leaves already-saturated colours alone, from -1 to 1. Gentler than saturation on skin tones.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vksumi", minimum=-1, maximum=1, requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.hue_deg", "Hue rotation", "Rotates every colour around the wheel, in degrees from -180 to 180.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vksumi", minimum=-180, maximum=180, requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.temperature", "Colour temperature", "Positive is warmer, negative is cooler.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vksumi", requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.tint", "Tint", "Positive is magenta, negative is green. The axis at right angles to temperature.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vksumi", requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.red_gain", "Red gain", "Gain on the red channel alone.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vksumi", requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.green_gain", "Green gain", "Gain on the green channel alone.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vksumi", requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.blue_gain", "Blue gain", "Gain on the blue channel alone.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vksumi", requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.shadows", "Shadows", "Lifts or lowers the darkest third of the range.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vksumi", requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.midtones", "Midtones", "Lifts or lowers the middle third of the range.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vksumi", requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.highlights", "Highlights", "Lifts or lowers the brightest third of the range.", VULKAN_LAYER_RENDERERS, kind="float", adapter="vksumi", requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.censor0", "Privacy censor region", "Covers one rectangle of the screen, for hiding an account name or friend code in a screenshot. Written as x, y, w, h, shape, mode, strength, feather with x and y the centre and w and h half-sizes, all 0 to 1 across the screen; shape is rect or ellipse and mode is pixelate, blur or fill. It stays on even when the grade is toggled off.", VULKAN_LAYER_RENDERERS, kind="text", adapter="vksumi", requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
    _option("vksumi.censor1", "Second privacy censor region", "A second region in the same format as the first.", VULKAN_LAYER_RENDERERS, kind="text", adapter="vksumi", requires_any_environment=frozenset({"ENABLE_VKSUMI"})),
)


def _names(text):
    return frozenset(text.split())


DXWRAPPER_BOOL_SECTIONS = {
    "General": _names("WaitForProcess DisableLogging"),
    "Compatibility": _names("""
        D3d9to9Ex DisableHighDPIScaling DisableGameUX DisableGDIGammaRamp
        EnableOpenDialogHook FixPerfCounterUptime ForceTermination
        HandleExceptions EnableDumpFileCreation ResetScreenRes
    """),
    "ddraw": _names("""
        DdrawUseDirect3D9Caps DdrawResolutionHack DirectShowEmulation
    """),
    "Dd7to9": _names("""
        DdrawAutoFrameSkip DdrawFillSurfaceColor DdrawEmulateSurface
        DdrawEmulateLock DdrawUseShadowSurface DdrawKeepAllInterfaceCache
        DdrawDisableDirect3DCaps DdrawAllowMultiSampling
        DdrawForceMipMapAutoGen DdrawNoDrawBufferSysLock
        DdrawNoMultiThreaded DdrawAlternatePixelCenter DdrawClampVertexZDepth
        DdrawVertexLockDiscard DdrawFlipFillColor DdrawEnableByteAlignment
        DdrawFixByteAlignment DdrawIntroVideoFix DdrawFilterActivateApp
        DdrawRemoveScanlines DdrawRemoveInterlacing DdrawReadFromGDI
        DdrawWriteToGDI DdrawEnableMouseHook DdrawLimitTextureFormats
        DdrawLimitDisplayModeCount DdrawLinearTextureFilter
        DdrawUseNativeResolution DdrawIntegerScalingClamp
        DdrawMaintainAspectRatio
    """),
    "d3d9": _names("""
        AnisotropicFiltering AntiAliasing EnableMultisamplingATOC
        CacheClipPlane EnvironmentCubeMapFix ForceMipMapAutoGen
        LimitStateBlocks ForceSingleBeginEndScene EnableVSync ForceVsyncMode
        ShowFPSCounter LimitDisplayModeCount EnableWindowMode WindowModeBorder
        WindowModeGammaShader SetInitialWindowPosition FullscreenWindowMode
        HideWindowFocusChanges ForceExclusiveFullscreen
        ForceMixedVertexProcessing ForceSystemMemVertexCache
        UseShadowBackbuffer FlipEx EnableImgui SetSwapEffectShim
        DisableMaxWindowedMode
    """),
    "FullScreen": _names("""
        FullScreen ForceWindowResize SendAltEnter WaitForWindowChanges
        SetFullScreenLayer
    """),
}

DXWRAPPER_NUMERIC_OPTIONS: dict[
    str, tuple[OptionKind, float | None, float | None]
] = {
    "Compatibility.SingleProcAffinity": ("int", 0, 256),
    "Compatibility.WinVersionLieSP": ("int", 0, 5),
    "ddraw.DdrawOverrideBitMode": ("choice", None, None),
    "Dd7to9.DdrawExtraEmulationSize": ("int", 0, 10000),
    "Dd7to9.DdrawCustomWidth": ("int", 1, 16384),
    "Dd7to9.DdrawCustomHeight": ("int", 1, 16384),
    "Dd7to9.DdrawClippedWidth": ("int", 1, 16384),
    "Dd7to9.DdrawClippedHeight": ("int", 1, 16384),
    "Dd7to9.DdrawOverrideWidth": ("int", 1, 16384),
    "Dd7to9.DdrawOverrideHeight": ("int", 1, 16384),
    "Dd7to9.DdrawOverrideStencilFormat": ("int", 0, 255),
    "d3d9.DepthBiasFactor": ("float", None, None),
    "d3d9.DepthBiasDropOffValue": ("float", None, None),
    "d3d9.OverrideRefreshRate": ("int", 0, MAX_RATE),
    "d3d9.CustomDisplayWidth": ("int", 1, 16384),
    "d3d9.CustomDisplayHeight": ("int", 1, 16384),
    "d3d9.LimitPerFrameFPS": ("float", 0, MAX_RATE),
    "d3d9.InitialWindowPositionLeft": ("int", -16384, 16384),
    "d3d9.InitialWindowPositionTop": ("int", -16384, 16384),
    "d3d9.OverrideStencilFormat": ("int", 0, 255),
    "d3d9.SetPOW2Caps": ("int", 0, 4),
    "d3d9.GraphicsHybridAdapter": ("int", 0, 16),
    "FullScreen.LoopSleepTime": ("int", 0, 10000),
    "FullScreen.WindowSleepTime": ("int", 0, 10000),
}

DXWRAPPER_TEXT_OPTIONS = _names("""
Compatibility.WinVersionLie FullScreen.SetNamedLayer
FullScreen.IgnoreWindowName
""")

DXWRAPPER_DESCRIPTIONS = {
    "General.DisableLogging": (
        "Stops dxwrapper from writing diagnostic logs. Leave this off while "
        "troubleshooting."
    ),
    "General.WaitForProcess": (
        "Pauses game startup until the process launched by dxwrapper exits."
    ),
    "Compatibility.DisableGDIGammaRamp": (
        "Prevents the game from changing the desktop gamma ramp through GDI."
    ),
    "Compatibility.DisableGameUX": (
        "Turns off legacy Windows Game Explorer integration that can interfere "
        "with older games."
    ),
    "Compatibility.DisableHighDPIScaling": (
        "Stops Windows DPI scaling from changing the game's requested window "
        "size."
    ),
    "Compatibility.EnableDumpFileCreation": (
        "Creates a crash dump when dxwrapper captures an exception, which can "
        "help diagnose a failed launch."
    ),
    "Compatibility.EnableOpenDialogHook": (
        "Adjusts incompatible file-open dialogs used by some older games."
    ),
    "Compatibility.FixPerfCounterUptime": (
        "Corrects the uptime value returned by the performance counter to old "
        "games."
    ),
    "Compatibility.ForceTermination": (
        "Forces the wrapped game process to terminate when normal shutdown "
        "leaves it running."
    ),
    "Compatibility.HandleExceptions": (
        "Lets dxwrapper handle selected game exceptions instead of passing "
        "them directly to Windows."
    ),
    "Compatibility.ResetScreenRes": (
        "Restores the desktop display mode after the game changes the screen "
        "resolution."
    ),
    "Compatibility.SingleProcAffinity": (
        "Selects the processor affinity mask used by the wrapped game process."
    ),
    "Compatibility.WinVersionLieSP": (
        "Reports a selected Windows service-pack version to games that check it."
    ),
    "Compatibility.D3d9to9Ex": (
        "Uses Direct3D 9Ex to improve lost-surface handling after Alt+Tab."
    ),
    "ddraw.DdrawResolutionHack": (
        "Removes DirectDraw's old 2K resolution limit so supported higher "
        "modes can be used."
    ),
    "ddraw.DdrawUseDirect3D9Caps": (
        "Reports Direct3D 9 capabilities to DirectDraw instead of its legacy "
        "capability set."
    ),
    "ddraw.DirectShowEmulation": (
        "Hooks DirectShow calls to bypass video playback that prevents a game "
        "from starting."
    ),
    "ddraw.DdrawOverrideBitMode": (
        "Reports the selected color depth to the game for legacy DirectDraw "
        "surfaces."
    ),
    "Dd7to9.DdrawAllowMultiSampling": (
        "Allows multisample antialiasing during DirectDraw-to-Direct3D 9 "
        "conversion."
    ),
    "Dd7to9.DdrawAlternatePixelCenter": (
        "Uses alternate pixel-center coordinates to correct texture or sprite "
        "alignment. This option is inactive in some dxwrapper builds."
    ),
    "Dd7to9.DdrawAutoFrameSkip": (
        "Skips redundant updates within one frame when vertical sync causes "
        "slowdowns."
    ),
    "Dd7to9.DdrawClampVertexZDepth": (
        "Clamps legacy vertex depth values to avoid invalid depth output."
    ),
    "Dd7to9.DdrawDisableDirect3DCaps": (
        "Hides converted 3D capabilities so a game can fall back to software "
        "rendering."
    ),
    "Dd7to9.DdrawEmulateLock": (
        "Emulates legacy surface locks for games that depend on old lock "
        "behavior."
    ),
    "Dd7to9.DdrawEnableByteAlignment": (
        "Enables byte-aligned surface handling for games with unaligned data."
    ),
    "Dd7to9.DdrawEnableMouseHook": (
        "Keeps the mouse cursor inside the game window while it is running."
    ),
    "Dd7to9.DdrawFillSurfaceColor": (
        "Fills newly created surfaces with a visible color to expose surfaces "
        "that the game leaves blank."
    ),
    "Dd7to9.DdrawFilterActivateApp": (
        "Filters application-activation events to reduce focus changes during "
        "legacy presentation."
    ),
    "Dd7to9.DdrawFixByteAlignment": (
        "Corrects byte alignment when reading or writing legacy surfaces."
    ),
    "Dd7to9.DdrawFlipFillColor": (
        "Fills a surface with the configured color when it is flipped."
    ),
    "Dd7to9.DdrawForceMipMapAutoGen": (
        "Forces mipmap generation for textures that do not request it "
        "correctly."
    ),
    "Dd7to9.DdrawIntroVideoFix": (
        "Adjusts intro-video surface handling for games with broken opening "
        "videos."
    ),
    "Dd7to9.DdrawKeepAllInterfaceCache": (
        "Keeps DirectDraw interface objects cached to prevent invalid reuse."
    ),
    "Dd7to9.DdrawLimitDisplayModeCount": (
        "Limits the display modes reported to the game to avoid invalid or "
        "crashing choices."
    ),
    "Dd7to9.DdrawLimitTextureFormats": (
        "Reports a smaller set of texture formats for games that reject modern "
        "formats."
    ),
    "Dd7to9.DdrawLinearTextureFilter": (
        "Uses linear filtering instead of blocky nearest-neighbor filtering "
        "for converted textures."
    ),
    "Dd7to9.DdrawNoDrawBufferSysLock": (
        "Avoids system-memory locks on draw buffers that can stall rendering."
    ),
    "Dd7to9.DdrawNoMultiThreaded": (
        "Disables multithreaded DirectDraw access for games that are unsafe "
        "with concurrent calls."
    ),
    "Dd7to9.DdrawReadFromGDI": (
        "Copies pixels from GDI surfaces when a mixed GDI and DirectDraw game "
        "reads them."
    ),
    "Dd7to9.DdrawRemoveInterlacing": (
        "Removes interlaced output from legacy video surfaces."
    ),
    "Dd7to9.DdrawRemoveScanlines": (
        "Removes scanline effects from legacy output."
    ),
    "Dd7to9.DdrawUseShadowSurface": (
        "Uses an intermediate surface to keep CPU and GPU copies synchronized."
    ),
    "Dd7to9.DdrawVertexLockDiscard": (
        "Uses discard-style vertex locking to avoid waiting for old buffer "
        "contents."
    ),
    "Dd7to9.DdrawWriteToGDI": (
        "Copies converted frames into GDI surfaces for mixed GDI and DirectDraw "
        "games."
    ),
    "Dd7to9.DdrawEmulateSurface": (
        "Preserves legacy surface memory for games that fail after Alt+Tab."
    ),
    "Dd7to9.DdrawCustomWidth": (
        "Adds this width to the resolutions the game can select. Set the "
        "matching custom height and limit display modes."
    ),
    "Dd7to9.DdrawCustomHeight": (
        "Adds this height to the resolutions the game can select. Set the "
        "matching custom width and limit display modes."
    ),
    "Dd7to9.DdrawOverrideWidth": (
        "Scales the game output to this width. Set the matching override height."
    ),
    "Dd7to9.DdrawOverrideHeight": (
        "Scales the game output to this height. Set the matching override width."
    ),
    "Dd7to9.DdrawUseNativeResolution": (
        "Scales the game output to the monitor's current resolution."
    ),
    "Dd7to9.DdrawIntegerScalingClamp": (
        "Uses whole-number scaling and adds borders where needed."
    ),
    "Dd7to9.DdrawMaintainAspectRatio": (
        "Preserves the game's aspect ratio and adds borders where needed."
    ),
    "Dd7to9.DdrawExtraEmulationSize": (
        "Allocates extra emulated surface memory when a game needs more than "
        "the reported amount."
    ),
    "Dd7to9.DdrawClippedWidth": (
        "Clips the converted output to this width. Content beyond it is cut "
        "off."
    ),
    "Dd7to9.DdrawClippedHeight": (
        "Clips the converted output to this height. Content beyond it is cut "
        "off."
    ),
    "Dd7to9.DdrawOverrideStencilFormat": (
        "Selects the Direct3D 9 depth and stencil format used during conversion."
    ),
    "d3d9.EnableWindowMode": "Runs the converted Direct3D 9 output in a window.",
    "d3d9.FullscreenWindowMode": (
        "Uses a borderless fullscreen window instead of exclusive fullscreen."
    ),
    "d3d9.ForceExclusiveFullscreen": (
        "Forces exclusive fullscreen and cannot be combined with window modes."
    ),
    "d3d9.AnisotropicFiltering": (
        "Enables Direct3D 9 anisotropic filtering at the selected level."
    ),
    "d3d9.AntiAliasing": (
        "Enables Direct3D 9 multisample antialiasing at the selected level. "
        "Some games may show artifacts."
    ),
    "d3d9.CacheClipPlane": (
        "Caches clip-plane state to work around driver and Windows rendering "
        "regressions."
    ),
    "d3d9.DisableMaxWindowedMode": (
        "Stops DirectDraw and Direct3D from exposing maximum windowed mode."
    ),
    "d3d9.EnableImgui": (
        "Shows dxwrapper's diagnostic ImGui overlay on the game window."
    ),
    "d3d9.EnableMultisamplingATOC": (
        "Enables alpha-to-coverage with multisampling for foliage and other "
        "transparent surfaces."
    ),
    "d3d9.EnableVSync": "Enables vertical sync for the converted renderer.",
    "d3d9.EnvironmentCubeMapFix": (
        "Corrects environment cube maps that render with incorrect faces or "
        "coordinates."
    ),
    "d3d9.FlipEx": "Uses flip-ex presentation for the Direct3D 9 window.",
    "d3d9.ForceMipMapAutoGen": (
        "Forces automatic mipmap generation for textures that need it."
    ),
    "d3d9.ForceMixedVertexProcessing": (
        "Uses mixed hardware and software vertex processing instead of software "
        "processing alone."
    ),
    "d3d9.ForceSingleBeginEndScene": (
        "Skips extra BeginScene and EndScene calls so each frame has one valid "
        "pair."
    ),
    "d3d9.ForceSystemMemVertexCache": (
        "Stores vertex buffers in system memory for games that cannot use GPU "
        "vertex memory reliably."
    ),
    "d3d9.ForceVsyncMode": (
        "Forces dxwrapper's vertical-sync behavior instead of the game's "
        "request."
    ),
    "d3d9.HideWindowFocusChanges": (
        "Suppresses focus transitions while the game window changes state."
    ),
    "d3d9.LimitDisplayModeCount": (
        "Limits the display modes reported to the game to avoid invalid choices."
    ),
    "d3d9.LimitStateBlocks": (
        "Releases stale state blocks to prevent memory growth in games that "
        "create them every frame."
    ),
    "d3d9.SetInitialWindowPosition": (
        "Moves the game window to the configured starting coordinates."
    ),
    "d3d9.SetSwapEffectShim": (
        "Uses the compatibility swap effect expected by converted DirectDraw "
        "and Direct3D 8 games."
    ),
    "d3d9.ShowFPSCounter": "Draws an FPS counter on the game window.",
    "d3d9.UseShadowBackbuffer": (
        "Uses an intermediate back buffer for games with invalid back-buffer "
        "access."
    ),
    "d3d9.WindowModeBorder": (
        "Keeps a normal window border when forced window mode is enabled."
    ),
    "d3d9.WindowModeGammaShader": (
        "Applies gamma with a shader instead of changing the desktop gamma "
        "control."
    ),
    "d3d9.DepthBiasFactor": (
        "Adjusts polygon depth bias to reduce z-fighting between nearby surfaces."
    ),
    "d3d9.DepthBiasDropOffValue": (
        "Controls the depth at which the polygon depth bias stops applying."
    ),
    "d3d9.OverrideRefreshRate": (
        "Reports this refresh rate to the game instead of the display's default."
    ),
    "d3d9.CustomDisplayWidth": (
        "Adds this width to the Direct3D 9 display modes available to the game."
    ),
    "d3d9.CustomDisplayHeight": (
        "Adds this height to the Direct3D 9 display modes available to the game."
    ),
    "d3d9.LimitPerFrameFPS": (
        "Caps the converted Direct3D 9 frame rate on every frame."
    ),
    "d3d9.InitialWindowPositionLeft": (
        "Sets the starting horizontal position of the game window."
    ),
    "d3d9.InitialWindowPositionTop": (
        "Sets the starting vertical position of the game window."
    ),
    "d3d9.OverrideStencilFormat": (
        "Selects the Direct3D 9 depth and stencil format used by the game."
    ),
    "d3d9.SetPOW2Caps": (
        "Controls which power-of-two texture capability flags the game sees."
    ),
    "d3d9.GraphicsHybridAdapter": (
        "Selects the graphics adapter used on systems with hybrid GPUs."
    ),
    "FullScreen.FullScreen": (
        "Makes the main game window fill the screen and updates the display "
        "resolution to match it."
    ),
    "FullScreen.ForceWindowResize": (
        "Allows dxwrapper to resize the game window or display to the requested "
        "fullscreen dimensions."
    ),
    "FullScreen.SendAltEnter": (
        "Sends Alt+Enter when the game window does not fill the screen."
    ),
    "FullScreen.SetFullScreenLayer": (
        "Selects which window layer dxwrapper treats as the fullscreen game."
    ),
    "FullScreen.WaitForWindowChanges": (
        "Waits for resize and window-state updates to finish before continuing."
    ),
    "FullScreen.LoopSleepTime": (
        "Sets the delay between fullscreen window checks in milliseconds."
    ),
    "FullScreen.WindowSleepTime": (
        "Sets the delay for window and display updates in milliseconds."
    ),
    "FullScreen.IgnoreWindowName": (
        "Excludes matching window classes from fullscreen handling."
    ),
    "FullScreen.SetNamedLayer": (
        "Selects a matching named window layer for fullscreen handling."
    ),
    "Compatibility.WinVersionLie": (
        "Reports a selected older Windows version to the game for compatibility "
        "checks."
    ),
}

DXWRAPPER_LABELS = {
    "Compatibility.D3d9to9Ex": "Use Direct3D 9Ex",
    "ddraw.DdrawResolutionHack": "Enable DirectDraw resolution overrides",
    "ddraw.DdrawUseDirect3D9Caps": "Use Direct3D 9 capabilities",
}


def _dxwrapper_label(section: str, name: str) -> str:
    override = DXWRAPPER_LABELS.get(f"{section}.{name}")
    if override:
        return override
    words = name.replace("Ddraw", "DirectDraw")
    words = words.replace("D3d9", "Direct3D 9")
    words = words.replace("Direct3D9", "Direct3D 9")
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", words)
    words = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", words)
    return words.replace("Direct Draw", "DirectDraw").replace(
        "Direct3 D", "Direct3D"
    )


def _dxwrapper_option(
    section: str,
    name: str,
    kind: OptionKind = "bool",
    minimum: float | None = None,
    maximum: float | None = None,
) -> RendererOption:
    choices: tuple[str, ...] = ()
    if name == "DdrawOverrideBitMode":
        choices = ("8", "16", "24", "32")
    elif name == "WinVersionLie":
        kind = "choice"
        choices = ("off", "95", "nt4", "98", "2000", "xp")
    return _option(
        f"dxwrapper.{section}.{name}",
        _dxwrapper_label(section, name),
        DXWRAPPER_DESCRIPTIONS.get(
            f"{section}.{name}",
            f"Changes how {_dxwrapper_label(section, name).lower()} is "
            "handled for compatibility with older games.",
        ),
        "dxwrapper",
        kind=kind,
        adapter="dxwrapper",
        choices=choices,
        minimum=minimum,
        maximum=maximum,
    )


RENDERER_OPTIONS += tuple(
    _dxwrapper_option(section, name)
    for section, names in DXWRAPPER_BOOL_SECTIONS.items()
    for name in sorted(names)
)
RENDERER_OPTIONS += tuple(
    _dxwrapper_option(section, name, kind, minimum, maximum)
    for dotted, (kind, minimum, maximum) in DXWRAPPER_NUMERIC_OPTIONS.items()
    for section, name in (dotted.split(".", 1),)
)
RENDERER_OPTIONS += tuple(
    _dxwrapper_option(section, name, "text")
    for dotted in sorted(DXWRAPPER_TEXT_OPTIONS)
    for section, name in (dotted.split(".", 1),)
)


SOURCE_BOOL_KEYS = _names("""
d3d11.clampNegativeLodBias d3d11.constantBufferRangeCheck d3d11.dcSingleUseMode d3d11.disableDirectImageMapping d3d11.disableMsaa
d3d11.enableContextLock d3d11.enableRtOutputNanFixup d3d11.exposeDriverCommandLists d3d11.floatControls d3d11.forceComputeLdsBarriers
d3d11.forceComputeUavBarriers d3d11.forceSampleRateShading d3d11.forceTgsmBarriers d3d11.ignoreGraphicsBarriers d3d11.invariantPosition
d3d11.relaxedBarriers d3d11.relaxedGraphicsBarriers d3d11.reproducibleCommandStream d3d11.zeroInitWorkgroupMemory d3d8.batching
d3d8.forceLegacyDiscard d3d8.placeP8InScratch d3d8.shadowPerspectiveDivide d3d8.textureUAFGuard d3d9.allowDirectBufferMapping
d3d9.allowDiscard d3d9.allowDoNotWait d3d9.alphaTestWiggleRoom d3d9.cachedDynamicBuffers d3d9.cachedWriteOnlyBuffers
d3d9.clampNegativeLodBias d3d9.countLosableResources d3d9.deferSurfaceCreation d3d9.deviceLossOnFocusLoss d3d9.disableA8RT
d3d9.dpiAware d3d9.enableDialogMode d3d9.enumerateByDisplays d3d9.evictManagedOnUnlock d3d9.extraFrontbuffer
d3d9.forceDrawTimeBufferUpload d3d9.forceSampleRateShading d3d9.forceSamplerTypeSpecConstants d3d9.ignoreDefaultBufferLockRange d3d9.invariantPosition
d3d9.lenientClear d3d9.longMad d3d9.memoryTrackTest d3d9.modeCountCompatibility d3d9.noExplicitFrontBuffer
d3d9.reproducibleCommandStream d3d9.seamlessCubes d3d9.strictConstantCopies d3d9.strictPow d3d9.supportCubeDepthFormats
d3d9.ffUbershaderFS d3d9.ffUbershaderVS d3d9.supportD32 d3d9.supportDFFormats d3d9.supportVCache d3d9.supportX4R4G4B4 d3d9.useD32forD24
ddraw.apitraceMode ddraw.autoGenMipMaps ddraw.backBufferResize ddraw.colorKeyMasking ddraw.cpuProcessVertices
ddraw.deviceResourceSharing ddraw.emulateFrontBuffer ddraw.forceDCForwarding ddraw.forceLegacyDiscard ddraw.forceLegacyPresent
ddraw.forceMultiThreaded ddraw.forceRTFlip ddraw.forceSWVP ddraw.ignoreGammaRamp ddraw.legacyDeviceNames
ddraw.managedVertexBuffers ddraw.mask8BitModes ddraw.nonLocalVideoMemory ddraw.robustTextureLifeCycle ddraw.support32BitDepth
ddraw.supportD16 ddraw.supportR3G3B2 ddraw.useD16forD24X8 ddraw.useD24X8forD32 ddraw.viewportZCorrection
dxgi.deferSurfaceCreation dxgi.emulateUMA dxgi.enableDummyCompositionSwapchain dxgi.enableHDR dxgi.enableUe4Workarounds
dxgi.nvapiHack dxvk.allowFse dxvk.enableDebugUtils dxvk.enableDescriptorUpdateTemplates dxvk.enableDyasync
dxvk.enableImplicitResolves dxvk.enableNvRawAccessChains dxvk.enableStateCache dxvk.enableUnifiedImageLayouts dxvk.hideIntegratedGraphics dxvk.lowLatencyAllowCpuFramesOverlap
dxvk.zeroMappedMemory
""")
SOURCE_TRISTATE_KEYS = _names("""
d3d9.deviceLocalConstantBuffers d3d9.generalHazards d3d9.hideAmdGpu d3d9.hideIntelGpu d3d9.hideNvidiaGpu
d3d9.hideNvkGpu d3d9.tearFree d3d9.useFP16 dxgi.hideAmdGpu dxgi.hideIntelGpu
dxgi.hideNvidiaGpu dxgi.hideNvkGpu dxgi.tearFree dxvk.disableNvLowLatency2 dxvk.enableDescriptorBuffer
dxvk.enableDescriptorHeap dxvk.enableGraphicsPipelineLibrary dxvk.enableMemoryDefrag dxvk.latencySleep dxvk.lowerSinCos
dxvk.shrinkNvidiaHvvHeap dxvk.tearFree dxvk.tilerMode dxvk.trackPipelineLifetime dxvk.useRawSsbo
""")
SOURCE_INT_KEYS = _names("""
d3d11.maxDynamicImageBufferSize d3d11.maxImplicitDiscardSize d3d11.maxTessFactor d3d11.samplerAnisotropy d3d8.scaleDref
d3d9.forceRefreshRate d3d9.forceSwapchainMSAA d3d9.maxAvailableMemory d3d9.maxFrameLatency d3d9.maxFrameRate
d3d9.numBackBuffers d3d9.presentInterval d3d9.samplerAnisotropy d3d9.shaderModel d3d9.textureMemory
dxgi.forceRefreshRate dxgi.maxDeviceMemory dxgi.maxFrameLatency dxgi.maxFrameRate dxgi.maxSharedMemory
dxgi.numBackBuffers dxgi.syncInterval dxvk.latencyTolerance dxvk.lowLatencyOffset dxvk.maxFrameRate
dxvk.maxMemoryBudget dxvk.numCompilerThreads dxvk.numDyasyncThreads
""")
SOURCE_FLOAT_KEYS = _names("""
d3d11.samplerLodBias d3d9.samplerLodBias ddraw.vertexOffset
""")
SOURCE_TEXT_KEYS = _names("""
d3d11.cachedDynamicResources d3d11.maxFeatureLevel d3d8.forceVsDecl d3d9.customDeviceDesc d3d9.customDeviceId
d3d9.customVendorId d3d9.floatEmulation d3d9.forceAspectRatio ddraw.emulateFSAA ddraw.legacyPresentGuard
dxgi.customDeviceDesc dxgi.customDeviceId dxgi.customVendorId dxvk.deviceFilter dxvk.framePace
""")
# dxvk.hud is deliberately absent. It writes the same config key as the
# dxvk.hud.* checkboxes above, and DXVK keeps only the last dxvk.hud line in a
# file, so offering both meant the free-text box and the checkboxes silently
# overwrote each other. Saved values are migrated in read_renderer_config.
SAREK_MISSING_KEYS = _names("""
d3d11.clampNegativeLodBias d3d11.disableDirectImageMapping d3d11.forceComputeUavBarriers d3d11.forceSampleRateShading
d3d11.reproducibleCommandStream d3d11.samplerLodBias d3d9.clampNegativeLodBias d3d9.countLosableResources
d3d9.deviceLossOnFocusLoss d3d9.extraFrontbuffer d3d9.ffUbershaderFS d3d9.ffUbershaderVS d3d9.forceDrawTimeBufferUpload d3d9.forceSampleRateShading
d3d9.ignoreDefaultBufferLockRange d3d9.modeCountCompatibility d3d9.reproducibleCommandStream d3d9.samplerLodBias
d3d9.textureMemory d3d9.useFP16 dxgi.enableDummyCompositionSwapchain dxgi.enableHDR dxgi.enableUe4Workarounds
dxvk.allowFse dxvk.disableNvLowLatency2 dxvk.enableDescriptorBuffer dxvk.enableDescriptorHeap dxvk.enableDescriptorUpdateTemplates
dxvk.enableGraphicsPipelineLibrary dxvk.enableImplicitResolves dxvk.enableMemoryDefrag dxvk.enableNvRawAccessChains
dxvk.enableUnifiedImageLayouts dxvk.latencySleep dxvk.latencyTolerance dxvk.lowLatencyAllowCpuFramesOverlap dxvk.tearFree dxvk.trackPipelineLifetime
""")
LOW_LATENCY_DXVK_KEYS = _names("""
d3d9.ffUbershaderFS d3d9.ffUbershaderVS dxvk.framePace
dxvk.lowLatencyAllowCpuFramesOverlap dxvk.lowLatencyOffset
""")
LOW_LATENCY_SAREK_SHARED_KEYS = _names("""
dxvk.framePace dxvk.lowLatencyOffset
""")
LOW_LATENCY_DXVK_MISSING_KEYS = _names("""
d3d8.textureUAFGuard d3d9.forceDrawTimeBufferUpload
d3d9.ignoreDefaultBufferLockRange d3d9.supportCubeDepthFormats d3d9.useFP16
dxvk.enableDescriptorUpdateTemplates dxvk.enableNvRawAccessChains
dxvk.maxFrameRate
""")
SAREK_ONLY_SOURCE_KEYS = _names("""
d3d11.constantBufferRangeCheck d3d11.dcSingleUseMode d3d11.enableRtOutputNanFixup d3d11.floatControls d3d11.forceTgsmBarriers
d3d11.ignoreGraphicsBarriers d3d11.invariantPosition d3d11.maxDynamicImageBufferSize d3d11.maxImplicitDiscardSize d3d11.zeroInitWorkgroupMemory
d3d9.allowDoNotWait d3d9.alphaTestWiggleRoom d3d9.cachedDynamicBuffers d3d9.enableDialogMode d3d9.evictManagedOnUnlock
d3d9.forceSwapchainMSAA d3d9.generalHazards d3d9.invariantPosition d3d9.longMad d3d9.noExplicitFrontBuffer
d3d9.numBackBuffers d3d9.strictConstantCopies d3d9.strictPow d3d9.supportD32 d3d9.supportVCache
d3d9.tearFree ddraw.forceDCForwarding dxgi.emulateUMA dxgi.numBackBuffers dxgi.nvapiHack
dxgi.tearFree dxvk.enableDyasync dxvk.enableStateCache dxvk.framePace dxvk.lowLatencyOffset
dxvk.numDyasyncThreads dxvk.shrinkNvidiaHvvHeap
""") - LOW_LATENCY_SAREK_SHARED_KEYS

D3D8_BACKEND_KEYS = _names("""
d3d9.forceAspectRatio d3d9.forceRefreshRate d3d9.maxAvailableMemory
d3d9.maxFrameLatency d3d9.maxFrameRate d3d9.modeCountCompatibility
d3d9.presentInterval d3d9.samplerAnisotropy d3d9.samplerLodBias
d3d9.textureMemory
""")


def _source_renderers(key):
    prefix = key.partition(".")[0]
    if prefix == "d3d9":
        d3d8 = " d3d8" if key in D3D8_BACKEND_KEYS else ""
        return f"d7vk{d3d8} d3d9 dxwrapper"
    return {
        "ddraw": "d7vk",
        "d3d8": "d3d8",
        "d3d11": "dxvk",
        "dxgi": "dxvk",
        "dxvk": "d7vk dxwrapper d3d8 d3d9 dxvk",
    }[prefix]


def _source_label(key):
    family, _, name = key.partition(".")
    words = re.sub(r"(?<!^)(?=[A-Z])", " ", name).replace("_", " ")
    return f"{words.capitalize()} ({family.upper()})"


def _source_option(key, kind, choices=()):
    requirements = frozenset()
    if key in LOW_LATENCY_DXVK_KEYS:
        requirements = frozenset({"PROTON_DXVK_LOWLATENCY"})
        if key in LOW_LATENCY_SAREK_SHARED_KEYS:
            requirements = requirements | {"PROTON_DXVK_SAREK"}
    bounds = {}
    if key == "dxvk.lowLatencyOffset":
        bounds = {"minimum": -10000, "maximum": 10000}
    return _option(
        key,
        _source_label(key),
        f"{key.partition('.')[0].upper()} option read by the installed renderer. Only override it for a game-specific fix.",
        _source_renderers(key),
        kind=kind,
        choices=choices,
        sarek_supported=key not in SAREK_MISSING_KEYS,
        sarek_only=key in SAREK_ONLY_SOURCE_KEYS,
        requires_any_environment=requirements,
        blocked_by_environment=(
            frozenset({"PROTON_DXVK_LOWLATENCY"})
            if key in LOW_LATENCY_DXVK_MISSING_KEYS else frozenset()
        ),
        **bounds,
    )


_curated_keys = {option.key for option in RENDERER_OPTIONS}
_source_specs = (
    ((key, "bool", ()) for key in sorted(SOURCE_BOOL_KEYS)),
    (
        (key, "choice", ("Auto", "True", "False"))
        for key in sorted(SOURCE_TRISTATE_KEYS)
    ),
    ((key, "int", ()) for key in sorted(SOURCE_INT_KEYS)),
    ((key, "float", ()) for key in sorted(SOURCE_FLOAT_KEYS)),
    ((key, "text", ()) for key in sorted(SOURCE_TEXT_KEYS)),
)
RENDERER_OPTIONS += tuple(
    _source_option(key, kind, choices)
    for specs in _source_specs
    for key, kind, choices in specs
    if key not in _curated_keys
)

VKD3D_SOURCE_FLAGS = _names("""
vk_debug skip_application_workarounds debug_utils force_static_cbv dxr single_queue descriptor_qa_checks nodxr fault
no_upload_hvv log_memory_budget force_host_cached app_debug_marker_only no_invariant_position global_pipeline_cache
pipeline_library_no_serialize_spirv pipeline_library_sanitize_spirv pipeline_library_log pipeline_library_ignore_spirv
mutable_single_set memory_allocator_skip_clear recycle_command_pools pipeline_library_ignore_mismatch_driver breadcrumbs
pipeline_library_app_cache shader_cache_sync force_raw_va_cbv dxr12 allow_sbt_collection host_import_fallback
preallocate_srv_mip_clamps force_initial_transition disable_simultaneous_uav_compression skip_driver_workarounds retain_psos
enable_experimental_features reject_padded_small_resource_alignment disable_uav_compression disable_depth_compression
disable_color_compression memory_allocator_skip_image_heap_clear small_vram_rebar no_staggered_submit no_clear_uav_sync
force_dynamic_msaa instruction_qa_checks no_nvx no_gpu_upload_heap one_time_submit skip_null_sparse_tiles queue_profile_extra
damage_not_zeroed_allocations defer_resource_destruction prefer_thin_uav_tiling descriptor_heap avoid_image_buffer_aliasing
extra_rtas_sync zero_fill_blp rtas_allow_blas_rebuild_sizes disallow_committed_texture_suballocation
allow_image_heap_suballocation breadcrumbs_sync breadcrumbs_trace
""")
_known_keys = {option.key for option in RENDERER_OPTIONS}
RENDERER_OPTIONS += tuple(
    _option(
        f"vkd3d.{flag}",
        flag.replace("_", " ").capitalize() + " (VKD3D)",
        f"VKD3D_CONFIG flag named {flag}. Only override it for a game-specific fix.",
        "vkd3d",
        adapter="vkd3d_flag",
    )
    for flag in sorted(VKD3D_SOURCE_FLAGS)
    if f"vkd3d.{flag}" not in _known_keys
)


OPTION_BY_KEY = {option.key: option for option in RENDERER_OPTIONS}


def option_available(
    option: RendererOption,
    renderer: str,
    sarek: bool,
    environment: Mapping[str, str] | None,
) -> bool:
    """Whether the editor offers this option and activation writes it.

    The option has to belong to the renderer, the DXVK build has to read it
    (Sarek lacks some options and has some of its own), and the environment
    has to switch on what it needs and nothing that blocks it.
    """
    return (
        renderer in option.renderers
        and (not sarek or option_supported_by_sarek(option))
        and (sarek or not option.sarek_only)
        and option_supported_by_environment(option, environment, sarek)
    )


def options_for_renderer(
    renderer: Renderer,
    sarek: bool = False,
    environment: Mapping[str, str] | None = None,
) -> tuple[RendererOption, ...]:
    return tuple(
        option for option in RENDERER_OPTIONS
        if option_available(option, renderer, sarek, environment)
    )


def option_supported_by_sarek(option: RendererOption) -> bool:
    return option.sarek_supported and option.key not in SAREK_MISSING_KEYS


def option_supported_by_environment(
    option: RendererOption,
    environment: Mapping[str, str] | None,
    sarek: bool = False,
) -> bool:
    active = {
        key for key, value in (environment or {}).items()
        if environment_enabled(value)
    }
    if sarek:
        active.add("PROTON_DXVK_SAREK")
    if (
        option.requires_any_environment
        and not option.requires_any_environment.intersection(active)
    ):
        return False
    return not option.blocked_by_environment.intersection(active)


def environment_enabled(value: str | None) -> bool:
    """Whether an environment switch is on: set, and not one of the
    spellings of off."""
    return value is not None and value.strip().lower() not in {
        "",
        "0", "false", "no", "off", "disable", "disabled", "none",
    }
