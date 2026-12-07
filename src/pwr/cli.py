"""CLI entry point for `pwr`."""

import argparse
from dataclasses import asdict
import json
import sys

from pwr import __version__, autostart, checks, gpu_apps, monitor, nvapi, powercfg, state, undervolt
from pwr.profiles import (
    ASPM_LABELS,
    BOOST_LABELS,
    COOLING_LABELS,
    CPU_PROFILES,
    GPU_PROFILES,
    OVERLAY_LABELS,
    PREFERRED_GPU_LABELS,
    PREFERRED_PSTATE_ID,
    PSTATE_LABELS,
    SHIM_MCCOMPAT_ID,
    SHIM_RENDERING_MODE_ID,
    SUB_PCIEXPRESS,
    SUB_PROCESSOR,
    SUB_SWITCHABLE_GFX,
    SWITCHABLE_LABELS,
    TRACKED_DRS_IDS,
    TRACKED_POWERCFG_SETTINGS,
    PCIE_ASPM,
    PERFBOOSTMODE,
    PERFEPP,
    PROCFREQMAX,
    PROCTHROTTLEMAX,
    PROCTHROTTLEMIN,
    SWITCHABLE_GLOBAL,
    SYSCOOLPOL,
    detect_cpu_profile,
    detect_gpu_profile,
)


def _apply_cpu_profile(name: str, dry_run: bool = False) -> list[str]:
    prof = CPU_PROFILES[name]
    actions: list[str] = []
    actions.extend(powercfg.set_setting(SUB_PROCESSOR, PROCTHROTTLEMIN, prof.proc_min, prof.proc_min, dry_run))
    actions.extend(powercfg.set_setting(SUB_PROCESSOR, PROCTHROTTLEMAX, prof.proc_max, prof.proc_max, dry_run))
    actions.extend(powercfg.set_setting(SUB_PROCESSOR, PERFBOOSTMODE, prof.proc_boost, prof.proc_boost, dry_run))
    actions.extend(powercfg.set_setting(SUB_PROCESSOR, PERFEPP, prof.proc_epp, prof.proc_epp, dry_run))
    actions.extend(powercfg.set_setting(SUB_PROCESSOR, PROCFREQMAX, prof.proc_freq_max, prof.proc_freq_max, dry_run))
    actions.extend(powercfg.set_setting(SUB_PROCESSOR, SYSCOOLPOL, prof.cooling, prof.cooling, dry_run))
    actions.extend(powercfg.apply_active_scheme(dry_run))
    actions.extend(powercfg.set_overlay_guid(prof.overlay_guid, dry_run))
    return actions


def _apply_gpu_profile(name: str, dry_run: bool = False) -> list[str]:
    prof = GPU_PROFILES[name]
    actions: list[str] = []
    actions.extend(
        powercfg.set_setting(
            SUB_SWITCHABLE_GFX,
            SWITCHABLE_GLOBAL,
            prof.switchable_ac,
            prof.switchable_dc,
            dry_run,
        )
    )
    actions.extend(powercfg.set_setting(SUB_PCIEXPRESS, PCIE_ASPM, prof.pcie_aspm, prof.pcie_aspm, dry_run))
    actions.extend(powercfg.apply_active_scheme(dry_run))
    actions.extend(
        nvapi.apply_drs_settings(
            {
                SHIM_MCCOMPAT_ID: prof.shim_mccompat,
                SHIM_RENDERING_MODE_ID: prof.shim_rendering_mode,
                PREFERRED_PSTATE_ID: prof.preferred_pstate,
            },
            dry_run=dry_run,
        )
    )
    return actions


