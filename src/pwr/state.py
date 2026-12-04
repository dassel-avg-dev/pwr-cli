"""Baseline snapshot capture and restore for pwr."""

import json
from pathlib import Path

from pwr import nvapi, powercfg
from pwr.profiles import TRACKED_DRS_IDS, TRACKED_POWERCFG_SETTINGS

BASELINE_PATH = Path.home() / ".pwr" / "baseline.json"


def capture_current_state() -> dict[str, object]:
    """Capture current powercfg, overlay, and NVIDIA DRS settings."""
    pwr_vals: dict[str, dict[str, object]] = {}
    for name, (subgroup, setting) in TRACKED_POWERCFG_SETTINGS.items():
        ac, dc = powercfg.query_setting(subgroup, setting)
        pwr_vals[name] = {
            "subgroup": subgroup,
            "setting": setting,
            "ac": ac,
            "dc": dc,
        }

    overlay_guid = powercfg.get_overlay_guid()
    drs_raw = nvapi.get_drs_settings(TRACKED_DRS_IDS)
    drs_vals = {str(sid): val for sid, val in drs_raw.items()}

    return {
        "powercfg": pwr_vals,
        "overlay_guid": overlay_guid,
        "nvapi_drs": drs_vals,
    }


def ensure_baseline(path: Path = BASELINE_PATH) -> bool:
    """Save baseline.json once before the first mutation. Returns True if created."""
    if path.exists():
        return False
    snapshot = capture_current_state()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    return True


def restore_baseline(path: Path = BASELINE_PATH, dry_run: bool = False) -> list[str]:
    """Restore settings from baseline.json."""
    if not path.exists():
        raise FileNotFoundError(
            f"No baseline snapshot found at {path}. Run a profile command first."
        )
    data = json.loads(path.read_text(encoding="utf-8"))
    actions: list[str] = []

    for item in data.get("powercfg", {}).values():
        actions.extend(
            powercfg.set_setting(
                item["subgroup"],
                item["setting"],
                int(item["ac"]),
                int(item["dc"]),
                dry_run=dry_run,
            )
        )
    actions.extend(powercfg.apply_active_scheme(dry_run=dry_run))

    overlay_guid = data.get("overlay_guid")
    if overlay_guid:
        actions.extend(powercfg.set_overlay_guid(overlay_guid, dry_run=dry_run))

    drs_updates = {int(sid): val for sid, val in data.get("nvapi_drs", {}).items()}
    if drs_updates:
        actions.extend(nvapi.apply_drs_settings(drs_updates, dry_run=dry_run))

    return actions
