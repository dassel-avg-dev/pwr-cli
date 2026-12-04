"""Per-app Windows DirectX GPU preference management (HKCU)."""

import os
import re
import shutil
import winreg

REG_PATH = r"Software\Microsoft\DirectX\UserGpuPreferences"
GLOBAL_KEY_NAME = "DirectXUserGlobalSettings"

MODE_TO_CODE = {
    "auto": 0,
    "igpu": 1,
    "dgpu": 2,
}
CODE_TO_MODE = {v: k for k, v in MODE_TO_CODE.items()}

_GPU_PREF_RE = re.compile(r"(?:^|;)GpuPreference=(\d+)(?:;|$)")


def parse_gpu_pref_code(raw: str) -> int | None:
    """Extract GpuPreference integer code from a registry value string."""
    match = _GPU_PREF_RE.search(raw)
    return int(match.group(1)) if match else None


def merge_gpu_pref_value(existing: str | None, pref_code: int) -> str:
    """Set GpuPreference=<code> while preserving any other DirectX flags."""
    parts: list[str] = []
    if existing:
        for token in existing.split(";"):
            token = token.strip()
            if token and not token.startswith("GpuPreference="):
                parts.append(token)
    return ";".join([f"GpuPreference={pref_code}", *parts]) + ";"


def resolve_exe_path(exe: str) -> str:
    """Resolve an executable name on PATH or normalize a file path."""
    if os.path.sep not in exe and "/" not in exe:
        found = shutil.which(exe)
        if found:
            return os.path.abspath(found)
    return os.path.abspath(exe)


def list_apps() -> list[dict[str, object]]:
    """List all per-app GPU preferences in HKCU."""
    apps: list[dict[str, object]] = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH, 0, winreg.KEY_READ) as key:
            idx = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(key, idx)
                    idx += 1
                except OSError:
                    break
                if name == GLOBAL_KEY_NAME or not isinstance(val, str):
                    continue
                code = parse_gpu_pref_code(val)
                apps.append(
                    {
                        "exe": name,
                        "mode": CODE_TO_MODE.get(code, f"code:{code}"),
                        "raw": val,
                    }
                )
    except FileNotFoundError:
        return []
    return sorted(apps, key=lambda item: str(item["exe"]).lower())


def set_app_gpu(exe: str, mode: str) -> tuple[str, str]:
    """Pin an executable to dgpu, igpu, or auto."""
    if mode not in MODE_TO_CODE:
        raise ValueError(f"Invalid GPU mode: {mode}")
    path = resolve_exe_path(exe)
    code = MODE_TO_CODE[mode]
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, REG_PATH, 0, winreg.KEY_READ | winreg.KEY_WRITE
    ) as key:
        try:
            existing, _ = winreg.QueryValueEx(key, path)
            existing_str = existing if isinstance(existing, str) else None
        except FileNotFoundError:
            existing_str = None
        new_val = merge_gpu_pref_value(existing_str, code)
        winreg.SetValueEx(key, path, 0, winreg.REG_SZ, new_val)
    return path, new_val


def remove_app_gpu(exe: str) -> tuple[str, bool]:
    """Remove an executable's explicit GPU preference."""
    target = resolve_exe_path(exe)
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, REG_PATH, 0, winreg.KEY_READ | winreg.KEY_WRITE
        ) as key:
            exact_name: str | None = None
            idx = 0
            while True:
                try:
                    name, _, _ = winreg.EnumValue(key, idx)
                    idx += 1
                except OSError:
                    break
                if name.lower() == target.lower() or name.lower() == exe.lower():
                    exact_name = name
                    break
            if exact_name is None:
                return target, False
            winreg.DeleteValue(key, exact_name)
            return exact_name, True
    except FileNotFoundError:
        return target, False