def _collect_status() -> dict[str, object]:
    sys_pwr = powercfg.get_system_power_status()
    pwr_vals = {
        name: powercfg.query_setting(subgroup, setting)
        for name, (subgroup, setting) in TRACKED_POWERCFG_SETTINGS.items()
    }
    overlay_guid = powercfg.get_overlay_guid()
    drs_vals = nvapi.get_drs_settings(TRACKED_DRS_IDS)
    telemetry = nvapi.get_gpu_telemetry()

    return {
        "system": sys_pwr,
        "cpu_profile": detect_cpu_profile(pwr_vals, overlay_guid),
        "gpu_profile": detect_gpu_profile(pwr_vals, drs_vals),
        "overlay_guid": overlay_guid,
        "overlay_label": OVERLAY_LABELS.get(overlay_guid.lower(), overlay_guid),
        "powercfg": {k: {"ac": v[0], "dc": v[1]} for k, v in pwr_vals.items()},
        "nvapi_drs": {
            "shim_mccompat": drs_vals.get(SHIM_MCCOMPAT_ID),
            "shim_rendering_mode": drs_vals.get(SHIM_RENDERING_MODE_ID),
            "preferred_pstate": drs_vals.get(PREFERRED_PSTATE_ID),
        },
        "telemetry": telemetry,
        "baseline_saved": state.BASELINE_PATH.exists(),
        "saved": autostart.load_saved(),
        "fuse_tripped": autostart.is_fuse_tripped(),
    }


def _print_status(data: dict[str, object]) -> None:
    sys_pwr = data["system"]
    src = "AC" if sys_pwr["on_ac"] else "Battery"
    pct = f"{sys_pwr['battery_percent']}%" if sys_pwr["battery_percent"] is not None else "N/A"
    saver = "ON" if sys_pwr["energy_saver"] else "OFF"
    pc = data["powercfg"]
    drs = data["nvapi_drs"]

    print(f"Power Source : {src} ({pct}) | Energy Saver: {saver}")
    print(f"Active State : CPU={data['cpu_profile']} | GPU={data['gpu_profile']} | Overlay={data['overlay_label']}")
    print(f"Baseline     : {'saved' if data['baseline_saved'] else 'not yet captured'}")
    print(f"Saved Config : {autostart.format_saved_summary(data.get('saved'))}")
    if data.get("fuse_tripped"):
        print("WARNING      : Crash fuse tripped (uv.pending exists) — autostart UV is paused. Run 'pwr autostart clear-fuse'.")
    print("")
    print("CPU (AC / DC):")
    print(f"  Min / Max State : {pc['proc_min']['ac']}% / {pc['proc_min']['dc']}%  ->  {pc['proc_max']['ac']}% / {pc['proc_max']['dc']}%")
    print(f"  Boost Mode      : {BOOST_LABELS.get(pc['proc_boost']['ac'], pc['proc_boost']['ac'])} / {BOOST_LABELS.get(pc['proc_boost']['dc'], pc['proc_boost']['dc'])}")
    print(f"  EPP (0=perf)    : {pc['proc_epp']['ac']}% / {pc['proc_epp']['dc']}%")
    ac_freq = "Unlimited" if pc["proc_freq_max"]["ac"] == 0 else f"{pc['proc_freq_max']['ac']} MHz"
    dc_freq = "Unlimited" if pc["proc_freq_max"]["dc"] == 0 else f"{pc['proc_freq_max']['dc']} MHz"
    print(f"  Max Frequency   : {ac_freq} / {dc_freq}")
    print(f"  Cooling Policy  : {COOLING_LABELS.get(pc['cooling']['ac'], pc['cooling']['ac'])} / {COOLING_LABELS.get(pc['cooling']['dc'], pc['cooling']['dc'])}")
    print("")
    print("dGPU & PCIe (AC / DC):")
    print(f"  Switchable Gfx  : {SWITCHABLE_LABELS.get(pc['switchable_gfx']['ac'], pc['switchable_gfx']['ac'])} / {SWITCHABLE_LABELS.get(pc['switchable_gfx']['dc'], pc['switchable_gfx']['dc'])}")
    print(f"  PCIe ASPM       : {ASPM_LABELS.get(pc['pcie_aspm']['ac'], pc['pcie_aspm']['ac'])} / {ASPM_LABELS.get(pc['pcie_aspm']['dc'], pc['pcie_aspm']['dc'])}")
    print(f"  NVIDIA Pref GPU : {PREFERRED_GPU_LABELS.get(drs['shim_mccompat'], drs['shim_mccompat'])}")
    print(f"  NVIDIA PowerMgt : {PSTATE_LABELS.get(drs['preferred_pstate'], drs['preferred_pstate'])}")

    tel = data["telemetry"]
    if tel:
        print("")
        print(f"RTX Telemetry ({tel['name']}):")
        print(
            f"  P-State {tel['pstate']} | {tel['power_draw_w']}W / {tel['power_limit_w']}W | "
            f"{tel['temp_c']}C | Util {tel['util_pct']}% | Clocks {tel['clock_gr_mhz']}/{tel['clock_mem_mhz']} MHz"
        )


