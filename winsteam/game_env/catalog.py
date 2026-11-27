"""Environment names and renderer families supported by WinSteam's stack.

The names were read off proton-salkim wineland-11.0-20261124: the `proton`
launcher and every module it imports (proton_config.py, utilities.py,
vulkan_layers.py, desktop_monitor.py, mesa.py, upscalers/ and protonfixes/).
Every name added or retired for that build was also checked against the Wine,
DXVK, VKD3D and Mesa binaries it ships. A line reference such as proton:2344
points into that build. The per-build DXVK sets further down, SAREK_UNSUPPORTED
and D7VK_UNSUPPORTED, are older: they were read off the DLLs of
cachyos-wineland-11.0-20260713.2rc and have not been derived again.

salkim also reads $XDG_CONFIG_HOME/proton/config.ini (proton_config.py): a
[global] section and per-game [steam:<appid>] sections of the same variables,
applied with setdefault so anything already in the environment wins. WinSteam
does not read or write that file yet. PROTON_CONFIG_NOTE in options.py is what
the editor says about it.
"""


# Names read by the installed Proton launcher and its modules. Internal values
# that Proton creates itself are included because a user can still explicitly
# override them.
#
# New with the salkim builds, and what each one is:
#   PROTON_UPSCALER_UPGRADE  upscalers/__init__.py:75. Only the exact value 1
#       turns it on. Downloads the FSR, FidelityFX, DLSS and XeSS libraries
#       this build pins and lets Wine substitute them for a game's own.
#   PROTON_UPSCALER_INFO     proton:2042, 2444-2447. Sets FSR_WATERMARK,
#       FSR_FG_WATERMARK and the NGX DLSS indicators in one switch.
#   PROTON_HUD               proton:1967-1991. A level from 1 to 5, optionally
#       followed by a comma and more DXVK_HUD items; expands to DXVK_HUD
#       unless that is already set.
#   PROTON_RADV              proton:47, mesa.py:123-171. Exactly 1 selects the
#       RADV build bundled under files/lib/mesa instead of the system one.
#   PROTON_BUILD_NAME        proton:1639. Filled in from the version file with
#       setdefault; DXVK prints it in the HUD.
#   PROTON_WAYLAND_CURSOR_SCALE  winewayland.drv. A factor from 0.25 to 8 for
#       Wine's bitmap cursors.
#   PROTON_WAYLAND_SLICING   winewayland.drv. 0 turns window slicing off. It
#       is not documented upstream, so it is known here and not offered.
#   PROTON_WAYLAND_STEAM_OVERLAY, PROTON_WAYLAND_OPENGL_OVERLAY and
#   PROTON_WAYLAND_VULKAN_LAYER_ORDER  proton:1710-1779, 2316-2333. The bridge
#       that lets the Linux Steam client's overlay draw on winewayland. See
#       NATIVE_STEAM_INERT below: none of it runs under WinSteam.
PROTON_NAMES = frozenset("""
PROTONFIXES_DISABLE PROTON_ADD_CONFIG PROTON_AUDIO_CONVERT
PROTON_AUDIO_CONVERT_BIN
PROTON_BATTLEYE_RUNTIME PROTON_BUILD_NAME PROTON_CPU_TOPOLOGY
PROTON_CRASH_REPORT_DIR PROTON_D7VK_DDRAW PROTON_DEMUX
PROTON_DISABLE_HIDRAW PROTON_DISABLE_LSTEAMCLIENT PROTON_DISABLE_NVAPI
PROTON_DLL_COPY
PROTON_DXVK_D3D8 PROTON_DXVK_LOWLATENCY PROTON_DXVK_SAREK
PROTON_EAC_RUNTIME PROTON_EMULATE_STEAMINPUT PROTON_ENABLE_HIDRAW
PROTON_ENABLE_INT3_HACK PROTON_ENABLE_MEDIACONV
PROTON_ENABLE_WAYLAND PROTON_MMDEV_FAKE_EXCLUSIVE PROTON_ORIG_LAUNCHER_NAME
PROTON_FORCE_LARGE_ADDRESS_AWARE
PROTON_FORCE_NVAPI PROTON_FRAME_RATE
PROTON_GST_VIDEO_ORIENTATION
PROTON_HEAP_DELAY_FREE PROTON_HEAP_ZERO_MEMORY PROTON_HIDE_APU
PROTON_HIDE_INTEL_GPU PROTON_HIDE_NVIDIA_GPU PROTON_HIDE_PROCESS_WINDOW
PROTON_HIDE_VANGOGH_GPU PROTON_HUD
PROTON_LIMIT_ADDRESS_SPACE PROTON_LIMIT_RESOLUTIONS
PROTON_LOCAL_SHADER_CACHE PROTON_LOG PROTON_LOG_DIR
PROTON_MEDIACONV_NO_VIDEO PROTON_MEDIA_FORCE_GST PROTON_MLFG_UPGRADE
PROTON_NATIVE_AGS PROTON_NATIVE_STEAM PROTON_NO_D3D10 PROTON_NO_D3D11
PROTON_NO_ESYNC PROTON_NO_FSYNC PROTON_NO_NTSYNC PROTON_NO_STEAMINPUT
PROTON_NO_WM_DECORATION PROTON_NO_XALIA PROTON_NO_XIM
PROTON_NVIDIA_LIBS PROTON_NVIDIA_LIBS_NO_32BIT PROTON_NVIDIA_NVCUDA
PROTON_NVIDIA_NVENC PROTON_NVIDIA_NVML PROTON_NVIDIA_NVOPTIX
PROTON_OLD_GL_STRING PROTON_OPTISCALER_CONFIG PROTON_OPTISCALER_NAME
PROTON_PREFER_SDL PROTON_RADV PROTON_REMOTE_DEBUG_CMD PROTON_SET_GAME_DRIVE
PROTON_SET_STEAM_DRIVE PROTON_SPOOF_STEAMINPUT_VIDPID
PROTON_UPSCALER_INFO PROTON_UPSCALER_UPGRADE
PROTON_USE_ARM64 PROTON_USE_OPTISCALER
PROTON_USE_PIPEWIRE PROTON_USE_SDL PROTON_USE_WAYLAND
PROTON_USE_WINED3D PROTON_USE_WINED3D11 PROTON_USE_WOW64
PROTON_USE_TABTIP PROTON_USE_XALIA PROTON_VERB PROTON_VIDEO_CONVERT
PROTON_VOICE_FILES PROTON_VR_RUNTIME
PROTON_WAIT_ATTACH PROTON_WAYLAND_CURSOR_SCALE PROTON_WAYLAND_OPENGL_OVERLAY
PROTON_WAYLAND_SLICING PROTON_WAYLAND_STEAM_OVERLAY
PROTON_WAYLAND_VULKAN_LAYER_ORDER
""".split())

