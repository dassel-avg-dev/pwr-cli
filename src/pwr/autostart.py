"""Saved configuration, crash fuse, and Windows Task Scheduler autostart for pwr."""

from collections.abc import Callable
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from pwr import nvapi, undervolt
from pwr.profiles import CPU_PROFILES, GPU_PROFILES

TASK_NAME = "pwr-autostart"
SAVED_PATH = Path.home() / ".pwr" / "saved.json"
LAST_UV_PATH = Path.home() / ".pwr" / "last_uv.json"
FUSE_PATH = Path.home() / ".pwr" / "uv.pending"
LOG_PATH = Path.home() / ".pwr" / "autostart.log"

_UNSET: Any = object()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_saved(path: Path | None = None) -> dict[str, Any] | None:
    """Load saved configuration from saved.json, or None if not present."""
    target = SAVED_PATH if path is None else path
    if not target.exists():
        return None
    return dict(json.loads(target.read_text(encoding="utf-8")))


def update_saved(
    cpu_profile: Any = _UNSET,
    gpu_profile: Any = _UNSET,
    uv: Any = _UNSET,
    path: Path | None = None,
) -> dict[str, Any]:
    """Update saved.json while preserving omitted fields. Passing None clears a field."""
    target = SAVED_PATH if path is None else path
    data = load_saved(target) or {}

    if cpu_profile is not _UNSET:
        if cpu_profile is None:
            data.pop("cpu_profile", None)
        else:
            if cpu_profile not in CPU_PROFILES:
                raise ValueError(f"Unknown CPU profile: {cpu_profile!r}")
            data["cpu_profile"] = str(cpu_profile)

    if gpu_profile is not _UNSET:
        if gpu_profile is None:
            data.pop("gpu_profile", None)
        else:
            if gpu_profile not in GPU_PROFILES:
                raise ValueError(f"Unknown GPU profile: {gpu_profile!r}")
            data["gpu_profile"] = str(gpu_profile)

    if uv is not _UNSET:
        if uv is None:
            data.pop("uv", None)
        else:
            data["uv"] = {
                "core_mhz": int(uv["core_mhz"]),
                "max_clock_mhz": int(uv["max_clock_mhz"]),
                "mem_mhz": int(uv.get("mem_mhz", 0)),
                "preset": uv.get("preset"),
            }

    data["updated_at"] = _utc_now_iso()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data


def clear_saved(path: Path | None = None) -> bool:
    """Delete saved.json if present. Returns True if removed."""
    target = SAVED_PATH if path is None else path
    if target.exists():
        target.unlink()
        return True
    return False


