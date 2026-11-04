# -*- coding: utf-8 -*-
"""雷达信号模拟器（用于无硬件测试与演示数据）

关键点：能按**已知介电常数**合成数据，从而反向验证分析算法能不能算回来。
"""
import numpy as np

from . import config


def ricker(t_ns, f_ghz=2.0):
    """雷克子波（探地雷达常用的理论子波）"""
    t_s = np.asarray(t_ns, dtype=np.float64) * 1e-9
    f = f_ghz * 1e9
    a = (np.pi * f * t_s) ** 2
    return (1.0 - 2.0 * a) * np.exp(-a)


def reflection_coeff(eps_r):
    """空气→介质 的法向反射系数（绝对值）

    铜板是理想全反射（|ρ|=1），所以这里的值就等于 A_路面 / A_铜板。
    """
    eps = np.asarray(eps_r, dtype=np.float64)
    return np.abs((1.0 - np.sqrt(eps)) / (1.0 + np.sqrt(eps)))


def eps_from_rho(rho):
    return ((1.0 + rho) / (1.0 - rho)) ** 2


def synth_traces(n_traces=200, ns=None, tw_ns=12.0, eps_r=6.0, a_cu=8000.0,
                 f_ghz=2.0, noise=25.0, layers=None, seed=0, jitter=0.02,
                 t_surface_ns=1.8):
    """合成一批雷达道

    参数
    ----
    eps_r    : 表层介电常数（决定表面反射幅度）
    a_cu     : 铜板全反射幅度（相当于满量程）
    layers   : [(深度m, 相对幅度), ...] 额外层反射
    jitter   : 每道幅度随机抖动比例
    """
    ns = int(ns or config.SCAN_LEN)
    rng = np.random.default_rng(seed)
    t = np.linspace(0.0, tw_ns, ns)

    v = 0.3 / np.sqrt(eps_r)          # m/ns
    rho = float(reflection_coeff(eps_r))
    out = np.zeros((n_traces, ns), dtype=np.float64)

    # 直达波/耦合（时间零点附近的强振荡）
    out += 0.35 * a_cu * ricker(t - 0.25, f_ghz * 1.2)

    # 表面反射：天线离地约 27 cm，双程约 1.8 ns
    surf_amp = a_cu * rho
    out += surf_amp * ricker(t - t_surface_ns, f_ghz)

    # 分层
    for (depth_m, rel) in (layers or []):
        t0 = t_surface_ns + 2.0 * depth_m / v
        if t0 < tw_ns:
            out += a_cu * rho * rel * ricker(t - t0, f_ghz * 0.9)

    out *= (1.0 + rng.normal(0, jitter, (n_traces, 1)))
    out += rng.normal(0, noise, (n_traces, ns))
    return np.clip(out, -32768, 32767).astype(np.int16)


def synth_plate(n_traces=300, ns=None, tw_ns=12.0, a_cu=8000.0, noise=25.0, seed=1,
                t_surface_ns=1.8):
    """合成铜板标定数据：只有一个极强的全反射"""
    ns = int(ns or config.SCAN_LEN)
    rng = np.random.default_rng(seed)
    t = np.linspace(0.0, tw_ns, ns)
    out = np.zeros((n_traces, ns), dtype=np.float64)
    out += 0.4 * a_cu * ricker(t - 0.25, 2.4)
    out += a_cu * ricker(t - t_surface_ns, 2.0)
    out *= (1.0 + rng.normal(0, 0.01, (n_traces, 1)))
    out += rng.normal(0, noise, (n_traces, ns))
    return np.clip(out, -32768, 32767).astype(np.int16)


class ScenarioRadar:
    """给测试用的"会出毛病"的雷达模拟器

    mode:
        normal      正常出数
        slow        read 阻塞 N 秒（测线程 join）
        disconnect  读几次后返回空（模拟断线）
        start_fail  StartRadar 返回失败
        connect_fail 永远连不上
    """

    def __init__(self, mode="normal", ns=None, block_s=0.0, good_reads=5,
                 tw_ns=12.0, eps_r=6.0, read_interval=0.05):
        self.mode = mode
        self.ns = int(ns or config.SCAN_LEN)
        self.block_s = block_s
        self.good_reads = good_reads
        self.tw_ns = tw_ns
        self.eps_r = eps_r
        self.reads = 0
        self.read_interval = read_interval
        self._plate = synth_plate(64, ns=self.ns, tw_ns=tw_ns, seed=7)

    # --- 接口 ---
    def LoadParams(self):
        return 1

    def OpenRadar(self):
        return 0

    def IsConnect(self):
        return 0 if self.mode == "connect_fail" else 1

    def StartRadar(self):
        return 0 if self.mode == "start_fail" else 1

    def IsWorking(self):
        return 1

    def GetScanLen(self, ch):
        return self.ns if ch in (0, 1) else 0

    def StopRadar(self):
        return 1

    def CloseRadar(self):
        return 0

    def read(self, ch):
        import time
        if self.mode == "slow":
            time.sleep(self.block_s)
        elif self.read_interval:
            time.sleep(self.read_interval)
        if self.mode == "disconnect" and self.reads >= self.good_reads:
            return None, 0
        self.reads += 1
        n = 18
        idx = np.arange(n) % len(self._plate)
        block = self._plate[idx].copy()
        return block.tobytes(), n