DXVK_NAMES = frozenset("""
DXVK_CAPTURE_FRAMES DXVK_CONFIG DXVK_CONFIG_FILE DXVK_DEBUG
DXVK_ENABLE_NVAPI DXVK_FILTER_DEVICE_NAME DXVK_FILTER_DEVICE_UUID
DXVK_FORCE_WINDOWED DXVK_FRAME_PACE DXVK_FRAME_RATE DXVK_HDR DXVK_HUD DXVK_LOG_LEVEL
DXVK_LOG_PATH DXVK_NO_HDR DXVK_NO_VR DXVK_SHADER_CACHE
DXVK_SHADER_CACHE_PATH DXVK_SHADER_DUMP_PATH DXVK_STATE_CACHE_PATH
DXVK_WSI_DRIVER
""".split())

SAREK_NAMES = frozenset("""
DXVK_ALL_CORES DXVK_PERF_EVENTS DXVK_STATE_CACHE
""".split())

D7VK_NAMES = frozenset("""
D7VK_LOG_LEVEL D7VK_LOG_PATH
""".split())

VKD3D_NAMES = frozenset("""
ENABLE_FAIR_SCHEDULING
VKD3D_CAPS_OVERRIDE VKD3D_CONFIG VKD3D_DEBUG
VKD3D_DESCRIPTOR_HEAP_META_DESCRIPTOR_COUNT VKD3D_DISABLE_EXTENSIONS
VKD3D_FEATURE_LEVEL VKD3D_FILTER_DEVICE_NAME VKD3D_FRAME_RATE
VKD3D_LIMIT_TESS_FACTORS VKD3D_LOG_BUFFERED VKD3D_LOG_FILE
VKD3D_QA_HASHES VKD3D_QUEUE_PROFILE
VKD3D_QUEUE_PROFILE_ABSOLUTE VKD3D_SHADER_CACHE VKD3D_SHADER_CACHE_PATH
VKD3D_SHADER_CONFIG VKD3D_SHADER_DEBUG VKD3D_SHADER_DEBUG_RING_SIZE_LOG2
VKD3D_SHADER_DUMP_PATH VKD3D_SHADER_MODEL VKD3D_SHADER_OVERRIDE
VKD3D_SHADER_QUIRKS VKD3D_SWAPCHAIN_DEBUG_LATENCY
VKD3D_SWAPCHAIN_IMAGES VKD3D_SWAPCHAIN_LATENCY_FRAMES
VKD3D_SWAPCHAIN_PRESENT_MODE VKD3D_UNIX_ENV VKD3D_UNIX_POST_ENV
VKD3D_VULKAN_DEVICE
""".split())

NVAPI_NAMES = frozenset("""
DXVK_NVAPI_ALLOW_OTHER_DRIVERS DXVK_NVAPI_DISABLE_ENTRYPOINTS
DXVK_NVAPI_DRIVER_VERSION DXVK_NVAPI_DRS_SETTINGS DXVK_NVAPI_FAKE_VKREFLEX
DXVK_NVAPI_GPU_ARCH DXVK_NVAPI_LOG_LEVEL DXVK_NVAPI_LOG_PATH
DXVK_NVAPI_SET_NGX_DEBUG_OPTIONS DXVK_NVAPI_VKREFLEX
NVPRESENT_ENABLES NVPRESENT_ENABLE_SMOOTH_MOTION NVPRESENT_LOG_FILE
NVPRESENT_LOG_LEVEL NVPRESENT_QUEUE_FAMILY
""".split())

