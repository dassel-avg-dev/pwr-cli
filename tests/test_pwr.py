"""Unit tests for pwr."""

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

from pwr import autostart, checks, cli, gpu_apps, monitor, nvapi, powercfg, state, undervolt
from pwr.profiles import OVERLAY_BALANCE, OVERLAY_LOW, OVERLAY_PERFORMANCE, TRACKED_DRS_IDS


class TestPowerCfg(unittest.TestCase):
    def test_parse_qh_output(self) -> None:
        sample = """
          Current AC Power Setting Index: 0x00000063
          Current DC Power Setting Index: 0x00000032
        """
        self.assertEqual(powercfg.parse_qh_output(sample), (99, 50))

    def test_parse_qh_output_missing_raises(self) -> None:
        with self.assertRaises(powercfg.PowerCfgError):
            powercfg.parse_qh_output("Current AC Power Setting Index: 0x1")

    def test_set_setting_dry_run_and_live(self) -> None:
        with mock.patch("pwr.powercfg._run_powercfg") as run_mock:
            actions = powercfg.set_setting("sub", "set", 10, 20, dry_run=True)
            self.assertEqual(len(actions), 2)
            run_mock.assert_not_called()

            powercfg.set_setting("sub", "set", 10, 20, dry_run=False)
            self.assertEqual(run_mock.call_count, 2)

    def test_guid_round_trip(self) -> None:
        for g in (OVERLAY_LOW, OVERLAY_BALANCE, OVERLAY_PERFORMANCE):
            struct_g = powercfg.uuid_to_guid(g)
            self.assertEqual(powercfg.guid_to_uuid(struct_g), g)


class TestNvApi(unittest.TestCase):
    def test_nvdrs_struct_size_and_version(self) -> None:
        import ctypes

        self.assertEqual(ctypes.sizeof(nvapi.NVDRS_SETTING_V1), 12320)
        self.assertEqual(nvapi.NVDRS_SETTING_VER1, 12320 | (1 << 16))


class TestGpuApps(unittest.TestCase):
    def test_merge_gpu_pref_preserves_extra_flags(self) -> None:
        merged = gpu_apps.merge_gpu_pref_value("SwapEffectUpgradeEnable=1;GpuPreference=1;", 2)
        self.assertEqual(merged, "GpuPreference=2;SwapEffectUpgradeEnable=1;")

    def test_merge_gpu_pref_from_none(self) -> None:
        self.assertEqual(gpu_apps.merge_gpu_pref_value(None, 2), "GpuPreference=2;")


class TestState(unittest.TestCase):
    def test_ensure_baseline_write_once_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            baseline_file = Path(tmp) / "baseline.json"
            fake_snap = {
                "powercfg": {
                    "proc_min": {"subgroup": "s1", "setting": "k1", "ac": 99, "dc": 50}
                },
                "overlay_guid": OVERLAY_BALANCE,
                "nvapi_drs": {"284810369": None, "274197361": 1},
            }
            with mock.patch("pwr.state.capture_current_state", return_value=fake_snap):
                self.assertTrue(state.ensure_baseline(baseline_file))
                self.assertFalse(state.ensure_baseline(baseline_file))

            saved = json.loads(baseline_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["overlay_guid"], OVERLAY_BALANCE)

            with (
                mock.patch("pwr.powercfg.set_setting", return_value=["set"]) as set_mock,
                mock.patch("pwr.powercfg.apply_active_scheme", return_value=["active"]),
                mock.patch("pwr.powercfg.set_overlay_guid", return_value=["overlay"]),
                mock.patch("pwr.nvapi.apply_drs_settings", return_value=["drs"]) as drs_mock,
            ):
                state.restore_baseline(baseline_file, dry_run=False)
                set_mock.assert_called_once_with("s1", "k1", 99, 50, dry_run=False)
                drs_mock.assert_called_once_with({284810369: None, 274197361: 1}, dry_run=False)


