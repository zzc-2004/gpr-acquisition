# -*- coding: utf-8 -*-
"""冒烟测试：不连雷达，验证界面能构建、能渲染、能算"""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class TestSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tkinter as tk
        cls.tk = tk
        try:
            cls.root = tk.Tk()
            cls.root.withdraw()
        except Exception as e:      # 无显示环境
            raise unittest.SkipTest("Tk 不可用: %s" % e)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.root.destroy()
        except Exception:
            pass

    def test_import_and_version(self):
        import gpr_viewer as g
        self.assertTrue(g.VERSION)
        self.assertGreater(g.SCAN_LEN, 0)

    def test_constants_consistent(self):
        import gpr_viewer as g
        self.assertEqual(g.SCAN_BYTES, g.SCAN_LEN * 2)
        self.assertLess(g.PEAK_LO, g.PEAK_HI)

    def test_build_app(self):
        import gpr_viewer as g
        app = g.App(self.root)
        try:
            self.assertTrue(app.S("中", "en"))
            app.toggle_lang()
            self.assertEqual(app.lang, "en")
            app.toggle_lang()
            self.assertEqual(app.lang, "zh")
        finally:
            for w in list(app.root.winfo_children()):
                try:
                    w.destroy()
                except Exception:
                    pass

    def test_render_with_fake_radar(self):
        import gpr_viewer as g

        class FakeRadar:
            def __init__(self):
                n = 40
                data = np.zeros((n, g.SCAN_LEN), dtype=np.int16)
                data[:, 300] = 1000
                self._f = {0: [r.copy() for r in data], 1: [r.copy() for r in data]}

            def grab_frames(self):
                return {ch: list(v) for ch, v in self._f.items()}

            def snapshot(self):
                n = sum(len(v) for v in self._f.values())
                return {"received": [n, n], "written": [n, n], "bytes": [n * 4096] * 2}

            def channel_count(self):
                return 2

        app = g.App(self.root)
        try:
            app.radar = FakeRadar()
            app.enc = None
            app.session = g.Session(os.path.join(os.environ.get("TEMP", "."), "gpr_smoke"))
            app.session.start_recording()
            app.state = g.STATE_RUNNING
            cap = {}
            app._show = lambda im: cap.__setitem__("img", im.copy())
            app.redraw()
            self.assertIn("img", cap, "渲染没有产出图像")
            self.assertGreater(cap["img"].width, 100)
        finally:
            for w in list(app.root.winfo_children()):
                try:
                    w.destroy()
                except Exception:
                    pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