# New with the salkim builds:
#   WINE_HIDE_AMD_CPU     ntdll. Exactly 1 makes CPUID report GenuineIntel on
#       an AMD processor. proton:1697-1701 sets it for Crysis and Crysis
#       Warhead, and only when the name is not already in the environment.
#   WINE_GRAPHICS_DRIVER  explorer.exe prefers it to the Graphics value under
#       HKCU\Software\Wine\Drivers. proton:2312 assigns "wayland" over it
#       whenever the native Wayland driver is selected.
#   WINE_FSR4_PROVIDER, WINE_FFX_PROVIDER, WINE_DLSS_PROVIDER and
#   WINE_XESS_PROVIDER    where Wine takes replacement upscaler libraries
#       from. PROTON_UPSCALER_UPGRADE fills them in; set by hand they are the
#       manual override. The FSR one names amdxcffx64.dll itself and the other
#       three name an absolute directory (upscalers/storage.py:91-101).
#   WINE_FSR4_LITE        win32u. 1 asks for the lighter FSR 4 model and 0
#       declines it where upscalers/__init__.py:94 would pick it by default.
WINE_NAMES = frozenset("""
DXIL_SPIRV_CONFIG FAUDIO_LOG_EVERYTHING FSR_FG_WATERMARK
FSR_WATERMARK HOST_LC_ALL MLFG_UPGRADE WAYLANDDRV_DIRECT_TOPLEVEL
WAYLANDDRV_FOCUS_LOSS WAYLANDDRV_PRIMARY_MONITOR
WAYLANDDRV_SHORTCUT_INHIBIT WAYLANDDRV_SSD WINEALSA_CHANNELS
WINEALSA_SPATIAL WINEARCH WINEDEBUG WINEDLLOVERRIDES WINEDLLPATH
WINEESYNC WINEFSYNC WINELOADERNOEXEC WINEPREFIX WINEPRELOADRESERVE
WINESERVER WINESERVERSOCKET WINESTEAMNOEXEC WINE_ADDITIONAL_CERTS_DIR
WINE_ALERT_SIMULATE_SCHED_QUANTUM WINE_AUDIO_DRIVER WINE_BLOCK_HOSTS
WINE_CANONICAL_HOLE
WINE_CENTER_DISPLAY_MODES WINE_CPU_TOPOLOGY WINE_CRASH_REPORT_DIR
WINE_D3D_CONFIG WINE_DBGHELP_OLD_PDB WINE_DISABLE_EAC_ALT_DOWNLOAD
WINE_DISABLE_FULLSCREEN_HACK WINE_DISABLE_GAMESCOPE_MAX_SIZE_HACK
WINE_DISABLE_HARDWARE_SCHEDULING WINE_DISABLE_KERNEL_WRITEWATCH
WINE_DISABLE_SFN WINE_DISABLE_VULKAN_OPWR WINE_DLSS_PROVIDER
WINE_DO_NOT_CREATE_DXGI_DEVICE_MANAGER WINE_ENABLE_GST_LIVE_LATENCY
WINE_ENABLE_HARDWARE_SCHEDULING WINE_FAKE_ETH_PRESENCE WINE_FFX_PROVIDER
WINE_FSR4_LITE WINE_FSR4_PROVIDER
WINE_FSYNC_HELP_SIMULATED_PULSE WINE_FSYNC_SIMULATE_SCHED_QUANTUM
WINE_FSYNC_YIELD_TO_WAITERS WINE_FTRACE_FILE WINE_FULLSCREEN_FSR
WINE_FULLSCREEN_FSR_CUSTOM_MODE WINE_FULLSCREEN_FSR_MODE
WINE_FULLSCREEN_FSR_STRENGTH WINE_FULLSCREEN_INTEGER_SCALING WINE_GDB
WINE_GECKO_MAIN_THREAD WINE_GL_VENDOR_REPORT_AMD WINE_GRAPHICS_DRIVER
WINE_GST_REGISTRY_DIR
WINE_HEAP_DELAY_FREE WINE_HEAP_TOP_DOWN WINE_HEAP_ZERO_MEMORY
WINE_HIDE_AMD_CPU WINE_HIDE_AMD_GPU WINE_HIDE_APU WINE_HIDE_INTEL_GPU
WINE_HIDE_NVIDIA_GPU WINE_HIDE_VANGOGH_GPU WINE_KERNEL_STACK_SIZE
WINE_LARGE_ADDRESS_AWARE WINE_LD_PRELOAD WINE_LOGICAL_CPUS_AS_CORES
WINE_MONO_AOT WINE_MONO_HIDETYPES
WINE_MONO_OVERRIDES WINE_MONO_TRACE WINE_MONO_VERBOSE
WINE_NO_OPEN_FILE_SEARCH WINE_NO_WM_DECORATION WINE_RAM_REPORTING_BIAS
WINE_RES_MEM_LOW_BOUND WINE_SIMULATE_ASYNC_READ WINE_SIMULATE_WRITECOPY
WINE_USE_EGL WINE_USE_KWIN_HACKS WINE_WAYLAND_EDID
WINE_WAYLAND_NO_SYNCOBJ WINE_WMCLASS WINE_FORCE_SR_LOCALE
WINE_OPTISCALER_NAME WINE_SHRINK_ENV WINE_XESS_PROVIDER WINEUNIXCP
WINEUSERLOCALE WINEUSERNAME WINENTSYNC
""".split())