class TestChecks(unittest.TestCase):
    def _patch_all_pass(self):
        return (
            mock.patch.object(checks.sys, "platform", "win32"),
            mock.patch.object(checks.ctypes, "sizeof", return_value=8),
            mock.patch("pwr.checks.nvapi.get_drs_settings", return_value={sid: 1 for sid in TRACKED_DRS_IDS}),
            mock.patch("pwr.checks.powercfg.query_setting", return_value=(1, 1)),
            mock.patch(
                "pwr.checks.nvapi.get_gpu_telemetry",
                return_value={"name": "NVIDIA GeForce RTX 4050 Laptop GPU"},
            ),
            mock.patch("pwr.checks.os.path.isdir", return_value=True),
            mock.patch("pwr.checks.os.access", return_value=True),
            mock.patch("pwr.checks._read_system_model", return_value="Victus by HP Gaming Laptop 15-fb3xxx"),
        )

    def test_all_pass(self) -> None:
        patches = self._patch_all_pass()
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            results = checks.run_checks()
        self.assertFalse(checks.has_blocking_failures(results))
        by_name = {r.name: r for r in results}
        self.assertEqual(
            set(by_name.keys()),
            {"os", "python_arch", "nvapi", "powercfg_guids", "nvidia_smi", "drs_permissions", "reference_hardware"},
        )
        for result in results:
            self.assertEqual(result.status, "PASS", f"Expected PASS for {result.name}: {result.detail}")

    def test_non_windows_fails(self) -> None:
        patches = self._patch_all_pass()
        with (
            mock.patch.object(checks.sys, "platform", "linux"),
            patches[1],
            patches[2],
            patches[3],
            patches[4],
            patches[5],
            patches[6],
            patches[7],
        ):
            results = checks.run_checks()
            with self.assertRaises(RuntimeError):
                checks.assert_supported_platform()
        by_name = {r.name: r for r in results}
        self.assertEqual(by_name["os"].status, "FAIL")
        self.assertTrue(by_name["os"].blocking)
        self.assertTrue(checks.has_blocking_failures(results))

    def test_32bit_python_fails(self) -> None:
        patches = self._patch_all_pass()
        with (
            patches[0],
            mock.patch.object(checks.ctypes, "sizeof", return_value=4),
            patches[2],
            patches[3],
            patches[4],
            patches[5],
            patches[6],
            patches[7],
        ):
            results = checks.run_checks()
            with self.assertRaises(RuntimeError):
                checks.assert_supported_platform()
        by_name = {r.name: r for r in results}
        self.assertEqual(by_name["python_arch"].status, "FAIL")
        self.assertTrue(by_name["python_arch"].blocking)
        self.assertEqual(by_name["nvapi"].status, "FAIL")
        self.assertTrue(checks.has_blocking_failures(results))

    def test_missing_nvapi_fails(self) -> None:
        patches = self._patch_all_pass()
        with (
            patches[0],
            patches[1],
            mock.patch("pwr.checks.nvapi.get_drs_settings", side_effect=nvapi.NvApiError("Could not load nvapi64.dll")),
            patches[3],
            patches[4],
            patches[5],
            patches[6],
            patches[7],
        ):
            results = checks.run_checks()
        by_name = {r.name: r for r in results}
        self.assertEqual(by_name["nvapi"].status, "FAIL")
        self.assertTrue(by_name["nvapi"].blocking)
        self.assertTrue(checks.has_blocking_failures(results))

    def test_missing_powercfg_guid_fails(self) -> None:
        patches = self._patch_all_pass()

        def fake_query(subgroup: str, setting: str) -> tuple[int, int]:
            if setting == "a1662ab2-9d34-4e53-ba8b-2639b9e20857":
                raise powercfg.PowerCfgError("not found")
            return (1, 1)

        with (
            patches[0],
            patches[1],
            patches[2],
            mock.patch("pwr.checks.powercfg.query_setting", side_effect=fake_query),
            patches[4],
            patches[5],
            patches[6],
            patches[7],
        ):
            results = checks.run_checks()
        by_name = {r.name: r for r in results}
        self.assertEqual(by_name["powercfg_guids"].status, "FAIL")
        self.assertIn("switchable_gfx", by_name["powercfg_guids"].detail)
        self.assertTrue(checks.has_blocking_failures(results))

    def test_non_victus_hardware_warns_only(self) -> None:
        patches = self._patch_all_pass()
        with (
            patches[0],
            patches[1],
            patches[2],
            patches[3],
            mock.patch("pwr.checks.nvapi.get_gpu_telemetry", return_value={"name": "NVIDIA GeForce RTX 4070"}),
            patches[5],
            patches[6],
            mock.patch("pwr.checks._read_system_model", return_value="ThinkPad X1 Extreme"),
        ):
            results = checks.run_checks()
        by_name = {r.name: r for r in results}
        self.assertEqual(by_name["reference_hardware"].status, "WARN")
        self.assertFalse(by_name["reference_hardware"].blocking)
        self.assertIn("HP Victus", by_name["reference_hardware"].detail)
        self.assertFalse(checks.has_blocking_failures(results))

    def test_soft_warnings_for_drs_permissions_and_nvidia_smi(self) -> None:
        patches = self._patch_all_pass()
        with (
            patches[0],
            patches[1],
            patches[2],
            patches[3],
            mock.patch("pwr.checks.nvapi.get_gpu_telemetry", return_value=None),
            patches[5],
            mock.patch("pwr.checks.os.access", return_value=False),
            patches[7],
        ):
            results = checks.run_checks()
        by_name = {r.name: r for r in results}
        self.assertEqual(by_name["nvidia_smi"].status, "WARN")
        self.assertEqual(by_name["drs_permissions"].status, "WARN")
        self.assertEqual(by_name["reference_hardware"].status, "WARN")
        self.assertFalse(checks.has_blocking_failures(results))


