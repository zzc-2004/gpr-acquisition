from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from gprlib import config, preferences


class DeviceSettings(TestCase):
    def setUp(self):
        self.app = SimpleNamespace(
            state="idle",
            job="",
            workers_busy=False,
            settings={"theme": "dark"},
            apply_connection=Mock(),
            offline=True,
            monitor=Mock(enabled=False),
            invalidate=Mock(),
            a_cu=100.0,
        )
        self.params = {
            "radar_ip": "127.0.0.1",
            "radar_port": "5600",
            "radar_backend": "pure",
            "com_port": "com3",
        }

    def test_valid(self):
        self.assertEqual(preferences.parse(self.params)["com_port"], "COM3")

    def test_invalid(self):
        for k, v in (
            ("radar_port", "0"),
            ("com_port", "COMx"),
            ("radar_ip", "bad"),
            ("radar_backend", "bogus"),
        ):
            with self.assertRaises(ValueError):
                preferences.parse(dict(self.params, **{k: v}))

    def test_no_stale_calibration(self):
        with patch.object(config, "save_settings", return_value=True):
            self.assertTrue(preferences.apply(self.app, self.params))
        self.assertTrue(self.app.settings["recalibrate_required"])
        self.assertIsNone(self.app.a_cu)
        self.assertFalse(self.app.monitor.enabled)
        self.assertEqual(self.app.settings["theme"], "dark")

    def test_unchanged_after_io_failure(self):
        with (
            patch.object(config, "save_settings", return_value=False),
            self.assertRaises(OSError),
        ):
            preferences.apply(self.app, self.params)
        self.assertEqual(self.app.a_cu, 100)
        self.app.apply_connection.assert_not_called()

    def test_busy(self):
        self.app.state = "running"
        with (
            patch.object(config, "save_settings") as save,
            self.assertRaises(ValueError),
        ):
            preferences.apply(self.app, self.params)
        save.assert_not_called()