COMMON_NAMES = frozenset("""
SDL_GAMECONTROLLERCONFIG SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD
SDL_GAMECONTROLLER_IGNORE_DEVICES SDL_GAMECONTROLLER_IGNORE_DEVICES_EXCEPT
SDL_JOYSTICK_HIDAPI SteamVirtualGamepadInfo
ENABLE_GAMESCOPE_WSI ENABLE_HDR_WSI ENABLE_VKBASALT
ENABLE_VULKAN_RENDERDOC_CAPTURE FNA3D_FORCE_DRIVER GST_GL_WINDOW
MANGOHUD
MANGOHUD_CONFIG MANGOHUD_CONFIGFILE MANGOHUD_DEBUG_DLOPEN
MANGOHUD_DEBUG_DLSYM MANGOHUD_FPS_LIMIT MANGOHUD_LOG_LEVEL
MANGOHUD_PRESETSFILE MANGOHUD_RECURSION MANGOHUD_USE_LOGFILE
ENABLE_VKSUMI DISABLE_VKSUMI VKSUMI_CONFIG_FILE VKSUMI_DEBUG
DXVK_NVAPI_VKREFLEX_ALLOW_FALLBACK_TO_OOB_FRAME_ID
DXVK_NVAPI_VKREFLEX_ALLOW_FALLBACK_TO_PRESENT_FRAME_ID
DXVK_NVAPI_VKREFLEX_ALLOW_FALLBACK_TO_SIMULATION_FRAME_ID
DXVK_NVAPI_VKREFLEX_INJECT_PRESENT_FRAME_IDS
DXVK_NVAPI_VKREFLEX_INJECT_SUBMIT_FRAME_IDS
DXVK_NVAPI_VKREFLEX_LAYER_LOG_LEVEL
PYROVEIL PYROVEIL_CONFIG
VKBASALT_CONFIG_FILE VK_ADD_DRIVER_FILES VK_ADD_IMPLICIT_LAYER_PATH
VK_ADD_LAYER_PATH VK_IMPLICIT_LAYER_PATH VK_INSTANCE_LAYERS VK_LAYER_PATH
""".split())


# Every implicit Vulkan layer that ships here is selected by an enable variable
# and can be turned back off by a matching disable variable. A player copying a
# forum post hits the disable half as often as the enable half, so both belong
# in the catalog even though only the enable half is worth a checkbox.
#
# The steam_overlay pair is Steam's own overlay layer, and both the Linux and
# the Windows client ship a manifest that uses these two names. WinSteam's
# renderer staging sets the enable half for the Windows layer itself. Proton
# reads both while it decides whether its Wayland overlay bridge can run
# (proton:1729-1730), and assigns DISABLE_VK_LAYER_VALVE_steam_overlay_1=1
# whenever PROTON_WAYLAND_STEAM_OVERLAY is 0 (proton:2321-2323).
LAYER_NAMES = frozenset("""
DISABLE_GAMESCOPE_WSI DISABLE_LAYER_MESA_ANTI_LAG DISABLE_LAYER_NV_OPTIMUS_1
DISABLE_LAYER_NV_PRESENT_1 DISABLE_VKBASALT
DISABLE_VK_LAYER_VALVE_steam_overlay_1
ENABLE_LAYER_MESA_ANTI_LAG ENABLE_VK_LAYER_VALVE_steam_overlay_1
NODEVICE_SELECT
""".split())


# Mesa and RADV as installed here (mesa 26.2). RADV_THREAD_TRACE and its
# trigger are deliberately absent: Mesa replaced them with the driver-agnostic
# MESA_VK_TRACE family, so they are retired rather than known.
#
# The RADV that Proton bundles for PROTON_RADV=1 reads the same names, plus:
#   AMD_USERQ  submit through AMD user queues instead of the kernel. The
#       bundled RADV turns them on by itself where hardware, firmware and
#       kernel support them (wineland-11.0-20261114), so 0 is the off switch.
#   DRIRC_CONFIGDIR and AMDGPU_ASIC_ID_TABLE_PATHS  mesa.py:165-166 points
#       them at the bundled driver's data with setdefault, so a value set by
#       hand stays authoritative.
MESA_NAMES = frozenset("""
AMD_CU_MASK AMD_DEBUG AMD_FORCE_FAMILY AMD_PRIORITY AMD_USERQ
AMDGPU_ASIC_ID_TABLE_PATHS DRIRC_CONFIGDIR
MESA_EXTENSION_MAX_YEAR MESA_LOG_FILE MESA_LOG_LEVEL
MESA_SHADER_CACHE_DISABLE
MESA_VK_ABORT_ON_DEVICE_LOSS MESA_VK_MAX_TIMEOUT MESA_VK_TRACE
MESA_VK_TRACE_FRAME MESA_VK_TRACE_PER_SUBMIT MESA_VK_TRACE_TRIGGER
MESA_VK_WSI_PRESENT_MODE
RADV_BVH_STATS_FILE RADV_CACHE_COUNTERS_BUFFER_SIZE RADV_DEBUG
RADV_EXPERIMENTAL RADV_FORCE_VRS RADV_FORCE_VRS_CONFIG_FILE
RADV_GPU_TRACEPOINT RADV_PERFTEST RADV_PRINTF_BUFFER_SIZE
RADV_PROFILE_PSTATE RADV_QUEUE_DISABLE RADV_RRA_TRACE_COPY_AFTER_BUILD
RADV_RRA_TRACE_HISTORY_SIZE RADV_RRA_TRACE_RESOLUTION_SCALE
RADV_RRA_TRACE_VALIDATE RADV_SPM_COUNTERS_CONFIG
RADV_THREAD_TRACE_CACHE_COUNTERS RADV_THREAD_TRACE_INSTRUCTION_TIMING
RADV_THREAD_TRACE_INSTRUCTION_TIMING_SE_MASK RADV_THREAD_TRACE_QUEUE_EVENTS
RADV_TEX_ANISO RADV_TRAP_HANDLER RADV_TRAP_HANDLER_EXCP
""".split())