class TestCli(unittest.TestCase):
    def test_dry_run_commands(self) -> None:
        self.assertEqual(cli.main(["performance", "--dry-run"]), 0)
        self.assertEqual(cli.main(["cpu", "low", "--dry-run"]), 0)
        self.assertEqual(cli.main(["gpu", "auto", "--dry-run"]), 0)

    def test_check_json_exit_code_0(self) -> None:
        fake_results = [
            checks.CheckResult("os", "PASS", "Windows (win32)", blocking=True),
            checks.CheckResult("reference_hardware", "WARN", "Non-reference laptop", blocking=False),
        ]
        buf = io.StringIO()
        with (
            mock.patch("pwr.checks.run_checks", return_value=fake_results),
            mock.patch("sys.stdout", buf),
        ):
            rc = cli.main(["check", "--json"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["checks"]), 2)
        self.assertEqual(payload["checks"][0]["status"], "PASS")
        self.assertEqual(payload["checks"][1]["status"], "WARN")

    def test_check_json_exit_code_1_on_blocking_failure(self) -> None:
        fake_results = [
            checks.CheckResult("os", "FAIL", "Unsupported OS 'linux'", blocking=True),
            checks.CheckResult("nvidia_smi", "WARN", "missing", blocking=False),
        ]
        buf = io.StringIO()
        with (
            mock.patch("pwr.checks.run_checks", return_value=fake_results),
            mock.patch("sys.stdout", buf),
        ):
            rc = cli.main(["check", "--json"])
        self.assertEqual(rc, 1)
        payload = json.loads(buf.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["checks"][0]["status"], "FAIL")

    def test_non_check_command_fails_fast_on_unsupported_platform(self) -> None:
        err = io.StringIO()
        with (
            mock.patch("pwr.checks.assert_supported_platform", side_effect=RuntimeError("Unsupported OS")),
            mock.patch("sys.stderr", err),
        ):
            rc = cli.main(["low", "--dry-run"])
        self.assertEqual(rc, 1)
        self.assertIn("Unsupported OS", err.getvalue())


class TestUndervoltAndMonitor(unittest.TestCase):
    def test_build_pstates20_set_buffer(self) -> None:
        import struct

        buf = nvapi.build_pstates20_set_buffer(150, 400)
        self.assertEqual(len(buf), 0x1C94)
        ver, _ed, n_ps, n_clk, n_volt = struct.unpack_from("<5I", buf, 0)
        self.assertEqual(ver, 0x1C94 | (1 << 16))
        self.assertEqual((n_ps, n_clk, n_volt), (1, 2, 0))
        dom0, _t0, ed0, d0, _mn0, _mx0 = struct.unpack_from("<3I3i", buf, 28)
        dom1, _t1, ed1, d1, _mn1, _mx1 = struct.unpack_from("<3I3i", buf, 72)
        self.assertEqual((dom0, ed0, d0), (0, 1, 150000))
        self.assertEqual((dom1, ed1, d1), (4, 1, 400000))

        with self.assertRaises(ValueError):
            nvapi.build_pstates20_set_buffer(400, 0)
        with self.assertRaises(ValueError):
            nvapi.build_pstates20_set_buffer(0, 1500)

    def test_undervolt_dry_run_and_admin_guard(self) -> None:
        self.assertEqual(cli.main(["uv", "efficient", "--dry-run"]), 0)
        self.assertEqual(cli.main(["uv", "set", "--core", "150", "--max-clock", "2265", "--mem", "400", "--dry-run"]), 0)
        self.assertEqual(cli.main(["uv", "reset", "--dry-run"]), 0)

        with mock.patch("pwr.undervolt.is_admin", return_value=False):
            with self.assertRaises(nvapi.NvApiError):
                undervolt.apply_uv(150, 2265, 400, dry_run=False)
            with self.assertRaises(nvapi.NvApiError):
                undervolt.reset_uv(dry_run=False)

    def test_monitor_summarize_and_persistence(self) -> None:
        samples = [
            {"util_pct": 5.0, "clock_gr_mhz": 300.0, "power_draw_w": 8.0, "temp_c": 35.0, "sw_power_cap": False, "hw_thermal_slowdown": False, "on_ac": True},
            {"util_pct": 95.0, "clock_gr_mhz": 2250.0, "power_draw_w": 40.0, "temp_c": 65.0, "sw_power_cap": True, "hw_thermal_slowdown": False, "on_ac": True},
            {"util_pct": 98.0, "clock_gr_mhz": 2250.0, "power_draw_w": 40.0, "temp_c": 67.0, "sw_power_cap": False, "hw_thermal_slowdown": False, "on_ac": True},
        ]
        summary = monitor.summarize_samples(samples, label="825mv", score=5000.0, min_util=50.0)
        self.assertTrue(summary["filtered"])
        self.assertEqual(summary["sample_count"], 2)
        self.assertEqual(summary["avg_clock_mhz"], 2250.0)
        self.assertEqual(summary["avg_power_w"], 40.0)
        self.assertEqual(summary["mhz_per_watt"], 56.25)
        self.assertEqual(summary["score_per_watt"], 125.0)
        self.assertEqual(summary["power_cap_pct"], 50.0)
        self.assertEqual(summary["max_temp_c"], 67.0)

        idle_only = [{"util_pct": 5.0, "clock_gr_mhz": 300.0, "power_draw_w": 8.0, "temp_c": 35.0, "sw_power_cap": False, "hw_thermal_slowdown": False, "on_ac": True}]
        idle_sum = monitor.summarize_samples(idle_only, label="idle", min_util=50.0)
        self.assertFalse(idle_sum["filtered"])
        self.assertEqual(idle_sum["sample_count"], 1)

        with tempfile.TemporaryDirectory() as tmp:
            runs_file = Path(tmp) / "runs.json"
            monitor.save_run(summary, path=runs_file)
            loaded = monitor.load_runs(path=runs_file)
            self.assertEqual(len(loaded), 1)
            table = monitor.format_compare_table(loaded)
            self.assertIn("825mv", table)
            self.assertIn("125.00", table)
            self.assertTrue(monitor.clear_runs(path=runs_file))
            self.assertFalse(monitor.clear_runs(path=runs_file))


