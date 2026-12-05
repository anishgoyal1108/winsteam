"""List the attached HID devices and decide which a session passes to Windows as raw HID."""
import json
import os
import re
import sys
from pathlib import Path
from typing import TypedDict

from winsteam.env import load_config

SYS_HID = Path("/sys/bus/hid/devices")
DEV = Path("/dev")


def hid_root():
    """Where the HID devices are listed; WINSTEAM_SYS_HID overrides it."""
    override = os.environ.get("WINSTEAM_SYS_HID")
    return Path(override) if override else SYS_HID


def dev_root():
    """Where the device nodes are; WINSTEAM_DEV overrides it."""
    override = os.environ.get("WINSTEAM_DEV")
    return Path(override) if override else DEV


# The kernel driver for Valve's controllers; a device it is bound to speaks Steam Input's protocol.
STEAM_INPUT_DRIVER = "hid-steam"

# HID_ID looks like "0003:000028DE:00001304" (bus:vendor:product).
_HID_ID = re.compile(r"^([0-9a-fA-F]+):([0-9a-fA-F]+):([0-9a-fA-F]+)$")

# Wine ignores a PROTON_ENABLE_HIDRAW list longer than its buffer of this many characters.
RAW_LIST_LIMIT = 1023

# Matches a modules.alias line such as "alias hid:b0003g*v000028DEp00001304 hid_steam".
_HID_ALIAS = re.compile(
    r"^alias\s+hid:b[0-9A-Fa-f*]+g[0-9A-Fa-f*]+"
    r"v([0-9A-Fa-f]{8})p([0-9A-Fa-f]{8})\s+(\S+)\s*$")


def vidpid_tag(vid, pid):
    """A device as PROTON_ENABLE_HIDRAW spells it; Wine looks for exactly this form in the list."""
    return f"0x{vid:04X}/0x{pid:04X}"


def driver_of(d):
    """The kernel driver bound to one HID device, or "" for none."""
    try:
        return os.path.basename(os.readlink(d / "driver"))
    except OSError:
        return ""


def modules_alias_path() -> Path:
    """The running kernel's modules.alias, or the file WINSTEAM_MODULES_ALIAS names."""
    override = os.environ.get("WINSTEAM_MODULES_ALIAS")
    if override:
        return Path(override)
    return Path("/lib/modules") / os.uname().release / "modules.alias"


def driver_module(driver):
    """The module a HID driver comes from, as the kernel names it."""
    try:
        return os.path.basename(
            os.readlink(hid_root().parent / "drivers" / driver / "module"))
    except OSError:
        return driver.replace("-", "_")


def driver_products(driver: str = STEAM_INPUT_DRIVER) -> list[str]:
    """Every product the driver's module says it binds, plugged in or not; empty when unknown."""
    module = driver_module(driver)
    try:
        text = modules_alias_path().read_text(errors="replace")
    except OSError:
        return []
    found: set[str] = set()
    for line in text.splitlines():
        m = _HID_ALIAS.match(line)
        if m and m.group(3) == module:
            found.add(vidpid_tag(int(m.group(1), 16), int(m.group(2), 16)))
    return sorted(found)

# HID usage pages worth calling out, so the list is skimmable.
KIND = {
    (0x01, 0x02): "mouse",
    (0x01, 0x04): "joystick",
    (0x01, 0x05): "gamepad",
    (0x01, 0x06): "keyboard",
    (0x01, 0x07): "keypad",
    (0x0C, 0x01): "consumer",
}


def read(p, default=""):
    try:
        return p.read_text(errors="replace").strip()
    except OSError:
        return default


def parse_uevent(d: Path) -> dict[str, str] | None:
    """The KEY=VALUE settings in a device's uevent; None when the file exists but cannot be read."""
    try:
        text = (d / "uevent").read_text(errors="replace")
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    out: dict[str, str] = {}
    for line in text.splitlines():
        key, separator, value = line.partition("=")
        # Anything that is not KEY=VALUE is not a setting.
        if not separator or not key.strip():
            continue
        out[key.strip()] = value
    return out