# PROTON_LOCAL_SHADER_CACHE writes all of these itself, with setdefault, so a
# value already in the environment survives. They are known names rather than
# unknown ones, and setting one alongside the switch is worth a word.
SHADER_CACHE_NAMES = frozenset("""
AMD_VK_PIPELINE_CACHE_FILENAME AMD_VK_PIPELINE_CACHE_PATH
AMD_VK_USE_PIPELINE_CACHE
MESA_DISK_CACHE_READ_ONLY_FOZ_DBS MESA_DISK_CACHE_SINGLE_FILE
MESA_GLSL_CACHE_DIR MESA_GLSL_CACHE_MAX_SIZE MESA_SHADER_CACHE_DIR
MESA_SHADER_CACHE_MAX_SIZE
__GL_SHADER_DISK_CACHE_APP_NAME __GL_SHADER_DISK_CACHE_PATH
__GL_SHADER_DISK_CACHE_READ_ONLY_APP_NAME __GL_SHADER_DISK_CACHE_SIZE
""".split())

KNOWN_NAMES = (
    PROTON_NAMES | DXVK_NAMES | SAREK_NAMES | D7VK_NAMES | VKD3D_NAMES | NVAPI_NAMES
    | WINE_NAMES | COMMON_NAMES | LAYER_NAMES | MESA_NAMES | SHADER_CACHE_NAMES
)

# What the per-vendor upgrade switches became. One sentence, shared, so the
# names that salkim folded into PROTON_UPSCALER_UPGRADE all say the same thing.
#
# The messages below say what the installed build does and never which
# release changed it: a release name in text the user reads names a build he
# may not have, and goes stale with the next one. The history is in these
# comments instead. Upgrade and indicator switches: removed upstream in
# wineland-11.0-20261117.
_UPSCALER_UPGRADE = (
    "This switch was removed upstream and nothing in the "
    "installed build reads it. Use PROTON_UPSCALER_UPGRADE=1, which fetches "
    "the FSR, DLSS and XeSS libraries this build pins; a version can no "
    "longer be chosen here."
)
_UPSCALER_INFO = (
    "This switch was removed upstream and nothing in the "
    "installed build reads it. Use PROTON_UPSCALER_INFO=1, which turns on the "
    "FSR and DLSS indicators together."
)
# The standalone layer and the separate VKD3D build: dropped upstream in
# wineland-11.0-20261022.
_LOW_LATENCY_LAYER = (
    "The standalone low latency Vulkan layer is no longer bundled, so "
    "nothing in the installed build reads this name. Remove it."
)

