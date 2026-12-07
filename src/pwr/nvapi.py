"""NVIDIA DRS (nvapi64.dll) control and nvidia-smi telemetry."""

from collections.abc import Iterable
import ctypes
import struct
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


_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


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
            creationflags=_CREATE_NO_WINDOW,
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


_CLOCK_MASK_SIZE = 0x182C
_VFP_CURVE_SIZE = 0x1C28
_PSTATES20_SIZE = 0x1C94


def _bind_gpu_api() -> tuple[_NvApi, dict[str, object]]:
    api = _NvApi()
    dll = ctypes.WinDLL("nvapi64.dll")
    qi = dll.nvapi_QueryInterface
    qi.argtypes = [ctypes.c_uint32]
    qi.restype = ctypes.c_void_p

    def bind(fid: int, restype: object, argtypes: list[object]) -> object:
        addr = qi(fid)
        if not addr:
            raise NvApiError(f"Missing NVAPI function {hex(fid)}")
        return ctypes.CFUNCTYPE(restype, *argtypes)(addr)

    fns = {
        "enum_gpus": bind(0xE5AC921F, ctypes.c_int, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]),
        "get_mask": bind(0x507B4B59, ctypes.c_int, [ctypes.c_void_p, ctypes.c_void_p]),
        "get_vfp": bind(0x21537AD4, ctypes.c_int, [ctypes.c_void_p, ctypes.c_void_p]),
        "get_pstates20": bind(0x6FF81213, ctypes.c_int, [ctypes.c_void_p, ctypes.c_void_p]),
        "set_pstates20": bind(0x0F4DAE6B, ctypes.c_int, [ctypes.c_void_p, ctypes.c_void_p]),
    }
    return api, fns


def _first_gpu_handle(api: _NvApi, fns: dict[str, object]) -> ctypes.c_void_p:
    handles = (ctypes.c_void_p * 64)()
    cnt = ctypes.c_uint32(0)
    api.check(fns["enum_gpus"](handles, ctypes.byref(cnt)), "NvAPI_EnumPhysicalGPUs")
    if cnt.value == 0 or not handles[0]:
        raise NvApiError("No NVIDIA physical GPU found")
    return ctypes.c_void_p(handles[0])


def build_pstates20_set_buffer(core_mhz: int, mem_mhz: int) -> bytearray:
    """Build an NV_GPU_PERF_PSTATES20_INFO_V1 buffer for P0 core/mem offsets."""
    if not (-500 <= core_mhz <= 300):
        raise ValueError(f"core_mhz must be between -500 and 300 (got {core_mhz})")
    if not (-500 <= mem_mhz <= 1000):
        raise ValueError(f"mem_mhz must be between -500 and 1000 (got {mem_mhz})")

    buf = bytearray(_PSTATES20_SIZE)
    version = _PSTATES20_SIZE | (1 << 16)
    # Header: version, bIsEditable=0, numPstates=1, numClocks=2, numBaseVoltages=0
    struct.pack_into("<5I", buf, 0, version, 0, 1, 2, 0)
    # Pstate[0] at offset 20: pstateId=0 (P0), flags=0
    struct.pack_into("<2I", buf, 20, 0, 0)
    # Clock[0] at offset 28: domain=0 (GPU Core), type=1 (Delta), editable=1
    struct.pack_into("<3I3i", buf, 28, 0, 1, 1, core_mhz * 1000, 0, 0)
    # Clock[1] at offset 72: domain=4 (Memory), type=1 (Delta), editable=1
    struct.pack_into("<3I3i", buf, 72, 4, 1, 1, mem_mhz * 1000, 0, 0)
    return buf


def get_vf_curve() -> list[dict[str, float | int]]:
    """Read active V/F curve points [{index, mv, mhz}, ...] via NVAPI."""
    api, fns = _bind_gpu_api()
    api.check(api.initialize(), "NvAPI_Initialize")
    try:
        gpu = _first_gpu_handle(api, fns)
        mask_buf = (ctypes.c_ubyte * _CLOCK_MASK_SIZE)()
        ctypes.cast(mask_buf, ctypes.POINTER(ctypes.c_uint32))[0] = _CLOCK_MASK_SIZE | (1 << 16)
        api.check(fns["get_mask"](gpu, mask_buf), "NvAPI_GPU_GetClockBoostMask")

        vfp = (ctypes.c_ubyte * _VFP_CURVE_SIZE)()
        ctypes.cast(vfp, ctypes.POINTER(ctypes.c_uint32))[0] = _VFP_CURVE_SIZE | (1 << 16)
        for i in range(4, 36):
            vfp[i] = mask_buf[i]
        api.check(fns["get_vfp"](gpu, vfp), "NvAPI_GPU_GetVFPCurve")

        dwords = struct.unpack(f"<{_VFP_CURVE_SIZE // 4}I", bytes(vfp))
        pts: list[dict[str, float | int]] = []
        for idx in range(255):
            base = 17 + idx * 7
            if base + 2 >= len(dwords):
                break
            freq_khz = dwords[base + 1]
            volt_uv = dwords[base + 2]
            if freq_khz or volt_uv:
                pts.append({"index": idx, "mv": volt_uv / 1000.0, "mhz": int(round(freq_khz / 1000.0))})
        return pts
    finally:
        api.unload()