class TestAutostart(unittest.TestCase):
    def test_saved_config_read_update_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            saved_path = Path(tmp) / "saved.json"
            self.assertIsNone(autostart.load_saved(saved_path))
            self.assertFalse(autostart.clear_saved(saved_path))

            # Initial CPU+GPU save
            d1 = autostart.update_saved(cpu_profile="performance", gpu_profile="balance", path=saved_path)
            self.assertEqual(d1["cpu_profile"], "performance")
            self.assertEqual(d1["gpu_profile"], "balance")
            self.assertNotIn("uv", d1)

            # Updating UV preserves CPU & GPU
            uv_cfg = {"core_mhz": 150, "max_clock_mhz": 2265, "mem_mhz": 400, "preset": "efficient"}
            d2 = autostart.update_saved(uv=uv_cfg, path=saved_path)
            self.assertEqual(d2["cpu_profile"], "performance")
            self.assertEqual(d2["gpu_profile"], "balance")
            self.assertEqual(d2["uv"], uv_cfg)

            # Updating CPU preserves GPU & UV
            d3 = autostart.update_saved(cpu_profile="low", path=saved_path)
            self.assertEqual(d3["cpu_profile"], "low")
            self.assertEqual(d3["gpu_profile"], "balance")
            self.assertEqual(d3["uv"], uv_cfg)

            # Passing uv=None clears UV while preserving profiles
            d4 = autostart.update_saved(uv=None, path=saved_path)
            self.assertEqual(d4["cpu_profile"], "low")
            self.assertEqual(d4["gpu_profile"], "balance")
            self.assertIsNone(d4.get("uv"))

            loaded = autostart.load_saved(saved_path)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded["cpu_profile"], "low")
            self.assertIsNone(loaded.get("uv"))

            self.assertTrue(autostart.clear_saved(saved_path))
            self.assertIsNone(autostart.load_saved(saved_path))

    def test_last_uv_and_snapshot_current_to_saved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            last_uv_path = Path(tmp) / "last_uv.json"
            saved_path = Path(tmp) / "saved.json"

            self.assertIsNone(autostart.load_last_uv(last_uv_path))
            autostart.save_last_uv(150, 2265, 400, preset="efficient", path=last_uv_path)
            last = autostart.load_last_uv(last_uv_path)
            self.assertIsNotNone(last)
            assert last is not None
            self.assertEqual(last["core_mhz"], 150)
            self.assertEqual(last["max_clock_mhz"], 2265)
            self.assertEqual(last["mem_mhz"], 400)
            self.assertEqual(last["preset"], "efficient")

            # Active non-zero offsets -> includes UV
            with mock.patch("pwr.nvapi.get_pstates20_offsets", return_value={"core_mhz": 150, "mem_mhz": 400}):
                snap = autostart.snapshot_current_to_saved(
                    "performance", "balance", last_uv_path=last_uv_path, saved_path=saved_path
                )
            self.assertEqual(snap["cpu_profile"], "performance")
            self.assertEqual(snap["gpu_profile"], "balance")
            self.assertEqual(snap["uv"]["max_clock_mhz"], 2265)
            self.assertEqual(snap["uv"]["preset"], "efficient")

            # Stale last_uv (reboot reset offsets to 0/0 while last_uv was 150/400) -> UV not saved
            with mock.patch("pwr.nvapi.get_pstates20_offsets", return_value={"core_mhz": 0, "mem_mhz": 0}):
                snap2 = autostart.snapshot_current_to_saved(
                    "low", "auto", last_uv_path=last_uv_path, saved_path=saved_path
                )
            self.assertEqual(snap2["cpu_profile"], "low")
            self.assertEqual(snap2["gpu_profile"], "auto")
            self.assertIsNone(snap2.get("uv"))

            # Clock-cap-only UV (0/0 matches last_uv 0/0) -> UV saved
            autostart.save_last_uv(0, 2100, 0, preset=None, path=last_uv_path)
            with mock.patch("pwr.nvapi.get_pstates20_offsets", return_value={"core_mhz": 0, "mem_mhz": 0}):
                snap3 = autostart.snapshot_current_to_saved(
                    "custom", "custom", last_uv_path=last_uv_path, saved_path=saved_path
                )
            self.assertIsNone(snap3.get("cpu_profile"))
            self.assertIsNone(snap3.get("gpu_profile"))
            self.assertEqual(snap3["uv"]["max_clock_mhz"], 2100)

            # Neither profile nor active UV -> raises ValueError
            autostart.clear_last_uv(last_uv_path)
            self.assertIsNone(autostart.load_last_uv(last_uv_path))
            with self.assertRaises(ValueError):
                autostart.snapshot_current_to_saved(
                    "custom", "custom", last_uv_path=last_uv_path, saved_path=saved_path
                )

    def test_undervolt_updates_last_uv_when_live(self) -> None:
        with (
            mock.patch("pwr.undervolt.is_admin", return_value=True),
            mock.patch("pwr.nvapi.set_pstates20_offsets", return_value=["ps"]),
            mock.patch("pwr.nvapi.lock_gpu_clocks", return_value=["lgc"]),
            mock.patch("pwr.autostart.save_last_uv") as save_mock,
            mock.patch("pwr.autostart.clear_last_uv") as clear_mock,
        ):
            undervolt.apply_uv(150, 2265, 400, dry_run=True, preset_name="efficient")
            save_mock.assert_not_called()

            undervolt.apply_uv(150, 2265, 400, dry_run=False, preset_name="efficient")
            save_mock.assert_called_once_with(150, 2265, 400, preset="efficient")

            undervolt.reset_uv(dry_run=True)
            clear_mock.assert_not_called()

            undervolt.reset_uv(dry_run=False)
            clear_mock.assert_called_once_with()

    def test_crash_fuse_normal_tripped_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            saved_path = Path(tmp) / "saved.json"
            fuse_path = Path(tmp) / "uv.pending"
            log_path = Path(tmp) / "autostart.log"

            # Missing saved.json raises FileNotFoundError
            with self.assertRaises(FileNotFoundError):
                autostart.apply_saved(
                    lambda p, dry_run=False: [],
                    lambda p, dry_run=False: [],
                    saved_path=saved_path,
                    fuse_path=fuse_path,
                    log_path=log_path,
                )

            autostart.update_saved(
                cpu_profile="performance",
                gpu_profile="balance",
                uv={"core_mhz": 150, "max_clock_mhz": 2265, "mem_mhz": 400, "preset": "efficient"},
                path=saved_path,
            )

            fuse_seen_during_apply: list[bool] = []

            def fake_apply_uv(core: int, cap: int, mem: int, dry_run: bool = False, preset_name: str | None = None) -> list[str]:
                fuse_seen_during_apply.append(fuse_path.exists())
                return [f"uv {core}/{cap}/{mem}"]

            cpu_calls: list[tuple[str, bool]] = []
            gpu_calls: list[tuple[str, bool]] = []

            def fake_cpu(name: str, dry_run: bool = False) -> list[str]:
                cpu_calls.append((name, dry_run))
                return [f"cpu {name}"]

            def fake_gpu(name: str, dry_run: bool = False) -> list[str]:
                gpu_calls.append((name, dry_run))
                return [f"gpu {name}"]

            # 1) Normal autostart: writes fuse before apply_uv, sleeps, clears fuse, logs OK
            with (
                mock.patch("pwr.autostart.undervolt.apply_uv", side_effect=fake_apply_uv),
                mock.patch("pwr.autostart.time.sleep") as sleep_mock,
                mock.patch("pwr.autostart.nvapi.get_gpu_sample", return_value={"temp_c": 45.0}),
            ):
                res = autostart.apply_saved(
                    fake_cpu,
                    fake_gpu,
                    autostart=True,
                    fuse_wait=5.0,
                    dry_run=False,
                    saved_path=saved_path,
                    fuse_path=fuse_path,
                    log_path=log_path,
                )

            self.assertEqual(fuse_seen_during_apply, [True])
            self.assertFalse(autostart.is_fuse_tripped(fuse_path))
            self.assertTrue(res["uv_applied"])
            self.assertFalse(res["uv_skipped_fuse"])
            sleep_mock.assert_called_once_with(5.0)
            self.assertEqual(cpu_calls, [("performance", False)])
            self.assertEqual(gpu_calls, [("balance", False)])
            recent = autostart.read_recent_log(5, log_path=log_path)
            self.assertTrue(any("OK:" in line for line in recent))

            # 2) Tripped fuse: uv.pending already exists -> skips UV, logs warning, keeps fuse
            fuse_path.write_text('{"timestamp": "2026-01-01T00:00:00+00:00"}', encoding="utf-8")
            self.assertTrue(autostart.is_fuse_tripped(fuse_path))

            with mock.patch("pwr.autostart.undervolt.apply_uv") as uv_mock:
                res2 = autostart.apply_saved(
                    fake_cpu,
                    fake_gpu,
                    autostart=True,
                    fuse_wait=5.0,
                    dry_run=False,
                    saved_path=saved_path,
                    fuse_path=fuse_path,
                    log_path=log_path,
                )

            uv_mock.assert_not_called()
            self.assertFalse(res2["uv_applied"])
            self.assertTrue(res2["uv_skipped_fuse"])
            self.assertTrue(autostart.is_fuse_tripped(fuse_path))
            recent2 = autostart.read_recent_log(5, log_path=log_path)
            self.assertTrue(any("CRASH FUSE TRIPPED" in line for line in recent2))

            # 3) clear_fuse removes uv.pending
            self.assertTrue(autostart.clear_fuse(fuse_path))
            self.assertFalse(autostart.is_fuse_tripped(fuse_path))
            self.assertFalse(autostart.clear_fuse(fuse_path))

            # 4) Manual `pwr apply` clears any stale fuse and applies UV directly
            fuse_path.write_text("{}", encoding="utf-8")
            with mock.patch("pwr.autostart.undervolt.apply_uv", return_value=["uv"]) as uv_mock:
                res3 = autostart.apply_saved(
                    fake_cpu,
                    fake_gpu,
                    autostart=False,
                    dry_run=False,
                    saved_path=saved_path,
                    fuse_path=fuse_path,
                    log_path=log_path,
                )
            self.assertFalse(autostart.is_fuse_tripped(fuse_path))
            self.assertTrue(res3["uv_applied"])
            uv_mock.assert_called_once()

    def test_build_task_xml_and_resolve_pythonw(self) -> None:
        xml_text = autostart.build_task_xml(
            user_id=r"MYPC\Alice",
            python_exe=r"C:\Python311\pythonw.exe",
            logon_delay_sec=15,
        )
        root = ET.fromstring(xml_text)
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}

        self.assertEqual(root.attrib.get("version"), "1.2")

        logon = root.find("t:Triggers/t:LogonTrigger", ns)
        self.assertIsNotNone(logon)
        assert logon is not None
        self.assertEqual(logon.findtext("t:Delay", namespaces=ns), "PT15S")
        self.assertEqual(logon.findtext("t:UserId", namespaces=ns), r"MYPC\Alice")

        events = root.findall("t:Triggers/t:EventTrigger", ns)
        self.assertEqual(len(events), 2)
        subs = [e.findtext("t:Subscription", namespaces=ns) or "" for e in events]
        delays = [e.findtext("t:Delay", namespaces=ns) for e in events]
        self.assertEqual(delays, ["PT5S", "PT5S"])
        self.assertTrue(
            any("Microsoft-Windows-Kernel-Power" in s and "EventID=507" in s for s in subs)
        )
        self.assertTrue(
            any("Microsoft-Windows-Power-Troubleshooter" in s and "EventID=1" in s for s in subs)
        )

        principal = root.find("t:Principals/t:Principal", ns)
        self.assertIsNotNone(principal)
        assert principal is not None
        self.assertEqual(principal.findtext("t:UserId", namespaces=ns), r"MYPC\Alice")
        self.assertEqual(principal.findtext("t:LogonType", namespaces=ns), "InteractiveToken")
        self.assertEqual(principal.findtext("t:RunLevel", namespaces=ns), "HighestAvailable")

        settings = root.find("t:Settings", ns)
        self.assertIsNotNone(settings)
        assert settings is not None
        self.assertEqual(settings.findtext("t:MultipleInstancesPolicy", namespaces=ns), "IgnoreNew")
        self.assertEqual(settings.findtext("t:DisallowStartIfOnBatteries", namespaces=ns), "false")
        self.assertEqual(settings.findtext("t:StopIfGoingOnBatteries", namespaces=ns), "false")
        self.assertEqual(settings.findtext("t:AllowHardTerminate", namespaces=ns), "true")
        self.assertEqual(settings.findtext("t:StartWhenAvailable", namespaces=ns), "true")
        self.assertEqual(settings.findtext("t:ExecutionTimeLimit", namespaces=ns), "PT2M")
        self.assertEqual(settings.findtext("t:Enabled", namespaces=ns), "true")

        exec_el = root.find("t:Actions/t:Exec", ns)
        self.assertIsNotNone(exec_el)
        assert exec_el is not None
        self.assertEqual(exec_el.findtext("t:Command", namespaces=ns), r"C:\Python311\pythonw.exe")
        self.assertEqual(exec_el.findtext("t:Arguments", namespaces=ns), "-m pwr.cli apply --autostart")

        # resolve_pythonw_exe prefers sibling pythonw.exe when present
        with tempfile.TemporaryDirectory() as tmp:
            py = Path(tmp) / "python.exe"
            py.write_text("", encoding="utf-8")
            self.assertEqual(autostart.resolve_pythonw_exe(str(py)), str(py))
            pyw = Path(tmp) / "pythonw.exe"
            pyw.write_text("", encoding="utf-8")
            self.assertEqual(autostart.resolve_pythonw_exe(str(py)), str(pyw))

    def test_cli_save_apply_and_autostart_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            saved_path = Path(tmp) / "saved.json"
            fuse_path = Path(tmp) / "uv.pending"
            log_path = Path(tmp) / "autostart.log"

            # pwr performance --save --dry-run does not write saved.json
            buf = io.StringIO()
            with (
                mock.patch.object(autostart, "SAVED_PATH", saved_path),
                mock.patch("sys.stdout", buf),
            ):
                rc = cli.main(["performance", "--save", "--dry-run"])
            self.assertEqual(rc, 0)
            self.assertIn("cpu_profile=performance", buf.getvalue())
            self.assertFalse(saved_path.exists())

            # pwr uv efficient --save --dry-run
            buf_uv = io.StringIO()
            with (
                mock.patch.object(autostart, "SAVED_PATH", saved_path),
                mock.patch("sys.stdout", buf_uv),
            ):
                rc_uv = cli.main(["uv", "efficient", "--save", "--dry-run"])
            self.assertEqual(rc_uv, 0)
            self.assertIn("uv=efficient", buf_uv.getvalue())
            self.assertFalse(saved_path.exists())

            # pwr autostart install --dry-run outputs parseable XML
            buf_xml = io.StringIO()
            with mock.patch("sys.stdout", buf_xml):
                rc_inst = cli.main(["autostart", "install", "--delay", "20", "--dry-run"])
            self.assertEqual(rc_inst, 0)
            root = ET.fromstring(buf_xml.getvalue())
            ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
            self.assertEqual(root.findtext("t:Triggers/t:LogonTrigger/t:Delay", namespaces=ns), "PT20S")

            # pwr autostart uninstall --dry-run
            buf_un = io.StringIO()
            with mock.patch("sys.stdout", buf_un):
                rc_un = cli.main(["autostart", "uninstall", "--dry-run"])
            self.assertEqual(rc_un, 0)
            self.assertIn("schtasks /Delete", buf_un.getvalue())

            # pwr apply --dry-run with saved.json
            autostart.update_saved(
                cpu_profile="performance",
                gpu_profile="balance",
                uv={"core_mhz": 150, "max_clock_mhz": 2265, "mem_mhz": 400, "preset": "efficient"},
                path=saved_path,
            )
            buf_apply = io.StringIO()
            with (
                mock.patch.object(autostart, "SAVED_PATH", saved_path),
                mock.patch.object(autostart, "FUSE_PATH", fuse_path),
                mock.patch.object(autostart, "LOG_PATH", log_path),
                mock.patch("sys.stdout", buf_apply),
            ):
                rc_apply = cli.main(["apply", "--dry-run"])
            self.assertEqual(rc_apply, 0)
            out_apply = buf_apply.getvalue()
            self.assertIn("powercfg", out_apply)
            self.assertIn("nvidia-smi -lgc 210,2265", out_apply)

            # pwr save --show and --clear
            buf_show = io.StringIO()
            with mock.patch.object(autostart, "SAVED_PATH", saved_path), mock.patch("sys.stdout", buf_show):
                self.assertEqual(cli.main(["save", "--show"]), 0)
            shown = json.loads(buf_show.getvalue())
            self.assertEqual(shown["cpu_profile"], "performance")

            # pwr uv reset --save --dry-run and pwr restore --save --dry-run
            buf_rst = io.StringIO()
            with mock.patch.object(autostart, "SAVED_PATH", saved_path), mock.patch("sys.stdout", buf_rst):
                self.assertEqual(cli.main(["uv", "reset", "--save", "--dry-run"]), 0)
            self.assertIn("clear uv", buf_rst.getvalue())

            buf_res = io.StringIO()
            with (
                mock.patch("pwr.state.restore_baseline", return_value=["restore-action"]),
                mock.patch.object(autostart, "SAVED_PATH", saved_path),
                mock.patch("sys.stdout", buf_res),
            ):
                self.assertEqual(cli.main(["restore", "--save", "--dry-run"]), 0)
            self.assertIn("clear ", buf_res.getvalue())
            self.assertTrue(saved_path.exists())

            # pwr autostart status --json and clear-fuse
            fuse_path.write_text("{}", encoding="utf-8")
            autostart.append_log("WARNING: test entry", log_path=log_path)
            fake_proc = mock.Mock(returncode=1, stdout="", stderr="ERROR: The system cannot find the file specified.")
            buf_st = io.StringIO()
            with (
                mock.patch("pwr.autostart.subprocess.run", return_value=fake_proc),
                mock.patch.object(autostart, "SAVED_PATH", saved_path),
                mock.patch.object(autostart, "FUSE_PATH", fuse_path),
                mock.patch.object(autostart, "LOG_PATH", log_path),
                mock.patch("sys.stdout", buf_st),
            ):
                rc_st = cli.main(["autostart", "status", "--json"])
            self.assertEqual(rc_st, 0)
            payload = json.loads(buf_st.getvalue())
            self.assertFalse(payload["installed"])
            self.assertTrue(payload["fuse_tripped"])
            self.assertEqual(payload["saved"]["cpu_profile"], "performance")
            self.assertEqual(len(payload["recent_log"]), 1)

            buf_cf = io.StringIO()
            with mock.patch.object(autostart, "FUSE_PATH", fuse_path), mock.patch("sys.stdout", buf_cf):
                self.assertEqual(cli.main(["autostart", "clear-fuse"]), 0)
            self.assertFalse(fuse_path.exists())

            # pwr status prints saved config & crash-fuse warning
            fuse_path.write_text("{}", encoding="utf-8")
            fake_status = {
                "system": {"on_ac": True, "battery_percent": 100, "energy_saver": False},
                "cpu_profile": "performance",
                "gpu_profile": "balance",
                "overlay_guid": OVERLAY_PERFORMANCE,
                "overlay_label": "Best Performance",
                "powercfg": {
                    k: {"ac": 0, "dc": 0}
                    for k in ("proc_min", "proc_max", "proc_boost", "proc_epp", "proc_freq_max", "cooling", "switchable_gfx", "pcie_aspm")
                },
                "nvapi_drs": {"shim_mccompat": 1, "shim_rendering_mode": 1, "preferred_pstate": 0},
                "telemetry": None,
                "baseline_saved": True,
                "saved": autostart.load_saved(saved_path),
                "fuse_tripped": True,
            }
            buf_status = io.StringIO()
            with mock.patch("pwr.cli._collect_status", return_value=fake_status), mock.patch("sys.stdout", buf_status):
                self.assertEqual(cli.main(["status"]), 0)
            status_out = buf_status.getvalue()
            self.assertIn("Saved Config : CPU=performance, GPU=balance, UV=efficient", status_out)
            self.assertIn("Crash fuse tripped", status_out)

            # pwr save --clear removes saved.json
            buf_clr = io.StringIO()
            with mock.patch.object(autostart, "SAVED_PATH", saved_path), mock.patch("sys.stdout", buf_clr):
                self.assertEqual(cli.main(["save", "--clear"]), 0)
            self.assertFalse(saved_path.exists())


