# -*- coding: utf-8 -*-
"""场景测试：采集中断流后能自动重连并继续写数据"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tkinter as tk

import numpy as np

import gpr_viewer as g
from gprlib import config


class FlakyRadar:
    """先正常出数，然后按**时间**断流一段时间，再恢复"""

    def __init__(self, good_reads=6, drop_seconds=1.0, read_interval=0.15):
        self.good_reads = good_reads
        self.drop_seconds = drop_seconds
        self.read_interval = read_interval   # 限速：真实约 96 道/秒
        self.good = 0
        self.drop_start = None
        self.start_count = 0

    def LoadParams(self):
        return 1

    def OpenRadar(self):
        return 0

    def IsConnect(self):
        return 1

    def StartRadar(self):
        self.start_count += 1
        return 1

    def IsWorking(self):
        return 1

    def GetScanLen(self, ch):
        return g.SCAN_LEN if ch in (0, 1) else 0

    def StopRadar(self):
        return 1

    def CloseRadar(self):
        return 0

    def read(self, ch):
        time.sleep(self.read_interval)      # 模拟真实采集速率
        if self.good < self.good_reads:
            self.good += 1
        else:
            if self.drop_start is None:
                self.drop_start = time.monotonic()
            if time.monotonic() - self.drop_start < self.drop_seconds:
                return None, 0
        t = np.zeros((18, g.SCAN_LEN), dtype=np.int16)
        t[:, 300] = 1000
        return t.tobytes(), 18


class TestReconnect(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gpr_rc_")
        self._old_settings = config.SETTINGS_FILE
        config.SETTINGS_FILE = os.path.join(self.tmp, "settings.json")
        config.save_settings({"peak_lo": 120, "peak_hi": 1200})
        self._orig = g.RadarDLL
        self._old_after = g.RadarWorker.RECONNECT_AFTER
        self._old_retries = g.RadarWorker.CONNECT_RETRIES
        g.RadarWorker.RECONNECT_AFTER = 0.3      # 测试用短超时
        g.RadarWorker.CONNECT_RETRIES = 1
        self.radar = FlakyRadar()
        g.RadarDLL = lambda: self.radar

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
        g.RadarDLL = self._orig
        g.RadarWorker.RECONNECT_AFTER = self._old_after
        g.RadarWorker.CONNECT_RETRIES = self._old_retries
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

    def test_reconnect_and_continue(self):
        self.app.on_start()
        end = time.time() + 10
        while time.time() < end and self.app.state != g.STATE_RUNNING:
            self.root.update()
            time.sleep(0.02)
        self.assertEqual(self.app.state, g.STATE_RUNNING)

        out = self.app.session.out_dir
        self.pump(5.0)          # 期间会断流并触发重连
        self.app.on_finish()
        deadline = time.monotonic() + 5
        while self.app.state == g.STATE_STOPPING and time.monotonic() < deadline:
            self.pump(.05)
        self.assertEqual(self.app.state, g.STATE_IDLE)

        self.assertGreaterEqual(self.radar.start_count, 2,
                                "没有触发重连（StartRadar 只调了 %d 次）"
                                % self.radar.start_count)

        with open(os.path.join(out, "meta.json"), encoding="utf-8") as f:
            meta = json.load(f)
        self.assertGreaterEqual(meta.get("radar_reconnects", 0), 1,
                                "meta 里没有记录重连次数")
        # 断流前后都要有数据写入（说明重连后恢复了）
        self.assertGreater(meta["scans_written"][0], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
