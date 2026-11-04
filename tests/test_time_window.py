# -*- coding: utf-8 -*-
"""时窗相关回归测试：防止 CH1 用错时窗这个 bug 复发"""
import json
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gprlib import config, segy


def _write_ini(path, tw0, tw1):
    with open(path, "w", encoding="gbk") as f:
        f.write("[Chan1Param]\nAntFreq=2000\nTimeWindow=%s\nScanLen=2048\n\n" % tw0)
        f.write("[Chan2Param]\nAntFreq=600\nTimeWindow=%s\nScanLen=2048\n" % tw1)


class TestTimeWindow(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="gpr_tw_")
        self.ini = os.path.join(self.dir, "RadarParam.ini")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_per_channel(self):
        _write_ini(self.ini, 12, 40)
        self.assertEqual(config.read_time_windows(self.ini), [12.0, 40.0])

    def test_missing_ini_default(self):
        self.assertEqual(config.read_time_windows(os.path.join(self.dir, "no.ini")),
                         [12.0, 12.0])

    def test_legacy_single_returns_ch0(self):
        _write_ini(self.ini, 12, 40)
        self.assertEqual(config.read_time_window_ns(self.ini), 12.0)

    def test_malformed_value_ignored(self):
        with open(self.ini, "w", encoding="gbk") as f:
            f.write("[Chan1Param]\nTimeWindow=abc\n[Chan2Param]\nTimeWindow=40\n")
        self.assertEqual(config.read_time_windows(self.ini), [12.0, 40.0])


class TestExportPerChannelDt(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="gpr_dt_")
        for ch in (0, 1):
            np.zeros((3, 2048), dtype=np.int16).tofile(
                os.path.join(self.dir, "radar_ch%d.bin" % ch))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _meta(self, tws):
        meta = {"scan_len": 2048, "scans_written": [3, 3],
                "calibration": {"a_cu": 3000.0}}
        if tws is not None:
            meta["time_window_ns"] = tws
        with open(os.path.join(self.dir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f)

    def test_meta_windows_used(self):
        """采集时记录的 [12,40] 必须分别用于两个通道"""
        self._meta([12.0, 40.0])
        res = segy.export_folder(self.dir)
        dts = {}
        for ch, path, _ in res:
            meta, _ = segy.read_segy(path)
            dts[ch] = meta["dt_ns"]
        self.assertEqual(dts[0], 6)     # 12ns/2048 -> 5.86 -> 6
        self.assertEqual(dts[1], 20)    # 40ns/2048 -> 19.5 -> 20
        self.assertNotEqual(dts[0], dts[1], "两通道时窗不同，dt 也必须不同")

    def test_manual_dt_override(self):
        self._meta([12.0, 40.0])
        res = segy.export_folder(self.dir, dt_ns=7)
        for ch, path, _ in res:
            meta, _ = segy.read_segy(path)
            self.assertEqual(meta["dt_ns"], 7)

    def test_dt_never_zero(self):
        """时窗极小时也不能写出 dt=0 的非法文件"""
        self._meta([0.5, 0.5])
        res = segy.export_folder(self.dir)
        for ch, path, _ in res:
            meta, _ = segy.read_segy(path)
            self.assertGreaterEqual(meta["dt_ns"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
