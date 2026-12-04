"""Unit tests for pwr."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from pwr import cli, gpu_apps, nvapi, powercfg, state
from pwr.profiles import OVERLAY_BALANCE, OVERLAY_LOW, OVERLAY_PERFORMANCE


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


class TestCli(unittest.TestCase):
    def test_dry_run_commands(self) -> None:
        self.assertEqual(cli.main(["performance", "--dry-run"]), 0)
        self.assertEqual(cli.main(["cpu", "low", "--dry-run"]), 0)
        self.assertEqual(cli.main(["gpu", "auto", "--dry-run"]), 0)


if __name__ == "__main__":
    unittest.main()
