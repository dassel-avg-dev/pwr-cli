"""Windows powercfg, Power Mode overlay (powrprof.dll), and battery status."""

import ctypes
import re
import struct
import subprocess
import uuid

_AC_RE = re.compile(r"Current AC Power Setting Index:\s*0x([0-9a-fA-F]+)")
_DC_RE = re.compile(r"Current DC Power Setting Index:\s*0x([0-9a-fA-F]+)")


class PowerCfgError(RuntimeError):
    """Raised when powercfg or powrprof calls fail."""


class GUID(ctypes.Structure):
    """Windows GUID structure (little-endian Data1/2/3)."""

    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class SYSTEM_POWER_STATUS(ctypes.Structure):
    """Win32 SYSTEM_POWER_STATUS structure."""

    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_uint32),
        ("BatteryFullLifeTime", ctypes.c_uint32),
    ]


def uuid_to_guid(guid_str: str) -> GUID:
    """Convert a UUID string into a Windows GUID ctypes struct."""
    raw = uuid.UUID(guid_str).bytes_le
    d1, d2, d3, *d4 = struct.unpack("<IHH8B", raw)
    return GUID(d1, d2, d3, (ctypes.c_ubyte * 8)(*d4))


def guid_to_uuid(guid: GUID) -> str:
    """Convert a Windows GUID ctypes struct into a lowercase UUID string."""
    raw = struct.pack("<IHH8B", guid.Data1, guid.Data2, guid.Data3, *guid.Data4)
    return str(uuid.UUID(bytes_le=raw))


_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run_powercfg(args: list[str]) -> str:
    proc = subprocess.run(
        ["powercfg", *args],
        capture_output=True,
        text=True,
        check=False,
        creationflags=_CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip() or f"exit code {proc.returncode}"
        if "access" in msg.lower() or "denied" in msg.lower():
            msg += " (try running from an elevated Administrator terminal)"
        raise PowerCfgError(f"powercfg {' '.join(args)} failed: {msg}")
    return proc.stdout


def parse_qh_output(output: str) -> tuple[int, int]:
    """Parse AC and DC hex indices from `powercfg /qh` output."""
    ac_match = _AC_RE.search(output)
    dc_match = _DC_RE.search(output)
    if not ac_match or not dc_match:
        raise PowerCfgError("Could not parse AC/DC power setting indices from powercfg output")
    return int(ac_match.group(1), 16), int(dc_match.group(1), 16)


def query_setting(subgroup: str, setting: str) -> tuple[int, int]:
    """Return (ac_value, dc_value) for a setting on SCHEME_CURRENT."""
    out = _run_powercfg(["/qh", "SCHEME_CURRENT", subgroup, setting])
    return parse_qh_output(out)


def set_setting(
    subgroup: str,
    setting: str,
    ac_val: int,
    dc_val: int,
    dry_run: bool = False,
) -> list[str]:
    """Set AC and DC values for a power setting on SCHEME_CURRENT."""
    actions = [
        f"powercfg /setacvalueindex SCHEME_CURRENT {subgroup} {setting} {ac_val}",
        f"powercfg /setdcvalueindex SCHEME_CURRENT {subgroup} {setting} {dc_val}",
    ]
    if not dry_run:
        _run_powercfg(["/setacvalueindex", "SCHEME_CURRENT", subgroup, setting, str(ac_val)])
        _run_powercfg(["/setdcvalueindex", "SCHEME_CURRENT", subgroup, setting, str(dc_val)])
    return actions


def apply_active_scheme(dry_run: bool = False) -> list[str]:
    """Re-apply SCHEME_CURRENT so updated values take effect immediately."""
    action = "powercfg /setactive SCHEME_CURRENT"
    if not dry_run:
        _run_powercfg(["/setactive", "SCHEME_CURRENT"])
    return [action]


def get_overlay_guid() -> str:
    """Read the effective Windows Power Mode overlay GUID."""
    powrprof = ctypes.WinDLL("powrprof.dll")
    fn = powrprof.PowerGetEffectiveOverlayScheme
    fn.argtypes = [ctypes.POINTER(GUID)]
    fn.restype = ctypes.c_uint32
    guid = GUID()
    rc = fn(ctypes.byref(guid))
    if rc != 0:
        raise PowerCfgError(f"PowerGetEffectiveOverlayScheme failed with code {rc}")
    return guid_to_uuid(guid)


def set_overlay_guid(guid_str: str, dry_run: bool = False) -> list[str]:
    """Set the active Windows Power Mode overlay GUID."""
    action = f"PowerSetActiveOverlayScheme({guid_str})"
    if not dry_run:
        powrprof = ctypes.WinDLL("powrprof.dll")
        fn = powrprof.PowerSetActiveOverlayScheme
        fn.argtypes = [ctypes.POINTER(GUID)]
        fn.restype = ctypes.c_uint32
        guid = uuid_to_guid(guid_str)
        rc = fn(ctypes.byref(guid))
        if rc != 0:
            # Some Windows 11/OEM configurations reject specific overlay GUIDs (e.g. code 87);
            # powercfg CPU/GPU settings still apply directly.
            return [f"PowerSetActiveOverlayScheme({guid_str}) skipped (code {rc})"]
    return [action]


def get_system_power_status() -> dict[str, object]:
    """Read AC/battery state, charge %, and Energy Saver flag."""
    status = SYSTEM_POWER_STATUS()
    ok = ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status))
    if not ok:
        raise PowerCfgError("GetSystemPowerStatus failed")
    on_ac = status.ACLineStatus == 1
    pct = None if status.BatteryLifePercent == 255 else int(status.BatteryLifePercent)
    life_sec = None if status.BatteryLifeTime == 0xFFFFFFFF else int(status.BatteryLifeTime)
    return {
        "on_ac": on_ac,
        "battery_percent": pct,
        "energy_saver": bool(status.SystemStatusFlag == 1),
        "battery_life_sec": life_sec,
    }