def save_last_uv(
    core_mhz: int,
    max_clock_mhz: int,
    mem_mhz: int,
    preset: str | None = None,
    path: Path | None = None,
) -> None:
    """Persist the last applied undervolt parameters to last_uv.json."""
    target = LAST_UV_PATH if path is None else path
    payload = {
        "core_mhz": int(core_mhz),
        "max_clock_mhz": int(max_clock_mhz),
        "mem_mhz": int(mem_mhz),
        "preset": preset,
        "updated_at": _utc_now_iso(),
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def clear_last_uv(path: Path | None = None) -> None:
    """Delete last_uv.json if present."""
    target = LAST_UV_PATH if path is None else path
    if target.exists():
        target.unlink()


def load_last_uv(path: Path | None = None) -> dict[str, Any] | None:
    """Load last applied undervolt from last_uv.json, or None if missing."""
    target = LAST_UV_PATH if path is None else path
    if not target.exists():
        return None
    return dict(json.loads(target.read_text(encoding="utf-8")))


def snapshot_current_to_saved(
    cpu_profile: str | None,
    gpu_profile: str | None,
    last_uv_path: Path | None = None,
    saved_path: Path | None = None,
) -> dict[str, Any]:
    """Snapshot detected CPU/GPU profiles and active undervolt into saved.json."""
    uv_target = LAST_UV_PATH if last_uv_path is None else last_uv_path
    save_target = SAVED_PATH if saved_path is None else saved_path
    valid_cpu = cpu_profile if cpu_profile in CPU_PROFILES else None
    valid_gpu = gpu_profile if gpu_profile in GPU_PROFILES else None

    uv_to_save: dict[str, Any] | None = None
    last_uv = load_last_uv(uv_target)
    if last_uv is not None:
        try:
            offsets = nvapi.get_pstates20_offsets()
        except (nvapi.NvApiError, OSError):
            offsets = None

        if offsets is not None:
            cur_core = int(offsets.get("core_mhz", 0))
            cur_mem = int(offsets.get("mem_mhz", 0))
            non_zero = (cur_core != 0) or (cur_mem != 0)
            matches_last = (
                cur_core == int(last_uv.get("core_mhz", 0))
                and cur_mem == int(last_uv.get("mem_mhz", 0))
            )
            if non_zero or matches_last:
                uv_to_save = {
                    "core_mhz": int(last_uv["core_mhz"]),
                    "max_clock_mhz": int(last_uv["max_clock_mhz"]),
                    "mem_mhz": int(last_uv.get("mem_mhz", 0)),
                    "preset": last_uv.get("preset"),
                }

    if valid_cpu is None and valid_gpu is None and uv_to_save is None:
        raise ValueError(
            "Nothing to save: neither a known CPU/GPU profile nor an active undervolt was detected."
        )

    return update_saved(
        cpu_profile=valid_cpu,
        gpu_profile=valid_gpu,
        uv=uv_to_save,
        path=save_target,
    )


def is_fuse_tripped(fuse_path: Path | None = None) -> bool:
    """Return True if the crash fuse sentinel file (uv.pending) exists."""
    target = FUSE_PATH if fuse_path is None else fuse_path
    return target.exists()


def clear_fuse(fuse_path: Path | None = None) -> bool:
    """Remove the crash fuse sentinel file if present. Returns True if removed."""
    target = FUSE_PATH if fuse_path is None else fuse_path
    if target.exists():
        target.unlink()
        return True
    return False


def append_log(message: str, log_path: Path | None = None) -> None:
    """Append a timestamped log line to autostart.log."""
    target = LOG_PATH if log_path is None else log_path
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as fh:
        fh.write(f"{_utc_now_iso()} {message}\n")


def read_recent_log(lines: int = 5, log_path: Path | None = None) -> list[str]:
    """Return the last N lines of autostart.log."""
    target = LOG_PATH if log_path is None else log_path
    if lines <= 0 or not target.exists():
        return []
    content = target.read_text(encoding="utf-8").splitlines()
    return content[-lines:]


def format_saved_summary(saved: dict[str, Any] | None) -> str:
    """Format saved configuration as a single-line human-readable summary."""
    if not saved:
        return "none"
    parts: list[str] = []
    if saved.get("cpu_profile"):
        parts.append(f"CPU={saved['cpu_profile']}")
    if saved.get("gpu_profile"):
        parts.append(f"GPU={saved['gpu_profile']}")
    uv = saved.get("uv")
    if uv:
        preset = uv.get("preset")
        detail = f"{int(uv['core_mhz']):+d}/{int(uv['max_clock_mhz'])}/{int(uv.get('mem_mhz', 0)):+d} MHz"
        if preset:
            parts.append(f"UV={preset} ({detail})")
        else:
            parts.append(f"UV={detail}")
    return ", ".join(parts) if parts else "empty"


def apply_saved(
    apply_cpu_fn: Callable[..., list[str]],
    apply_gpu_fn: Callable[..., list[str]],
    autostart: bool = False,
    skip_uv: bool = False,
    fuse_wait: float = 10.0,
    dry_run: bool = False,
    saved_path: Path | None = None,
    fuse_path: Path | None = None,
    log_path: Path | None = None,
) -> dict[str, Any]:
    """Apply saved CPU/GPU profiles and (with crash-fuse protection on autostart) GPU undervolt."""
    saved_path = SAVED_PATH if saved_path is None else saved_path
    fuse_path = FUSE_PATH if fuse_path is None else fuse_path
    log_path = LOG_PATH if log_path is None else log_path
    saved = load_saved(saved_path)
    if saved is None:
        if autostart and not dry_run:
            append_log(f"ERROR: No saved configuration found at {saved_path}", log_path=log_path)
        raise FileNotFoundError(
            f"No saved configuration found at {saved_path}. Run 'pwr save' or use '--save' first."
        )

    cpu_prof = saved.get("cpu_profile")
    gpu_prof = saved.get("gpu_profile")
    uv = saved.get("uv")

    actions: list[str] = []
    if cpu_prof:
        actions.extend(apply_cpu_fn(cpu_prof, dry_run=dry_run))
    if gpu_prof:
        actions.extend(apply_gpu_fn(gpu_prof, dry_run=dry_run))

    uv_applied = False
    uv_skipped_fuse = False
    uv_skipped_flag = False
    gpu_sample: dict[str, object] | None = None

    if uv:
        core_mhz = int(uv["core_mhz"])
        max_clock_mhz = int(uv["max_clock_mhz"])
        mem_mhz = int(uv.get("mem_mhz", 0))
        preset_name = uv.get("preset")

        if skip_uv:
            uv_skipped_flag = True
            if autostart and not dry_run:
                append_log(
                    f"OK: applied cpu={cpu_prof} gpu={gpu_prof} (UV skipped via --skip-uv)",
                    log_path=log_path,
                )
        elif autostart and not dry_run:
            if fuse_path.exists():
                uv_skipped_fuse = True
                append_log(
                    "WARNING: CRASH FUSE TRIPPED (uv.pending exists) — skipping GPU undervolt "
                    "to prevent a boot loop. Run 'pwr autostart clear-fuse' once stable.",
                    log_path=log_path,
                )
            else:
                fuse_path.parent.mkdir(parents=True, exist_ok=True)
                fuse_payload = {
                    "timestamp": _utc_now_iso(),
                    "uv": {
                        "core_mhz": core_mhz,
                        "max_clock_mhz": max_clock_mhz,
                        "mem_mhz": mem_mhz,
                        "preset": preset_name,
                    },
                }
                fuse_path.write_text(json.dumps(fuse_payload, indent=2), encoding="utf-8")
                uv_actions = undervolt.apply_uv(
                    core_mhz,
                    max_clock_mhz,
                    mem_mhz,
                    dry_run=False,
                    preset_name=preset_name,
                )
                actions.extend(uv_actions)
                uv_applied = True
                if fuse_wait > 0:
                    time.sleep(fuse_wait)
                try:
                    gpu_sample = nvapi.get_gpu_sample()
                except Exception:
                    gpu_sample = None
                if fuse_path.exists():
                    fuse_path.unlink()
                append_log(
                    f"OK: applied cpu={cpu_prof} gpu={gpu_prof} "
                    f"uv={core_mhz:+d}/{max_clock_mhz}/{mem_mhz:+d} MHz",
                    log_path=log_path,
                )
        elif autostart and dry_run:
            if fuse_path.exists():
                uv_skipped_fuse = True
                actions.append("skip UV: CRASH FUSE TRIPPED (uv.pending exists)")
            else:
                actions.append(f"write crash fuse {fuse_path}")
                actions.extend(
                    undervolt.apply_uv(
                        core_mhz,
                        max_clock_mhz,
                        mem_mhz,
                        dry_run=True,
                        preset_name=preset_name,
                    )
                )
                actions.append(f"wait {fuse_wait}s then clear crash fuse {fuse_path}")
        else:
            # Manual `pwr apply`
            if not dry_run and fuse_path.exists():
                fuse_path.unlink()
            actions.extend(
                undervolt.apply_uv(
                    core_mhz,
                    max_clock_mhz,
                    mem_mhz,
                    dry_run=dry_run,
                    preset_name=preset_name,
                )
            )
            uv_applied = not dry_run
    elif autostart and not dry_run:
        append_log(f"OK: applied cpu={cpu_prof} gpu={gpu_prof} (no uv)", log_path=log_path)

    return {
        "cpu_profile": cpu_prof,
        "gpu_profile": gpu_prof,
        "uv": uv,
        "actions": actions,
        "uv_applied": uv_applied,
        "uv_skipped_fuse": uv_skipped_fuse,
        "uv_skipped_flag": uv_skipped_flag,
        "gpu_sample": gpu_sample,
        "dry_run": dry_run,
        "autostart": autostart,
    }


def resolve_pythonw_exe(python_exe: str | None = None) -> str:
    """Return sibling pythonw.exe if it exists, otherwise the given python executable."""
    exe = Path(python_exe if python_exe is not None else sys.executable)
    candidate = exe.with_name("pythonw.exe")
    if candidate.exists():
        return str(candidate)
    return str(exe)


def _current_user_id() -> str:
    domain = os.environ.get("USERDOMAIN")
    user = os.environ.get("USERNAME") or getpass.getuser()
    return f"{domain}\\{user}" if domain else user


def build_task_xml(user_id: str, python_exe: str, logon_delay_sec: int = 15) -> str:
    """Build Windows Task Scheduler 1.2 XML for pwr-autostart."""
    if logon_delay_sec < 0:
        raise ValueError(f"logon_delay_sec must be >= 0 (got {logon_delay_sec})")

    esc_user = xml_escape(user_id)
    esc_exe = xml_escape(python_exe)
    sub_507 = xml_escape(
        '<QueryList><Query Id="0" Path="System">'
        "<Select Path=\"System\">*[System[Provider[@Name='Microsoft-Windows-Kernel-Power'] and EventID=507]]</Select>"
        "</Query></QueryList>"
    )
    sub_1 = xml_escape(
        '<QueryList><Query Id="0" Path="System">'
        "<Select Path=\"System\">*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]</Select>"
        "</Query></QueryList>"
    )

    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Re-apply saved pwr power profile and GPU undervolt on logon and wake.</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{esc_user}</UserId>
      <Delay>PT{logon_delay_sec}S</Delay>
    </LogonTrigger>
    <EventTrigger>
      <Enabled>true</Enabled>
      <Delay>PT5S</Delay>
      <Subscription>{sub_507}</Subscription>
    </EventTrigger>
    <EventTrigger>
      <Enabled>true</Enabled>
      <Delay>PT5S</Delay>
      <Subscription>{sub_1}</Subscription>
    </EventTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{esc_user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT2M</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{esc_exe}</Command>
      <Arguments>-m pwr.cli apply --autostart</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def install_task(delay_sec: int = 15, dry_run: bool = False) -> str:
    """Register the pwr-autostart scheduled task (or return XML on dry_run)."""
    xml_text = build_task_xml(
        user_id=_current_user_id(),
        python_exe=resolve_pythonw_exe(),
        logon_delay_sec=delay_sec,
    )
    if dry_run:
        return xml_text

    if not undervolt.is_admin():
        raise RuntimeError("Installing the autostart scheduled task requires an Administrator terminal.")

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".xml",
            encoding="utf-16",
            delete=False,
        ) as fh:
            fh.write(xml_text)
            tmp_path = Path(fh.name)

        proc = subprocess.run(
            ["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(tmp_path), "/F"],
            capture_output=True,
            text=True,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout).strip() or f"exit code {proc.returncode}"
            raise RuntimeError(f"schtasks /Create failed: {msg}")
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()

    return f"Installed scheduled task '{TASK_NAME}' (logon delay {delay_sec}s, wake delay 5s)."


def uninstall_task(dry_run: bool = False) -> str:
    """Remove the pwr-autostart scheduled task."""
    if dry_run:
        return f"schtasks /Delete /TN {TASK_NAME} /F"

    if not undervolt.is_admin():
        raise RuntimeError("Uninstalling the autostart scheduled task requires an Administrator terminal.")

    proc = subprocess.run(
        ["schtasks", "/Delete", "/TN", TASK_NAME, "/F"],
        capture_output=True,
        text=True,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip() or f"exit code {proc.returncode}"
        raise RuntimeError(f"schtasks /Delete failed: {msg}")

    return f"Removed scheduled task '{TASK_NAME}'."


def task_status(
    saved_path: Path | None = None,
    fuse_path: Path | None = None,
    log_path: Path | None = None,
) -> dict[str, Any]:
    """Query pwr-autostart scheduled task, saved config, fuse state, and recent log."""
    saved_path = SAVED_PATH if saved_path is None else saved_path
    fuse_path = FUSE_PATH if fuse_path is None else fuse_path
    log_path = LOG_PATH if log_path is None else log_path
    installed = False
    raw_output = ""
    parsed: dict[str, str] = {}

    try:
        proc = subprocess.run(
            ["schtasks", "/Query", "/TN", TASK_NAME, "/FO", "LIST"],
            capture_output=True,
            text=True,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        raw_output = (proc.stdout or proc.stderr).strip()
        if proc.returncode == 0:
            installed = True
            for line in proc.stdout.splitlines():
                if ":" in line:
                    key, val = line.split(":", 1)
                    k = key.strip()
                    v = val.strip()
                    if k:
                        parsed[k] = v
    except OSError as exc:
        raw_output = str(exc)

    return {
        "task_name": TASK_NAME,
        "installed": installed,
        "status": parsed.get("Status") if installed else None,
        "task_info": parsed,
        "raw_output": raw_output,
        "saved": load_saved(saved_path),
        "fuse_tripped": is_fuse_tripped(fuse_path),
        "recent_log": read_recent_log(lines=5, log_path=log_path),
    }
