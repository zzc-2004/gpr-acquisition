# -*- coding: utf-8 -*-
"""使用本进程隐藏 Tk 窗口和内存中的 HDROP，不访问真实文件或外部程序。"""

import ctypes as ct
import os
import struct
import unittest

from gprlib import windrop


@unittest.skipUnless(os.name == "nt", "需要 Windows")
class TestWindowsDrop(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from ctypes import wintypes as wt

        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        self.addCleanup(self._close)
        self.events = []
        self.assertTrue(windrop.bind_drop(self.root, self.events.append))
        self.user = ct.WinDLL("user32")
        self.user.GetAncestor.argtypes = [wt.HWND, wt.UINT]
        self.user.GetAncestor.restype = wt.HWND
        self.user.GetWindowLongW.argtypes = [wt.HWND, ct.c_int]
        self.user.GetWindowLongW.restype = wt.LONG
        self.user.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        self.user.SendMessageW.restype = ct.c_ssize_t

        self.hwnd = self.user.GetAncestor(self.root.winfo_id(), 2)  # GA_ROOT
        self.assertIn(self.hwnd, windrop._bindings)
        self.assertTrue(self.user.GetWindowLongW(self.hwnd, -20) & 0x10)  # WS_EX_ACCEPTFILES

    def _close(self):
        if self.root is not None:
            self.root.destroy()
            self.root = None
            self.assertNotIn(self.hwnd, windrop._bindings)

    def _send(self, paths):
        from ctypes import wintypes as wt

        kernel = ct.WinDLL("kernel32")
        kernel.GlobalAlloc.argtypes = [wt.UINT, ct.c_size_t]
        kernel.GlobalAlloc.restype = wt.HGLOBAL
        kernel.GlobalLock.argtypes = [wt.HGLOBAL]
        kernel.GlobalLock.restype = ct.c_void_p
        kernel.GlobalUnlock.argtypes = [wt.HGLOBAL]
        kernel.GlobalUnlock.restype = wt.BOOL
        kernel.GlobalFlags.argtypes = [wt.HGLOBAL]
        kernel.GlobalFlags.restype = wt.UINT
        # DROPFILES，fWide = TRUE，其后为以两个空字符结尾的 UTF-16 路径列表。
        data = struct.pack("<IiiII", 20, 0, 0, 0, 1) + ("\0".join(paths) + "\0\0").encode("utf-16-le")
        handle = kernel.GlobalAlloc(0x42, len(data))
        self.assertTrue(handle)
        ptr = kernel.GlobalLock(handle)
        self.assertTrue(ptr)
        ct.memmove(ptr, data, len(data))
        kernel.GlobalUnlock(handle)
        self.user.SendMessageW(self.hwnd, 0x0233, handle, 0)
        self.assertEqual(kernel.GlobalFlags(handle), 0x8000)  # DragFinish 已释放

    def test_multifile_unicode_and_long_path(self):
        files = [r"C:\外业数据\测线 ①.xlsx", r"D:\雷达\标定 📂", "D:\\" + "长路径\\" * 90 + "终点.csv"]
        self._send(files)
        self.assertFalse(self.events)
        self.root.update()
        self.assertEqual(self.events, [files])

    def test_rebinding_replaces_callback(self):
        other = []
        self.assertTrue(windrop.bind_drop(self.root, other.append))
        self._send([r"C:\first.tsv"])
        self._send([r"C:\second.csv"])
        self.root.update()
        self.assertFalse(self.events)
        self.assertEqual(other, [[r"C:\first.tsv"], [r"C:\second.csv"]])

    def test_destroy_with_pending_event(self):
        self._send([r"C:\未处理.csv"])
        binding = windrop._bindings[self.hwnd]
        self.assertTrue(binding.pending)
        self._close()
        self.assertFalse(binding.pending)
        self.assertFalse(self.events)


if __name__ == "__main__":
    unittest.main()