def get_pstates20_offsets() -> dict[str, int]:
    """Read current P0 core and memory MHz offsets via NVAPI."""
    api, fns = _bind_gpu_api()
    api.check(api.initialize(), "NvAPI_Initialize")
    try:
        gpu = _first_gpu_handle(api, fns)
        ps = (ctypes.c_ubyte * _PSTATES20_SIZE)()
        ctypes.cast(ps, ctypes.POINTER(ctypes.c_uint32))[0] = _PSTATES20_SIZE | (1 << 16)
        api.check(fns["get_pstates20"](gpu, ps), "NvAPI_GPU_GetPstates20")
        raw = bytes(ps)
        _, _, _, n_clk, _ = struct.unpack_from("<5I", raw, 0)
        core_mhz = 0
        mem_mhz = 0
        for i in range(n_clk):
            dom, _typ, _ed, val_khz, _mn, _mx = struct.unpack_from("<3I3i", raw, 28 + i * 44)
            if dom == 0:
                core_mhz = int(round(val_khz / 1000.0))
            elif dom == 4:
                mem_mhz = int(round(val_khz / 1000.0))
        return {"core_mhz": core_mhz, "mem_mhz": mem_mhz}
    finally:
        api.unload()


def set_pstates20_offsets(core_mhz: int, mem_mhz: int, dry_run: bool = False) -> list[str]:
    """Apply P0 core and memory MHz offsets via NvAPI_GPU_SetPstates20."""
    buf = build_pstates20_set_buffer(core_mhz, mem_mhz)
    action = f"nvapi SetPstates20 core={core_mhz:+d} MHz, mem={mem_mhz:+d} MHz"
    if dry_run:
        return [action]

    api, fns = _bind_gpu_api()
    api.check(api.initialize(), "NvAPI_Initialize")
    try:
        gpu = _first_gpu_handle(api, fns)
        c_buf = (ctypes.c_ubyte * _PSTATES20_SIZE).from_buffer(buf)
        api.check(fns["set_pstates20"](gpu, c_buf), "NvAPI_GPU_SetPstates20")
    finally:
        api.unload()
    return [action]


def lock_gpu_clocks(max_mhz: int | None, min_mhz: int = 210, dry_run: bool = False) -> list[str]:
    """Lock max GPU clock via nvidia-smi -lgc, or reset with -rgc when max_mhz is None."""
    if max_mhz is None:
        cmd = ["nvidia-smi", "-rgc"]
        action = "nvidia-smi -rgc"
    else:
        if not (1000 <= max_mhz <= 2600):
            raise ValueError(f"max_mhz must be between 1000 and 2600 (got {max_mhz})")
        cmd = ["nvidia-smi", "-lgc", f"{min_mhz},{max_mhz}"]
        action = f"nvidia-smi -lgc {min_mhz},{max_mhz}"

    if dry_run:
        return [action]

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
        creationflags=_CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip() or f"exit code {proc.returncode}"
        raise NvApiError(f"{action} failed: {msg}")
    return [action]


def get_gpu_sample() -> dict[str, object] | None:
    """Query numeric RTX GPU sample including throttle flags via nvidia-smi."""
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,pstate,power.draw,power.default_limit,temperature.gpu,utilization.gpu,clocks.gr,clocks.mem,clocks_event_reasons.sw_power_cap,clocks_event_reasons.hw_thermal_slowdown",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
    except OSError:
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None

    parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
    if len(parts) < 10:
        return None

    return {
        "name": parts[0],
        "pstate": parts[1],
        "power_draw_w": float(parts[2]),
        "power_limit_w": float(parts[3]),
        "temp_c": float(parts[4]),
        "util_pct": float(parts[5]),
        "clock_gr_mhz": float(parts[6]),
        "clock_mem_mhz": float(parts[7]),
        "sw_power_cap": parts[8].lower() == "active",
        "hw_thermal_slowdown": parts[9].lower() == "active",
    }
