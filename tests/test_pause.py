# -*- coding: utf-8 -*-
"""新增测试：暂停后写入道数与编码器行数必须停止增长"""
import os
import shutil
import sys
import tempfile
import time
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tkinter as tk

import gpr_viewer as g
from gprlib import config


class PauseRadar:
    def LoadParams(self):
        return 1

    def OpenRadar(self):
        return 0

    def IsConnect(self):
        return 1

    def StartRadar(self):
        return 1

    def IsWorking(self):
        return 1

    def GetScanLen(self, ch):
        return g.SCAN_LEN

    def StopRadar(self):
        return 1

    def CloseRadar(self):
        return 0

    def read(self, ch):
        time.sleep(0.02)
        t = np.zeros((18, g.SCAN_LEN), dtype=np.int16)
        t[:, 400:424] = 5000
        return t.tobytes(), 18


class TestPauseStopsWrites(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gpr_pause_")
        self._old = config.SETTINGS_FILE
        config.SETTINGS_FILE = os.path.join(self.tmp, "settings.json")
        config.save_settings({"peak_lo": 120, "peak_hi": 1200})
        self._orig = g.RadarDLL
        self._orig_retries = g.RadarWorker.CONNECT_RETRIES
        g.RadarWorker.CONNECT_RETRIES = 1
        g.RadarDLL = PauseRadar

        self.root = tk.Tk()
        self.root.withdraw()
        self.app = g.App(self.root)
        self.app.CALIB_FILE = os.path.join(self.tmp, "calibration.json")
        self.app.var_dir.set(os.path.join(self.tmp, "data"))
        os.makedirs(self.app.var_dir.get(), exist_ok=True)
        self.app.ask_rename_project = lambda: None
        self.app._ui_error = lambda m: None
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
        g.RadarDLL = self._orig
        g.RadarWorker.CONNECT_RETRIES = self._orig_retries
        config.SETTINGS_FILE = self._old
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

    def wait_running(self, timeout=12):
        end = time.time() + timeout
        while time.time() < end:
            self.root.update()
            if self.app.state == g.STATE_RUNNING:
                return True
            time.sleep(0.02)
        return False

    def test_pause_freezes_counters(self):
        self.app.on_start()
        self.assertTrue(self.wait_running(), "没能进入采集状态")
        self.pump(1.0)

        self.app.on_pause()
        self.assertEqual(self.app.state, g.STATE_PAUSED)

        sn1 = self.app.radar.snapshot()
        enc1 = self.app.enc.snapshot() if self.app.enc else {"lines": 0}
        w1 = list(sn1["written"])
        l1 = enc1["lines"]

        self.pump(1.5)          # 暂停期间观察

        sn2 = self.app.radar.snapshot()
        enc2 = self.app.enc.snapshot() if self.app.enc else {"lines": 0}
        w2 = list(sn2["written"])
        l2 = enc2["lines"]

        self.assertEqual(w1, w2,
                         "暂停后写入道数还在涨: %s -> %s" % (w1, w2))
        self.assertEqual(l1, l2,
                         "暂停后编码器行数还在涨: %s -> %s" % (l1, l2))
        # 但收到的数据应该继续（雷达还在读）
        self.assertGreaterEqual(sn2["received"][0], sn1["received"][0])

    def test_resume_continues(self):
        self.app.on_start()
        self.assertTrue(self.wait_running())
        self.pump(0.8)
        self.app.on_pause()
        w_paused = list(self.app.radar.snapshot()["written"])
        self.pump(0.5)
        self.app.on_pause()      # 继续
        self.assertEqual(self.app.state, g.STATE_RUNNING)
        self.pump(0.8)
        w_after = list(self.app.radar.snapshot()["written"])
        self.assertGreater(w_after[0], w_paused[0], "继续后没有恢复写入")


if __name__ == "__main__":
    unittest.main(verbosity=2)