def guess_kind(d: Path) -> str:
    """Best-effort device class from the report descriptor's usage page/usage."""
    try:
        blob = (d / "report_descriptor").read_bytes()
    except OSError:
        return ""
    page: int | None = None
    usage: int | None = None
    i = 0
    while i < len(blob) and i < 64:
        b = blob[i]
        size = b & 3
        size = 4 if size == 3 else size
        tag = b & 0xFC
        val = int.from_bytes(blob[i + 1:i + 1 + size], "little") if size else 0
        if tag == 0x04 and page is None:      # Usage Page
            page = val
        elif tag == 0x08 and usage is None:   # Usage
            usage = val
        if page is not None and usage is not None:
            break
        i += 1 + size
    if page is None or usage is None:
        return ""
    return KIND.get((page, usage), "")


class HidDevice(TypedDict):
    """One device of scan(), as `winsteam_hid.py --json` prints it."""
    vidpid: str         # "0x28DE/0x1304", the form PROTON_ENABLE_HIDRAW takes
    vendor: str         # "28de"
    product: str        # "1304"
    name: str
    interfaces: int     # its entries under /sys/bus/hid/devices
    kinds: list[str]    # what its report descriptors say it is
    steam_input: bool   # hid-steam is bound to one of its interfaces


class RawHidAnswer(TypedDict):
    """What raw_hid() decides: the user's entries, bound devices, known products, dropped ones."""
    every: bool
    auto: bool
    chosen: list[str]
    bound: list[str]
    known: list[str]
    dropped: list[str]


def devices() -> list[HidDevice]:
    """Every HID device that could be read."""
    return scan()[0]


def scan() -> tuple[list[HidDevice], list[Path]]:
    """(devices, unreadable) -- what was found, and what could not be asked."""
    out: list[HidDevice] = []
    unreadable: list[Path] = []
    root = hid_root()
    if not root.is_dir():
        return out, unreadable
    seen: dict[str, HidDevice] = {}
    for d in sorted(root.iterdir()):
        ue = parse_uevent(d)
        if ue is None:
            unreadable.append(d)
            continue
        m = _HID_ID.match(ue.get("HID_ID", ""))
        if not m:
            continue
        vid, pid = int(m.group(2), 16), int(m.group(3), 16)
        name = ue.get("HID_NAME", d.name)
        tag = vidpid_tag(vid, pid)
        rec = seen.get(tag)
        if rec is None:
            rec = {"vidpid": tag, "vendor": f"{vid:04x}", "product": f"{pid:04x}",
                   "name": name, "interfaces": 0, "kinds": [],
                   "steam_input": False}
            seen[tag] = rec
            out.append(rec)
        rec["interfaces"] += 1
        # One bound interface is enough: the driver may leave others of the device alone.
        if driver_of(d) == STEAM_INPUT_DRIVER:
            rec["steam_input"] = True
        k = guess_kind(d)
        if k and k not in rec["kinds"]:
            rec["kinds"].append(k)
    return out, unreadable


def raw_hid(explicit: str = "", auto: bool = True) -> RawHidAnswer:
    """What a session passes as PROTON_ENABLE_HIDRAW, split by where each entry came from."""
    chosen = list(dict.fromkeys(
        value.strip() for value in explicit.split(",") if value.strip()))
    answer: RawHidAnswer = {"every": "1" in chosen, "auto": bool(auto),
                            "chosen": chosen, "bound": [], "known": [],
                            "dropped": []}
    if answer["every"]:
        answer["chosen"] = ["1"]
        return answer
    if not auto:
        return answer
    have = {value.upper() for value in chosen}

    def add(tag, to):
        if tag.upper() not in have:
            have.add(tag.upper())
            to.append(tag)

    for dev in devices():
        if dev["steam_input"]:
            add(dev["vidpid"], answer["bound"])
    for tag in driver_products():
        add(tag, answer["known"])
    # Products that are not plugged in go first when the list is too long.
    while answer["known"] and len(raw_hid_value(answer)) > RAW_LIST_LIMIT:
        answer["dropped"].insert(0, answer["known"].pop())
    return answer