# Names that used to do something and no longer have a reader. Each message
# says what replaced the name, and may only mention names the catalog knows.
RETIRED = {
    "PROTON_ENABLE_HDR": "Nothing in the installed build reads this name. HDR is automatic now: under the native Wayland backend it follows the desktop HDR state of the monitor the game is on, so switch HDR on for that monitor with the launcher's HDR setting. DXVK_HDR=1 forces HDR on and DXVK_NO_HDR=1 forces it off for one game.",
    "PROTON_VKREFLEX": "This option was retired. Use DXVK_NVAPI_VKREFLEX where the game supports Reflex.",
    "PROTON_MEDIA_USE_GST": "This option was retired. Use PROTON_MEDIA_FORCE_GST for media problems.",
    "WINEPULSE_FAST_POLLING": "This Wine audio option was removed and has no reader in the installed build.",
    "PROTON_VKD3D_HEAP": "This option was removed and has no reader in the installed build.",
    "PROTON_USE_SECCOMP": "This option has been obsolete since Proton 5.13.",
    "PROTON_USE_D9VK": "D9VK was merged into DXVK. This option has done nothing since Proton 5.0.",
    "PROTON_USE_D7VK": "Nothing in the installed build reads this name. Some protonfixes game scripts still set it, but no DLL selection depends on it. Select DirectX 3-7 as the renderer or use PROTON_D7VK_DDRAW=1.",
    "PROTON_USE_NTSYNC": "The installed build does not read this option. It only exposes PROTON_NO_NTSYNC to disable ntsync.",
    "PROTON_DISCORD_BRIDGE": "The installed build logs this name but does not use it to enable the bundled Discord bridge.",
    "DXVK_ASYNC": "None of the installed DXVK builds read this name. The shipped DXVK compiles pipelines through graphics pipeline libraries instead.",
    "DXVK_DISABLE_DYASYNC": "The Sarek DXVK build no longer reads this name, and none of the other installed DXVK builds ever did.",
    "PROTON_ENABLE_NGX_UPDATER": "Nothing in the installed build reads this name. Use PROTON_UPSCALER_UPGRADE=1 to fetch newer DLSS libraries.",
    "RADV_THREAD_TRACE": "The installed Mesa no longer reads this name. Use MESA_VK_TRACE with MESA_VK_TRACE_FRAME or MESA_VK_TRACE_TRIGGER.",
    "RADV_THREAD_TRACE_TRIGGER": "The installed Mesa no longer reads this name. Use MESA_VK_TRACE_TRIGGER.",
    "MANGOHUD_DLSYM": "The installed MangoHud does not read this name. It reads MANGOHUD_DEBUG_DLSYM instead.",
    # salkim wineland-11.0-20261117: one upgrade switch and one indicator
    # switch in place of the per-vendor ones. None of these names appears in
    # the build's Python or binaries any more.
    "PROTON_DLSS_UPGRADE": _UPSCALER_UPGRADE + " WINE_DLSS_PROVIDER can name a directory of DLSS libraries of your own instead.",
    "PROTON_XESS_UPGRADE": _UPSCALER_UPGRADE + " WINE_XESS_PROVIDER can name a directory of XeSS libraries of your own instead.",
    "PROTON_FSR4_UPGRADE": _UPSCALER_UPGRADE + " WINE_FSR4_PROVIDER can name an amdxcffx64.dll of your own instead.",
    "PROTON_FSR3_UPGRADE": "Nothing in the installed build reads this name. Use PROTON_UPSCALER_UPGRADE=1, which fetches the FidelityFX libraries this build pins.",
    "PROTON_FFX3_UPGRADE": _UPSCALER_UPGRADE + " WINE_FFX_PROVIDER can name a directory of FidelityFX libraries of your own instead.",
    "PROTON_FFX4_UPGRADE": _UPSCALER_UPGRADE + " WINE_FFX_PROVIDER can name a directory of FidelityFX libraries of your own instead.",
    "PROTON_FSR4_RDNA3_UPGRADE": "Nothing in the installed build reads this name. PROTON_UPSCALER_UPGRADE=1 chooses the FSR 4 library for the GPU itself, and WINE_FSR4_LITE selects the lighter model.",
    "PROTON_DLSS_INDICATOR": _UPSCALER_INFO,
    "PROTON_FSR4_INDICATOR": _UPSCALER_INFO,
    "FSR4_UPGRADE": "Wine no longer reads this name. It takes the FSR 4 library from WINE_FSR4_PROVIDER, which PROTON_UPSCALER_UPGRADE=1 fills in.",
    "WINE_UPSCALER_REPLACE": "Wine no longer reads this name. Replacement upscaler libraries come from WINE_FSR4_PROVIDER, WINE_FFX_PROVIDER, WINE_DLSS_PROVIDER and WINE_XESS_PROVIDER, which PROTON_UPSCALER_UPGRADE=1 fills in.",
    # salkim wineland-11.0-20261022 dropped the separate low latency VKD3D
    # build and the standalone layer. The low latency DXVK build is still
    # shipped, so PROTON_DXVK_LOWLATENCY stays a known name.
    "PROTON_VKD3D_LOWLATENCY": "The separate low latency VKD3D build was removed upstream and nothing in the installed build reads this name. Every DirectX 12 game uses the one VKD3D build now, so remove it.",
    "VKD3D_LOW_LATENCY_OFFSET": "This name was read only by the separate low latency VKD3D build, which was removed upstream. The installed VKD3D does not read it.",
    "LOW_LATENCY_LAYER": _LOW_LATENCY_LAYER,
    "LOW_LATENCY_LAYER_REFLEX": _LOW_LATENCY_LAYER,
    "LOW_LATENCY_LAYER_FORCE_DECOUPLED": _LOW_LATENCY_LAYER,
    "LOW_LATENCY_LAYER_SPOOF_NVIDIA": _LOW_LATENCY_LAYER,
    "DISABLE_LOW_LATENCY_LAYER": _LOW_LATENCY_LAYER,
    "WINE_MOVE_HACK": "This Wine option was removed and has no reader in the installed build. Proton used to set it by itself under the native Wayland driver and no longer does.",
    # dwmapi stopped reading it after cachyos-wineland-11.0-20260713.2rc.
    "PROTON_CLOAK_OCCLUDERS": "The installed build no longer reads this name: its dwmapi stopped reading it. Remove it.",
    "WINE_LOADDLL_REDIRECT": "This Wine option was removed and has no reader in the installed build.",
    "DXIL_SPIRV_GRAPHVIZ_PATH": "The installed VKD3D no longer reads this name.",
}

MANAGED_GPU_NAMES = frozenset("""
DRI_PRIME VK_LOADER_DRIVERS_DISABLE MESA_VK_DEVICE_SELECT
MESA_VK_DEVICE_SELECT_FORCE_DEFAULT_DEVICE VK_ICD_FILENAMES
VK_DRIVER_FILES __NV_PRIME_RENDER_OFFLOAD __GLX_VENDOR_LIBRARY_NAME
__VK_LAYER_NV_optimus DXVK_FILTER_DEVICE_NAME DXVK_FILTER_DEVICE_UUID
VKD3D_FILTER_DEVICE_NAME VKD3D_VULKAN_DEVICE
""".split())

