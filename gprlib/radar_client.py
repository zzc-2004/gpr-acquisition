# -*- coding: utf-8 -*-
"""
纯 Python 雷达客户端（不依赖 RadarObject.dll）
==============================================
实现与 RadarDLL 完全相同的接口，可以直接替换：

    radar = PureRadarClient()
    radar.LoadParams(); radar.OpenRadar()
    ... radar.read(ch) -> (bytes, n_scans)

协议见 docs/protocol_re_notes.md，要点：

    连接 192.168.1.3:5000，发 5 个初始化包（其中把每帧采样数设为 2048），
    设备随即持续推送 4096 字节的帧：

        [上一个采样] [0x7FFF 同步] [0] [通道 1/2] [序号] + 2043 个采样

    本类把每帧重新装成与厂商 DLL 一致的 4096 字节"道"：

        [32767] [0] [通道] [序号] + 2036 采样 + 8 个 0

    这样上层代码（分析/导出/显示）完全不用改。
"""
import socket
import struct
import threading
import time

RADAR_IP = "192.168.1.3"
RADAR_PORT = 5000

# 帧内采样数：改成 2048 后才与厂商 DLL 的数据量一致
SAMPLES_PER_FRAME = 2048
FRAME_BYTES = (5 + SAMPLES_PER_FRAME) * 2      # 5 个头部值 + 采样

# 输出"道"的布局（与 DLL 一致）
SCAN_SAMPLES = 2048
SCAN_BYTES = SCAN_SAMPLES * 2
HDR_OUT = 4                                     # [32767][0][ch][seq]
PAYLOAD_OUT = 2036                              # 2036 + 4 + 8 = 2048

SYNC = 0x7FFF


def build_init_packets(samples_per_frame=SAMPLES_PER_FRAME):
    spf = int(samples_per_frame) & 0xFFFF
    return [
        bytes.fromhex("BB A0 00 01 00 09"),
        bytes([0xAA, 0xA0, 0x00, 0x01, 0x00, 0x09,
               (spf >> 8) & 0xFF, spf & 0xFF]) +
        bytes.fromhex("00 02 D4 02 00 00 00 00 00 00 00 00"),
        bytes.fromhex("AA A1 00 00 D7 A0 00 00 00 64"
                      " 00 00 00 00 00 00 00 00 00 00"),
        bytes.fromhex("AA A2 0A 3D 3C 37 1D 9F 00 00"
                      " 0A 3D 3C 37 1D 9F 00 00 00 00"),
        bytes.fromhex("BB 00"),
    ]


class PureRadarClient:
    """与 RadarDLL 同接口的纯 Python 实现"""

    def __init__(self, ip=RADAR_IP, port=RADAR_PORT,
                 samples_per_frame=SAMPLES_PER_FRAME, connect_timeout=5.0):
        self.ip = ip
        self.port = port
        self.spf = int(samples_per_frame)
        if not 1 <= self.spf <= 65535:
            raise ValueError("samples_per_frame out of range")
        self.frame_bytes = (5 + self.spf) * 2
        self.connect_timeout = connect_timeout

        self._sock = None
        self._rx = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._buf = {1: bytearray(), 2: bytearray()}      # 按通道累积字节
        self._scans = {1: [], 2: []}                      # 组装好的道
        self._seq = {1: 0, 2: 0}
        self._connected = 0
        self._working = 0
        self.error = None

    # ---------- 与 DLL 同名的方法 ----------
    def LoadParams(self):
        return 1

    def OpenRadar(self):
        # 一代连接只由一个读取线程持有。断线时不把半帧、停止信号传给下一次连接。
        self.CloseRadar()
        if self._rx and self._rx.is_alive():
            self.error = "Previous receiver has not stopped"
            return 0
        self._stop = threading.Event()
        self._pending = bytearray()
        with self._lock:
            self._scans = {1: [], 2: []}
        self.error = None
        try:
            s = socket.create_connection((self.ip, self.port),
                                         timeout=self.connect_timeout)
        except Exception as e:
            self.error = str(e)
            self._connected = 0
            return 0
        s.settimeout(0.2)
        self._sock = s
        for p in build_init_packets(self.spf):
            try:
                s.sendall(p)
                time.sleep(0.02)
            except Exception as e:
                self.error = "初始化包发送失败: %s" % e
                self._close_sock()
                return 0
        self._connected = 1
        self._rx = threading.Thread(target=self._recv_loop, daemon=True)
        self._rx.start()
        return 0

    def IsConnect(self):
        return self._connected

    def StartRadar(self):
        # 协议里没有"开始"命令，初始化包发完设备就推送数据
        self._working = 1 if self._connected else 0
        return self._working

    def IsWorking(self):
        return self._working

    def GetScanLen(self, ch):
        return SCAN_SAMPLES

    def read(self, ch):
        """返回 (字节, 道数)，每道 4096 字节，布局与 DLL 完全一致"""
        idx = 1 if int(ch) == 0 else 2
        with self._lock:
            items = self._scans[idx]
            if not items:
                return None, 0
            self._scans[idx] = []
        blob = b"".join(items)
        return blob, len(items)

    def StopRadar(self):
        self._working = 0
        return 1

    def CloseRadar(self):
        self._stop.set()
        self._close_sock()
        if self._rx and self._rx is not threading.current_thread():
            self._rx.join(timeout=0.7)
        self._connected = 0
        self._working = 0
        return 0

    # ---------- 内部 ----------
    def _close_sock(self):
        try:
            if self._sock:
                self._sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            if self._sock:
                self._sock.close()
        except Exception:
            pass
        self._sock = None

    def _recv_loop(self):
        s = self._sock
        try:
            while not self._stop.is_set() and s is not None:
                try:
                    data = s.recv(262144)
                except socket.timeout:
                    continue
                if not data:
                    if not self._stop.is_set():
                        self.error = "Radar connection closed"
                    break
                self._feed(data)
        except Exception as exc:
            if not self._stop.is_set():
                self.error = str(exc)
        finally:
            self._connected = self._working = 0

    def _feed(self, data):
        """切帧并组装成与 DLL 一致的 4096 字节道"""
        self._split_stream(data)

    def _split_stream(self, data):
        self._pending = getattr(self, "_pending", bytearray())
        self._pending.extend(data)
        buf = self._pending
        fb = self.frame_bytes
        while True:
            # 同步字前有两个字节。只从可完整解码的位置寻找，失败则保留前缀。
            j = buf.find(b"\xFF\x7F", 2)
            if j < 0:
                if len(buf) > 3:
                    del buf[:-3]
                return
            base = j - 2
            if len(buf) < base + 10:
                return
            try:
                prev, sync, zero, ch, seq = struct.unpack_from("<5h", buf, base)
            except struct.error:
                del buf[:base + 1]
                continue
            if sync != SYNC or zero != 0 or ch not in (1, 2):
                del buf[:base + 1]
                continue
            if len(buf) < base + fb:
                return
            payload = bytes(buf[base + 10: base + fb])
            del buf[:base + fb]
            self._emit_scan(ch, seq, payload)

    def _emit_scan(self, ch, seq, payload):
        samples = payload[:PAYLOAD_OUT * 2]
        if len(samples) < PAYLOAD_OUT * 2:
            samples = samples + b"\x00" * (PAYLOAD_OUT * 2 - len(samples))
        out = struct.pack("<4h", SYNC, 0, ch, seq & 0x7FFF) + samples
        out += b"\x00" * (SCAN_BYTES - len(out))
        with self._lock:
            self._scans[ch].append(out)
            self._seq[ch] = seq