class TestNoWindowSubprocess(unittest.TestCase):
    def test_subprocess_calls_pass_create_no_window(self) -> None:
        import subprocess
        from pwr import autostart

        expected = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        ok_proc = mock.Mock(returncode=0, stdout="", stderr="")
        sample_proc = mock.Mock(
            returncode=0,
            stdout="RTX 4050, P0, 40.0, 50.0, 65.0, 95.0, 2265, 7001, Not Active, Not Active\n",
            stderr="",
        )

        with mock.patch("pwr.powercfg.subprocess.run", return_value=ok_proc) as m_pwr:
            powercfg._run_powercfg(["/getactivescheme"])
            self.assertEqual(m_pwr.call_args.kwargs.get("creationflags"), expected)

        with mock.patch("pwr.nvapi.subprocess.run", return_value=ok_proc) as m_lock:
            nvapi.lock_gpu_clocks(2265, dry_run=False)
            self.assertEqual(m_lock.call_args.kwargs.get("creationflags"), expected)

        with mock.patch("pwr.nvapi.subprocess.run", return_value=sample_proc) as m_sample:
            nvapi.get_gpu_sample()
            self.assertEqual(m_sample.call_args.kwargs.get("creationflags"), expected)

        with mock.patch("pwr.autostart.subprocess.run", return_value=ok_proc) as m_task:
            autostart.task_status()
            self.assertEqual(m_task.call_args.kwargs.get("creationflags"), expected)


if __name__ == "__main__":
    unittest.main()