def _print_autostart_status(info: dict[str, object]) -> None:
    installed = bool(info["installed"])
    task_info = info.get("task_info") or {}
    state_str = info.get("status") or ("Installed" if installed else "Not installed")
    print(f"Task Name    : {info['task_name']}")
    print(f"Task Status  : {state_str}")
    if installed and isinstance(task_info, dict) and task_info.get("Next Run Time"):
        print(f"Next Run     : {task_info['Next Run Time']}")
    print(f"Saved Config : {autostart.format_saved_summary(info.get('saved'))}")
    fuse = (
        "TRIPPED (uv.pending exists — run 'pwr autostart clear-fuse')"
        if info.get("fuse_tripped")
        else "OK (clear)"
    )
    print(f"Crash Fuse   : {fuse}")
    recent = info.get("recent_log") or []
    if recent:
        print("Recent Log:")
        for line in recent:
            print(f"  {line}")
    else:
        print("Recent Log   : (empty)")


def _print_checks(results: list[checks.CheckResult]) -> None:
    for item in results:
        kind = "required" if item.blocking else "optional"
        print(f"[{item.status:<4}] {item.name:<20} ({kind}) {item.detail}")
    failed = sum(1 for r in results if r.blocking and r.status == "FAIL")
    warned = sum(1 for r in results if r.status == "WARN")
    print("")
    if failed:
        print(f"Result: FAILED ({failed} blocking check(s) failed, {warned} warning(s)).")
    elif warned:
        print(f"Result: OK with {warned} warning(s).")
    else:
        print("Result: OK (all checks passed).")


