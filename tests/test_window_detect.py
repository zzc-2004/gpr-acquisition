# -*- coding: utf-8 -*-
"""表面反射窗自动检测的回归测试"""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gprlib import analysis


def make_traces(depth, noise=40, amp=4000, extra=None, n=200, ns=2048, seed=0):
    rng = np.random.default_rng(seed)
    t = rng.normal(0, noise, (n, ns)).astype(np.int16)
    t[:, depth:depth + 24] += amp
    if extra:
        d2, a2 = extra
        t[:, d2:d2 + 24] += a2
    return t


class TestDetectWindow(unittest.TestCase):
    def test_various_depths(self):
        for depth in (200, 300, 600, 900, 1500):
            lo, hi, info = analysis.detect_surface_window(make_traces(depth))
            self.assertTrue(info["ok"], "深度 %d 应判定成功" % depth)
            self.assertTrue(lo <= depth < hi,
                            "深度 %d 未落在窗 %d-%d 内" % (depth, lo, hi))

    def test_shallow_wins_over_stronger_deep(self):
        """深层强反射体不能把表面反射挤掉"""
        t = make_traces(300, extra=(1400, 12000))
        lo, hi, info = analysis.detect_surface_window(t)
        self.assertTrue(info["ok"])
        self.assertLess(info["onset"], 600, "误把深层反射当成表面反射")
        self.assertTrue(lo <= 300 < hi)

    def test_zero_data_falls_back(self):
        lo, hi, info = analysis.detect_surface_window(
            np.zeros((10, 2048), dtype=np.int16))
        self.assertFalse(info["ok"])
        self.assertLess(lo, hi)

    def test_empty_does_not_crash(self):
        lo, hi, info = analysis.detect_surface_window(
            np.zeros((0, 2048), dtype=np.int16))
        self.assertFalse(info["ok"])

    def test_pure_noise_rejected(self):
        rng = np.random.default_rng(3)
        t = rng.normal(0, 50, (100, 2048)).astype(np.int16)
        lo, hi, info = analysis.detect_surface_window(t)
        # 纯噪声不应被判为"有明确反射"
        self.assertFalse(info["ok"], "纯噪声被误判成有反射")

    def test_window_bounds_valid(self):
        for depth in (5, 2000, 2040):
            lo, hi, info = analysis.detect_surface_window(make_traces(depth))
            self.assertGreaterEqual(lo, 0)
            self.assertLessEqual(hi, 2048)
            self.assertLess(lo, hi)


class TestWindowPriority(unittest.TestCase):
    """分析时的窗口来源优先级"""

    def test_calibration_window_wins(self):
        import json
        import shutil
        import tempfile

        d = tempfile.mkdtemp()
        try:
            t = make_traces(420, n=60)
            t.tofile(os.path.join(d, "radar_ch0.bin"))
            with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as f:
                json.dump({"scan_len": 2048, "scans_written": [60, 0],
                           "calibration": {"a_cu": 9000.0, "window": [100, 300]}}, f)
            _text, res = analysis.analyze_folder(d, {"name": "x"},
                                                 time_window_ns=12.0)
            self.assertEqual(res["window"], [100, 300])
            self.assertEqual(res["window_source"], "calibration")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_auto_when_no_calibration_window(self):
        import json
        import shutil
        import tempfile

        d = tempfile.mkdtemp()
        try:
            t = make_traces(420, n=60)
            t.tofile(os.path.join(d, "radar_ch0.bin"))
            with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as f:
                json.dump({"scan_len": 2048, "scans_written": [60, 0],
                           "calibration": {"a_cu": 9000.0}}, f)
            _text, res = analysis.analyze_folder(d, {"name": "x"},
                                                 time_window_ns=12.0)
            self.assertEqual(res["window_source"], "auto")
            self.assertTrue(res["window"][0] <= 420 < res["window"][1])
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
