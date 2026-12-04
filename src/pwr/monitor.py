"""1 Hz GPU performance-per-watt telemetry logger and run comparator."""

from datetime import datetime, timezone
import json
from pathlib import Path
import time

from pwr import nvapi, powercfg

RUNS_PATH = Path.home() / ".pwr" / "runs.json"


def summarize_samples(
    samples: list[dict[str, object]],
    label: str,
    score: float | None = None,
    min_util: float = 50.0,
) -> dict[str, object]:
    """Aggregate 1 Hz GPU samples into perf-per-watt metrics."""
    if not samples:
        raise ValueError("No GPU samples collected")

    active = [s for s in samples if float(s["util_pct"]) >= min_util]
    filtered = bool(active)
    used = active if active else samples

    clocks = [float(s["clock_gr_mhz"]) for s in used]
    powers = [float(s["power_draw_w"]) for s in used]
    temps = [float(s["temp_c"]) for s in used]
    n = len(used)

    avg_clock = sum(clocks) / n
    avg_power = sum(powers) / n
    mhz_per_watt = (avg_clock / avg_power) if avg_power > 0 else 0.0
    score_per_watt = (score / avg_power) if (score is not None and avg_power > 0) else None
    power_cap_pct = (sum(1 for s in used if s.get("sw_power_cap")) / n) * 100.0
    thermal_pct = (sum(1 for s in used if s.get("hw_thermal_slowdown")) / n) * 100.0

    return {
        "label": label,
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "on_ac": bool(used[-1].get("on_ac", True)),
        "filtered": filtered,
        "sample_count": n,
        "total_samples": len(samples),
        "avg_clock_mhz": round(avg_clock, 1),
        "min_clock_mhz": round(min(clocks), 1),
        "max_clock_mhz": round(max(clocks), 1),
        "avg_power_w": round(avg_power, 2),
        "peak_power_w": round(max(powers), 2),
        "mhz_per_watt": round(mhz_per_watt, 2),
        "score": score,
        "score_per_watt": round(score_per_watt, 2) if score_per_watt is not None else None,
        "power_cap_pct": round(power_cap_pct, 1),
        "thermal_throttle_pct": round(thermal_pct, 1),
        "max_temp_c": round(max(temps), 1),
    }


def load_runs(path: Path = RUNS_PATH) -> list[dict[str, object]]:
    """Load saved benchmark runs from runs.json."""
    if not path.exists():
        return []
    return list(json.loads(path.read_text(encoding="utf-8")))


def save_run(summary: dict[str, object], path: Path = RUNS_PATH) -> None:
    """Append a run summary to runs.json."""
    runs = load_runs(path)
    runs.append(summary)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(runs, indent=2), encoding="utf-8")


def clear_runs(path: Path = RUNS_PATH) -> bool:
    """Delete runs.json if present. Returns True if removed."""
    if path.exists():
        path.unlink()
        return True
    return False


def record_run(
    label: str,
    duration: float | None = None,
    interval: float = 1.0,
    score: float | None = None,
    save: bool = False,
    min_util: float = 50.0,
    path: Path = RUNS_PATH,
) -> dict[str, object]:
    """Poll GPU telemetry at 1 Hz until duration expires or Ctrl+C."""
    samples: list[dict[str, object]] = []
    start = time.monotonic()
    try:
        while True:
            sample = nvapi.get_gpu_sample()
            if sample is not None:
                try:
                    sample["on_ac"] = powercfg.get_system_power_status()["on_ac"]
                except powercfg.PowerCfgError:
                    sample["on_ac"] = True
                samples.append(sample)
            if duration is not None and (time.monotonic() - start) >= duration:
                break
            time.sleep(interval)
    except KeyboardInterrupt:
        pass

    summary = summarize_samples(samples, label=label, score=score, min_util=min_util)
    if save:
        save_run(summary, path=path)
    return summary


def format_summary(s: dict[str, object]) -> str:
    """Format a single run summary for terminal display."""
    src = "AC" if s["on_ac"] else "Battery"
    lines = [
        f"Run '{s['label']}' ({src}, {s['sample_count']}/{s['total_samples']} active samples):",
        f"  Clock (avg/min/max) : {s['avg_clock_mhz']} / {s['min_clock_mhz']} / {s['max_clock_mhz']} MHz",
        f"  Power (avg/peak)    : {s['avg_power_w']} W / {s['peak_power_w']} W",
        f"  Efficiency          : {s['mhz_per_watt']} MHz/W",
    ]
    if s.get("score") is not None:
        lines.append(f"  Score / Watt        : {s['score']} ({s['score_per_watt']} pts/W)")
    lines.append(
        f"  Throttling / Temp   : PowerCap {s['power_cap_pct']}% | Thermal {s['thermal_throttle_pct']}% | Max {s['max_temp_c']}C"
    )
    return "\n".join(lines)


def format_compare_table(runs: list[dict[str, object]]) -> str:
    """Format saved runs sorted by score_per_watt (if any) or mhz_per_watt."""
    if not runs:
        return "No saved monitor runs yet."
    has_scores = any(r.get("score_per_watt") is not None for r in runs)
    ordered = sorted(
        runs,
        key=lambda r: (
            r.get("score_per_watt") if (has_scores and r.get("score_per_watt") is not None) else -1.0,
            float(r.get("mhz_per_watt", 0.0)),
        ),
        reverse=True,
    )
    header = f"{'Label':<16} {'Src':<4} {'AvgMHz':>7} {'AvgW':>6} {'MHz/W':>7} {'Score/W':>8} {'PwrCap%':>8} {'MaxC':>6}"
    rows = [header, "-" * len(header)]
    for r in ordered:
        src = "AC" if r.get("on_ac", True) else "DC"
        spw = f"{r['score_per_watt']:.2f}" if r.get("score_per_watt") is not None else "-"
        rows.append(
            f"{str(r['label'])[:16]:<16} {src:<4} {r['avg_clock_mhz']:>7.1f} {r['avg_power_w']:>6.2f} "
            f"{r['mhz_per_watt']:>7.2f} {spw:>8} {r['power_cap_pct']:>7.1f}% {r['max_temp_c']:>5.1f}C"
        )
    return "\n".join(rows)