def unopenable_nodes(answer: RawHidAnswer) -> list[str]:
    """The raw HID nodes of plugged devices a session passes on that this user cannot open."""
    passed = {tag.upper() for tag in answer["chosen"] + answer["bound"] + answer["known"]}
    root = hid_root()
    if not root.is_dir():
        return []
    found = []
    for d in sorted(root.iterdir()):
        m = _HID_ID.match((parse_uevent(d) or {}).get("HID_ID", ""))
        if not m:
            continue
        tag = vidpid_tag(int(m.group(2), 16), int(m.group(3), 16))
        # Every device goes raw with "1"; only a controller's node is expected to open.
        if tag.upper() not in passed and not (
                answer["every"] and driver_of(d) == STEAM_INPUT_DRIVER):
            continue
        for entry in sorted((d / "hidraw").glob("hidraw*")):
            node = dev_root() / entry.name
            if node.exists() and not os.access(node, os.R_OK | os.W_OK):
                found.append(str(node))
    return found


def node_warning(nodes: list[str]) -> str:
    """One clause for the session's raw HID line; "" when every node opens."""
    if not nodes:
        return ""
    return (f"WARNING: this user cannot open {', '.join(nodes)}, so that controller "
            "does not reach Windows Steam as raw HID")


def raw_hid_value(answer: RawHidAnswer) -> str:
    """The PROTON_ENABLE_HIDRAW value for an answer of raw_hid()."""
    return ",".join(answer["chosen"] + answer["bound"] + answer["known"])


def raw_hid_reason(answer: RawHidAnswer) -> str:
    """One line for the log: which entry came from where."""
    if answer["every"]:
        return "every HID device, as configured"
    parts = []
    if answer["chosen"]:
        parts.append(f"{len(answer['chosen'])} configured")
    if answer["bound"]:
        parts.append(f"{', '.join(answer['bound'])} automatic, handled by "
                     f"{STEAM_INPUT_DRIVER}")
    if answer["known"]:
        parts.append(f"{len(answer['known'])} more that {STEAM_INPUT_DRIVER} "
                     "handles when plugged in")
    if answer["dropped"]:
        parts.append(f"{len(answer['dropped'])} left out, the list was full")
    if not answer["auto"]:
        parts.append("Steam Input devices are not added: "
                     "WINSTEAM_HIDRAW_AUTO=0")
    elif not answer["bound"] and not answer["known"]:
        parts.append(f"no device handled by {STEAM_INPUT_DRIVER} was found")
    if len(raw_hid_value(answer)) > RAW_LIST_LIMIT:
        parts.append(f"TOO LONG: Wine ignores a list of more than "
                     f"{RAW_LIST_LIMIT} characters")
    return "; ".join(parts)


def _setting(name, default=""):
    """A setting as winsteam-env.sh resolves it: the environment, then the config file."""
    value = os.environ.get(name)
    if value:
        return value
    return load_config().get(name, default)


def session_answer() -> RawHidAnswer:
    """raw_hid() for the settings a session starts with."""
    return raw_hid(_setting("WINSTEAM_HIDRAW"),
                   _setting("WINSTEAM_HIDRAW_AUTO", "1") != "0")


def raw_list_main() -> int:
    answer = session_answer()
    print(raw_hid_value(answer))
    print("; ".join(part for part in (
        raw_hid_reason(answer), node_warning(unopenable_nodes(answer))) if part))
    return 0


def main(argv: list[str]) -> int:
    if "raw-list" in argv[1:]:
        return raw_list_main()
    devs, unreadable = scan()
    for path in unreadable:
        print(f"  warning: {path} could not be read, so it is not listed",
              file=sys.stderr)
    if "--json" in argv:
        json.dump(devs, sys.stdout, indent=1)
        print()
        # An empty bus exits 1, as the human-readable form does.
        return 0 if devs else 1
    if not devs:
        print("no HID devices found (is /sys/bus/hid mounted?)")
        return 1
    print(f"{'VID/PID':<16} {'ifaces':>6}  {'kinds':<22} name")
    for d in devs:
        mark = "  [Steam Input]" if d["steam_input"] else ""
        print(f"{d['vidpid']:<16} {d['interfaces']:>6}  "
              f"{','.join(d['kinds']) or '-':<22} {d['name'][:44]}{mark}")
    print("\nPick the controller(s) that need raw HID; several can be "
          "comma-separated.\nDevices marked [Steam Input] are passed "
          "automatically unless WINSTEAM_HIDRAW_AUTO=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
