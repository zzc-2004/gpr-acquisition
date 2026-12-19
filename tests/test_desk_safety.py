"""验证掉线重连、离线开关、计算列和标定保存的回归问题。"""

import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import gpr_viewer as g
from gprlib.table_analysis import analyze_table


class TestDeskSafety(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def test_serial_reopens_preserve_records(self):
        session = g.Session(str(self.folder))
        session.start_recording()
        enc = g.EncoderWorker(session, self.fail, lambda _: None)
        with patch("serial.Serial") as port, patch("gpr_viewer.time.sleep"):
            for value in [b"1,1", b"2,2"]:
                port.return_value.readline.side_effect = [value, OSError("simulated loss")]
                enc._session_once()
        with (self.folder / "encoder_raw.csv").open(encoding="utf-8") as f:
            rows = list(csv.reader(f))
        self.assertEqual([row[-1] for row in rows], ["raw_line", "1,1", "2,2"])

    def test_explicit_fixed_reference_wins_only_when_selected(self):
        table = self.folder / "test.csv"
        table.write_text("A,A_cu\n10,20\n")
        _, result = analyze_table(table, {}, amplitude_col=0, a_cu=50, fixed=True)
        self.assertEqual(result["a_cu"], 50)
        self.assertIsNone(result["copper_col"])
        self.assertEqual(analyze_table(table, {}, a_cu=50)[1]["a_cu"], 20)

    def test_failed_calibration_save_keeps_previous_file(self):
        app = g.App.__new__(g.App)
        app.CALIB_FILE = str(self.folder / "calibration.json")
        old = Path(app.CALIB_FILE)
        old.write_bytes(b"old")
        app.a_cu = 500
        app.status = Mock()
        with patch("gpr_viewer.os.replace", side_effect=OSError("busy")):
            with self.assertRaises(RuntimeError):
                app.save_calibration([500])
        self.assertEqual(old.read_bytes(), b"old")

    def test_background_measurement_is_independent_of_current_page(self):
        import numpy as np

        app = g.App.__new__(g.App)
        app.a_cu = 400
        app.peak_q = []
        app._eps_count = 0
        app.radar = Mock()
        app.radar.snapshot.return_value = {"received": [50, 0]}
        app.radar.grab_frames.return_value = {0: [np.full(2048, 100, dtype=np.int16)] * 50}
        app.update_measurement()
        app.update_measurement()
        self.assertEqual(len(app.peak_q), 50)
        self.assertAlmostEqual(app.eps, (1.25 / 0.75) ** 2)

    def test_hardware_busy_blocks_new_session(self):
        app = g.App.__new__(g.App)
        app.state = "idle"
        app.job = ""
        app.offline = False
        app.enc = Mock()
        app.radar = None
        app.enc.is_alive.return_value = True
        with patch("gpr_viewer.RadarWorker") as worker:
            app.on_start()
            worker.assert_not_called()

    def test_offline_mode_never_opens_devices(self):
        app = g.App.__new__(g.App)
        app.offline = True
        app.state = "idle"
        app.job = ""
        app.enc = app.radar = None
        app.flash = Mock()
        with (
            patch("gpr_viewer.RadarWorker") as worker,
            patch("gpr_viewer.make_radar") as radar,
            patch("socket.socket") as sock,
            patch("serial.Serial") as serial,
        ):
            app.on_start()
            app.on_check()
            app.on_calibrate()
            for operation in (worker, radar, sock, serial):
                operation.assert_not_called()
