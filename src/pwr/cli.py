"""CLI entry point for `pwr`."""

import argparse
from dataclasses import asdict
import json
import sys

from pwr import __version__, checks, gpu_apps, nvapi, powercfg, state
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

    p_cpu = sub.add_parser("cpu", help="Set CPU power profile only")
    p_cpu.add_argument("profile", choices=tuple(CPU_PROFILES.keys()))
    p_cpu.add_argument("--dry-run", action="store_true", help="Print planned changes without applying")

    p_gpu = sub.add_parser("gpu", help="Set dGPU power profile only")
    p_gpu.add_argument("profile", choices=tuple(GPU_PROFILES.keys()))
    p_gpu.add_argument("--dry-run", action="store_true", help="Print planned changes without applying")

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
            if args.dry_run:
                print("\n".join(actions))
            else:
                print(f"Applied '{cmd}' profile to CPU and dGPU (AC & Battery).")
            return 0

        if cmd == "cpu":
            if not args.dry_run:
                state.ensure_baseline()
            actions = _apply_cpu_profile(args.profile, dry_run=args.dry_run)
            if args.dry_run:
                print("\n".join(actions))
            else:
                print(f"Applied CPU '{args.profile}' profile (AC & Battery).")
            return 0

        if cmd == "gpu":
            if not args.dry_run:
                state.ensure_baseline()
            actions = _apply_gpu_profile(args.profile, dry_run=args.dry_run)
            if args.dry_run:
                print("\n".join(actions))
            else:
                print(f"Applied dGPU '{args.profile}' profile (AC & Battery).")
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
            if args.dry_run:
                print("\n".join(actions))
            else:
                print("Restored baseline power and NVIDIA DRS settings.")
            return 0

    except (powercfg.PowerCfgError, nvapi.NvApiError, RuntimeError, FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
