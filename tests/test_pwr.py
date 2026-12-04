"""Unit tests for pwr."""

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from pwr import checks, cli, gpu_apps, monitor, nvapi, powercfg, state, undervolt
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


if __name__ == "__main__":
    unittest.main()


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
