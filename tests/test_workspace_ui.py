"""只在临时项目中检查工作台交互。无需连接硬件。"""

import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

import gpr_viewer as g


class TestWorkspaceUI(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(self.root.destroy)
        self.folder = Path(tmp.name) / "测线 1"
        self.folder.mkdir()
        with (
            patch.object(g, "load_settings", return_value={"last_dir": tmp.name}),
            patch.object(g.App, "load_calibration"),
        ):
            self.app = g.App(self.root)
        self.app.monitor.enabled = False
        self.app.offline = True
        self.root.update_idletasks()
        self.app.scale = 1.5
        self.app.face.cache_clear()
        self.app.measure.cache_clear()
        self.app.width, self.app.height = 960, 610
        self.app.navigate("library")
        self.root.update_idletasks()

    def hover(self, key):
        a = self.app
        x, y, w, h = next(x.bounds for x in a.actions if x.key == key)
        a._motion(SimpleNamespace(x=a.px(x + w / 2), y=a.px(y + h / 2)))

    def test_hover_keyboard_and_exit(self):
        a = self.app
        self.hover("refresh")
        done = tk.BooleanVar(self.root)
        self.root.after(520, lambda: done.set(True))
        self.root.wait_variable(done)
        self.assertTrue(a._tip_open)
        self.assertIn("F5", a._tip_message)
        self.assertEqual(len(a.canvas.find_withtag("tip")), 2)
        a._escape(None)
        self.assertFalse(a.canvas.find_withtag("tip"))
        self.hover("search")
        self.assertIn("Ctrl+F", a._tip_message)
        a.navigate("live")
        self.assertIsNone(a._tip_timer)

    def test_context_actions_follow_current_folder(self):
        a = self.app
        self.assertFalse(a.canvas.find_withtag("context-icon"))
        self.hover(str(self.folder))
        self.assertEqual(len(a.canvas.find_withtag("context-icon")), 2)
        self.hover("rename" + str(self.folder))
        self.assertIn("F2", a._tip_message)
        self.assertEqual(len(a.canvas.find_withtag("context-icon")), 2)
        self.hover("refresh")
        self.assertFalse(a.canvas.find_withtag("context-icon"))
        a.focus_key = "menu" + str(self.folder)
        a._highlight(None)
        self.assertEqual(len(a.canvas.find_withtag("context-icon")), 2)

    def test_resize_reuses_canvas_items(self):
        a = self.app
        a.navigate("calc")
        self.root.update_idletasks()
        ids = a.canvas.find_all()
        self.assertGreater(len(ids), 10)
        for step in range(5):
            a._resize(SimpleNamespace(width=1440 + step * 35, height=915 + step * 15))
            self.root.update_idletasks()
            self.assertEqual(ids, a.canvas.find_all())
        a._settled()
        self.assertFalse(a._resizing)
        self.hover("material")
        self.assertIn("Gmm", a._tip_message)
        self.assertFalse(any("Gmm" in node[3].get("text", "") for node in a._nodes))

    def test_scan_does_not_reprocess_same_frames(self):
        a = self.app
        a.radar = Mock()
        a.radar.snapshot.return_value = {"received": [5, 0], "written": [5, 0]}
        a.radar.grab_frames.return_value = {0: [np.zeros(2048, dtype=np.int16)] * 5}
        first = a._scan_rasters()[1]
        self.assertIs(first, a._scan_rasters()[1])
        a.radar.grab_frames.assert_called_once()
        a.radar.snapshot.return_value = {"received": [6, 0], "written": [6, 0]}
        self.assertIsNot(first, a._scan_rasters()[1])
        self.assertEqual(a.radar.grab_frames.call_count, 2)

    def test_plot_at_minimum_window_size(self):
        a = self.app
        a.source = self.folder
        a.result = dict(
            mode="raw",
            eps_r=5,
            rho=0.35,
            v_m_per_ns=0.1,
            phi=None,
            scans=600,
            amp=3010,
            a_cu=7995,
            window=[283, 363],
            depth_max_m=0.7,
            profile=[3000, 3020, 3010],
        )
        a.report = "ok"
        with patch.object(a, "amplitude_plot", wraps=a.amplitude_plot) as plot:
            a.navigate("calc")
            self.root.update_idletasks()
            plot.assert_called_once()
            x, y, w, h, _ = plot.call_args.args
            self.assertLessEqual(y + h, a.height - 20)
