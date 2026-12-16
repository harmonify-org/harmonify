"""Reaching the phones over USB. Linux: one udev rule file that gives the person at this computer the phones (hdc,
adb) and /dev/kvm through `uaccess`, installed with one admin prompt from a constant script: nothing of the
user's is pasted into it. Windows: harmonify binds or installs no driver; it finds the phones Windows sees
with a driver problem and names what to do."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from harmonify.system import host

RULE_PATH = Path("/etc/udev/rules.d/70-harmonify.rules")  # 70: before 73-seat-late.rules, which applies uaccess
RULE = """\
# Made by harmonify: lets the person logged in at this computer use phones over USB (hdc, adb) and the Android
# emulator (/dev/kvm). Remove it with: sudo rm /etc/udev/rules.d/70-harmonify.rules
SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="12d1", TAG+="uaccess"
SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ENV{ID_USB_INTERFACES}=="*:ff4201:*", TAG+="uaccess"
SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ENV{ID_USB_INTERFACES}=="*:ff5001:*", TAG+="uaccess"
KERNEL=="kvm", TAG+="uaccess"
"""
UNDO = f"sudo rm {RULE_PATH}"


def rule_installed(path: Path = RULE_PATH) -> bool:
    """The file holds exactly harmonify's rule (another content is offered for replacing)."""
    try:
        return path.read_text(encoding="utf-8") == RULE
    except (OSError, UnicodeDecodeError):
        return False


def rule_argv(path: Path = RULE_PATH) -> list[str]:
    """The admin command that installs the rule: written as `.new`, renamed, then udev reloads and applies it to the
    phones and /dev/kvm already there. The here-document's quoted delimiter keeps the text as it is."""
    new = f"{path}.new"
    script = (f"umask 022; mkdir -p {path.parent} && cat > {new} <<\"EOF\"\n{RULE}EOF\n"  # paths without spaces
              f"mv -f {new} {path} && udevadm control --reload-rules && "
              f"udevadm trigger --subsystem-match=usb --subsystem-match=misc")
    return ["/bin/sh", "-c", script]


# present devices in an error state, with their hardware and compatible IDs, as JSON
PNP = ("$d = @(Get-PnpDevice -PresentOnly -Status ERROR -ErrorAction SilentlyContinue | ForEach-Object "
       "{ [pscustomobject]@{ id = $_.InstanceId; ids = @($_.HardwareID) + @($_.CompatibleID) } }); "
       "ConvertTo-Json -InputObject $d -Compress -Depth 3")
ADB_INTERFACE = "CLASS_FF&SUBCLASS_42&PROT_01"  # the ADB interface, every Android maker's
HUAWEI = "VID_12D1"
# the maker's USB driver page by USB vendor ID; Android's own list of the makers' pages for the rest it names
OEM_LIST = "https://developer.android.com/studio/run/oem-usb"
DRIVER_PAGES = {"18D1": "https://developer.android.com/studio/run/win-usb",  # Google
                "04E8": "https://developer.samsung.com/android-usb-driver",  # Samsung
                "2717": OEM_LIST, "22D9": OEM_LIST, "2D95": OEM_LIST}  # Xiaomi, OPPO, vivo


def problem_devices() -> list[tuple[str, list[str]]]:
    """Windows' present devices with a driver problem: (instance ID, upper-case hardware and compatible IDs). Empty
    elsewhere, or when Windows can't say."""
    if sys.platform != "win32":
        return []
    try:
        out = subprocess.run([host.powershell(), "-NoProfile", "-NonInteractive", "-Command", PNP], stdin=subprocess.DEVNULL,
                             capture_output=True, encoding="utf-8", errors="replace", timeout=20).stdout
        found = json.loads(out or "[]")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return []
    return [(str(d.get("id") or "").upper(), [i.upper() for i in d.get("ids") or [] if isinstance(i, str)])
            for d in found if isinstance(d, dict)] if isinstance(found, list) else []


def android_driver_problem() -> str | None:
    """An Android phone Windows sees with a driver problem: its maker's driver page ("" for a maker not in the
    table); None when there is none."""
    for instance, ids in problem_devices():
        if any(ADB_INTERFACE in i for i in ids):
            vid = re.search(r"VID_([0-9A-F]{4})", " ".join([instance, *ids]))
            return DRIVER_PAGES.get(vid[1] if vid else "", "")
    return None


def harmony_driver_problem() -> bool:
    """A Huawei USB device Windows sees with a driver problem (the WinUSB walk-through fixes it)."""
    return any(HUAWEI in " ".join([instance, *ids]) for instance, ids in problem_devices())
