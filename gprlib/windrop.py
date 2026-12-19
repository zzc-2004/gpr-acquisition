# -*- coding: utf-8 -*-
"""在 Tk 顶层窗口接收 Windows 文件拖放，不修改 Tk 自己的窗口过程。"""

import ctypes as ct
import logging
import os

_log = logging.getLogger("gpr")
_WM_DROPFILES = 0x0233
_WM_NCDESTROY = 0x0082
_bindings = {}
_proc = None


def _init_api():
    from ctypes import wintypes as wt

    global _shell, _controls, _proc
    _shell = ct.WinDLL("shell32", use_last_error=True)
    _controls = ct.WinDLL("comctl32", use_last_error=True)
    _shell.DragAcceptFiles.argtypes = [wt.HWND, wt.BOOL]
    _shell.DragAcceptFiles.restype = None
    _shell.DragQueryFileW.argtypes = [wt.HANDLE, wt.UINT, wt.LPWSTR, wt.UINT]
    _shell.DragQueryFileW.restype = wt.UINT
    _shell.DragFinish.argtypes = [wt.HANDLE]
    _shell.DragFinish.restype = None

    # HWND、WPARAM、LPARAM、LRESULT 和两个附加参数在 x64 上都是 64 位。
    args = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    subclass_proc = ct.WINFUNCTYPE(ct.c_ssize_t, *args, ct.c_size_t, ct.c_size_t)
    _controls.SetWindowSubclass.argtypes = [wt.HWND, subclass_proc, ct.c_size_t, ct.c_size_t]
    _controls.SetWindowSubclass.restype = wt.BOOL
    _controls.RemoveWindowSubclass.argtypes = [wt.HWND, subclass_proc, ct.c_size_t]
    _controls.RemoveWindowSubclass.restype = wt.BOOL
    _controls.DefSubclassProc.argtypes = args
    _controls.DefSubclassProc.restype = ct.c_ssize_t
    # Win32 仅保存函数地址，必须在 Python 端保留强引用。
    _proc = subclass_proc(_window_message)


def _paths(handle):
    query = _shell.DragQueryFileW
    paths = []
    try:
        count = query(handle, 0xFFFFFFFF, None, 0)
        for index in range(count):
            length = query(handle, index, None, 0)
            buf = ct.create_unicode_buffer(length + 1)
            if length and query(handle, index, buf, length + 1) == length:
                paths.append(buf.value)
    finally:
        _shell.DragFinish(handle)
    return paths


class _Binding:
    def __init__(self, root, callback):
        self.root = root
        self.callback = callback
        self.pending = set()

    def enqueue(self, paths):
        # 原生消息中只取文件名，回到 Tk 事件循环再操作界面或复制文件。
        def deliver():
            self.pending.discard(token)
            self.callback(paths)

        token = self.root.after_idle(deliver)
        self.pending.add(token)

    def cancel(self):
        for token in self.pending:
            self.root.after_cancel(token)
        self.pending.clear()


def _window_message(hwnd, msg, wp, lp, subclass_id, data):
    try:
        if msg == _WM_DROPFILES:
            paths = _paths(wp)
            if paths and hwnd in _bindings:
                _bindings[hwnd].enqueue(paths)
            return 0
        if msg == _WM_NCDESTROY:
            binding = _bindings.pop(hwnd, None)
            _shell.DragAcceptFiles(hwnd, False)
            _controls.RemoveWindowSubclass(hwnd, _proc, subclass_id)
            if binding:
                binding.cancel()
    except Exception:
        # 异常不得跨越 ctypes 回调边界，也不能把已释放的 HDROP 转交下游。
        _log.exception("处理文件拖放消息失败")
        if msg == _WM_DROPFILES:
            return 0
    return _controls.DefSubclassProc(hwnd, msg, wp, lp)


def bind_drop(root, callback):
    """在 Tk 主线程调用。成功后 callback(list[str]) 接收每次拖入的所有路径。"""
    if os.name != "nt" or not callable(callback):
        return False
    try:
        if _proc is None:
            _init_api()
        # 几何布局完成前，wm frame 可能返回内层客户窗口的句柄。
        root.update_idletasks()
        hwnd = int(str(root.tk.call("wm", "frame", root._w)), 0)
        if not hwnd:
            return False
        if hwnd in _bindings:
            _bindings[hwnd].callback = callback
            return True
        if not _controls.SetWindowSubclass(hwnd, _proc, id(_proc), 0):
            _log.warning("无法绑定文件拖放，请使用导入按钮")
            return False
        _bindings[hwnd] = _Binding(root, callback)
        _shell.DragAcceptFiles(hwnd, True)
        return True
    except Exception:
        _log.exception("文件拖放不可用，请使用导入按钮")
        return False