DXVK_ONLY = (DXVK_NAMES - {"DXVK_HDR", "DXVK_NO_HDR"}) | frozenset({
    "PROTON_DXVK_LOWLATENCY", "PROTON_DXVK_SAREK", "PROTON_DXVK_D3D8",
    "PROTON_NO_D3D10", "PROTON_NO_D3D11",
})
SAREK_ONLY = SAREK_NAMES
D7VK_ONLY = D7VK_NAMES | frozenset({"PROTON_D7VK_DDRAW"})
VKD3D_ONLY = VKD3D_NAMES
SHARED_DXGI = frozenset({"DXVK_HDR", "DXVK_NO_HDR"})
WINED3D_ONLY = frozenset({
    "PROTON_USE_WINED3D", "PROTON_USE_WINED3D11", "WINE_D3D_CONFIG",
    "WINE_USE_EGL",
})

# The tool ships four DXVK builds and PROTON_DXVK_SAREK or PROTON_D7VK_DDRAW
# decides which DLLs a game loads. They do not read the same names, so a
# variable that works on the shipped DXVK can quietly do nothing once another
# build is selected. Both sets were read off the shipped DLLs.
SAREK_UNSUPPORTED = frozenset("""
DXVK_CAPTURE_FRAMES DXVK_DEBUG DXVK_FILTER_DEVICE_UUID DXVK_HDR DXVK_NO_HDR
DXVK_SHADER_CACHE DXVK_SHADER_CACHE_PATH DXVK_WSI_DRIVER
""".split())
D7VK_UNSUPPORTED = frozenset("""
DXVK_ENABLE_NVAPI DXVK_FRAME_PACE DXVK_FRAME_RATE DXVK_HDR DXVK_LOG_LEVEL
DXVK_NO_HDR DXVK_SHADER_CACHE
""".split())

# Values the installed stack already applies on its own. A switch that sets one
# of these to the value it already has is not a setting, it is a decoration, so
# the editor offers the opposite and says so when it sees the no-op. Every line
# names where the default comes from.
DEFAULT_VALUES = {
    # proton:1961-1965, "for performance, logging is disabled by default"
    "WINEDEBUG": "-all",
    "DXVK_LOG_LEVEL": "none",
    "VKD3D_DEBUG": "none",
    "VKD3D_SHADER_DEBUG": "none",
    # proton:2036, setdefault before the compat-config check reads it back
    "PROTON_ENABLE_WAYLAND": "1",
    # proton:1682-1684, "turn forcelgadd on by default unless it is disabled"
    "PROTON_FORCE_LARGE_ADDRESS_AWARE": "1",
    # proton:1563, ret.add("gamedrive") with no condition
    "PROTON_SET_GAME_DRIVE": "1",
    # proton:1573, ret.add("pipewire")
    "PROTON_USE_PIPEWIRE": "1",
    # proton:1994-1995, added whenever the nvidia module is loaded
    "PROTON_NVIDIA_NVML": "1",
    # proton:565, os.environ.get("PROTON_USE_ARM64", "1")
    "PROTON_USE_ARM64": "1",
    # DXVK's own default; only DXVK_SHADER_CACHE=0 does anything
    "DXVK_SHADER_CACHE": "1",
}

# Names another part of WinSteam already writes, with the reason each one is
# not this editor's to set. Deliberately short: a variable only belongs here
# when the other owner overwrites rather than merges, or when the two controls
# are the same switch under two names.
APP_MANAGED_NAMES = {
    "PROTON_ENABLE_WAYLAND": "The Display backend setting in global Settings already chooses between winewayland.drv and XWayland for the whole Steam session. Set it there so the session and this game cannot disagree.",
    "PROTON_USE_WAYLAND": "This is the same Wayland switch the Display backend setting in global Settings already controls for the whole Steam session. Set it there instead.",
    # proton:2312 assigns "wayland" over it whenever the native Wayland driver
    # is selected, and under XWayland a value here would name a driver the
    # session was not set up for.
    "WINE_GRAPHICS_DRIVER": "The Display backend setting in global Settings already chooses the Wine graphics driver for the whole Steam session. Under native Wayland Proton assigns WINE_GRAPHICS_DRIVER=wayland over whatever is set here, and under XWayland a value here names a driver the session was not started for. Set it there instead.",
}

