"""NVIDIA DRS (nvapi64.dll) control and nvidia-smi telemetry."""

from collections.abc import Iterable
import ctypes
import subprocess

NVAPI_SETTING_NOT_FOUND = -160
NVDRS_SETTING_TYPE_DWORD = 0


class NvApiError(RuntimeError):
    """Raised when an NVAPI call fails."""


class NVDRS_SETTING_UNION(ctypes.Union):
    """NVDRS_SETTING union payload."""

    _fields_ = [
        ("u32Value", ctypes.c_uint32),
        ("binaryValue", ctypes.c_ubyte * 4100),
        ("wszValue", ctypes.c_wchar * 2048),
    ]


class NVDRS_SETTING_V1(ctypes.Structure):
    """NVDRS_SETTING_V1 struct (sizeof == 12320)."""

    _fields_ = [
        ("version", ctypes.c_uint32),
        ("settingName", ctypes.c_wchar * 2048),
        ("settingId", ctypes.c_uint32),
        ("settingType", ctypes.c_uint32),
        ("settingLocation", ctypes.c_uint32),
        ("isCurrentPredefined", ctypes.c_uint32),
        ("isPredefinedValid", ctypes.c_uint32),
        ("predefinedValue", NVDRS_SETTING_UNION),
        ("currentValue", NVDRS_SETTING_UNION),
    ]


NVDRS_SETTING_VER1 = ctypes.sizeof(NVDRS_SETTING_V1) | (1 << 16)


class _NvApi:
    """Lazy-bound nvapi64.dll interface."""

    def __init__(self) -> None:
        try:
            dll = ctypes.WinDLL("nvapi64.dll")
        except OSError as exc:
            raise NvApiError(f"Could not load nvapi64.dll: {exc}") from exc

        qi = dll.nvapi_QueryInterface
        qi.argtypes = [ctypes.c_uint32]
        qi.restype = ctypes.c_void_p

        def bind(fid: int, restype: object, argtypes: list[object]) -> object:
            addr = qi(fid)
            if not addr:
                raise NvApiError(f"Missing NVAPI function {hex(fid)}")
            return ctypes.CFUNCTYPE(restype, *argtypes)(addr)

        self.initialize = bind(0x0150E828, ctypes.c_int, [])
        self.unload = bind(0xD22BDD7E, ctypes.c_int, [])
        self.get_error_message = bind(0x6C2D048C, ctypes.c_int, [ctypes.c_int, ctypes.c_char_p])
        self.create_session = bind(0x0694D52E, ctypes.c_int, [ctypes.POINTER(ctypes.c_void_p)])
        self.destroy_session = bind(0xDAD9CFF8, ctypes.c_int, [ctypes.c_void_p])
        self.load_settings = bind(0x375DBD6B, ctypes.c_int, [ctypes.c_void_p])
        self.save_settings = bind(0xFCBC7E14, ctypes.c_int, [ctypes.c_void_p])
        self.get_base_profile = bind(
            0xDA8466A0, ctypes.c_int, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        )
        self.get_setting = bind(
            0x73BF8338, ctypes.c_int, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
        )
        self.set_setting = bind(
            0x577DD202, ctypes.c_int, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        )
        self.delete_setting = bind(
            0xE4A26362, ctypes.c_int, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        )

    def check(self, rc: int, op: str) -> None:
        if rc == 0:
            return
        buf = ctypes.create_string_buffer(128)
        self.get_error_message(rc, buf)
        msg = buf.value.decode("ascii", errors="replace") or f"code {rc}"
        raise NvApiError(f"{op} failed: {msg} ({rc})")


class _DrsSession:
    """Context manager for an initialized NVAPI DRS session on the base profile."""

    def __init__(self) -> None:
        self.api = _NvApi()
        self.session = ctypes.c_void_p()
        self.profile = ctypes.c_void_p()
        self._initialized = False

    def __enter__(self) -> "_DrsSession":
        self.api.check(self.api.initialize(), "NvAPI_Initialize")
        self._initialized = True
        self.api.check(self.api.create_session(ctypes.byref(self.session)), "DRS_CreateSession")
        self.api.check(self.api.load_settings(self.session), "DRS_LoadSettings")
        self.api.check(
            self.api.get_base_profile(self.session, ctypes.byref(self.profile)),
            "DRS_GetBaseProfile",
        )
        return self

    def __exit__(self, *_args: object) -> None:
        if self.session:
            self.api.destroy_session(self.session)
        if self._initialized:
            self.api.unload()


def get_drs_settings(setting_ids: Iterable[int]) -> dict[int, int | None]:
    """Read DWORD values for base-profile DRS settings (None if unset)."""
    results: dict[int, int | None] = {}
    with _DrsSession() as drs:
        for sid in setting_ids:
            setting = NVDRS_SETTING_V1()
            setting.version = NVDRS_SETTING_VER1
            rc = drs.api.get_setting(drs.session, drs.profile, sid, ctypes.byref(setting))
            if rc == NVAPI_SETTING_NOT_FOUND:
                results[sid] = None
            else:
                drs.api.check(rc, f"DRS_GetSetting({hex(sid)})")
                results[sid] = int(setting.currentValue.u32Value)
    return results


def apply_drs_settings(updates: dict[int, int | None], dry_run: bool = False) -> list[str]:
    """Set or delete base-profile DRS DWORD settings and save."""
    actions: list[str] = []
    for sid, val in updates.items():
        if val is None:
            actions.append(f"nvapi DRS delete {hex(sid)}")
        else:
            actions.append(f"nvapi DRS set {hex(sid)} = {hex(val)}")

    if dry_run:
        return actions

    with _DrsSession() as drs:
        for sid, val in updates.items():
            if val is None:
                rc = drs.api.delete_setting(drs.session, drs.profile, sid)
                if rc != NVAPI_SETTING_NOT_FOUND:
                    drs.api.check(rc, f"DRS_DeleteProfileSetting({hex(sid)})")
            else:
                setting = NVDRS_SETTING_V1()
                setting.version = NVDRS_SETTING_VER1
                setting.settingId = sid
                setting.settingType = NVDRS_SETTING_TYPE_DWORD
                setting.currentValue.u32Value = val
                drs.api.check(
                    drs.api.set_setting(drs.session, drs.profile, ctypes.byref(setting)),
                    f"DRS_SetSetting({hex(sid)})",
                )
        drs.api.check(drs.api.save_settings(drs.session), "DRS_SaveSettings")
    return actions


def get_gpu_telemetry() -> dict[str, object] | None:
    """Query live RTX GPU telemetry via nvidia-smi, or None if unavailable."""
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,pstate,power.draw,power.default_limit,temperature.gpu,utilization.gpu,clocks.gr,clocks.mem",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None

    parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
    if len(parts) < 8:
        return None

    return {
        "name": parts[0],
        "pstate": parts[1],
        "power_draw_w": parts[2],
        "power_limit_w": parts[3],
        "temp_c": parts[4],
        "util_pct": parts[5],
        "clock_gr_mhz": parts[6],
        "clock_mem_mhz": parts[7],
    }
