# -*- coding: utf-8 -*-
"""核心层单元测试：python -m unittest discover -s tests -v"""
import json
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gprlib import analysis, config


class TestMath(unittest.TestCase):
    def test_rho_to_eps(self):
        # rho=0 -> 0 振幅比意味着全透射, 不该算
        self.assertAlmostEqual(analysis.rho_to_eps(0.5), 9.0, places=6)
        self.assertAlmostEqual(analysis.rho_to_eps(1 / 3), 4.0, places=6)

    def test_rho_out_of_range(self):
        for bad in (0.0, -0.1, 1.0, 1.5):
            with self.assertRaises(analysis.AnalysisError):
                analysis.rho_to_eps(bad)

    def test_crim_normal(self):
        phi, note = analysis.crim_porosity(7.111, 8.0)
        self.assertIsNotNone(phi)
        self.assertTrue(0 < phi < 0.5)
        self.assertAlmostEqual(phi, 0.0885, places=3)

    def test_crim_inconsistent(self):
        # εr 大于集料介电常数 -> 必须拒绝，而不是给 0 孔隙率
        phi, note = analysis.crim_porosity(7.111, 6.8)
        self.assertIsNone(phi)
        self.assertIn("不自洽", note)

    def test_crim_invalid_eps_s(self):
        phi, note = analysis.crim_porosity(5.0, 1.0)
        self.assertIsNone(phi)

    def test_surface_amplitude(self):
        t = np.zeros((10, 2048), dtype=np.int16)
        t[:, 300] = 1000
        self.assertAlmostEqual(analysis.surface_amplitude(t, 120, 1200), 1000.0)
        # 窗口外的不该影响
        self.assertAlmostEqual(analysis.surface_amplitude(t, 400, 1200), 0.0)


class TestAnalyzeFolder(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="gpr_test_")
        n, sl = 50, 2048
        data = np.zeros((n, sl), dtype=np.int16)
        data[:, 300] = 1000          # 表面反射
        data.tofile(os.path.join(self.dir, "radar_ch0.bin"))
        meta = {
            "scan_len": sl,
            "scans_written": [n, n],
            "calibration": {"a_cu": 3000.0, "window": [120, 1200]},
            "started_at_wall": "2026-01-01 00:00:00",
        }
        with open(os.path.join(self.dir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_end_to_end(self):
        mat = {"name": "AC13", "eps_s": "8.0", "Gmm": "2.46"}
        text, res = analysis.analyze_folder(self.dir, mat, time_window_ns=12.0)
        self.assertAlmostEqual(res["rho"], 1 / 3, places=5)    # 1000/3000
        self.assertAlmostEqual(res["eps_r"], 4.0, places=6)    # ((4/3)/(2/3))^2
        self.assertAlmostEqual(res["v_m_per_ns"], 0.15, places=6)
        self.assertIsNotNone(res["phi"])
        self.assertGreater(res["phi"], 0)
        self.assertGreater(res["Gmb"], 0)
        self.assertIn("介电常数", text)

    def test_missing_meta(self):
        empty = tempfile.mkdtemp(prefix="gpr_empty_")
        try:
            with self.assertRaises(analysis.AnalysisError):
                analysis.analyze_folder(empty, {})
        finally:
            shutil.rmtree(empty, ignore_errors=True)

    def test_missing_calibration(self):
        meta = json.load(open(os.path.join(self.dir, "meta.json"), encoding="utf-8"))
        meta["calibration"]["a_cu"] = None
        json.dump(meta, open(os.path.join(self.dir, "meta.json"), "w", encoding="utf-8"))
        with self.assertRaises(analysis.AnalysisError):
            analysis.analyze_folder(self.dir, {})


class TestConfig(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="gpr_cfg_")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_settings_roundtrip(self):
        p = os.path.join(self.dir, "settings.json")
        self.assertTrue(config.save_settings({"last_dir": "D:/x"}, path=p))
        with open(p, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["last_dir"], "D:/x")

    def test_materials_crud(self):
        d = os.path.join(self.dir, "materials")
        config.save_material({"name": "AC13-SBS", "eps_s": "6.8"}, material_dir=d)
        got = config.load_materials(material_dir=d)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["name"], "AC13-SBS")
        # 改名应删除旧文件
        obj = got[0]
        obj["name"] = "SMA13"
        config.save_material(obj, material_dir=d)
        names = [m["name"] for m in config.load_materials(material_dir=d)]
        self.assertEqual(names, ["SMA13"])
        # 删除
        config.delete_material(config.load_materials(material_dir=d)[0], material_dir=d)
        self.assertEqual(config.load_materials(material_dir=d), [])

    def test_safe_filename(self):
        self.assertEqual(config.safe_filename("a/b:c*d"), "a_b_c_d")
        self.assertEqual(config.safe_filename("  "), "material")

    def test_read_time_window(self):
        p = os.path.join(self.dir, "RadarParam.ini")
        with open(p, "w", encoding="gbk") as f:
            f.write("[Chan1Param]\nTimeWindow=40\nScanLen=2048\n")
        self.assertAlmostEqual(config.read_time_window_ns(p), 40.0)
        # 文件不存在时用默认值
        self.assertAlmostEqual(config.read_time_window_ns(os.path.join(self.dir, "nope.ini"), 12.0), 12.0)

    def test_apply_settings(self):
        old = (config.PORT, config.PEAK_LO, config.PEAK_HI)
        try:
            config.apply_settings({"com_port": "COM9", "peak_lo": 200, "peak_hi": 900})
            self.assertEqual(config.PORT, "COM9")
            self.assertEqual((config.PEAK_LO, config.PEAK_HI), (200, 900))
            # 非法值应被忽略
            config.apply_settings({"peak_lo": 99999, "peak_hi": 5})
            self.assertEqual((config.PEAK_LO, config.PEAK_HI), (200, 900))
        finally:
            config.PORT, config.PEAK_LO, config.PEAK_HI = old


if __name__ == "__main__":
    unittest.main(verbosity=2)