# Names that cannot do anything in a WinSteam session, with the reason. WinSteam
# always starts the client with PROTON_NATIVE_STEAM=1 (run-winsteam-safe.sh),
# and on that switch Proton turns its Wayland overlay bridge off before it
# looks at anything else:
#
#     if os.environ.get("PROTON_NATIVE_STEAM", "0") == "1":      # proton:1677
#         self.dlloverrides.pop("steam.exe", None)
#         self.env["PROTON_DISABLE_LSTEAMCLIENT"] = "1"
#         self.env["PROTON_WAYLAND_STEAM_OVERLAY"] = "0"
#
# An assignment, not a setdefault, so neither 0 nor 1 set here survives it. The
# bridge exists to give the Linux Steam client's overlay an X11 window to draw
# on; the Windows client WinSteam runs draws its overlay itself. The other two
# names are only read while that bridge is on: setup_wayland_steam_overlay is
# the one place Proton reads them (proton:1710-1779), and winewayland.drv
# ignores both unless PROTON_WAYLAND_STEAM_OVERLAY is non-zero.
NATIVE_STEAM_INERT = {
    "PROTON_WAYLAND_STEAM_OVERLAY": "WinSteam always starts the Windows Steam client with PROTON_NATIVE_STEAM=1, and Proton then assigns PROTON_WAYLAND_STEAM_OVERLAY=0 over whatever is set here. The switch belongs to the bridge for the Linux Steam client's overlay; the Windows client draws its own overlay, so this setting has no effect. Remove it.",
    "PROTON_WAYLAND_OPENGL_OVERLAY": "This asks for the OpenGL half of Proton's Wayland overlay bridge for the Linux Steam client. WinSteam starts the Windows Steam client with PROTON_NATIVE_STEAM=1, which switches that bridge off, so the adapter this asks for is never loaded and the setting has no effect. Remove it.",
    "PROTON_WAYLAND_VULKAN_LAYER_ORDER": "Proton writes this name itself while it sets up the Wayland overlay bridge for the Linux Steam client, and discards any value it finds first. WinSteam starts the Windows Steam client with PROTON_NATIVE_STEAM=1, which switches that bridge off, so a value set here has no effect. Remove it.",
}

# The renderer selector emits these itself, but only for one renderer. On any
# other renderer the plain family rule already explains why they do nothing, so
# saying "the selector owns this" is only true, and only useful, here.
RENDERER_MANAGED_NAMES = {
    "PROTON_D7VK_DDRAW": ("d7vk", "DirectX 3-7"),
    "PROTON_DXVK_D3D8": ("d3d8", "DirectX 8"),
}

# Machine-learning frame generation needs an RDNA4 driver, which is a narrower
# requirement than the rest of the AMD names: those only need the Mesa driver
# stack. The FSR 4 upscaler itself is no longer in this set: salkim fetches
# its provider for older Radeons as well, with a Lite model for the weakest.
RDNA4_ONLY = frozenset("""
PROTON_MLFG_UPGRADE
""".split())

# Options whose value is either a switch or the version of the library to
# download. protonfixes reads them with get_version(), which treats anything
# other than 0 or 1 as the wanted version string. OptiScaler is the only one
# left: the upscaler libraries themselves are pinned by the build now and
# PROTON_UPSCALER_UPGRADE takes no version.
VERSIONED_UPGRADES = frozenset("""
PROTON_USE_OPTISCALER
""".split())

NVIDIA_ONLY = frozenset("""
DISABLE_LAYER_NV_OPTIMUS_1 DISABLE_LAYER_NV_PRESENT_1 DXVK_NVAPI_VKREFLEX
NVPRESENT_ENABLES NVPRESENT_ENABLE_SMOOTH_MOTION NVPRESENT_LOG_FILE
NVPRESENT_LOG_LEVEL NVPRESENT_QUEUE_FAMILY PROTON_NVIDIA_LIBS
PROTON_NVIDIA_LIBS_NO_32BIT PROTON_NVIDIA_NVCUDA PROTON_NVIDIA_NVENC
PROTON_NVIDIA_NVML PROTON_NVIDIA_NVOPTIX
__GL_SHADER_DISK_CACHE_APP_NAME __GL_SHADER_DISK_CACHE_PATH
__GL_SHADER_DISK_CACHE_READ_ONLY_APP_NAME __GL_SHADER_DISK_CACHE_SIZE
""".split())
AMD_ONLY = frozenset("""
AMD_CU_MASK AMD_DEBUG AMD_FORCE_FAMILY AMD_PRIORITY AMD_USERQ
AMD_VK_PIPELINE_CACHE_FILENAME AMD_VK_PIPELINE_CACHE_PATH
AMD_VK_USE_PIPELINE_CACHE
PROTON_MLFG_UPGRADE PROTON_NATIVE_AGS PROTON_RADV
RADV_BVH_STATS_FILE RADV_CACHE_COUNTERS_BUFFER_SIZE RADV_DEBUG
RADV_EXPERIMENTAL RADV_FORCE_VRS RADV_FORCE_VRS_CONFIG_FILE
RADV_GPU_TRACEPOINT RADV_PERFTEST RADV_PRINTF_BUFFER_SIZE
RADV_PROFILE_PSTATE RADV_QUEUE_DISABLE RADV_RRA_TRACE_COPY_AFTER_BUILD
RADV_RRA_TRACE_HISTORY_SIZE RADV_RRA_TRACE_RESOLUTION_SCALE
RADV_RRA_TRACE_VALIDATE RADV_SPM_COUNTERS_CONFIG
RADV_THREAD_TRACE_CACHE_COUNTERS RADV_THREAD_TRACE_INSTRUCTION_TIMING
RADV_THREAD_TRACE_INSTRUCTION_TIMING_SE_MASK RADV_THREAD_TRACE_QUEUE_EVENTS
RADV_TEX_ANISO RADV_TRAP_HANDLER RADV_TRAP_HANDLER_EXCP
MESA_VK_WSI_PRESENT_MODE WINE_GL_VENDOR_REPORT_AMD
""".split())
