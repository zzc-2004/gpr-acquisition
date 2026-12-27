"""离线测试。只允许 127.0.0.1 与临时文件。"""

import json
import socket
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

import numpy as np

import gpr_viewer as app
from gprlib import analysis, config, radar_client


def packet(channel, seq, n=2048):
    return struct.pack("<5h", 0, 32767, 0, channel, seq) + b"\x01\x00" * n


class TestTransport(unittest.TestCase):
    def test_bytewise_garbage_and_alignment(self):
        c = radar_client.PureRadarClient()
        for byte in b"\xff\x7f\x01\x00" + packet(1, 42) + packet(2, 44):
            c._feed(bytes([byte]))
        for ch, seq in [(0, 42), (1, 44)]:
            b, n = c.read(ch)
            self.assertEqual(n, 1)
            self.assertEqual(struct.unpack_from("<h", b, 6)[0], seq)

    def test_saturated_value_next_to_sync(self):
        c = radar_client.PureRadarClient()
        c._feed(b"\xff\x7f" + packet(1, 8)[2:] + packet(1, 9))
        self.assertEqual(c.read(0)[1], 2)

    def test_reopen_after_peer_shutdown(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(2)
            listener.settimeout(4)
            errors = []

            def serve():
                try:
                    for i in (1, 2):
                        conn, _ = listener.accept()
                        with conn:
                            conn.settimeout(3)
                            data = b""
                            while len(data) < 68:
                                section = conn.recv(128)
                                if not section:
                                    raise EOFError()
                                data += section
                            self.assertEqual(
                                data, b"".join(radar_client.build_init_packets())
                            )
                            conn.sendall(packet(1, i) + packet(2, i)[:55])
                except (OSError, EOFError, AssertionError) as exc:
                    errors.append(exc)

            t = threading.Thread(target=serve, daemon=True)
            t.start()
            c = radar_client.PureRadarClient(*listener.getsockname())
            try:
                for i in (1, 2):
                    c.OpenRadar()
                    end = time.monotonic() + 3
                    while c.IsConnect() and time.monotonic() < end:
                        time.sleep(0.01)
                    self.assertFalse(c.IsConnect())
                    self.assertFalse(c.IsWorking())
                    b, n = c.read(0)
                    self.assertEqual(n, 1)
                    self.assertEqual(struct.unpack_from("<h", b, 6)[0], i)
                    self.assertEqual(c.read(1)[1], 0)
                    c.CloseRadar()
            finally:
                c.CloseRadar()
            t.join(4)
            self.assertFalse(errors)

    def test_invalid_width(self):
        for n in [0, -1, 65536]:
            with self.assertRaises(ValueError):
                radar_client.PureRadarClient(samples_per_frame=n)

    def test_bad_driver_byte_count(self):
        r = app._VendorRadarDLL.__new__(app._VendorRadarDLL)
        r._buf = app.ctypes.create_string_buffer(app.BUFLEN)
        for n in (1, 4095, 4097, app.BUFLEN + 4096):
            r.ReadRadarDatas = lambda *args, n=n: n
            with self.assertRaises(RuntimeError):
                r.read(0)

    def test_no_bad_batch_written(self):
        worker = app.RadarWorker(Mock(recording=True), lambda _: None)
        worker.radar = Mock()
        worker.radar.read.return_value = (bytes(4096), 2)
        worker.f0 = Mock()
        with self.assertRaises((RuntimeError, ValueError, IOError)):
            worker._pump()
        worker.f0.write.assert_not_called()

    def test_late_close_failure_sets_error(self):
        worker = app.RadarWorker(Mock(), lambda _: None)
        worker.f0 = Mock()
        worker.f0.close.side_effect = OSError("disk")
        worker._shutdown()
        self.assertTrue(worker.error)
        self.assertEqual(worker.state, app.STATE_ERROR)


class TestMeasurements(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.meta = {
            "calibration": {"a_cu": 1000, "window": [20, 50]},
            "scan_len": 2048,
            "time_window_ns": [12, 40],
        }
        self.bin = self.root / "radar_ch0.bin"
        tr = np.zeros((100, 2048), "<i2")
        tr[:, 32] = 200
        tr.tofile(self.bin)

    def run_data(self, mat=None):
        (self.root / "meta.json").write_text(json.dumps(self.meta))
        return analysis.analyze_folder(self.root, mat or {})

    def test_invalid_material(self):
        for mat in [
            {"eps_override": "nan"},
            {"Gmm": -2},
            {"eps_s": "inf"},
            {"eps_override": "-3"},
        ]:
            with self.assertRaises(analysis.AnalysisError):
                self.run_data(mat)

    def test_truncated_trace(self):
        with self.bin.open("ab") as f:
            f.write(b"x")
        with self.assertRaises(analysis.AnalysisError):
            self.run_data()

    def test_unfinished(self):
        for s in ["partial", "error", "recording"]:
            self.meta["status"] = s
            with self.assertRaises(analysis.AnalysisError):
                self.run_data()

    def test_invalid_windows(self):
        for pair in [[20, 20], [-1, 60], [0, 5000], [0, 2]]:
            self.meta["calibration"]["window"] = pair
            with self.assertRaises(analysis.AnalysisError):
                self.run_data()

    def test_valid_legacy(self):
        self.assertAlmostEqual(self.run_data()[1]["eps_r"], 2.25)

    def test_block_processing(self):
        data = np.random.default_rng(13).integers(
            -400, 400, (2500, 245), dtype=np.int16
        )
        data[:, 130] = 26000
        short = analysis.detect_surface_window(data)[2]
        self.assertTrue(short["ok"])
        expected = np.mean(np.abs(data.astype(np.int32)), axis=0)
        np.testing.assert_allclose(
            short["env"], np.convolve(expected, np.ones(3) / 3, mode="same")
        )

    def test_case_only_rename_does_not_erase(self):
        a = {"name": "mix"}
        config.save_material(a, self.root)
        a["name"] = "MIX"
        path = Path(config.save_material(a, self.root))
        self.assertTrue(path.is_file())

    def test_invalid_paths_not_removed(self):
        d = self.root / "materials"
        d.mkdir()
        self.assertFalse(config.delete_material({"_file": "../radar_ch0.bin"}, d))
        self.assertTrue(self.bin.exists())

    def test_material_collision(self):
        config.save_material({"name": "mix"}, self.root)
        with self.assertRaises(FileExistsError):
            config.save_material({"name": "mix"}, self.root)
