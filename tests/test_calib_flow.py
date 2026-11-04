# -*- coding: utf-8 -*-
"""标定流程端到端测试：用假雷达驱动 calib_worker，验证自动定窗与持久化

这条用例覆盖的是"必须插硬件才能跑"的代码路径，
用假 RadarDLL 把它变成可回归的测试。
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tkinter as tk

import gpr_viewer as g
from gprlib import config

SURFACE = 400     # 合成的铜板反射位置
AMP = 5000        # 反射幅度


class FakeRadar:
    """返回带固定反射的合成数据，接口与 RadarDLL 一致"""
    instances = []

    def __init__(self):
        self.used = 0
        FakeRadar.instances.append(self)

    def LoadParams(self):
        return 1

    def OpenRadar(self):
        return 0

    def IsConnect(self):
        return 1

    def StartRadar(self):
        return 1

    def StopRadar(self):
        return 1

    def CloseRadar(self):
        return 0

    def read(self, ch):
        n = 18
        t = np.zeros((n, g.SCAN_LEN), dtype=np.int16)
        rng = np.random.default_rng(self.used)
        t += rng.normal(0, 30, size=t.shape).astype(np.int16)
        t[:, SURFACE:SURFACE + 24] += AMP
        self.used += 1
        return t.tobytes(), n


class TestCalibFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gpr_calib_")
        # 隔离 settings / calibration
        self._old_settings_file = config.SETTINGS_FILE
        self._old_calib = None
        config.SETTINGS_FILE = os.path.join(self.tmp, "settings.json")
        config.save_settings({"peak_lo": 120, "peak_hi": 1200})

        self.root = tk.Tk()
        self.root.withdraw()
        self.app = g.App(self.root)
        self._old_calib = self.app.CALIB_FILE
        self.app.CALIB_FILE = os.path.join(self.tmp, "calibration.json")

        # 时长压到秒级
        self.app._calib_warmup_s = 0.05
        self.app._calib_record_s = 1.2
        self.app._calib_discard_s = 0.05

        self._orig_radar = g.RadarDLL
        g.RadarDLL = FakeRadar

        import tkinter.messagebox as mb
        self._mb_info = mb.showinfo
        self._mb_err = mb.showerror
        mb.showinfo = lambda *a, **k: None
        mb.showerror = lambda *a, **k: None
        self._mb = mb

        self.app.settings = config.load_settings()
        config.apply_settings(self.app.settings)

    def tearDown(self):
        g.RadarDLL = self._orig_radar
        self._mb.showinfo = self._mb_info
        self._mb.showerror = self._mb_err
        self.app.CALIB_FILE = self._old_calib
        config.SETTINGS_FILE = self._old_settings_file
        try:
            self.root.destroy()
        except Exception:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_calibration_runs_and_auto_windows(self):
        self.app.calib_worker()

        self.assertIsNotNone(self.app.a_cu, "没有算出 A_cu")
        self.assertGreater(self.app.a_cu, 1000, "A_cu 明显偏小：%s" % self.app.a_cu)

        # 窗口应被自动定到表面反射附近
        self.assertTrue(g.PEAK_LO <= SURFACE < g.PEAK_HI,
                        "自动定窗 %d-%d 未覆盖反射位置 %d"
                        % (g.PEAK_LO, g.PEAK_HI, SURFACE))

        # calibration.json 必须写下来，且窗口一致
        self.assertTrue(os.path.exists(self.app.CALIB_FILE), "没有生成 calibration.json")
        with open(self.app.CALIB_FILE, encoding="utf-8") as f:
            cal = json.load(f)
        self.assertEqual(cal["window"], [g.PEAK_LO, g.PEAK_HI])

        # settings.json 必须同步（否则下次启动标定会被判失效）
        saved = config.load_settings()
        self.assertEqual(saved.get("peak_lo"), g.PEAK_LO)
        self.assertEqual(saved.get("peak_hi"), g.PEAK_HI)

        # 双通道：CH1 也必须有独立标定
        self.assertIsNotNone(self.app.a_cu_ch1, "CH1 没有算出 A_cu")
        self.assertIsNotNone(cal.get("a_cu_ch1"), "calibration.json 缺 a_cu_ch1")
        self.assertIsNotNone(cal.get("window_ch1"), "calibration.json 缺 window_ch1")
        self.assertEqual(len(cal["window_ch1"]), 2)

        # meta 里也要带上，分析才用得到
        self.assertIsNotNone(getattr(self.app, "win_ch1", None))

    def test_window_survives_restart(self):
        """重启后：apply_settings 不得把窗口改回去，标定不得被判失效"""
        self.app.calib_worker()
        lo, hi = g.PEAK_LO, g.PEAK_HI

        # 模拟重启：重新 load_settings + apply_settings
        config.apply_settings(config.load_settings())

        self.assertEqual((config.PEAK_LO, config.PEAK_HI), (lo, hi),
                         "重启后窗口被改回旧值，标定会被判失效")

        # 再模拟 App.load_calibration 的判定
        app2 = g.App(self.root)
        app2.CALIB_FILE = self.app.CALIB_FILE
        app2.load_calibration()
        self.assertFalse(app2.calib_stale, "重启后标定被误判为失效")
        self.assertIsNotNone(app2.a_cu, "重启后读不到 A_cu")


if __name__ == "__main__":
    unittest.main(verbosity=2)
