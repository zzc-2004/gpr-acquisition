"""验证用户快速点击开始、取消、完成时的界面响应和文件边界。"""

import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import gpr_viewer as g
from gprlib import simulate


class StartStopUI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.root = tk.Tk()
        self.root.withdraw()
        self.callback_errors = []
        self.root.report_callback_exception = lambda t, e, tb: (
            self.callback_errors.append(e)
        )
        self.addCleanup(lambda: self.assertFalse(self.callback_errors))
        self.addCleanup(self.root.destroy)
        self.enterContext(
            patch.object(g.cfg, "SETTINGS_FILE", str(self.path / "preferences.json"))
        )
        self.enterContext(
            patch.object(
                g, "load_settings", return_value={"last_dir": str(self.path / "data")}
            )
        )
        self.enterContext(patch("serial.Serial", side_effect=OSError("simulated")))
        self.warn = self.enterContext(patch.object(g.messagebox, "showwarning"))
        self.factory = self.enterContext(patch.object(g, "make_radar"))
        self.app = g.App(self.root)
        self.app.ask_rename_project = Mock()
        self.app.navigate("live")
        self.app.codes = ("reachable", "offline")
        self.root.update_idletasks()

    def pump(self, condition, timeout=5):
        end = time.monotonic() + timeout
        while not condition() and time.monotonic() < end:
            self.root.update()
            time.sleep(0.01)
        self.root.update_idletasks()
        self.assertTrue(condition(), self.app.state)

    def test_offline_blocks_before_creating_folder(self):
        self.app.codes = ("offline", "offline")
        self.app.on_start()
        self.assertIn("未检测到探地雷达信号", str(self.warn.call_args))
        self.factory.assert_not_called()
        self.assertFalse((self.path / "data").exists())
        self.assertEqual(self.app.state, "idle")
        self.assertTrue(next(a.command for a in self.app.actions if a.key == "start"))

    def test_cancel_during_initial_detection(self):
        self.app.monitor.enabled = True
        self.app.monitor.poll = Mock(return_value=("checking", "checking", []))
        self.app.codes = ("checking", "checking")
        self.app.on_start()
        self.assertEqual(self.app.state, "checking")
        self.app.on_finish()
        self.app.monitor.poll.return_value = ("reachable", "offline", [])
        self.app.tick()
        self.assertEqual(self.app.state, "idle")
        self.factory.assert_not_called()

    def test_late_check_offline(self):
        self.app.monitor.enabled = True
        self.app.monitor.poll = Mock(return_value=("offline", "offline", []))
        self.app.codes = ("checking", "checking")
        self.app.on_start()
        self.app.tick()
        self.warn.assert_called_once()
        self.assertEqual(self.app.state, "idle")
        self.factory.assert_not_called()

    def test_cancel_while_opening_then_restart(self):
        driver = simulate.ScenarioRadar()
        self.factory.return_value = driver
        a = self.app
        a.on_start()
        self.pump(lambda: self.factory.called)
        start = time.monotonic()
        a.on_finish()
        self.assertLess(time.monotonic() - start, 0.15)
        self.pump(lambda: a.state == "idle")
        self.assertFalse(a.workers_busy)
        self.assertFalse((self.path / "data").exists())
        self.assertTrue(next(x.command for x in a.actions if x.key == "start"))
        a.on_start()
        self.pump(lambda: a.state == "running")
        self.pump(lambda: sum(a.radar.snapshot()["written"]) > 0)
        a.on_finish()
        self.pump(lambda: a.state == "idle")
        self.assertEqual(len(list((self.path / "data").glob("*/meta.json"))), 1)
        self.assertFalse(a.workers_busy)

    def test_initial_no_frames(self):
        self.factory.return_value = simulate.ScenarioRadar(
            mode="disconnect", good_reads=0
        )
        with patch.object(g.RadarWorker, "FIRST_DATA_TIMEOUT", 0.25):
            self.app.on_start()
            self.pump(lambda: self.app.state == "idle")
        self.warn.assert_called_once()
        self.assertFalse((self.path / "data").exists())
        self.assertFalse(self.app.workers_busy)

    def test_no_metadata_or_restart_while_worker_exiting(self):
        a = self.app
        a.state = "connecting"
        a.session = g.Session(str(self.path / "missing"), create_on_data=True)
        a.radar = Mock()
        a.radar.snapshot.return_value = dict(received=[0, 0], written=[0, 0])
        a.radar.grab_frames.return_value = {}
        a.radar.is_alive.return_value = True
        a.radar.JOIN_TIMEOUT = 2.0
        a.on_finish()
        a.radar.join.assert_not_called()
        self.assertEqual(a.state, "stopping")
        a.on_start()
        self.factory.assert_not_called()
        a.radar.is_alive.return_value = False
        self.pump(lambda: a.state == "idle")
        self.assertFalse((self.path / "missing").exists())