def build_parser() -> argparse.ArgumentParser:
    """Construct CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="pwr",
        description="Control CPU and NVIDIA dGPU power profiles on AC and battery.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")

    p_status = sub.add_parser("status", help="Show current power and GPU status")
    p_status.add_argument("--json", action="store_true", help="Output status as JSON")

    p_check = sub.add_parser("check", help="Check OS, Python, NVAPI, powercfg, and hardware compatibility")
    p_check.add_argument("--json", action="store_true", help="Output check results as JSON")

    for prof in ("low", "balance", "performance"):
        p_prof = sub.add_parser(prof, help=f"Set both CPU and dGPU to '{prof}'")
        p_prof.add_argument("--dry-run", action="store_true", help="Print planned changes without applying")
        p_prof.add_argument("--save", action="store_true", help="Save this profile to ~/.pwr/saved.json")

    p_cpu = sub.add_parser("cpu", help="Set CPU power profile only")
    p_cpu.add_argument("profile", choices=tuple(CPU_PROFILES.keys()))
    p_cpu.add_argument("--dry-run", action="store_true", help="Print planned changes without applying")
    p_cpu.add_argument("--save", action="store_true", help="Save this CPU profile to ~/.pwr/saved.json")

    p_gpu = sub.add_parser("gpu", help="Set dGPU power profile only")
    p_gpu.add_argument("profile", choices=tuple(GPU_PROFILES.keys()))
    p_gpu.add_argument("--dry-run", action="store_true", help="Print planned changes without applying")
    p_gpu.add_argument("--save", action="store_true", help="Save this GPU profile to ~/.pwr/saved.json")

    p_app = sub.add_parser("app", help="Manage per-app Windows DirectX GPU preferences")
    app_sub = p_app.add_subparsers(dest="app_command", required=True)
    app_sub.add_parser("list", help="List configured apps")
    p_add = app_sub.add_parser("add", help="Pin an executable to a GPU")
    p_add.add_argument("exe", help="Executable name on PATH or full path")
    p_add.add_argument("--gpu", choices=("dgpu", "igpu", "auto"), default="dgpu")
    p_rem = app_sub.add_parser("remove", help="Remove an executable's GPU preference")
    p_rem.add_argument("exe", help="Executable name or path")

    p_res = sub.add_parser("restore", help="Restore pre-tool baseline settings")
    p_res.add_argument("--dry-run", action="store_true", help="Print planned changes without applying")
    p_res.add_argument("--save", action="store_true", help="Also clear ~/.pwr/saved.json")

    p_uv = sub.add_parser("uv", help="Zero-install GPU undervolt & V/F curve tools")
    uv_sub = p_uv.add_subparsers(dest="uv_command", required=True)
    p_uv_curve = uv_sub.add_parser("curve", help="Show current offsets and stock V/F curve")
    p_uv_curve.add_argument("--all", action="store_true", help="Show all V/F points (default >= 700 mV)")
    p_uv_curve.add_argument("--json", action="store_true", help="Output as JSON")
    for preset_name, preset_obj in undervolt.UV_PRESETS.items():
        p_uv_pre = uv_sub.add_parser(
            preset_name,
            help=f"Apply {preset_name} UV ({preset_obj.core_mhz:+d} MHz, cap {preset_obj.max_clock_mhz} MHz, mem {preset_obj.mem_mhz:+d} MHz)",
        )
        p_uv_pre.add_argument("--dry-run", action="store_true", help="Print planned changes without applying")
        p_uv_pre.add_argument("--save", action="store_true", help="Save this undervolt to ~/.pwr/saved.json")
    p_uv_set = uv_sub.add_parser("set", help="Apply custom core/mem offsets and max clock cap")
    p_uv_set.add_argument("--core", type=int, required=True, help="Core offset in MHz (-500..300)")
    p_uv_set.add_argument("--max-clock", type=int, required=True, help="Max GPU clock in MHz (1000..2600)")
    p_uv_set.add_argument("--mem", type=int, default=0, help="Memory offset in MHz (-500..1000)")
    p_uv_set.add_argument("--dry-run", action="store_true", help="Print planned changes without applying")
    p_uv_set.add_argument("--save", action="store_true", help="Save this undervolt to ~/.pwr/saved.json")
    p_uv_reset = uv_sub.add_parser("reset", help="Reset GPU clock cap and offsets to stock")
    p_uv_reset.add_argument("--dry-run", action="store_true", help="Print planned changes without applying")
    p_uv_reset.add_argument("--save", action="store_true", help="Also clear saved undervolt in ~/.pwr/saved.json")

    p_save = sub.add_parser("save", help="Snapshot, inspect, or clear ~/.pwr/saved.json")
    save_grp = p_save.add_mutually_exclusive_group()
    save_grp.add_argument("--show", action="store_true", help="Show saved configuration")
    save_grp.add_argument("--clear", action="store_true", help="Clear ~/.pwr/saved.json")

    p_apply = sub.add_parser("apply", help="Apply saved configuration from ~/.pwr/saved.json")
    p_apply.add_argument("--autostart", action="store_true", help="Run in autostart mode with crash-fuse protection")
    p_apply.add_argument("--skip-uv", action="store_true", help="Apply CPU/GPU profiles only, skipping GPU undervolt")
    p_apply.add_argument("--fuse-wait", type=float, default=10.0, help="Seconds to wait before clearing crash fuse")
    p_apply.add_argument("--dry-run", action="store_true", help="Print planned changes without applying")

    p_auto = sub.add_parser("autostart", help="Manage Windows Task Scheduler autostart and crash fuse")
    auto_sub = p_auto.add_subparsers(dest="autostart_command", required=True)
    p_auto_install = auto_sub.add_parser("install", help="Install pwr-autostart scheduled task")
    p_auto_install.add_argument("--delay", type=int, default=15, help="Logon trigger delay in seconds (default: 15)")
    p_auto_install.add_argument("--dry-run", action="store_true", help="Print Task Scheduler XML without registering")
    p_auto_uninstall = auto_sub.add_parser("uninstall", help="Uninstall pwr-autostart scheduled task")
    p_auto_uninstall.add_argument("--dry-run", action="store_true", help="Print planned schtasks command without removing")
    p_auto_status = auto_sub.add_parser("status", help="Show scheduled task, saved config, fuse, and log status")
    p_auto_status.add_argument("--json", action="store_true", help="Output as JSON")
    auto_sub.add_parser("clear-fuse", help="Clear tripped crash fuse (~/.pwr/uv.pending)")

    p_mon = sub.add_parser("monitor", help="1 Hz GPU perf-per-watt logger and comparator")
    p_mon.add_argument("--label", default="run", help="Label for this benchmark run")
    p_mon.add_argument("--duration", type=float, default=None, help="Duration in seconds (default: until Ctrl+C)")
    p_mon.add_argument("--interval", type=float, default=1.0, help="Polling interval in seconds")
    p_mon.add_argument("--score", type=float, default=None, help="Benchmark score to compute Score/W")
    p_mon.add_argument("--min-util", type=float, default=50.0, help="Minimum GPU util%% for active-load average")
    p_mon.add_argument("--save", action="store_true", help="Save run summary to ~/.pwr/runs.json")
    p_mon.add_argument("--compare", action="store_true", help="Compare saved runs sorted by efficiency")
    p_mon.add_argument("--clear", action="store_true", help="Clear saved runs")
    p_mon.add_argument("--json", action="store_true", help="Output as JSON")

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        cmd = args.command or "status"

        if cmd == "check":
            results = checks.run_checks()
            has_failures = checks.has_blocking_failures(results)
            if getattr(args, "json", False):
                payload = {
                    "ok": not has_failures,
                    "checks": [asdict(r) for r in results],
                }
                print(json.dumps(payload, indent=2))
            else:
                _print_checks(results)
            return 1 if has_failures else 0

        checks.assert_supported_platform()

        if cmd == "status":
            data = _collect_status()
            if getattr(args, "json", False):
                print(json.dumps(data, indent=2))
            else:
                _print_status(data)
            return 0

        if cmd in ("low", "balance", "performance"):
            if not args.dry_run:
                state.ensure_baseline()
            actions = _apply_cpu_profile(cmd, dry_run=args.dry_run)
            actions.extend(_apply_gpu_profile(cmd, dry_run=args.dry_run))
            if args.save:
                if args.dry_run:
                    actions.append(f"save {autostart.SAVED_PATH}: cpu_profile={cmd}, gpu_profile={cmd}")
                else:
                    autostart.update_saved(cpu_profile=cmd, gpu_profile=cmd)
            if args.dry_run:
                print("\n".join(actions))
            else:
                msg = f"Applied '{cmd}' profile to CPU and dGPU (AC & Battery)."
                if args.save:
                    msg += f" Saved to {autostart.SAVED_PATH}."
                print(msg)
            return 0

        if cmd == "cpu":
            if not args.dry_run:
                state.ensure_baseline()
            actions = _apply_cpu_profile(args.profile, dry_run=args.dry_run)
            if args.save:
                if args.dry_run:
                    actions.append(f"save {autostart.SAVED_PATH}: cpu_profile={args.profile}")
                else:
                    autostart.update_saved(cpu_profile=args.profile)
            if args.dry_run:
                print("\n".join(actions))
            else:
                msg = f"Applied CPU '{args.profile}' profile (AC & Battery)."
                if args.save:
                    msg += f" Saved to {autostart.SAVED_PATH}."
                print(msg)
            return 0

        if cmd == "gpu":
            if not args.dry_run:
                state.ensure_baseline()
            actions = _apply_gpu_profile(args.profile, dry_run=args.dry_run)
            if args.save:
                if args.dry_run:
                    actions.append(f"save {autostart.SAVED_PATH}: gpu_profile={args.profile}")
                else:
                    autostart.update_saved(gpu_profile=args.profile)
            if args.dry_run:
                print("\n".join(actions))
            else:
                msg = f"Applied dGPU '{args.profile}' profile (AC & Battery)."
                if args.save:
                    msg += f" Saved to {autostart.SAVED_PATH}."
                print(msg)
            return 0

        if cmd == "app":
            if args.app_command == "list":
                apps = gpu_apps.list_apps()
                if not apps:
                    print("No per-app GPU preferences configured.")
                else:
                    for item in apps:
                        print(f"{item['mode']:<6} {item['exe']}")
                return 0
            if args.app_command == "add":
                path, val = gpu_apps.set_app_gpu(args.exe, args.gpu)
                print(f"Set {path} -> {args.gpu} ({val})")
                return 0
            if args.app_command == "remove":
                path, removed = gpu_apps.remove_app_gpu(args.exe)
                if removed:
                    print(f"Removed GPU preference for {path}")
                else:
                    print(f"No GPU preference found for {path}")
                return 0

        if cmd == "restore":
            actions = state.restore_baseline(dry_run=args.dry_run)
            if args.save:
                if args.dry_run:
                    actions.append(f"clear {autostart.SAVED_PATH}")
                else:
                    autostart.clear_saved()
            if args.dry_run:
                print("\n".join(actions))
            else:
                msg = "Restored baseline power and NVIDIA DRS settings."
                if args.save:
                    msg += f" Cleared {autostart.SAVED_PATH}."
                print(msg)
            return 0

        if cmd == "uv":
            if args.uv_command == "curve":
                offsets = nvapi.get_pstates20_offsets()
                pts = nvapi.get_vf_curve()
                shown = pts if args.all else [p for p in pts if p["mv"] >= 700.0]
                if args.json:
                    print(json.dumps({"offsets": offsets, "points": shown}, indent=2))
                else:
                    print(f"Current Offsets: Core {offsets['core_mhz']:+d} MHz | Memory {offsets['mem_mhz']:+d} MHz")
                    print(f"V/F Curve Points ({len(shown)}/{len(pts)}):")
                    for p in shown:
                        print(f"  #{p['index']:3d}: {p['mv']:6.1f} mV -> {p['mhz']:4d} MHz")
                return 0
            if args.uv_command in undervolt.UV_PRESETS:
                preset = undervolt.UV_PRESETS[args.uv_command]
                actions = undervolt.apply_uv(
                    preset.core_mhz,
                    preset.max_clock_mhz,
                    preset.mem_mhz,
                    dry_run=args.dry_run,
                    preset_name=preset.name,
                )
                if args.save:
                    if args.dry_run:
                        actions.append(
                            f"save {autostart.SAVED_PATH}: uv={preset.name} "
                            f"({preset.core_mhz:+d}/{preset.max_clock_mhz}/{preset.mem_mhz:+d} MHz)"
                        )
                    else:
                        autostart.update_saved(
                            uv={
                                "core_mhz": preset.core_mhz,
                                "max_clock_mhz": preset.max_clock_mhz,
                                "mem_mhz": preset.mem_mhz,
                                "preset": preset.name,
                            }
                        )
                if args.dry_run:
                    print("\n".join(actions))
                else:
                    msg = f"Applied '{preset.name}' undervolt (~{preset.target_mv} mV)."
                    if args.save:
                        msg += f" Saved to {autostart.SAVED_PATH}."
                    print(msg)
                return 0
            if args.uv_command == "set":
                actions = undervolt.apply_uv(
                    args.core,
                    args.max_clock,
                    args.mem,
                    dry_run=args.dry_run,
                )
                if args.save:
                    if args.dry_run:
                        actions.append(
                            f"save {autostart.SAVED_PATH}: uv={args.core:+d}/{args.max_clock}/{args.mem:+d} MHz"
                        )
                    else:
                        autostart.update_saved(
                            uv={
                                "core_mhz": args.core,
                                "max_clock_mhz": args.max_clock,
                                "mem_mhz": args.mem,
                                "preset": None,
                            }
                        )
                if args.dry_run:
                    print("\n".join(actions))
                else:
                    msg = "Applied custom undervolt."
                    if args.save:
                        msg += f" Saved to {autostart.SAVED_PATH}."
                    print(msg)
                return 0
            if args.uv_command == "reset":
                actions = undervolt.reset_uv(dry_run=args.dry_run)
                if args.save:
                    if args.dry_run:
                        actions.append(f"save {autostart.SAVED_PATH}: clear uv")
                    else:
                        autostart.update_saved(uv=None)
                if args.dry_run:
                    print("\n".join(actions))
                else:
                    msg = "Reset GPU clock lock and offsets to stock."
                    if args.save:
                        msg += f" Cleared UV in {autostart.SAVED_PATH}."
                    print(msg)
                return 0

        if cmd == "save":
            if args.show:
                saved = autostart.load_saved()
                if saved is None:
                    print("No saved configuration.")
                else:
                    print(json.dumps(saved, indent=2))
                return 0
            if args.clear:
                removed = autostart.clear_saved()
                print("Cleared saved configuration." if removed else "No saved configuration to clear.")
                return 0
            pwr_vals = {
                name: powercfg.query_setting(subgroup, setting)
                for name, (subgroup, setting) in TRACKED_POWERCFG_SETTINGS.items()
            }
            overlay_guid = powercfg.get_overlay_guid()
            drs_vals = nvapi.get_drs_settings(TRACKED_DRS_IDS)
            cpu_prof = detect_cpu_profile(pwr_vals, overlay_guid)
            gpu_prof = detect_gpu_profile(pwr_vals, drs_vals)
            saved = autostart.snapshot_current_to_saved(cpu_prof, gpu_prof)
            print(f"Saved configuration ({autostart.format_saved_summary(saved)}) to {autostart.SAVED_PATH}.")
            return 0

        if cmd == "apply":
            if not args.dry_run:
                saved_preview = autostart.load_saved()
                if saved_preview and (saved_preview.get("cpu_profile") or saved_preview.get("gpu_profile")):
                    state.ensure_baseline()
            result = autostart.apply_saved(
                _apply_cpu_profile,
                _apply_gpu_profile,
                autostart=args.autostart,
                skip_uv=args.skip_uv,
                fuse_wait=args.fuse_wait,
                dry_run=args.dry_run,
            )
            if args.dry_run:
                print("\n".join(result["actions"]))
            else:
                summary = autostart.format_saved_summary(
                    {
                        "cpu_profile": result["cpu_profile"],
                        "gpu_profile": result["gpu_profile"],
                        "uv": result["uv"] if result["uv_applied"] else None,
                    }
                )
                if result["uv_skipped_fuse"]:
                    print(
                        f"Applied {summary}. WARNING: Crash fuse tripped (uv.pending exists) — "
                        "skipped GPU undervolt. Run 'pwr autostart clear-fuse' once stable."
                    )
                elif result["uv_skipped_flag"]:
                    print(f"Applied {summary} (GPU undervolt skipped via --skip-uv).")
                else:
                    print(f"Applied saved configuration: {summary}.")
            return 0

        if cmd == "autostart":
            if args.autostart_command == "install":
                print(autostart.install_task(delay_sec=args.delay, dry_run=args.dry_run))
                return 0
            if args.autostart_command == "uninstall":
                print(autostart.uninstall_task(dry_run=args.dry_run))
                return 0
            if args.autostart_command == "status":
                info = autostart.task_status()
                if args.json:
                    print(json.dumps(info, indent=2))
                else:
                    _print_autostart_status(info)
                return 0
            if args.autostart_command == "clear-fuse":
                cleared = autostart.clear_fuse()
                print("Cleared crash fuse (uv.pending)." if cleared else "No crash fuse active.")
                return 0

        if cmd == "monitor":
            if args.clear:
                removed = monitor.clear_runs()
                print("Cleared saved monitor runs." if removed else "No saved monitor runs to clear.")
                return 0
            if args.compare:
                runs = monitor.load_runs()
                if args.json:
                    print(json.dumps(runs, indent=2))
                else:
                    print(monitor.format_compare_table(runs))
                return 0
            summary = monitor.record_run(
                label=args.label,
                duration=args.duration,
                interval=args.interval,
                score=args.score,
                save=args.save,
                min_util=args.min_util,
            )
            if args.json:
                print(json.dumps(summary, indent=2))
            else:
                print(monitor.format_summary(summary))
            return 0

    except (powercfg.PowerCfgError, nvapi.NvApiError, RuntimeError, FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
