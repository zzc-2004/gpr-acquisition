# -*- coding: utf-8 -*-
"""SEG-Y 导出的单元测试：头结构 / 字节序 / 往返一致性 / 里程插值"""
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gprlib import segy


def _mkfolder(channels=(0,), n=10, ns=2048):
    d = tempfile.mkdtemp(prefix="gpr_segy_")
    rng = np.random.default_rng(1)
    for ch in channels:
        data = rng.integers(-2000, 2000, size=(n, ns), dtype=np.int16)
        data.tofile(os.path.join(d, "radar_ch%d.bin" % ch))
    meta = {"scan_len": ns, "scans_written": [n, n],
            "calibration": {"a_cu": 3000.0},
            "started_at_wall": "2026-01-01 00:00:00"}
    with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f)
    # 里程：每道 1 mm 递增
    with open(os.path.join(d, "track.csv"), "w", encoding="utf-8", newline="") as f:
        f.write("t_rec_s,t_wall_s,segment,written_ch0,written_ch1,pulses,distance_mm,enc_valid\n")
        for i in range(1, n + 1):
            f.write("%.3f,%.3f,1,%d,%d,%d,%.1f,1\n" % (i * 0.1, i * 0.1, i, i, i, float(i)))
    return d


class TestSegyStructure(unittest.TestCase):
    def setUp(self):
        self.dir = _mkfolder()
        self.traces = np.fromfile(os.path.join(self.dir, "radar_ch0.bin"),
                                  dtype="<i2").reshape(-1, 2048)
        self.path = os.path.join(self.dir, "t.segy")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_header_sizes(self):
        segy.write_segy(self.path, self.traces, dt_ns=6, distances_mm=np.arange(10))
        size = os.path.getsize(self.path)
        expect = 3200 + 400 + 10 * (240 + 2048 * 2)
        self.assertEqual(size, expect)

    def test_binary_header_fields(self):
        segy.write_segy(self.path, self.traces, dt_ns=6, distances_mm=np.arange(10))
        with open(self.path, "rb") as f:
            raw = f.read()
        bh = raw[3200:3600]
        self.assertEqual(struct.unpack_from(">h", bh, 16)[0], 6)      # dt
        self.assertEqual(struct.unpack_from(">h", bh, 20)[0], 2048)   # ns
        self.assertEqual(struct.unpack_from(">h", bh, 24)[0], 3)      # int16
        self.assertEqual(struct.unpack_from(">h", bh, 300)[0], 0x0100)  # rev1

    def test_textual_header_note(self):
        segy.write_segy(self.path, self.traces, dt_ns=6, distances_mm=np.arange(10))
        with open(self.path, "rb") as f:
            raw = f.read()
        txt = raw[:3200].decode("ascii")
        self.assertEqual(len(txt), 3200)
        self.assertIn("NANOSECONDS", txt)
        self.assertIn("MILLIMETER", txt)
        self.assertIn("CH0", txt)

    def test_big_endian_samples(self):
        tr = np.zeros((1, 4), dtype=np.int16)
        tr[0, 0] = 0x0102          # 258
        segy.write_segy(self.path, tr, dt_ns=6, distances_mm=[0])
        with open(self.path, "rb") as f:
            raw = f.read()
        body = raw[3600 + 240:]
        self.assertEqual(body[0], 0x01)
        self.assertEqual(body[1], 0x02)


class TestSegyRoundtrip(unittest.TestCase):
    def setUp(self):
        self.dir = _mkfolder(n=7)
        self.traces = np.fromfile(os.path.join(self.dir, "radar_ch0.bin"),
                                  dtype="<i2").reshape(-1, 2048)
        self.path = os.path.join(self.dir, "t.segy")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_roundtrip_data(self):
        dists = np.arange(len(self.traces)) * 1.5
        segy.write_segy(self.path, self.traces, dt_ns=6, distances_mm=dists)
        meta, data = segy.read_segy(self.path)
        self.assertEqual(meta["n_traces"], self.traces.shape[0])
        self.assertEqual(meta["nsamples"], 2048)
        self.assertEqual(meta["dt_ns"], 6)
        np.testing.assert_array_equal(data, self.traces)
        np.testing.assert_array_equal(meta["distances_mm"], dists.astype(np.int64))

    def test_empty_rejected(self):
        with self.assertRaises(ValueError):
            segy.write_segy(self.path, np.zeros((0, 2048), dtype=np.int16), dt_ns=6)


class TestTracksInterp(unittest.TestCase):
    def test_interp(self):
        pts = [(10, 0.0), (20, 100.0)]
        d = segy.distance_for_traces(pts, 20)
        self.assertAlmostEqual(d[9], 0.0)      # 第10道
        self.assertAlmostEqual(d[19], 100.0)   # 第20道
        self.assertAlmostEqual(d[14], 50.0)    # 第15道
        self.assertEqual(len(d), 20)

    def test_empty(self):
        self.assertEqual(len(segy.distance_for_traces([], 5)), 5)


class TestExportFolder(unittest.TestCase):
    def setUp(self):
        self.dir = _mkfolder(channels=(0, 1), n=6)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_export_two_channels(self):
        res = segy.export_folder(self.dir, dt_ns=6)
        self.assertEqual(len(res), 2)
        names = sorted(os.path.basename(p) for _, p, _ in res)
        self.assertEqual(names, ["gpr_ch0.segy", "gpr_ch1.segy"])
        for ch, path, n in res:
            self.assertTrue(os.path.exists(path))
            meta, data = segy.read_segy(path)
            self.assertEqual(meta["n_traces"], n)
            self.assertEqual(data.shape[1], 2048)

    def test_export_missing_meta(self):
        empty = tempfile.mkdtemp(prefix="gpr_nometa_")
        try:
            with self.assertRaises(ValueError):
                segy.export_folder(empty)
        finally:
            shutil.rmtree(empty, ignore_errors=True)

    def test_export_distances_from_track(self):
        res = segy.export_folder(self.dir, dt_ns=6)
        path = [p for ch, p, n in res if ch == 0][0]
        meta, _ = segy.read_segy(path)
        # track.csv 每道 1mm 递增
        self.assertEqual(meta["distances_mm"][0], 1)
        self.assertEqual(meta["distances_mm"][-1], 6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
