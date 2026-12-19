# -*- coding: utf-8 -*-
"""隔离可能长时间阻塞的厂商 DLL，仅供 RadarWorker 单线程调用。

调用者仍按原顺序执行 StopRadar、CloseRadar；重连时复用进程和已载入参数，
最后退出采集线程时调用 shutdown。界面只设置 stop_event，不操作管道。
Windows 打包入口须在定义 DLL 工厂后、启动 GUI 前调用 multiprocessing.freeze_support()。
"""
import logging
import multiprocessing as mp
import os
import threading
import time

_log = logging.getLogger("gpr")
_CLEANUP = {"StopRadar", "CloseRadar"}
_METHODS = _CLEANUP | {"LoadParams", "OpenRadar", "IsConnect", "StartRadar",
                       "IsWorking", "GetScanLen", "read"}


class RadarCancelled(RuntimeError):
    """用户请求停止采集，交回 RadarWorker 执行清理。"""


def _watch_parent(parent):
    # 父进程异常消失时管道会断开。给正常清理留出时间；若 DLL 卡死，避免遗留孤儿进程。
    parent.join()
    time.sleep(8)
    os._exit(1)


def _serve(pipe, factory):
    threading.Thread(target=_watch_parent, args=(mp.parent_process(),), daemon=True).start()
    radar = None
    opened = need_stop = False
    try:
        while True:
            method, args = pipe.recv()
            try:
                if method not in _METHODS:
                    raise ValueError(method)
                if radar is None:
                    if method in _CLEANUP:
                        # 驱动初始化失败后，清理动作不应再次尝试加载 DLL。
                        pipe.send((True, 0))
                        continue
                    radar = factory()
                if method == "OpenRadar":
                    opened = need_stop = True
                if method == "StartRadar":
                    need_stop = True
                value = getattr(radar, method)(*args)
                if method == "StopRadar":
                    need_stop = False
                if method == "CloseRadar":
                    opened = need_stop = False
                reply = True, value
            except Exception as exc:
                reply = False, f"{type(exc).__name__}: {exc}"
            pipe.send(reply)
    except (EOFError, OSError):
        pass
    finally:
        # 正常路径父端已经显式发送 Stop/Close；此处仅为意外断管补做。
        pipe.close()
        for required, method in ((need_stop, "StopRadar"), (opened, "CloseRadar")):
            if required:
                try:
                    getattr(radar, method)()
                except Exception:
                    _log.warning("雷达子进程清理失败：%s", method, exc_info=True)


class IsolatedRadarDLL:
    """每次采集独占一个进程。仅一个在途请求，数据和计数原样返回。"""

    def __init__(self, factory, *, stop_event=None, timeout=15.0,
                 cancel_grace=2.5, cleanup_timeout=3.0):
        self.factory = factory
        self.stop_event = stop_event
        self.timeout = timeout
        self.cancel_grace = cancel_grace
        self.cleanup_timeout = cleanup_timeout
        self._process = self._pipe = None
        self._closed = False

    def _start(self):
        ctx = mp.get_context("spawn")
        parent, child = ctx.Pipe()
        proc = ctx.Process(name="GPR-DLL", target=_serve, args=(child, self.factory), daemon=True)
        try:
            proc.start()
        except BaseException:
            parent.close()
            raise
        finally:
            child.close()
        self._pipe, self._process = parent, proc

    def _stopping(self):
        return self.stop_event is not None and self.stop_event.is_set()

    def _call(self, method, *args):
        cleanup = method in _CLEANUP
        if cleanup and self._process is None:
            return 0
        if not cleanup and self._stopping():
            raise RadarCancelled()
        if self._closed:
            raise RuntimeError("雷达驱动进程已关闭")
        if self._process is None:
            self._start()
        deadline = time.monotonic() + (self.cleanup_timeout if cleanup else self.timeout)
        cancelled = False
        try:
            # 命令只有方法名和通道号，上一个应答取回前绝不排入下一条。
            self._pipe.send((method, args))
            while True:
                now = time.monotonic()
                if not cleanup and not cancelled and self._stopping():
                    cancelled = True
                    deadline = min(deadline, now + self.cancel_grace)
                if self._pipe.poll(min(.05, max(0, deadline - now))):
                    ok, result = self._pipe.recv()
                    break
                if time.monotonic() >= deadline:
                    _log.error("厂商 DLL 调用 %s 超时，回收独立驱动进程", method)
                    self._dispose(.1)
                    if cancelled:
                        raise RadarCancelled()
                    raise RuntimeError(f"雷达驱动 {method} 响应超时，请检查设备连接")
        except (EOFError, OSError) as exc:
            self._dispose(.2)
            raise RuntimeError(f"雷达驱动进程在 {method} 时异常退出") from exc
        if not cleanup and (cancelled or self._stopping()):
            raise RadarCancelled()
        if not ok:
            raise RuntimeError(f"{method}: {result}")
        return result

    def _dispose(self, wait):
        self._closed = True
        proc = self._process
        if proc is None:
            return
        self._pipe.close()
        proc.join(wait)
        if proc.is_alive():
            # 仅回收本实例创建、已超时的 DLL 宿主。绝不按进程名或 PID 查找其他进程。
            _log.warning("驱动未正常结束，如重连失败请重新上电")
            proc.terminate()
            proc.join(1)
        if proc.is_alive():
            raise RuntimeError("独立雷达驱动进程未能退出")
        proc.close()
        self._process = self._pipe = None

    def shutdown(self):
        """最终释放，幂等。仅在采集结束调用，断流重连不调用。"""
        self._dispose(1.0)

    def __getattr__(self, name):
        if name in _METHODS:
            return lambda *args: self._call(name, *args)
        raise AttributeError(name)
