# -*- coding: utf-8 -*-
"""故障场景测试：连不上 / 启动失败 / 中途断流 / 读阻塞

这些是"假雷达太完美"时会漏掉的问题。
"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tkinter as tk

import gpr_viewer as g
from gprlib import config, simulate


class Base(unittest.TestCase):
    mode = "normal"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gpr_fault_")
        self._old_settings = config.SETTINGS_FILE
        config.SETTINGS_FILE = os.path.join(self.tmp, "settings.json")
        config.save_settings({"peak_lo": 120, "peak_hi": 1200})

        self._orig_radar = g.RadarDLL
        self._orig_retries = g.RadarWorker.CONNECT_RETRIES
        g.RadarWorker.CONNECT_RETRIES = 1          # 别等 40 秒

        def factory():
            return simulate.ScenarioRadar(mode=self.mode,
                                          block_s=getattr(self, "block_s", 0.0),
                                          good_reads=getattr(self, "good_reads", 5))

        g.RadarDLL = factory

        self.root = tk.Tk()
        self.root.withdraw()
        self.app = g.App(self.root)
        self.app.CALIB_FILE = os.path.join(self.tmp, "calibration.json")
        self.app.var_dir.set(os.path.join(self.tmp, "data"))
        os.makedirs(self.app.var_dir.get(), exist_ok=True)
        self.app.ask_rename_project = lambda: None
        self.errors = []
        self.app._ui_error = lambda m: self.errors.append(m)
        self.app._ui_info = lambda m: None

    def tearDown(self):
        try:
            if self.app.state != g.STATE_IDLE:
                self.app.on_finish()
                until = time.monotonic() + 5
                while self.app.state == g.STATE_STOPPING and time.monotonic() < until:
                    self.root.update()
                    time.sleep(.01)
        except Exception:
            pass
        g.RadarDLL = self._orig_radar
        g.RadarWorker.CONNECT_RETRIES = self._orig_retries
        config.SETTINGS_FILE = self._old_settings
        try:
            self.root.destroy()
        except Exception:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pump(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            self.root.update()
            time.sleep(0.01)

    def wait_state(self, state, timeout=10.0):
        end = time.time() + timeout
        while time.time() < end:
            self.root.update()
            if self.app.state == state:
                return True
            time.sleep(0.02)
        return False


class TestConnectFail(Base):
    mode = "connect_fail"

    def test_auto_recovery_after_connection_error(self):
        with patch.object(g.messagebox, "showwarning") as warning:
            self.app.on_start()
            self.assertTrue(self.wait_state(g.STATE_IDLE, 8))
            self.assertTrue(any("connect timeout" in e for e in self.errors))
            warning.assert_called_once()
            self.assertFalse(self.app.workers_busy)
            self.assertEqual(os.listdir(self.app.var_dir.get()), [])


class TestStartFail(Base):
    mode = "start_fail"

    def test_auto_recovery_after_driver_error(self):
        with patch.object(g.messagebox, "showwarning") as warning:
            self.app.on_start()
            self.assertTrue(self.wait_state(g.STATE_IDLE, 8))
            self.assertTrue(any("StartRadar" in e for e in self.errors))
            warning.assert_called_once()
            self.assertFalse(self.app.workers_busy)
            self.assertEqual(os.listdir(self.app.var_dir.get()), [])


class TestDisconnect(Base):
    mode = "disconnect"

    def test_survives_disconnect(self):
        self.app.on_start()
        self.assertTrue(self.wait_state(g.STATE_RUNNING, 8.0))
        self.pump(1.0)          # 读 5 次后断流
        out = self.app.session.out_dir
        self.app.on_finish()
        self.assertTrue(self.wait_state(g.STATE_IDLE, 5.0))
        # 断流不应导致崩溃；meta 必须存在
        with open(os.path.join(out, "meta.json"), encoding="utf-8") as f:
            meta = json.load(f)
        self.assertIn(meta["status"], ("complete", "partial", "error"))
        self.assertGreaterEqual(meta["scans_written"][0], 0)


class TestSlowReader(Base):
    mode = "slow"
    block_s = 3.0

    def test_finish_does_not_hang(self):
        g.RadarWorker.JOIN_TIMEOUT = 0.3
        try:
            self.app.on_start()
            self.assertTrue(self.wait_state(g.STATE_RUNNING, 10.0))
            self.pump(0.3)
            t0 = time.time()
            self.app.on_finish()
            elapsed = time.time() - t0
            self.assertLess(elapsed, 0.15,
                            "读阻塞时 on_finish 卡了 %.1f s" % elapsed)
            self.assertEqual(self.app.state,g.STATE_STOPPING)
            self.assertTrue(self.wait_state(g.STATE_IDLE, 6.0))
            self.assertFalse(self.app.workers_busy)
            self.assertTrue(any("did not exit" in e for e in self.errors),
                            "没有报告线程未退出: %s" % self.errors)
        finally:
            g.RadarWorker.JOIN_TIMEOUT = 10.0


if __name__ == "__main__":
    unittest.main(verbosity=2)
