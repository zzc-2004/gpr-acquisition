# -*- coding: utf-8 -*-
"""纯 Python 雷达客户端测试：喂合成帧，检查输出与厂商 DLL 的布局一致"""
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gprlib.radar_client import (PureRadarClient, build_init_packets,
                                 SCAN_BYTES, SYNC)


def make_frame(ch, seq, base=100, n=2048):
    """造一帧：5 个头部值 + n 个采样"""
    payload = struct.pack("<%dh" % n, *[(base + i) for i in range(n)])
    hdr = struct.pack("<5h", 0, SYNC, 0, ch, seq)
    return hdr + payload[:n * 2]


class TestInitPackets(unittest.TestCase):
    def test_packets(self):
        pkts = build_init_packets(2048)
        self.assertEqual(len(pkts), 5)
        self.assertEqual(sum(len(p) for p in pkts), 68)
        # 第 2 个包的 6-7 字节 = 每帧采样数（大端）
        self.assertEqual(pkts[1][6:8], b"\x08\x00")
        # 默认 512
        self.assertEqual(build_init_packets(512)[1][6:8], b"\x02\x00")
        # 首包与末包
        self.assertEqual(pkts[0][:2], b"\xBB\xA0")
        self.assertEqual(pkts[4], b"\xBB\x00")


class TestFrameAssembly(unittest.TestCase):
    def setUp(self):
        self.c = PureRadarClient()
        self.c._connected = 1

    def test_one_frame_becomes_one_scan(self):
        self.c._feed(make_frame(1, 1))
        blob, n = self.c.read(0)
        self.assertEqual(n, 1)
        self.assertEqual(len(blob), SCAN_BYTES)

        vals = struct.unpack("<%dh" % (SCAN_BYTES // 2), blob)
        self.assertEqual(vals[0], SYNC, "第0点必须是 32767")
        self.assertEqual(vals[1], 0)
        self.assertEqual(vals[2], 1, "通道号")
        self.assertEqual(vals[3], 1, "序号")
        # 数据区应该是 payload 的前 2036 个
        self.assertEqual(vals[4], 100)
        self.assertEqual(vals[5], 101)
        # 尾部 8 个零
        self.assertEqual(list(vals[-8:]), [0] * 8)

    def test_two_channels_separated(self):
        self.c._feed(make_frame(1, 1, base=100) + make_frame(2, 1, base=500))
        b0, n0 = self.c.read(0)
        b1, n1 = self.c.read(1)
        self.assertEqual((n0, n1), (1, 1))
        v0 = struct.unpack_from("<4h", b0, 0)
        v1 = struct.unpack_from("<4h", b1, 0)
        self.assertEqual(v0[2], 1)
        self.assertEqual(v1[2], 2)
        self.assertEqual(struct.unpack_from("<h", b0, 8)[0], 100)
        self.assertEqual(struct.unpack_from("<h", b1, 8)[0], 500)

    def test_partial_frame_buffered(self):
        f = make_frame(1, 1)
        self.c._feed(f[:1000])          # 只给一半
        self.assertEqual(self.c.read(0)[1], 0)
        self.c._feed(f[1000:])          # 给剩下的
        self.assertEqual(self.c.read(0)[1], 1)

    def test_garbage_ignored(self):
        self.c._feed(b"\x00" * 50 + make_frame(1, 7))
        blob, n = self.c.read(0)
        self.assertEqual(n, 1)
        self.assertEqual(struct.unpack_from("<h", blob, 6)[0], 7)

    def test_sequence_preserved(self):
        for s in range(1, 6):
            self.c._feed(make_frame(1, s))
        blob, n = self.c.read(0)
        self.assertEqual(n, 5)
        for k in range(5):
            seq = struct.unpack_from("<h", blob, k * SCAN_BYTES + 6)[0]
            self.assertEqual(seq, k + 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
