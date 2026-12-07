"""Zero-install GPU undervolt presets via NVAPI Pstates20 + nvidia-smi clock cap."""

import ctypes
from dataclasses import dataclass

from pwr import nvapi


@dataclass(frozen=True)
class UvPreset:
    """RTX 4050 undervolt preset (core offset + clock cap + mem offset)."""

    name: str
    core_mhz: int
    max_clock_mhz: int
    mem_mhz: int
    target_mv: int


UV_PRESETS: dict[str, UvPreset] = {
    "battery": UvPreset(
        name="battery",
        core_mhz=150,
        max_clock_mhz=2085,
        mem_mhz=300,
        target_mv=775,
    ),
    "efficient": UvPreset(
        name="efficient",
        core_mhz=150,
        max_clock_mhz=2265,
        mem_mhz=400,
        target_mv=825,
    ),
    "max": UvPreset(
        name="max",
        core_mhz=165,
        max_clock_mhz=2370,
        mem_mhz=400,
        target_mv=850,
    ),
}


def is_admin() -> bool:
    """Return True if running in an elevated Administrator process."""
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def apply_uv(
    core_mhz: int,
    max_clock_mhz: int,
    mem_mhz: int = 0,
    dry_run: bool = False,
    preset_name: str | None = None,
) -> list[str]:
    """Apply core/mem offsets and max clock cap."""
    if not dry_run and not is_admin():
        raise nvapi.NvApiError("Undervolt changes require an Administrator terminal.")
    actions = nvapi.set_pstates20_offsets(core_mhz, mem_mhz, dry_run=dry_run)
    actions.extend(nvapi.lock_gpu_clocks(max_clock_mhz, dry_run=dry_run))
    if not dry_run:
        from pwr import autostart

        autostart.save_last_uv(core_mhz, max_clock_mhz, mem_mhz, preset=preset_name)
    return actions


def reset_uv(dry_run: bool = False) -> list[str]:
    """Reset GPU clock lock and core/memory offsets to stock (0 MHz)."""
    if not dry_run and not is_admin():
        raise nvapi.NvApiError("Resetting undervolt settings requires an Administrator terminal.")
    actions = nvapi.lock_gpu_clocks(None, dry_run=dry_run)
    actions.extend(nvapi.set_pstates20_offsets(0, 0, dry_run=dry_run))
    if not dry_run:
        from pwr import autostart

        autostart.clear_last_uv()
    return actions
