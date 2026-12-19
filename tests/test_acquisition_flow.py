# -*- coding: utf-8 -*-
"""完整采集流程测试：开始 → 暂停 → 继续 → 完成 → 校验 meta.json

用假 RadarDLL 驱动真实的状态机与线程，覆盖 on_start / _poll_ready /
on_pause / on_finish / write_meta 这条主线。
"""
import json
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

SURFACE = 400
AMP = 4000


class FakeRadar:
    """接口与 RadarDLL 对齐：含 IsWorking / GetScanLen"""

    def __init__(self, read_interval=0.02):
        self.used = 0
        self.read_interval = read_interval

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
        return g.SCAN_LEN if ch in (0, 1) else 0

    def StopRadar(self):
        return 1

    def CloseRadar(self):
        return 0

    def read(self, ch):
        time.sleep(self.read_interval)      # 限速，避免写盘过大
        n = 18
        rng = np.random.default_rng(self.used + ch * 1000)
        t = rng.normal(0, 30, (n, g.SCAN_LEN)).astype(np.int16)
        t[:, SURFACE:SURFACE + 24] += AMP
        self.used += 1
        return t.tobytes(), n


class TestAcquisitionFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gpr_acq_")
        self._old_settings = config.SETTINGS_FILE
        config.SETTINGS_FILE = os.path.join(self.tmp, "settings.json")
        config.save_settings({"peak_lo": 120, "peak_hi": 1200})

        self._orig_radar = g.RadarDLL
        g.RadarDLL = FakeRadar

        self.root = tk.Tk()
        self.root.withdraw()
        self.app = g.App(self.root)
        self.app.CALIB_FILE = os.path.join(self.tmp, "calibration.json")
        self.app.var_dir.set(os.path.join(self.tmp, "data"))
        os.makedirs(self.app.var_dir.get(), exist_ok=True)
        # 完成时不弹重命名框
        self.app.ask_rename_project = lambda: None
        # 错误回调不需要弹窗
        self.app._ui_error = lambda msg: None
        self.app._ui_info = lambda msg: None

    def tearDown(self):
        try:
            if self.app.state not in (g.STATE_IDLE,):
                self.app.on_finish()
                until = time.monotonic() + 5
                while self.app.state == g.STATE_STOPPING and time.monotonic() < until:
                    self.root.update()
                    time.sleep(.01)
        except Exception:
            pass
        g.RadarDLL = self._orig_radar
        config.SETTINGS_FILE = self._old_settings
        try:
            self.root.destroy()
        except Exception:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _pump(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            self.root.update()
            time.sleep(0.01)

    def _wait_state(self, state, timeout=15.0):
        end = time.time() + timeout
        while time.time() < end:
            self.root.update()
            if self.app.state == state:
                return True
            time.sleep(0.02)
        return False

    def test_full_run(self):
        self.app.on_start()
        self.assertTrue(self._wait_state(g.STATE_RUNNING, 15.0),
                        "15 秒内没进入采集中（实际 %s）" % self.app.state)

        self._pump(0.6)
        self.app.on_pause()
        self.assertEqual(self.app.state, g.STATE_PAUSED)
        self._pump(0.3)
        self.app.on_pause()
        self.assertEqual(self.app.state, g.STATE_RUNNING)

        self._pump(0.6)
        out_dir = self.app.session.out_dir
        self.app.on_finish()
        self.assertTrue(self._wait_state(g.STATE_IDLE, 5.0))

        # ---- 文件层面的检查 ----
        for name in ("radar_ch0.bin", "radar_ch1.bin", "radar_index.csv", "meta.json"):
            self.assertTrue(os.path.exists(os.path.join(out_dir, name)),
                            "缺少文件 %s" % name)

        with open(os.path.join(out_dir, "meta.json"), encoding="utf-8") as f:
            meta = json.load(f)

        self.assertGreater(meta["scans_written"][0], 0, "没有写入任何道")
        self.assertGreater(meta["scans_written"][1], 0, "ch1 没有写入")
        self.assertIn("time_window_ns", meta, "meta 缺少时窗字段")
        self.assertEqual(len(meta["time_window_ns"]), 2)
        self.assertIn(meta["status"], ("complete", "partial"))
        self.assertIn("bytes_on_disk", meta)
        self.assertEqual(meta["bytes_on_disk"][0],
                         meta["scans_written"][0] * g.SCAN_BYTES,
                         "磁盘字节数与写入道数不一致")

        # 文件真实大小要对得上
        size0 = os.path.getsize(os.path.join(out_dir, "radar_ch0.bin"))
        self.assertEqual(size0, meta["bytes_on_disk"][0])

        # 暂停/继续应产生 2 个段
        self.assertGreaterEqual(meta["segments"], 2, "暂停后没有分段记录")

        # 有效采集时长应大于 0 且明显小于墙上时间
        self.assertGreater(meta["duration_recording_s"], 0.3)
        self.assertLessEqual(meta["duration_recording_s"],
                             meta["duration_wall_s"] + 0.5)

    def test_start_blocked_when_not_idle(self):
        self.app.state = g.STATE_RUNNING
        self.app.on_start()          # 不应有任何副作用
        self.assertEqual(self.app.state, g.STATE_RUNNING)


if __name__ == "__main__":
    unittest.main(verbosity=2)
