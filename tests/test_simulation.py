# -*- coding: utf-8 -*-
"""物理闭环测试：用已知介电常数合成数据，看分析能不能算回来"""
import json
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gprlib import analysis, segy, simulate


class TestPhysicsRoundTrip(unittest.TestCase):
    """核心思想：先定真值 εr，再按 ρ=(√εr-1)/(√εr+1) 造振幅，最后反算"""

    def _folder(self, eps_r, a_cu=8000.0, noise=25.0, n=300):
        d = tempfile.mkdtemp(prefix="gpr_phys_")
        plate = simulate.synth_plate(n, a_cu=a_cu, noise=noise, seed=11)
        road = simulate.synth_traces(n, eps_r=eps_r, a_cu=a_cu, noise=noise, seed=12)
        road.tofile(os.path.join(d, "radar_ch0.bin"))
        # 铜板参考用同一套参数算出来，和标定流程一致
        lo, hi, _ = analysis.detect_surface_window(plate, mode="peak")
        a_cu_meas = analysis.surface_amplitude(plate, lo, hi)

        layer = simulate.synth_traces(n, eps_r=eps_r, a_cu=a_cu,
                                      layers=[(0.10, 0.5), (0.25, 0.3)], seed=13)
        layer.tofile(os.path.join(d, "radar_ch0.bin"))

        with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({"scan_len": 2048, "scans_written": [n, 0],
                       "calibration": {"a_cu": a_cu_meas, "window": [lo, hi]},
                       "time_window_ns": [12.0, 40.0]}, f)
        return d, a_cu_meas

    def test_eps_recovery(self):
        for truth in (3.0, 5.0, 6.0, 8.0, 10.0):
            d, _ = self._folder(truth)
            try:
                _text, res = analysis.analyze_folder(d, {"name": "x"}, time_window_ns=12.0)
                err = abs(res["eps_r"] - truth) / truth
                self.assertLess(err, 0.05,
                                "εr 真值 %.1f 算成 %.2f（误差 %.1f%%）"
                                % (truth, res["eps_r"], err * 100))
            finally:
                shutil.rmtree(d, ignore_errors=True)

    def test_porosity_recovery(self):
        """按 CRIM 造一个已知孔隙率，反算应能对上"""
        eps_s = 8.0
        for phi_true in (0.03, 0.08, 0.15):
            eps = ((1 - phi_true) * eps_s ** 0.5 + phi_true * 1.0) ** 2
            phi, note = analysis.crim_porosity(eps, eps_s)
            self.assertIsNotNone(phi, note)
            self.assertAlmostEqual(phi, phi_true, places=6)

    def test_velocity_and_depth(self):
        eps = 6.25
        d, _ = self._folder(eps)
        try:
            _t, res = analysis.analyze_folder(d, {"name": "x"}, time_window_ns=12.0)
            v_true = 0.3 / np.sqrt(eps)
            self.assertAlmostEqual(res["v_m_per_ns"], v_true, delta=0.3 * v_true)
            self.assertAlmostEqual(res["depth_max_m"], v_true * 12.0 / 2.0,
                                   delta=0.1 * res["depth_max_m"])
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestSegyFromSimulation(unittest.TestCase):
    def test_export_and_readback(self):
        d = tempfile.mkdtemp(prefix="gpr_simsegy_")
        try:
            for ch, eps in ((0, 6.0), (1, 5.0)):
                simulate.synth_traces(120, eps_r=eps, seed=ch).tofile(
                    os.path.join(d, "radar_ch%d.bin" % ch))
            with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as f:
                json.dump({"scan_len": 2048, "scans_written": [120, 120],
                           "calibration": {"a_cu": 8000.0},
                           "time_window_ns": [12.0, 40.0]}, f)
            res = segy.export_folder(d)
            self.assertEqual(len(res), 2)
            dts = {}
            for ch, path, n in res:
                meta, data = segy.read_segy(path)
                dts[ch] = meta["dt_ns"]
                self.assertEqual(data.shape, (120, 2048))
                orig = np.fromfile(os.path.join(d, "radar_ch%d.bin" % ch), dtype="<i2")
                np.testing.assert_array_equal(data.reshape(-1), orig)
            self.assertEqual(dts[0], 6)
            self.assertEqual(dts[1], 20)
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
