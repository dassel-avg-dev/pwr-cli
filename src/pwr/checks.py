"""Environment and hardware compatibility checks for `pwr`."""

from collections.abc import Iterable
import ctypes
from dataclasses import dataclass
import os
import sys

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows fallback
    winreg = None  # type: ignore[assignment]

from pwr import nvapi, powercfg
from pwr.profiles import TRACKED_DRS_IDS, TRACKED_POWERCFG_SETTINGS

DRS_DIR = r"C:\ProgramData\NVIDIA Corporation\Drs"
BIOS_REG_PATH = r"HARDWARE\DESCRIPTION\System\BIOS"


@dataclass(frozen=True)
class CheckResult:
    """Result of a single environment or hardware constraint check."""

    name: str
    status: str  # "PASS", "WARN", or "FAIL"
    detail: str
    blocking: bool


def assert_supported_platform() -> None:
    """Fast preflight guard ensuring Windows OS and 64-bit Python."""
    if sys.platform != "win32":
        raise RuntimeError(
            f"Unsupported OS '{sys.platform}': pwr requires Windows 10/11 "
            "(powercfg.exe, powrprof.dll, kernel32.dll, winreg, nvapi64.dll)."
        )
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        bits = ctypes.sizeof(ctypes.c_void_p) * 8
        raise RuntimeError(
            f"Unsupported Python architecture ({bits}-bit): pwr requires 64-bit Python "
            "to load nvapi64.dll."
        )


def has_blocking_failures(results: Iterable[CheckResult]) -> bool:
    """Return True if any blocking check reported FAIL."""
    return any(r.blocking and r.status == "FAIL" for r in results)


def _read_system_model() -> str:
    """Read system product name or family from HKLM BIOS registry (fast, no WMI)."""
    if winreg is None:
        return ""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, BIOS_REG_PATH, 0, winreg.KEY_READ) as key:
            for value_name in ("SystemProductName", "SystemFamily"):
                try:
                    val, _ = winreg.QueryValueEx(key, value_name)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
                except OSError:
                    continue
    except OSError:
        return ""
    return ""


def run_checks() -> list[CheckResult]:
    """Run all hard and soft environment/hardware compatibility checks."""
    results: list[CheckResult] = []

    # a) Operating system (hard)
    is_win = sys.platform == "win32"
    if is_win:
        results.append(CheckResult("os", "PASS", f"Windows ({sys.platform})", blocking=True))
    else:
        results.append(
            CheckResult(
                "os",
                "FAIL",
                f"Unsupported OS '{sys.platform}'; requires Windows 10/11 "
                "(powercfg, powrprof.dll, kernel32.dll, winreg, nvapi64.dll)",
                blocking=True,
            )
        )

    # b) Python architecture (hard)
    ptr_size = ctypes.sizeof(ctypes.c_void_p)
    is_64bit = ptr_size == 8
    if is_64bit:
        results.append(CheckResult("python_arch", "PASS", "64-bit Python", blocking=True))
    else:
        results.append(
            CheckResult(
                "python_arch",
                "FAIL",
                f"{ptr_size * 8}-bit Python detected; 64-bit Python is required to load nvapi64.dll",
                blocking=True,
            )
        )

    # c) NVAPI DRS access (hard)
    if not is_win:
        results.append(
            CheckResult("nvapi", "FAIL", "Skipped: requires Windows to load nvapi64.dll", blocking=True)
        )
    elif not is_64bit:
        results.append(
            CheckResult("nvapi", "FAIL", "Skipped: requires 64-bit Python to load nvapi64.dll", blocking=True)
        )
    else:
        try:
            nvapi.get_drs_settings(TRACKED_DRS_IDS)
        except (nvapi.NvApiError, OSError) as exc:
            results.append(CheckResult("nvapi", "FAIL", str(exc), blocking=True))
        else:
            results.append(
                CheckResult(
                    "nvapi",
                    "PASS",
                    f"nvapi64.dll loaded; {len(TRACKED_DRS_IDS)} DRS base-profile settings readable",
                    blocking=True,
                )
            )

    # d) powercfg GUIDs on SCHEME_CURRENT (hard)
    if not is_win:
        results.append(
            CheckResult("powercfg_guids", "FAIL", "Skipped: requires Windows powercfg.exe", blocking=True)
        )
    else:
        missing: list[str] = []
        for setting_name, (subgroup, setting) in TRACKED_POWERCFG_SETTINGS.items():
            try:
                powercfg.query_setting(subgroup, setting)
            except (powercfg.PowerCfgError, OSError):
                missing.append(setting_name)
        if not missing:
            results.append(
                CheckResult(
                    "powercfg_guids",
                    "PASS",
                    f"All {len(TRACKED_POWERCFG_SETTINGS)} tracked powercfg GUIDs present on SCHEME_CURRENT",
                    blocking=True,
                )
            )
        else:
            results.append(
                CheckResult(
                    "powercfg_guids",
                    "FAIL",
                    f"Missing or unreadable powercfg GUIDs on SCHEME_CURRENT: {', '.join(missing)}",
                    blocking=True,
                )
            )

    # e) nvidia-smi optional telemetry (soft)
    telemetry = nvapi.get_gpu_telemetry()
    if telemetry is not None:
        gpu_name = str(telemetry.get("name", ""))
        results.append(
            CheckResult(
                "nvidia_smi",
                "PASS",
                f"nvidia-smi telemetry available ({gpu_name or 'unknown GPU'})",
                blocking=False,
            )
        )
    else:
        gpu_name = ""
        results.append(
            CheckResult(
                "nvidia_smi",
                "WARN",
                "nvidia-smi unavailable or returned no GPU data (optional live telemetry disabled)",
                blocking=False,
            )
        )

    # f) NVIDIA DRS folder write permissions (soft)
    if not is_win:
        results.append(
            CheckResult("drs_permissions", "WARN", "Skipped on non-Windows platform", blocking=False)
        )
    elif os.path.isdir(DRS_DIR) and os.access(DRS_DIR, os.W_OK):
        results.append(
            CheckResult("drs_permissions", "PASS", f"{DRS_DIR} exists and is writable", blocking=False)
        )
    elif not os.path.isdir(DRS_DIR):
        results.append(
            CheckResult(
                "drs_permissions",
                "WARN",
                f"{DRS_DIR} not found; Administrator elevation or NVIDIA driver install may be needed",
                blocking=False,
            )
        )
    else:
        results.append(
            CheckResult(
                "drs_permissions",
                "WARN",
                f"{DRS_DIR} is not writable; Administrator elevation may be needed to save DRS profiles",
                blocking=False,
            )
        )

    # g) Reference hardware match (soft)
    model = _read_system_model() if is_win else ""
    if "Victus" in model and "4050" in gpu_name:
        results.append(
            CheckResult(
                "reference_hardware",
                "PASS",
                f"Matched reference hardware: {model} + {gpu_name}",
                blocking=False,
            )
        )
    else:
        detected_model = model or "unknown system"
        detected_gpu = gpu_name or "unknown GPU"
        results.append(
            CheckResult(
                "reference_hardware",
                "WARN",
                f"Detected {detected_model} + {detected_gpu}; profiles "
                "(2500 MHz low cap, EPP targets, Switchable Graphics) were calibrated "
                "for HP Victus 15-fb3xxx + RTX 4050",
                blocking=False,
            )
        )

    return results
