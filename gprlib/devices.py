# -*- coding: utf-8 -*-
"""设备状态只读监视。空闲时检查网络和端口枚举，采集中以收到的数据为准。

雷达只允许一个连接，串口打开又会使 Arduino 复位。自动检查不建立
TCP 连接，不打开串口，也不从 UI 线程调用厂商 DLL。
"""

import ipaddress
import os
import queue
import re
import subprocess
import threading
import time

from . import config

_LABELS = {
    "checking": ("检测中", "Checking"),
    "reachable": ("网络可达", "Reachable"),
    "present": ("端口可见", "Port found"),
    "connected": ("数据在线", "Streaming"),
    "connecting": ("连接中", "Connecting"),
    "calibrating": ("标定中", "Calibrating"),
    "offline": ("未检测到", "Not found"),
    "stalled": ("无数据", "No data"),
    "error": ("异常", "Error"),
    "unknown": ("未检测", "Unknown"),
}


def label(code, lang="zh"):
    return _LABELS.get(code, _LABELS["unknown"])[1 if lang == "en" else 0]


def _ping(host):
    try:
        # 使用绝对路径，避免从数据目录意外启动同名程序。
        exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "PING.EXE")
        ip = str(ipaddress.IPv4Address(host))
        proc = subprocess.run(
            [exe, "-4", "-n", "1", "-w", "900", ip],
            capture_output=True,
            timeout=3,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        # Windows 收到网关的“目标主机不可达”也可能返回 0。只认实际 IPv4 回应。
        if proc.returncode == 0 and re.search(rb"TTL\s*=\s*\d+", proc.stdout, re.I):
            return "reachable"
        return "offline"
    except subprocess.TimeoutExpired:
        return "offline"
    except (ValueError, OSError):
        return "error"


def _port_status(port):
    try:
        from serial.tools import list_ports

        if any(p.device.upper() == port.upper() for p in list_ports.comports()):
            return "present"
        return "offline"
    except Exception:
        # pyserial 未装或系统枚举失败时，不能断言是拔线。
        return "error"


def _scan(results, host, port):
    """单次后台任务，线程内不持有窗口引用。"""
    results.put((_ping(host), _port_status(port)))


class DeviceMonitor:
    INTERVAL = 4.0
    STALL_AFTER = 3.0

    def __init__(self, enabled=False):
        self.enabled = enabled
        self._mode = None
        self._results = queue.SimpleQueue()
        self._thread = None
        self._next = 0
        self._passive = ("checking", "checking")
        self._misses = 0
        self._online = [None, None]

    def refresh(self):
        """下一次空闲轮询时重新检测。"""
        self._next = 0

    def _idle(self, now):
        if not self.enabled:
            return "unknown", "unknown"
        try:
            radar, enc = self._results.get_nowait()
        except queue.Empty:
            pass
        else:
            # 已在线时容忍一次偶发丢包。首次检查、串口拔出直接显示。
            self._misses = self._misses + 1 if radar == "offline" else 0
            if self._misses == 1 and self._passive[0] == "reachable":
                radar = "reachable"
                self._next = now + 0.5
            self._passive = radar, enc
        if now >= self._next and not (self._thread and self._thread.is_alive()):
            self._next = now + self.INTERVAL
            self._thread = threading.Thread(
                target=_scan,
                args=(self._results, config.RADAR_IP, config.PORT),
                name="GPR-device-check",
                daemon=True,
            )
            self._thread.start()
        return self._passive

    def _radar(self, state, worker, now):
        phase = getattr(worker, "state", state)
        if phase == "error" or state == "error":
            return "error"
        if phase == "connecting" or (phase == "idle" and state == "connecting"):
            return "connecting"
        if worker is None or phase == "idle":
            return "offline"
        # 暂停只停写盘，因此要检查 received，不能用 written。
        count = sum(worker.snapshot()["received"])
        if count != self._received:
            self._received, self._changed = count, now
        if now - self._changed >= self.STALL_AFTER:
            return "stalled"
        return "connected" if count else "connecting"

    def _encoder(self, worker, now):
        if worker is None:
            return "offline"
        snap = worker.snapshot()
        if not snap["port_open"]:
            if getattr(worker, "error", None) or now - self._started >= self.STALL_AFTER:
                return "offline"
            return "connecting"
        if snap["fresh"]:
            return "connected"
        # 固件首次打开串口后需要约 1.2 秒复位。
        if snap.get("age") is None and now - self._started < self.STALL_AFTER:
            return "connecting"
        return "stalled"

    def _notices(self, codes, passive):
        notices = []
        for index, code in enumerate(codes):
            if code in ("reachable", "present", "connected"):
                online = True
            elif code in ("offline", "stalled") or (code == "error" and not passive):
                online = False
            else:
                continue
            old, self._online[index] = self._online[index], online
            if old is None or old == online:
                continue
            if passive:
                subject = [("雷达网络", "Radar network"), ("编码器串口", "Encoder port")][index]
                detail = ("已恢复", "restored") if online else ("已断开", "disconnected")
            else:
                subject = [("雷达", "Radar"), ("编码器", "Encoder")][index]
                detail = ("数据已恢复", "stream restored") if online else ("数据中断", "stream lost")
            notices.append((subject[0] + detail[0], subject[1] + " " + detail[1]))
        return notices

    def poll(self, state, radar=None, enc=None):
        """在 UI 定时器中调用，返回雷达状态码、编码器状态码、一次性中英通知列表。"""
        now = time.monotonic()
        passive = state in ("idle", "checking", "calibrating")
        mode = (passive, config.RADAR_IP, config.PORT) if passive else (False, id(radar), id(enc))
        if mode != self._mode:
            self._mode = mode
            self._online = [None, None]
            self._changed = self._started = now
            # 建连最多可花 40 秒，零道等待计时从首次进入运行态算起。
            self._received = None
            self._misses = 0
            # 旧任务仍可正常退出，其结果不再影响新的会话或目标地址。
            self._results = queue.SimpleQueue()
            self._passive = ("checking", "checking")
            self.refresh()
        if passive:
            codes = self._idle(now)
        else:
            codes = self._radar(state, radar, now), self._encoder(enc, now)
        notices = self._notices(codes, passive)
        if state == "calibrating" and codes[0] != "offline":
            return "calibrating", codes[1], notices
        return codes[0], codes[1], notices
