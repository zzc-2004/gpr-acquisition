# -*- coding: utf-8 -*-
"""编码器方向测试"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import gpr_viewer as g
from gprlib import config


class TestEncoderDirection(unittest.TestCase):
    def setUp(self):
        self._old = config.ENCODER_INVERT
        config.ENCODER_INVERT = False

    def tearDown(self):
        config.ENCODER_INVERT = self._old

    def test_forward_positive_by_default(self):
        p, mm = g.encoder_apply_sign(100, 28.3)
        self.assertEqual(p, 100)
        self.assertAlmostEqual(mm, 28.3)

    def test_invert_flips_both(self):
        config.ENCODER_INVERT = True
        p, mm = g.encoder_apply_sign(100, 28.3)
        self.assertEqual(p, -100)
        self.assertAlmostEqual(mm, -28.3)

    def test_settings_roundtrip(self):
        config.apply_settings({"encoder_invert": True})
        self.assertTrue(config.ENCODER_INVERT)
        p, mm = g.encoder_apply_sign(-50, -14.1)
        self.assertEqual(p, 50)
        self.assertAlmostEqual(mm, 14.1)
        config.apply_settings({"encoder_invert": False})
        self.assertFalse(config.ENCODER_INVERT)


if __name__ == "__main__":
    unittest.main(verbosity=2)
