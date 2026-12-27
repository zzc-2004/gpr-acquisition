"""离线复查、CLI、跨通道体检和取消/失败测试。"""

import csv
import hashlib
import json
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import gpr_viewer
from gprlib import quality, review


class Scans(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.p = self.root / "测线"
        self.p.mkdir()
        self.meta = {
            "scan_len": 2048,
            "time_window_ns": [12, 40],
            "calibration": {
                "window": [90, 120],
                "a_cu": 600,
                "window_ch1": [90, 120],
                "a_cu_ch1": 800,
            },
        }
        (self.p / "meta.json").write_text(json.dumps(self.meta))
        self.data = np.full((65, 2048), 0, "<i2")
        self.data[:, 105] = 200
        self.data[:, 0] = 32767
        for i in [0, 1]:
            self.data.tofile(self.p / f"radar_ch{i}.bin")
        self.dest = self.root / "qc.csv"

    def test_background_and_gains(self):
        bounds = review.limits(self.data)
        self.assertEqual(bounds, (0, 65, 4, 2040))
        raw = review.render(self.data, bounds, 200, 2036, 0.5, False)[0]
        no_bg = review.render(self.data, bounds, 200, 2036, 0.5, True)[0]
        self.assertEqual(no_bg.getextrema(), (128, 128))
        self.assertNotEqual(raw.getextrema(), (128, 128))
        self.assertEqual(int(self.data[0, 105]), 200)

    def test_zoom_pan(self):
        self.assertEqual(review.zoom((0, 80), (0, 80), 2, 0.25), (10, 50))
        self.assertEqual(review.zoom((0, 80), (10, 50), 1, 0.25, -1), (0, 40))
        self.assertEqual(review.zoom((0, 80), (10, 50), 1, 0.25, 1), (40, 80))
        self.assertEqual(review.zoom((0, 1), (0, 1), 2), (0, 1))

    def test_sha_excludes_no_byte_stats_exclude_headers(self):
        data = self.data.copy()
        data[0, 105] = -32768
        data[1, :] = 0
        data[2, -1] = 32767
        rec = quality.trace_stats(data)
        self.assertEqual(rec["zero_traces"], 1)
        self.assertEqual(rec["clipped_samples"], 1)
        self.assertEqual(rec["sha256"], hashlib.sha256(data.tobytes()).hexdigest())

    def test_batch_and_reject_overwrite(self):
        (self.root / "=bad").mkdir()
        (self.root / "=bad" / "meta.json").write_text("BAD")
        info = quality.batch(self.root, self.dest)
        self.assertEqual(info["errors"], 1)
        self.assertEqual(info["rows"], 3)
        old = self.dest.read_bytes()
        with self.dest.open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
            self.assertEqual(rows[0]["project"], "'=bad")
            self.assertEqual(float(rows[1]["eps_r"]), 4.0)
            self.assertAlmostEqual(float(rows[2]["eps_r"]), 25 / 9)
        with self.assertRaises(FileExistsError):
            quality.batch(self.p, self.dest)
        self.assertEqual(self.dest.read_bytes(), old)

    def test_empty_channel(self):
        np.zeros_like(self.data).tofile(self.p / "radar_ch1.bin")
        row = quality.project_rows(self.p)[1]
        self.assertEqual(row["quality"], "ERROR")
        self.assertNotIn("eps_r", row)

    def test_cancel_before_publish(self):
        stop = threading.Event()
        with self.assertRaises(InterruptedError):
            quality.batch(
                self.root, self.dest, stop=stop, progress=lambda *args: stop.set()
            )
        self.assertFalse(self.dest.exists())

    def test_save_single_trace(self):
        data, dt, _, ch, _ = review.open_profile(self.p, 1)
        review.save_trace(self.dest, data, dt, ch, 10)
        with self.dest.open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 2036)
        self.assertEqual(rows[101]["raw_i16"], "200")
        self.assertEqual(rows[101]["trace_1based"], "11")
        self.assertAlmostEqual(float(rows[101]["time_ns"]), 105 * 40 / 2048)
        with self.assertRaises(FileExistsError):
            review.save_trace(self.dest, data, dt, ch, 0)

    def test_cli(self):
        inp = str(self.p)

        def run(*args):
            with patch("sys.stdout", None):
                return quality.run_cli(list(args))

        self.assertEqual(run("--qc", inp, "--out", str(self.dest)), 0)
        self.assertEqual(
            run("--inspect", inp, "--out", str(self.root / "report.json")), 0
        )
        self.assertEqual(run("--segy", inp, "--trim", "--out", str(self.root)), 0)
        self.assertEqual(run("--verify-export", str(self.root / "gpr_export.json")), 0)
        self.assertEqual(run("--qc", inp), 1)
        self.assertEqual(run("--recover", inp, "--unknown"), 1)
        self.assertEqual(run("--segy", inp, "--recover"), 1)
        self.assertIsNone(run("--offline"))

    def test_gui(self):
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.withdraw()
        with (
            patch.object(
                gpr_viewer, "load_settings", return_value={"last_dir": str(self.root)}
            ),
            patch.object(gpr_viewer.App, "load_calibration"),
        ):
            app = gpr_viewer.App(root)
        app.offline = True
        app.monitor.enabled = False
        errors = []
        root.report_callback_exception = lambda *e: errors.append(str(e[1]))

        def wait(condition):
            end = time.monotonic() + 4
            while time.monotonic() < end:
                root.update()
                self.assertFalse(errors, errors)
                if condition():
                    return
                time.sleep(0.01)
            self.fail("UI timeout")

        for en in [False, True]:
            app.lang = "en" if en else "zh"
            app._set_lang_global()
            app.width, app.height = 960, 610
            app.navigate("calc")
            root.update_idletasks()
            actions = {n.key: n.bounds for n in app.actions}
            self.assertIn("batchqc", actions)
            self.assertGreaterEqual(actions["profile"][0], app.x + 76)
            app.navigate("export")
            root.update_idletasks()
            self.assertTrue({"trim", "verify"} <= {n.key for n in app.actions})
        self.addCleanup(gpr_viewer.set_lang, "zh")
        # 隐藏测试窗口，使用 Tk 真实画布和后台任务。
        viewer = review.Review(app, self.p, review.open_profile(self.p, 0))
        viewer.win.withdraw()
        viewer.c.winfo_width = lambda: 850
        viewer.c.winfo_height = lambda: 430
        viewer.request()
        wait(lambda: viewer.ready)
        viewer.change(2)
        viewer.toggle()
        viewer.boost(0.5)
        wait(lambda: viewer.ready)
        viewer.switch()
        wait(lambda: viewer.ch == 1 and viewer.ready)
        self.assertTrue(viewer.c.find_withtag("cursor"))
        viewer.win.destroy()
        root.update()
        self.assertTrue(viewer.dead)
        self.assertFalse(errors)
