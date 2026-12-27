# -*- coding: utf-8 -*-
"""
GPR 采集助手
============
v4 变更:
  - 修复图上中文显示为方框：改为加载系统中文字体(msyh/simhei/simsun)
  - 新增 CN/EN 语言切换（默认简体中文）
  - 保留 v3 的全部审查修复

v3 修复（2026-11-04 代码审查）:
  P1-1 暂停期间不计入文件道数：received / written 分离，逐通道
  P1-2 时间轴不回退：time.monotonic()，固定墙钟起点，分段累计
  P1-3 雷达线程独占 DLL，停止时 join
  P1-4 写盘失败进入 ERROR 态
  P1-5 radar_index.csv + encoder_raw.csv 独立记录
  P1-6 状态机 + try/finally 回滚
  P1-7 编码器「端口打开/有效数据/数据新鲜」三态
  P1-8 εr 不截断，越界显示无效原因；标定保存原始峰值
"""

import os, sys, time, json, csv, threading, queue
import ctypes

import numpy as np
from PIL import ImageFont
import tkinter as tk

# ---------------- 核心层（可单元测试，见 gprlib/ 与 tests/） ----------------
from gprlib import config as cfg, integrity
from gprlib import analysis as _analysis

from gprlib import logging_setup as logsetup
from gprlib.i18n import T, set_lang
from gprlib.dll_worker import IsolatedRadarDLL, RadarCancelled

VERSION = cfg.APP_VERSION

SCAN_LEN = cfg.SCAN_LEN
SCAN_BYTES = cfg.SCAN_BYTES
BUFLEN = cfg.BUFLEN
WHEEL_MM = cfg.WHEEL_MM
PPR = cfg.PPR
MM_PER_PULSE = cfg.MM_PER_PULSE
BASE_DIR = cfg.BASE_DIR
SETTINGS_FILE = cfg.SETTINGS_FILE
MATERIAL_DIR = cfg.MATERIAL_DIR
MATERIAL_FIELDS = cfg.MATERIAL_FIELDS
DEFAULT_DIR = cfg.DEFAULT_DIR
PORT = cfg.PORT
BAUD = cfg.BAUD
RADAR_IP = cfg.RADAR_IP
RADAR_PORT = cfg.RADAR_PORT
PEAK_LO, PEAK_HI = cfg.PEAK_LO, cfg.PEAK_HI

load_settings = cfg.load_settings
save_settings = cfg.save_settings
load_materials = cfg.load_materials
save_material = cfg.save_material
delete_material = cfg.delete_material
sha256 = cfg.sha256
read_time_window_ns = cfg.read_time_window_ns


def _sync_cfg():
    """把 config 里的设备参数同步到本模块的全局名（UI 代码沿用旧名字）"""
    global PORT, RADAR_IP, RADAR_PORT, PEAK_LO, PEAK_HI
    PORT = cfg.PORT
    RADAR_IP = cfg.RADAR_IP
    RADAR_PORT = cfg.RADAR_PORT
    PEAK_LO, PEAK_HI = cfg.PEAK_LO, cfg.PEAK_HI


def apply_settings(s):
    applied = cfg.apply_settings(s)
    _sync_cfg()
    return applied


def analyze_folder(folder, material, cal_override=None):
    """薄包装：把 ini 路径与所选通道传给核心分析函数"""
    ch = int(material.get("_channel", 0) or 0)
    # 不传固定窗口：核心层会优先用标定时记录的窗，没有才自动检测
    return _analysis.analyze_folder(folder, material, ini_path=INI_PATH,
                                    peak=None, channel=ch,
                                    cal_override=cal_override)

from tkinter import ttk, filedialog as filedialog, messagebox

# ---------------- 常量 ----------------
SCAN_LEN = 2048
SCAN_BYTES = SCAN_LEN * 2
BUFLEN = 0x12000

PORT = "COM4"            # 串口名，可在 settings.json 用 com_port 覆盖
BAUD = 115200
RADAR_IP = "192.168.1.3"   # 雷达地址，可用 radar_ip 覆盖
RADAR_PORT = 5000          # 雷达端口，可用 radar_port 覆盖

WHEEL_MM = 565.5
PPR = 500
MM_PER_PULSE = WHEEL_MM / PPR

PEAK_LO, PEAK_HI = 120, 1200       # 表面反射搜索窗（未经本机验证）

DEFAULT_DIR = os.path.join(os.path.expanduser("~"), "Desktop", "GPR_data")

STATE_IDLE = "idle"
STATE_CHECKING = "checking"
STATE_CONNECTING = "connecting"
STATE_RUNNING = "running"
STATE_PAUSED = "paused"
STATE_STOPPING = "stopping"
STATE_ERROR = "error"
STATE_CALIB = "calibrating"

APP_ID = "GPR.Acquisition.Assistant"

# ---------------- 中文字体 ----------------
_FONT_CACHE = {}


def get_font(size, bold=False):
    key = (size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    cands = []
    if bold:
        cands += [r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\simhei.ttf"]
    cands += [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf",
              r"C:\Windows\Fonts\simsun.ttc", r"C:\Windows\Fonts\arial.ttf"]
    f = None
    for c in cands:
        try:
            if os.path.exists(c):
                f = ImageFont.truetype(c, size)
                break
        except Exception:
            continue
    if f is None:
        f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def _apply_app_icon(root):
    """窗口/任务栏图标。

    Tk 的默认窗口图标是一根"羽毛"，所以这里必须显式设置。
    优先 iconbitmap(.ico)；失败则用 iconphoto(.png) 兜底，
    因为 PhotoImage 走 Tk 自己的文件读取，兼容性更好。
    """
    log = []
    try:
        meipass = getattr(sys, "_MEIPASS", None)
        here = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False)
                                              else __file__))
        bases = []
        if meipass:
            bases.append(meipass)
        bases += [here, os.path.join(here, "vendor"), os.path.join(here, "_internal"), os.getcwd()]
        log.append("frozen=%s meipass=%s here=%s" % (getattr(sys, "frozen", False), meipass, here))

        ico = png = None
        for b in bases:
            if not ico and os.path.exists(os.path.join(b, "gpr_icon.ico")):
                ico = os.path.join(b, "gpr_icon.ico")
            if not png and os.path.exists(os.path.join(b, "gpr_icon.png")):
                png = os.path.join(b, "gpr_icon.png")
        log.append("ico=%s" % ico)
        log.append("png=%s" % png)

        if ico:
            try:
                root.iconbitmap(ico)
                log.append("iconbitmap ok")
            except Exception as e:
                log.append("iconbitmap FAIL: %s" % e)

        if png:
            try:
                img = tk.PhotoImage(file=png)
                root.iconphoto(True, img)
                root._gpr_icon_img = img          # 必须留引用，否则被回收
                log.append("iconphoto ok %dx%d" % (img.width(), img.height()))
            except Exception as e:
                log.append("iconphoto FAIL: %s" % e)
    except Exception as e:
        log.append("EXC: %s" % e)
    finally:
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except Exception:
            pass
        if os.environ.get("GPR_ICON_DEBUG"):
            try:
                with open(os.path.join(os.environ.get("TEMP", "."), "gpr_icon_debug.log"),
                          "w", encoding="utf-8") as f:
                    f.write("\n".join(log))
            except Exception:
                pass


def find_radar_dir():
    """按优先级查找 RadarObject.dll 所在目录。

    顺序: PyInstaller 解包目录 -> 程序目录 -> 程序目录/vendor。忽略打开文件所在目录。
    都找不到就返回程序目录，让 CDLL 抛出带路径的明确错误。
    """
    here = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
    cands = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cands.append(meipass)
    cands += [here,
              os.path.join(here, "vendor")]
    for d in cands:
        if os.path.exists(os.path.join(d, "RadarObject.dll")):
            return d
    return here


RADAR_DIR = find_radar_dir()
DLL_PATH = os.path.join(RADAR_DIR, "RadarObject.dll")
INI_PATH = os.path.join(RADAR_DIR, "RadarParam.ini")


# ---------------- 雷达 DLL ----------------
class RadarMissingError(RuntimeError):
    """找不到厂家 DLL 时抛出，消息面向最终用户"""
    pass


class _VendorRadarDLL:
    def __init__(self):
        if not os.path.exists(DLL_PATH):
            raise RadarMissingError(
                "找不到 RadarObject.dll\n\n"
                "请从雷达随机软件的安装目录中，把下面两个文件复制到：\n"
                "    %s\n"
                "或该目录下的 vendor\\ 子目录：\n"
                "    RadarObject.dll\n"
                "    RadarParam.ini\n\n"
                "说明：该 DLL 的版权归雷达厂商所有，本项目不随附、不再分发。"
                % RADAR_DIR)
        os.chdir(RADAR_DIR)
        try:
            self.dll = ctypes.CDLL(DLL_PATH)
        except OSError as e:
            raise RadarMissingError(
                "RadarObject.dll 无法加载：%s\n"
                "常见原因：\n"
                "  1. 用了 32 位 Python（本 DLL 是 64 位，必须用 64 位解释器）\n"
                "  2. DLL 依赖的其它库缺失\n"
                "  3. 文件损坏" % e)

        def f(name, argtypes, restype=ctypes.c_int):
            fn = getattr(self.dll, name)
            fn.argtypes = argtypes
            fn.restype = restype
            return fn

        self.LoadParams = f("LoadParams", [])
        self.OpenRadar = f("OpenRadar", [])
        self.IsConnect = f("IsConnect", [])
        self.StartRadar = f("StartRadar", [])
        self.StopRadar = f("StopRadar", [])
        self.CloseRadar = f("CloseRadar", [])
        self.IsWorking = f("IsWorking", [])
        self.GetScanLen = f("GetScanLen", [ctypes.c_int])
        self.ReadRadarDatas = f("ReadRadarDatas",
                                [ctypes.c_void_p, ctypes.c_int, ctypes.c_int])
        self._buf = (ctypes.c_ubyte * BUFLEN)()

    def read(self, ch):
        n = self.ReadRadarDatas(ctypes.cast(self._buf, ctypes.c_void_p), BUFLEN, ch)
        if not n or n <= 0:
            return None, 0
        if n > BUFLEN or n % SCAN_BYTES:
            raise RuntimeError("Invalid radar batch size (CH%d): %d bytes" % (ch, n))
        return bytes(self._buf[:n]), n // SCAN_BYTES


def RadarDLL():
    """让可能卡在底层驱动的调用与界面、写盘线程分离。"""
    return IsolatedRadarDLL(_VendorRadarDLL)


def make_radar():
    """按设置创建雷达后端

    默认用厂商 DLL；settings.json 里设 "radar_backend": "pure" 则用纯 Python 实现
    （不需要 RadarObject.dll，可跨平台）。
    """
    backend = str(getattr(cfg, "RADAR_BACKEND", "dll")).lower()
    if backend == "pure":
        from gprlib.radar_client import PureRadarClient
        logsetup.get().info("雷达后端: 纯 Python 协议实现")
        return PureRadarClient(ip=RADAR_IP, port=RADAR_PORT)
    logsetup.get().info("雷达后端: 厂商 DLL")
    return RadarDLL()


# ---------------- 会话 ----------------
class Session:
    def __init__(self, out_dir, create_on_data=False):
        self.out_dir = out_dir
        # 新采集在确实收到雷达数据后才创建目录。离线会话可以使用现有目录。
        self.prepared = not create_on_data
        self.wall_start = time.time()
        self.mono_start = time.monotonic()
        self.recorded = 0.0
        self.seg_start = None
        self.segment = 0
        self.recording = False

    def t_wall(self):
        return time.monotonic() - self.mono_start

    def t_rec(self):
        t = self.recorded
        if self.recording and self.seg_start is not None:
            t += time.monotonic() - self.seg_start
        return t

    def start_recording(self):
        if not self.recording:
            self.seg_start = time.monotonic()
            self.segment += 1
            self.recording = True

    def pause(self):
        if self.recording:
            if self.seg_start is not None:
                self.recorded += time.monotonic() - self.seg_start
            self.seg_start = None
            self.recording = False


# ---------------- 雷达线程 ----------------
class RadarWorker(threading.Thread):
    CONNECT_RETRIES = 40      # 测试可调小
    JOIN_TIMEOUT = 10.0       # 停止较慢时提示，界面始终不等待线程
    FIRST_DATA_TIMEOUT = 4.0
    RECONNECT_AFTER = 5.0     # 首次多久没数据就尝试重连（0 = 关闭）
    RECONNECT_TRIES = 3       # 每次重连尝试几轮
    RECONNECT_MAX_WAIT = 60.0 # 退避上限
    RECONNECT_ALARM = 3       # 连续失败几次后报警

    def __init__(self, session, on_error):
        super().__init__(daemon=True)
        self.session = session
        self.on_error = on_error
        self.q = queue.Queue()
        self.stop_flag = threading.Event()

        self.state = STATE_IDLE
        self.error = None
        self.loadparams_ok = None

        self.received = [0, 0]
        self.written = [0, 0]
        self.bytes_written = [0, 0]
        self.reconnects = 0
        self.reconnect_fails = 0

        self.frames = {0: [], 1: []}      # 每通道独立的显示缓冲
        self.frames_lock = threading.Lock()
        self.n_channels = 2               # 连接后按雷达实际能力更新
        self.counters_lock = threading.Lock()

        self.f0 = self.f1 = None
        self.radar = None
        self.idx_file = None
        self.idx_writer = None
        self.batch_seq = [0, 0]

    def post(self, cmd):
        self.q.put(cmd)

    def run(self):
        try:
            cmd = self.q.get(timeout=30)
        except Exception:
            return
        if cmd != "start":
            return
        try:
            self.state = STATE_CONNECTING
            if self.radar is None:
                try:
                    self.radar = make_radar()
                except RadarMissingError as e:
                    raise RuntimeError(str(e))
            if isinstance(self.radar, IsolatedRadarDLL):
                self.radar.stop_event = self.stop_flag
            if self.stop_flag.is_set():
                return
            self.loadparams_ok = (self.radar.LoadParams() == 1)
            if not self.loadparams_ok:
                try:
                    self.on_error("LoadParams 失败：RadarParam.ini 缺失或无效，"
                                  "雷达可能无法正常工作")
                except Exception:
                    pass

            ok = False
            for i in range(self.CONNECT_RETRIES):
                if self.stop_flag.is_set():
                    return
                self.radar.OpenRadar()
                if self.stop_flag.wait(1.0):
                    return
                if self.radar.IsConnect() == 1:
                    ok = True
                    break
            if not ok:
                raise RuntimeError("radar connect timeout (40s)")

            # 探测雷达实际通道数（GetScanLen 对不存在的通道返回 0）
            try:
                other = self.radar.GetScanLen(1) or 0
            except Exception:
                other = 0
            if other > 0 and other != SCAN_LEN:
                raise RuntimeError("CH1 scan_len=%d, expected %d" % (other, SCAN_LEN))
            self.n_channels = 2 if other > 0 else 1

            # 不同天线/型号的每道采样点数可能不同，用错会静默解析错位
            try:
                n = self.radar.GetScanLen(0)
                if n and n > 0 and n != SCAN_LEN:
                    raise RuntimeError(
                        "radar scan_len=%d but program expects %d; "
                        "edit SCAN_LEN in gpr_viewer.py for this antenna" % (n, SCAN_LEN))
            except RuntimeError:
                raise
            except Exception:
                pass

            if self.radar.StartRadar() != 1:
                raise RuntimeError("StartRadar returned failure")
            if self.stop_flag.wait(0.5):
                return
            if self.radar.IsWorking() != 1:
                raise RuntimeError("radar not working")

            # 仅网络可达或驱动返回成功，均不等于已收到道数据。
            # 此时 session.recording 为 False，_pump 只缓存预览，与原连接阶段相同。
            until = time.monotonic() + self.FIRST_DATA_TIMEOUT
            while not self.stop_flag.is_set() and not self._pump():
                if time.monotonic() >= until:
                    raise RuntimeError("No radar frames after start")
                self.stop_flag.wait(0.01)
            if self.stop_flag.is_set():
                return
            if not self.session.prepared:
                os.makedirs(self.session.out_dir, exist_ok=False)
            integrity.begin_capture(self.session.out_dir, SCAN_LEN, self.n_channels, VERSION,
                                    context=getattr(self.session, "start_context", None))
            self.session.prepared = True
            self.f0 = open(os.path.join(self.session.out_dir, "radar_ch0.bin"), "xb")
            self.f1 = open(os.path.join(self.session.out_dir, "radar_ch1.bin"), "xb")
            self.idx_file = open(os.path.join(self.session.out_dir, "radar_index.csv"),
                                 "x", newline="", encoding="utf-8")
            self.idx_writer = csv.writer(self.idx_file)
            self.idx_writer.writerow(["channel", "batch_seq", "t_wall_s", "t_rec_s",
                                      "segment", "scans_in_batch",
                                      "file_scan_start", "file_byte_offset"])
            self.idx_file.flush()

            self.state = STATE_RUNNING
            idle_since = time.monotonic()
            while not self.stop_flag.is_set():
                got = self._pump()
                now = time.monotonic()
                if got:
                    idle_since = now
                else:
                    # 没有数据时不要空转，否则 CPU 100% 且"空闲计时"跑得比真实时间快
                    time.sleep(0.005)
                if not got and (self.RECONNECT_AFTER > 0
                      and now - idle_since > self.RECONNECT_AFTER):
                    # 现场长时间没数据：多半是网络断了或者雷达复位了
                    logsetup.get().warning(
                        "%.0f s 没有数据，尝试重连雷达（第 %d 次）",
                        now - idle_since, self.reconnects + 1)
                    if self._try_reconnect():
                        self.reconnects += 1
                        self.reconnect_fails = 0
                        self.RECONNECT_AFTER = 5.0
                        logsetup.get().info("重连成功，累计 %d 次", self.reconnects)
                    else:
                        self.reconnect_fails += 1
                        # 指数退避：5 → 10 → 20 → 40 → 60 秒，避免把雷达固件打崩
                        wait = min(self.RECONNECT_MAX_WAIT,
                                   self.RECONNECT_AFTER * (2 ** min(self.reconnect_fails, 4)))
                        logsetup.get().error("重连失败 %d 次，%.0f 秒后再试",
                                             self.reconnect_fails, wait)
                        if self.reconnect_fails >= self.RECONNECT_ALARM:
                            self.on_error("雷达连续 %d 次没有数据。若 ping 通但一直采不到，"
                                          "把雷达断电 10 秒再上电（它的采集程序卡住了）"
                                          % self.reconnect_fails)
                        self.RECONNECT_AFTER = wait
                    idle_since = time.monotonic()
        except RadarCancelled:
            return
        except Exception as e:
            logsetup.get().exception("雷达线程异常")
            self.error = str(e)
            self.state = STATE_ERROR
            try:
                self.on_error("radar: %s" % e)
            except Exception:
                pass
        finally:
            self._shutdown()

    def _pump(self):
        got_any = False
        for ch in range(self.n_channels):
            if self.stop_flag.is_set():
                return got_any
            data, scans = self.radar.read(ch)
            integrity.check_batch(ch, data, scans, SCAN_BYTES)
            if not data:
                continue
            got_any = True
            with self.counters_lock:
                self.received[ch] += scans

            self._push_frames(ch, data)

            if self.session.recording:
                f = self.f0 if ch == 0 else self.f1
                try:
                    integrity.write_batch(f, data)
                except Exception as e:
                    logsetup.get().error("写盘失败 ch%d: %s", ch, e)
                    raise RuntimeError("disk write failed (ch%d): %s" % (ch, e))

                with self.counters_lock:
                    start = self.written[ch]
                    self.written[ch] += scans
                    self.bytes_written[ch] += len(data)
                    self.batch_seq[ch] += 1
                    seq = self.batch_seq[ch]

                try:
                    self.idx_writer.writerow([ch, seq,
                                              "%.4f" % self.session.t_wall(),
                                              "%.4f" % self.session.t_rec(),
                                              self.session.segment,
                                              scans, start, start * SCAN_BYTES])
                    self.idx_file.flush()
                except Exception as e:
                    raise RuntimeError("index write failed: %s" % e)
        return got_any

    def _try_reconnect(self):
        """断流重连：停 → 关 → 重新打开 → 启动。失败返回 False"""
        log = logsetup.get()
        try:
            self.radar.StopRadar()
        except Exception:
            pass
        try:
            self.radar.CloseRadar()
        except Exception:
            pass
        for _ in range(self.RECONNECT_TRIES):
            if self.stop_flag.is_set():
                return False
            try:
                self.radar.OpenRadar()
                if self.stop_flag.wait(1.0):
                    return False
                if self.radar.IsConnect() == 1:
                    if self.radar.StartRadar() == 1:
                        if self.stop_flag.wait(0.3):
                            return False
                        if self.radar.IsWorking() == 1:
                            return True
            except Exception:
                log.warning("重连过程中异常", exc_info=True)
        return False

    def _push_frames(self, ch, data):
        arr = np.frombuffer(data, dtype="<i2")
        if arr.size == 0:
            return
        if arr.size % SCAN_LEN:
            arr = arr[: arr.size - arr.size % SCAN_LEN]
        m = arr.reshape(-1, SCAN_LEN)
        with self.frames_lock:
            buf = self.frames.setdefault(ch, [])
            buf.extend(m)
            if len(buf) > 1500:
                del buf[: len(buf) - 1500]

    def _shutdown(self):
        log = logsetup.get()
        try:
            if self.radar:
                self.radar.StopRadar()
        except Exception:
            log.warning("StopRadar 失败", exc_info=True)
        try:
            if self.radar:
                self.radar.CloseRadar()
        except Exception:
            log.warning("CloseRadar 失败", exc_info=True)
        if isinstance(self.radar, IsolatedRadarDLL):
            try:
                self.radar.shutdown()
            except Exception:
                log.exception("回收驱动进程失败")
        for f in (self.f0, self.f1, self.idx_file):
            try:
                if f:
                    try:
                        f.flush()
                        os.fsync(f.fileno())
                    finally:
                        f.close()
            except Exception as exc:
                self.error = self.error or ("Failed to persist radar data: %s" % exc)
                self.state = STATE_ERROR
                logsetup.get().error("数据文件关闭失败", exc_info=True)
        self.f0 = self.f1 = self.idx_file = None
        if self.state != STATE_ERROR:
            self.state = STATE_IDLE

    def snapshot(self):
        with self.counters_lock:
            return {"received": list(self.received),
                    "written": list(self.written),
                    "bytes": list(self.bytes_written)}

    def grab_frames(self):
        """返回 {通道: [帧...]}，每通道最多 900 帧用于显示"""
        with self.frames_lock:
            return {ch: list(buf[-900:]) for ch, buf in self.frames.items() if buf}

    def channel_count(self):
        """有数据的通道数（至少 1）"""
        with self.frames_lock:
            n = sum(1 for buf in self.frames.values() if buf)
        return max(1, min(2, n))


# ---------------- 编码器线程 ----------------
def encoder_apply_sign(pulses, mm):
    """按 settings 的方向开关给编码器读数定符号

    推车前进时里程应为正；A/B 相接反会导致相反，用界面上的"⇄ 反向"翻转。
    """
    if getattr(cfg, "ENCODER_INVERT", False):
        return -pulses, -mm
    return pulses, mm


def probe_radar_port(host=None, port=None, timeout=2.0):
    """探测雷达的 TCP 端口，区分三种情况

    返回 (状态, 说明)：
         "ok"      连上了，雷达程序在跑
         "refused" 端口明确拒绝 —— 设备在线，但采集程序没运行（多半要断电重启）
         "timeout" 没有响应 —— 网络不通或设备卡死
    """
    import socket
    host = host or RADAR_IP
    port = port or RADAR_PORT
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return "ok", "端口 %d 可连接" % port
    except socket.timeout:
        return "timeout", "端口 %d 无响应（超时）" % port
    except ConnectionRefusedError:
        return "refused", "端口 %d 被拒绝（设备在，但采集程序没运行）" % port
    except OSError as e:
        return "timeout", "端口 %d 不可达（%s）" % (port, e)
    finally:
        try:
            s.close()
        except Exception:
            pass


def probe_encoder(port, seconds=1.5):
    """独立探测编码器（不依赖采集会话）——给「检查连接」用

    返回 (ok, 说明)。注意：采集进行中不要调用，端口会被抢。
    """
    try:
        import serial
    except ImportError:
        return False, "pyserial 未安装"
    try:
        s = serial.Serial(port, BAUD, timeout=0.3)
    except Exception as e:
        return False, "打不开 %s（%s）" % (port, str(e)[:60])
    try:
        time.sleep(1.2)                 # 等 Arduino 复位
        s.reset_input_buffer()
        t0 = time.time()
        n = 0
        sample = None
        while time.time() - t0 < seconds:
            line = s.readline()
            if not line:
                continue
            txt = line.decode("ascii", errors="replace").strip()
            if txt:
                n += 1
                if sample is None:
                    sample = txt
        if n:
            return True, "收到 %d 行，例如 \"%s\"" % (n, sample)
        return False, "端口能打开但 %.0f 秒内没有数据" % seconds
    except Exception as e:
        return False, "读取异常（%s）" % str(e)[:60]
    finally:
        try:
            s.close()
        except Exception:
            pass


class EncoderWorker(threading.Thread):
    RETRY_AFTER = 3.0        # 打不开/掉线后多久重试一次

    def __init__(self, session, on_error, on_info=None):
        super().__init__(daemon=True)
        self.session = session
        self.on_error = on_error
        self.on_info = on_info
        self.stop_flag = threading.Event()

        self.port_open = False
        self.valid = False
        self.last_valid = 0.0
        self.pulses = 0
        self.mm = 0.0
        self.lines = 0
        self.bad_lines = 0
        self.error = None
        self._lock = threading.Lock()
        self.raw = None

    def run(self):
        # 端口打不开或中途掉线时，每隔 RETRY_AFTER 重试，直到停止
        while not self.stop_flag.is_set():
            try:
                self._session_once()
            except Exception:
                logsetup.get().warning("编码器线程异常，将重试", exc_info=True)
            finally:
                pass
            if self.stop_flag.is_set():
                break
            logsetup.get().info("编码器将在 %.0f 秒后重试", self.RETRY_AFTER)
            if self.stop_flag.wait(self.RETRY_AFTER):
                break

    def _session_once(self):
        ser = None
        try:
            try:
                import serial
            except ImportError:
                self.error = "pyserial not installed"
                try:
                    if self.on_info:
                        self.on_info("pyserial 未安装（pip install pyserial）"
                                     " -> 无法读编码器，雷达采集不受影响")
                except Exception:
                    pass
                return
            ser = serial.Serial(PORT, BAUD, timeout=0.2)
            self.port_open = True
            if self.stop_flag.wait(1.2):
                return
            while not self.session.prepared:
                if self.stop_flag.wait(0.05):
                    return
            ser.reset_input_buffer()

            self.raw = open(os.path.join(self.session.out_dir, "encoder_raw.csv"),
                            "a", newline="", encoding="utf-8")
            rw = csv.writer(self.raw)
            if self.raw.tell() == 0:
                rw.writerow(["t_wall_s", "t_rec_s", "raw_line"])
            self.error = None

            while not self.stop_flag.is_set():
                line = ser.readline()
                if not line:
                    with self._lock:
                        if self.valid and (time.monotonic() - self.last_valid) > 2.0:
                            self.valid = False
                    continue

                txt = line.decode("ascii", errors="replace").strip()
                if not txt:
                    continue
                # 暂停时不写盘、不计行数，但下面仍会更新距离，
                # 这样继续采集时里程还能接上
                if self.session.recording:
                    try:
                        rw.writerow(["%.4f" % self.session.t_wall(),
                                     "%.4f" % self.session.t_rec(), txt])
                        self.raw.flush()
                    except Exception:
                        # 写不进去说明磁盘有问题，必须留下痕迹
                        logsetup.get().error("编码器原始数据写盘失败", exc_info=True)

                parts = txt.split(",")
                try:
                    if len(parts) != 2:
                        raise ValueError("bad field count")
                    p = int(float(parts[0]))
                    mm = float(parts[1])
                    if not np.isfinite(mm):
                        raise ValueError("non-finite")
                except Exception:
                    with self._lock:
                        self.bad_lines += 1
                    continue

                # 方向反转：推车前进时里程应为正
                p, mm = encoder_apply_sign(p, mm)

                with self._lock:
                    self.pulses = p
                    self.mm = mm
                    if self.session.recording:
                        self.lines += 1
                    self.valid = True
                    self.last_valid = time.monotonic()
        except Exception as e:
            self.error = str(e)
            with self._lock:
                self.port_open = False
                self.valid = False
            # 连不上编码器不是错误 —— 降级为"时间模式"继续采集
            try:
                if self.on_info:
                    self.on_info("encoder absent (%s) -> time mode" % e)
                else:
                    self.on_error("encoder: %s" % e)
            except Exception:
                pass
        finally:
            try:
                if self.raw:
                    self.raw.close()
            except Exception:
                pass
            try:
                if ser:
                    ser.close()
            except Exception:
                pass
            self.port_open = False

    def snapshot(self):
        with self._lock:
            fresh = self.valid and (time.monotonic() - self.last_valid) <= 2.0
            return {"port_open": self.port_open, "valid": self.valid, "fresh": fresh,
                    "pulses": self.pulses, "mm": self.mm,
                    "lines": self.lines, "bad": self.bad_lines,
                    "age": (time.monotonic() - self.last_valid) if self.last_valid else None}


# ---------------- 设置 / 材料参数 / 分析 ----------------


class MaterialDialog(tk.Toplevel):
    """材料参数管理：列表 + 编辑 + 新增/删除/保存，选一个去分析"""

    def __init__(self, master, materials, on_pick, selected):
        super().__init__(master)
        self.title(T("材料参数", "Material parameters"))
        self.geometry("%dx%d" % (round(810*master.winfo_fpixels("1i")/96), round(550*master.winfo_fpixels("1i")/96)))
        self.transient(master)
        self.grab_set()
        self.on_pick = on_pick
        self.materials = materials
        self.current = None
        self.entries = {}

        left = ttk.Frame(self, padding=8)
        left.pack(side=tk.LEFT, fill=tk.Y)
        ttk.Label(left, text=T("已有材料", "Saved materials")).pack(anchor=tk.W)
        self.listbox = tk.Listbox(left, width=26, height=18)
        self.listbox.pack(fill=tk.Y, expand=True, pady=4)
        self.listbox.bind("<<ListboxSelect>>", self._on_select)

        right = ttk.Frame(self, padding=8)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.form = ttk.Frame(right)
        self.form.pack(fill=tk.X)
        for i, (key, zh, en, dv, unit) in enumerate(MATERIAL_FIELDS):
            ttk.Label(self.form,
                      text=T(zh, en) + ("  (%s)" % unit if unit else "")).grid(
                row=i, column=0, sticky=tk.W, pady=3)
            var = tk.StringVar(value=dv)
            e = ttk.Entry(self.form, textvariable=var, width=28)
            e.grid(row=i, column=1, sticky=tk.W, padx=6)
            self.entries[key] = var
        ttk.Label(right,
                  text=T("留空的项会被跳过，不影响其它项的计算",
                         "Empty fields are skipped and do not affect other calculations"),
                  foreground="#888").pack(anchor=tk.W, pady=(6, 0))

        # 分析通道选择
        chrow = ttk.Frame(right)
        chrow.pack(side=tk.BOTTOM, fill=tk.X, pady=(4, 0))
        ttk.Label(chrow, text=T("分析通道:", "Analyze channel:")).pack(side=tk.LEFT)
        self.var_channel = tk.StringVar(value="CH0")
        cb = ttk.Combobox(chrow, textvariable=self.var_channel, width=6, state="readonly",
                          values=["CH0", "CH1"])
        cb.pack(side=tk.LEFT, padx=6)

        btns = ttk.Frame(right)
        btns.pack(side=tk.BOTTOM, fill=tk.X, pady=8)
        ttk.Button(btns, text=T("新增", "New"), command=self._new).pack(side=tk.LEFT, padx=3)
        ttk.Button(btns, text=T("删除", "Delete"), command=self._delete).pack(side=tk.LEFT, padx=3)
        ttk.Button(btns, text=T("保存修改", "Save"), command=self._save).pack(side=tk.LEFT, padx=3)
        ttk.Button(btns, text=T("取消", "Cancel"), command=self.destroy).pack(side=tk.RIGHT, padx=3)
        ttk.Button(btns, text=T("应用参数", "Apply"),
                   command=self._pick).pack(side=tk.RIGHT, padx=3)

        self._reload()
        self.listbox.selection_clear(0, tk.END)
        self.current = selected
        for k, zh, en, default, unit in MATERIAL_FIELDS:
            self.entries[k].set(selected.get(k, default) or "")
        self.var_channel.set("CH%d" % selected.get("_channel", 0))
        self.wait_window(self)

    def _reload(self):
        self.listbox.delete(0, tk.END)
        for m in self.materials:
            self.listbox.insert(tk.END, m.get("name", "?"))
        if self.materials:
            self.listbox.selection_set(0)
            self._on_select()

    def _on_select(self, evt=None):
        sel = self.listbox.curselection()
        if not sel:
            return
        self.current = self.materials[sel[0]]
        for key, var in self.entries.items():
            v = self.current.get(key, "")
            var.set("" if v is None else str(v))

    def _collect(self):
        d = {}
        for key, var in self.entries.items():
            d[key] = var.get().strip()
        for k in ("eps_s", "Gmm", "Pb", "Gsb", "Gb", "eps_override"):
            if d.get(k):
                try:
                    value = float(d[k])
                    if not np.isfinite(value) or (k in ("eps_s", "Gmm", "eps_override") and value <= 0):
                        raise ValueError
                except Exception:
                    raise ValueError(T("字段 %s 数值无效: %s" % (k, d[k]),
                                       "Invalid value for %s: %s" % (k, d[k])))
        return d

    def _new(self):
        self.current = None
        self.listbox.selection_clear(0, tk.END)
        for key, zh, en, dv, unit in MATERIAL_FIELDS:
            self.entries[key].set("" if key in ("eps_s", "Gmm", "Pb", "Gsb", "Gb",
                                                "eps_override", "note") else dv)
        self.entries["name"].set(T("新建材料", "New material"))

    def _save(self):
        try:
            d = self._collect()
        except ValueError as e:
            messagebox.showerror(T("参数错误", "Invalid input"), str(e), parent=self)
            return
        if not d.get("name"):
            messagebox.showerror(T("参数错误", "Invalid input"),
                                 T("材料名称不能为空", "Material name cannot be empty"),
                                 parent=self)
            return
        if self.current and self.current.get("_file"):
            d["_file"] = self.current["_file"]
        try:
            save_material(d)
        except Exception as e:
            messagebox.showerror(T("保存失败", "Save failed"), str(e), parent=self)
            return
        self.materials = load_materials()
        names = [m.get("name") for m in self.materials]
        self._reload()
        idx = names.index(d["name"]) if d["name"] in names else 0
        self.listbox.selection_clear(0, tk.END)
        self.listbox.selection_set(idx)
        self._on_select()
        self.current = self.materials[idx]

    def _delete(self):
        if not self.current:
            return
        if not messagebox.askyesno(
                T("删除", "Delete"),
                T("删除材料参数『%s』？" % self.current.get("name", ""),
                  "Delete material '%s'?" % self.current.get("name", "")),
                parent=self):
            return
        delete_material(self.current)
        self.materials = load_materials()
        self.current = None
        self._reload()

    def _pick(self):
        try:
            d = self._collect()
        except ValueError as e:
            messagebox.showerror(T("参数错误", "Invalid input"), str(e), parent=self)
            return
        if not d.get("name"):
            messagebox.showerror(T("参数错误", "Invalid input"),
                                 T("材料名称不能为空", "Material name cannot be empty"),
                                 parent=self)
            return
        if self.current and self.current.get("_file"):
            d["_file"] = self.current["_file"]
        # 把选择的通道带给分析流程（不写入材料文件）
        d["_channel"] = 1 if self.var_channel.get().endswith("1") else 0
        self.destroy()
        self.on_pick(d)


class CalibrationDialog(tk.Toplevel):
    """标定进度窗口：阶段 + 进度条 + 成功/失败状态

    注意：Tkinter 不允许工作线程直接操作控件，也不能调 after()。
    工作线程只往队列里塞消息，由主线程的定时器取出来更新界面。
    """

    def __init__(self, master, total_s):
        super().__init__(master)
        self.title(T("铜板标定", "Copper-plate calibration"))
        self.resizable(False, False)
        self.minsize(520, 240)
        self.transient(master)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", lambda: None)   # 运行中不许关
        self._total = max(1.0, float(total_s))
        self._done = False
        self._closed = False
        self._q = queue.Queue()
        self._tick = None

        # 全部从上到下顺序排列，窗口高度由内容决定，按钮一定在可视区内
        pad = ttk.Frame(self, padding=16)
        pad.pack(fill=tk.BOTH, expand=True)

        from gprlib import artwork
        self._theme = (artwork.DARK if ttk.Style().lookup(".", "background") == artwork.DARK["card"]
                       else artwork.LIGHT)
        self.spinner = tk.Canvas(pad, width=46, height=46,
                                 bg=ttk.Style().lookup(".", "background"), highlightthickness=0)
        self.spinner.pack(anchor="w", pady=(0, 12))
        self._angle = 0
        self.lbl_state = ttk.Label(pad, font=("Microsoft YaHei UI", 12, "bold"))
        self.lbl_state.pack(anchor="w", pady=(0, 6))

        self.lbl_phase = ttk.Label(pad, font=("Microsoft YaHei UI", 10))
        self.lbl_phase.pack(anchor="w")

        self.bar = ttk.Progressbar(pad, orient=tk.HORIZONTAL, mode="determinate",
                                   maximum=100.0)
        self.bar.pack(fill=tk.X, pady=(10, 10))

        self.lbl_detail = ttk.Label(pad, font=("Microsoft YaHei UI", 9),
                                    justify=tk.LEFT, anchor="nw",
                                    wraplength=520)
        self.lbl_detail.pack(anchor="nw", fill=tk.X)

        self.btn_close = ttk.Button(pad, text=T("关闭", "Close"),
                                    command=self._close, state=tk.DISABLED)
        self.btn_close.pack(anchor="e", pady=(12, 0))

        self.bind("<Escape>", self._on_esc)

        self._apply(("progress", T("准备中 ...", "Preparing ..."), 0.0, ""))
        self._fit()
        self._schedule()

    # ---------- 工作线程调用（只入队，安全）----------
    def post_progress(self, phase, frac, detail=""):
        self._q.put(("progress", phase, float(frac), detail))

    def post_success(self, summary):
        self._q.put(("ok", summary))

    def post_failure(self, msg):
        self._q.put(("fail", msg))

    # ---------- 主线程 ----------
    def _fit(self):
        """窗口按内容自适应，保证按钮永远在窗口内"""
        try:
            self.update_idletasks()
            w = max(560, self.winfo_reqwidth())
            h = max(340, self.winfo_reqheight() + 16)
            x = max(0, self.master.winfo_rootx()+(self.master.winfo_width()-w)//2)
            y = max(0, self.master.winfo_rooty()+(self.master.winfo_height()-h)//2)
            self.geometry("%dx%d+%d+%d" % (w,h,x,y))
        except Exception:
            pass

    def _schedule(self):
        try:
            self._tick = self.after(80, self._drain)
        except Exception:
            self._tick = None

    def _drain(self):
        if not self._done:
            self.spinner.delete("all")
            self._angle -= 23
            self.spinner.create_oval(5,5,41,41,outline=self._theme["track"],width=4)
            self.spinner.create_arc(5,5,41,41,style="arc",start=self._angle,extent=105,
                                    outline=self._theme["text"],width=4)
        try:
            while True:
                item = self._q.get_nowait()
                self._apply(item)
        except queue.Empty:
            pass
        except Exception:
            pass
        if self._done:
            self.spinner.delete("all")
            ok = float(self.bar["value"]) == 100
            fg = self._theme["green"] if ok else self._theme["red"]
            self.spinner.create_oval(4,4,42,42,outline=fg,width=3)
            if ok:
                self.spinner.create_line(13,23,21,31,34,16,fill=fg,width=3)
            else:
                self.spinner.create_line(15,15,31,31,fill=fg,width=3)
                self.spinner.create_line(15,31,31,15,fill=fg,width=3)
            return
        if not self._closed:
            try:
                if self.winfo_exists():
                    self._schedule()
            except Exception:
                pass

    def _apply(self, item):
        kind = item[0]
        if kind == "progress":
            if self._done:
                return
            _, phase, frac, detail = item
            self.lbl_state.config(text=T("正在标定", "Calibrating"),
                                  foreground=self._theme["text"])
            self.lbl_phase.config(text=phase)
            self.bar["value"] = max(0.0, min(100.0, frac * 100.0))
            self.lbl_detail.config(text=detail)
        elif kind == "ok":
            self._done = True
            self.bar["value"] = 100
            self.lbl_phase.config(text="")
            self.lbl_state.config(text=T("标定成功", "SUCCESS"),
                                  foreground=self._theme["green"])
            self.lbl_detail.config(text=item[1])
            self.btn_close.config(state=tk.NORMAL)
            self.protocol("WM_DELETE_WINDOW", self._close)
            self._fit()
        elif kind == "fail":
            self._done = True
            self.lbl_phase.config(text="")
            self.lbl_state.config(text=T("标定失败", "FAILED"),
                                  foreground=self._theme["red"])
            self.lbl_detail.config(text=item[1])
            self.btn_close.config(state=tk.NORMAL)
            self.protocol("WM_DELETE_WINDOW", self._close)
            self._fit()

    def _on_esc(self, _event=None):
        if self._done:
            self._close()

    def _close(self):
        self._closed = True
        try:
            if self._tick:
                self.after_cancel(self._tick)
        except Exception:
            pass
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()


from gprlib.desk import Workbench


class App(Workbench):
    apply_connection = staticmethod(apply_settings)
    font_scan = staticmethod(get_font)
    analyze_native = staticmethod(analyze_folder)

    def choose_material(self):
        MaterialDialog(self.root, load_materials(), self.use_material, self.material)

    def __init__(self, root):
        self.root = root
        self.lang = "zh"
        self._closing = False
        self._exit_requested = False
        self._start_error = None
        self._ready_timer = None
        self.settings = load_settings()
        self.lang = "en" if self.settings.get("language") == "en" else "zh"
        apply_settings(self.settings)

        self.state = STATE_IDLE
        self.session = None
        self.radar = None
        self.enc = None
        self.a_cu = None
        self.a_cu_ch1 = None
        self.win_ch1 = None
        self.calib_meta = None
        self.calib_stale = False
        self.eps = None
        self.eps_reason_zh = ""
        self.eps_reason_en = ""
        self.amp_now = 0.0
        self.peak_q = []
        self.last_ui_error = 0.0
        self._last_track = 0.0
        self._track_fp = None
        self._track_w = None
        self._spd = 0.0
        self._spd_t = time.time()
        self._spd_mm = 0.0
        self._uiq = queue.Queue()
        self._status_zh = ""
        self._status_en = ""

        base = os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, "frozen", False) \
            else os.path.dirname(os.path.abspath(__file__))
        self.CALIB_FILE = os.path.join(base, "calibration.json")
        self.load_calibration()
        try:
            self.time_windows = cfg.read_time_windows(INI_PATH)
        except Exception:
            self.time_windows = [12.0, 12.0]

        try:
            import serial
            self.has_pyserial = bool(serial)
        except Exception:
            self.has_pyserial = False

        self._set_lang_global()
        self._build_ui()
        try:
            self.root.after(80, self._drain_uiq)
        except Exception:
            pass
        self.apply_lang()
        if not self.has_pyserial:
            self.status("提示：未安装 pyserial，只能用雷达（pip install pyserial 可启用编码器）",
                        "Note: pyserial not installed; radar only (pip install pyserial for encoder)")
        self.root.after(200, self.tick)
        self.root.update_idletasks()

    # ---------- 语言 ----------
    def S(self, zh, en):
        return zh if self.lang == "zh" else en

    def _set_lang_global(self):
        set_lang(self.lang)

    def apply_lang(self):
        self.invalidate()
        self.root.title(self.S("GPR 采集助手 v%s" % VERSION,
                                   "GPR Acquisition Assistant v%s" % VERSION))
        if self._status_zh:
            self.var_status.set(self._status_zh if self.lang == "zh" else self._status_en)

    def toggle_encoder_dir(self):
        """翻转编码器方向：改接线太麻烦，软件里翻一下就行"""
        cur = bool(getattr(cfg, "ENCODER_INVERT", False))
        new = not cur
        cfg.ENCODER_INVERT = new
        self.settings["encoder_invert"] = new
        save_settings(self.settings)
        logsetup.get().info("编码器方向反转为 %s", new)
        if new:
            self.status("编码器方向已反转（现在前进=正）",
                        "Encoder direction inverted (forward = positive)")
        else:
            self.status("编码器方向已恢复",
                        "Encoder direction restored")

    def toggle_lang(self):
        self.lang = "en" if self.lang == "zh" else "zh"
        self.settings["language"] = self.lang
        if not save_settings(self.settings):
            self.flash(self.S("语言偏好未保存", "Language preference could not be saved"))
        self._set_lang_global()
        self.apply_lang()

    def status(self, zh, en=None):
        """线程安全：工作线程只入队，由主线程刷新"""
        self._status_zh = zh
        self._status_en = en if en is not None else zh
        text = self.S(zh, en)
        if threading.current_thread() is threading.main_thread():
            try:
                self.var_status.set(text)
            except Exception:
                pass
        else:
            self._uiq.put(("status", text))

    def _drain_uiq(self):
        """主线程定时器：把工作线程排队的 UI 更新刷出来"""
        if getattr(self, "_closing", False):
            return
        try:
            while True:
                item = self._uiq.get_nowait()
                kind = item[0]
                if kind == "status":
                    try:
                        self.var_status.set(item[1])
                    except Exception:
                        pass
                elif kind == "error":
                    now = time.time()
                    if now - self.last_ui_error > 3:
                        self.last_ui_error = now
                        try:
                            self.var_status.set(item[1])
                        except Exception:
                            pass
                elif kind == "info":
                    try:
                        self.var_status.set(item[1])
                    except Exception:
                        pass
        except queue.Empty:
            pass
        except Exception:
            pass
        try:
            self.root.after(80, self._drain_uiq)
        except Exception:
            pass

    def _on_dir_change(self, *args):
        """保存路径一改就记下来（防抖 400ms）"""
        if self._dir_timer:
            try:
                self.root.after_cancel(self._dir_timer)
            except Exception:
                pass
        self._dir_timer = self.root.after(400, self._commit_dir)

    def _commit_dir(self, force=False):
        self._dir_timer = None
        d = (self.var_dir.get() or "").strip()
        if not d:
            return
        if not force and not os.path.isdir(d):
            return
        self.settings["last_dir"] = d
        save_settings(self.settings)

    # ---------- 标定 ----------
    def load_calibration(self):
        self.calib_stale = False
        try:
            if os.path.exists(self.CALIB_FILE):
                with open(self.CALIB_FILE, "r", encoding="utf-8") as f:
                    d = json.load(f)
                win = d.get("window")
                if (self.settings.get("recalibrate_required")
                        or d.get("radar_backend", cfg.RADAR_BACKEND) != cfg.RADAR_BACKEND
                        or (win and list(win) != [PEAK_LO, PEAK_HI])):
                    self.a_cu = None
                    self.calib_meta = d
                    self.calib_stale = True
                else:
                    self.a_cu = float(d["a_cu"]) if d.get("a_cu") else None
                    self.a_cu_ch1 = float(d["a_cu_ch1"]) if d.get("a_cu_ch1") else None
                    self.win_ch1 = list(d["window_ch1"]) if d.get("window_ch1") else None
                    self.calib_meta = d
        except Exception:
            self.a_cu = None
            self.calib_meta = None

    def save_calibration(self, peaks, n_traces=None):
        try:
            d = {
                "a_cu": self.a_cu,
                "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                "n_traces": int(n_traces or len(peaks)),
                "radar_backend": cfg.RADAR_BACKEND,
                "peaks_median": float(np.median(peaks)) if peaks else None,
                "peaks_p10": float(np.percentile(peaks, 10)) if peaks else None,
                "peaks_p90": float(np.percentile(peaks, 90)) if peaks else None,
                "peaks_sample": [int(x) for x in peaks[:2000]],
                "window": [PEAK_LO, PEAK_HI],
                "a_cu_ch1": getattr(self, "a_cu_ch1", None),
                "window_ch1": getattr(self, "win_ch1", None),
                "scan_len": SCAN_LEN,
                "dll": DLL_PATH,
                "dll_sha256": sha256(DLL_PATH),
                "note": "A_cu bound to window/gain; changing either requires re-calibration",
            }
            cfg.atomic_json(self.CALIB_FILE, d)
            self.calib_meta = d
        except Exception as e:
            raise RuntimeError(T("标定结果保存失败", "Could not save calibration") + "  " + str(e)) from e

    def on_calibrate(self):
        if self.offline or self.workers_busy:
            return
        if self.state != STATE_IDLE or self.job:
            messagebox.showinfo(self.S("提示", "Info"),
                                self.S("请先完成/停止当前采集", "Finish the current run first"))
            return
        if self.monitor.enabled and self.codes[0] not in ("reachable", "connected"):
            return self._no_radar()
        msg_zh = ("1) 把铜板摆好：1 块在天线正下方，另外 4 块围在四边\n"
                  "2) 点确定后开始预热 %d 秒（铜板放着不用动）\n"
                  "3) 接着自动记录 %d 秒铜板反射\n\n"
                  "整个过程不要移动天线和小车。确定开始？"
                  % (int(float(getattr(self, "_calib_warmup_s", 30.0))),
                     int(float(getattr(self, "_calib_record_s", 65.0)))))
        msg_en = ("1) Place the copper plates: one under the antenna, four around it\n"
                  "2) Warm-up %d s (the plate can stay in place)\n"
                  "3) Then %d s of plate recording\n\n"
                  "Do not move the antenna or cart during the whole process. Start?"
                  % (int(float(getattr(self, "_calib_warmup_s", 30.0))),
                     int(float(getattr(self, "_calib_record_s", 65.0)))))
        if not messagebox.askokcancel(self.S("铜板标定",
                                             "Copper plate calibration"),
                                      self.S(msg_zh, msg_en)):
            return
        self.state = STATE_CALIB
        self.invalidate()

        total = (float(getattr(self, "_calib_warmup_s", 30.0))
                 + float(getattr(self, "_calib_record_s", 65.0)))
        try:
            self._calib_dlg = CalibrationDialog(self.root, total)
        except Exception:
            self._calib_dlg = None
            logsetup.get().exception("无法打开标定进度窗口")
        threading.Thread(target=self.calib_worker, daemon=True).start()

    def _cg(self, phase, frac, detail=""):
        """更新进度窗口 + 状态栏（线程安全：窗口内部转 UI 线程）"""
        try:
            self.status(phase, phase)
        except Exception:
            pass
        dlg = getattr(self, "_calib_dlg", None)
        if dlg is not None:
            try:
                dlg.post_progress(phase, frac, detail)
            except Exception:
                pass

    def _close_calib_dlg_ok(self, summary):
        dlg = getattr(self, "_calib_dlg", None)
        if dlg is not None:
            try:
                dlg.post_success(summary)
            except Exception:
                pass

    def _close_calib_dlg_fail(self, msg):
        dlg = getattr(self, "_calib_dlg", None)
        if dlg is not None:
            try:
                dlg.post_failure(msg)
            except Exception:
                pass

    def calib_worker(self):
        global PEAK_LO, PEAK_HI
        self._calib_warn = None
        previous = (PEAK_LO, PEAK_HI, self.a_cu, self.a_cu_ch1, self.win_ch1,
                    self.calib_stale, self.calib_meta, self.settings.copy())
        radar = None
        try:
            try:
                radar = make_radar()
            except RadarMissingError as e:
                raise RuntimeError(str(e))
            self._cg(self.S("连接雷达 ...", "Connecting to radar ..."), 0.0)
            if radar.LoadParams() != 1:
                logsetup.get().warning("RadarParam.ini 缺失或无效")
                self._cg(self.S("连接雷达 ...（参数文件缺失）",
                                "Connecting ...（ini missing）"), 0.0)

            ok = False
            _tries = int(getattr(self, "_calib_connect_retries", 40))
            for _k in range(_tries):
                radar.OpenRadar()
                time.sleep(1.0)
                if radar.IsConnect() == 1:
                    ok = True
                    break
                self._cg(self.S("连接雷达 ... %d s" % (_k + 1),
                                "Connecting ... %d s" % (_k + 1)),
                         min(0.02, 0.02 * (_k + 1) / max(1, _tries)))
            if not ok:
                raise RuntimeError(self.S("雷达连接失败", "radar connect failed"))
            if radar.StartRadar() != 1:
                raise RuntimeError("StartRadar failed")

            warm_s = float(getattr(self, "_calib_warmup_s", 30.0))
            record_sec = float(getattr(self, "_calib_record_s", 65.0))
            discard_sec = float(getattr(self, "_calib_discard_s", 8.0))
            total_s = max(1.0, warm_s + record_sec)
            t0 = time.monotonic()
            while time.monotonic() - t0 < warm_s:
                radar.read(0)
                el = time.monotonic() - t0
                left = warm_s - el
                self._cg(self.S("预热中（铜板保持不动）", "Warming up (keep plate still)"),
                         el / total_s,
                         self.S("还剩 %.0f 秒" % left, "%.0f s remaining" % left))
                time.sleep(0.05)

            samples = {0: [], 1: []}      # 每通道的样本道，用于定窗与求幅度
            t1 = time.monotonic()
            while True:
                el = time.monotonic() - t1
                if el >= record_sec:
                    break
                # 铜板同时被两个天线看到：两个通道都收
                for ch in (0, 1):
                    data, _scans = radar.read(ch)
                    if not data:
                        continue
                    arr = np.frombuffer(data, dtype="<i2")
                    if arr.size % SCAN_LEN:
                        arr = arr[: arr.size - arr.size % SCAN_LEN]
                    if arr.size == 0:
                        continue
                    m = arr.reshape(-1, SCAN_LEN)
                    if el >= discard_sec and len(samples[ch]) < 1000:
                        samples[ch].append(m[::9].copy())
                n0 = sum(len(batch) for batch in samples[0])
                self._cg(self.S("记录铜板", "Recording plate"),
                         (warm_s + el) / total_s,
                         self.S("还剩 %.0f 秒   已收 CH0 %d 道" % (record_sec - el, n0),
                                "%.0f s left, CH0 %d traces" % (record_sec - el, n0)))
                time.sleep(0.02)

            self._cg(self.S("分析数据 ...", "Analysing ..."), 0.97,
                     self.S("计算表面反射窗与 A_cu", "Detecting window and A_cu"))

            # ---- 可选：用户手动指定窗口，跳过自动定窗 ----
            manual = bool(self.settings.get("peak_manual"))
            auto_msg = " [手动窗 %d-%d]" % (PEAK_LO, PEAK_HI) if manual else ""
            found = {}
            for ch in (0, 1):
                if not samples[ch]:
                    continue
                alltr = np.vstack(samples[ch])
                if alltr.shape[0] < 50:
                    continue
                if manual:
                    lo, hi, info = PEAK_LO, PEAK_HI, {"ok": True, "onset": None}
                else:
                    # 按天线高度锁定地面反射位置（27cm -> 1.8ns），
                    # 否则会命中天线内部反射（它比地面回波还强）
                    try:
                        _tws = cfg.read_time_windows(cfg.find_ini())
                        _tw = float(_tws[ch] if ch < len(_tws) else _tws[0])
                        _sr = cfg.surface_sample_range(_tw)
                    except Exception:
                        logsetup.get().warning("计算几何搜索区间失败", exc_info=True)
                        _sr = None
                    lo, hi, info = _analysis.detect_surface_window(
                        alltr, mode="peak", fallback=(PEAK_LO, PEAK_HI),
                        search=_sr)
                    if info.get("ok"):
                        info["search"] = _sr
                        logsetup.get().info(
                            "CH%d 按几何位置搜索 %s（理论 %.2f ns）",
                            ch, _sr, cfg.surface_time_ns())
                if not info.get("ok"):
                    logsetup.get().warning("CH%d 自动定窗失败(%s)", ch, info.get("reason"))
                    lo, hi = PEAK_LO, PEAK_HI
                amp = _analysis.surface_amplitude(alltr, lo, hi)
                if not np.isfinite(amp) or amp <= 0:
                    logsetup.get().warning("CH%d 无有效标定幅度", ch)
                    continue
                found[ch] = (int(lo), int(hi), float(amp), int(alltr.shape[0]))
                logsetup.get().info("标定 CH%d: 窗(%d,%d) onset=%s A_cu=%.0f 道数=%d",
                                    ch, lo, hi, info.get("onset"), amp, alltr.shape[0])

            if 0 not in found:
                raise RuntimeError(self.S("CH0 有效道数太少，无法标定",
                                          "too few CH0 traces for calibration"))

            # ---- 把铜板原始波形存下来（诊断用：对比哪个事件随材料变化）----
            try:
                import numpy as _np
                for _ch in (0, 1):
                    if _ch not in found:
                        continue
                    _arr = _np.vstack(samples[_ch])
                    _keep = _arr[:: max(1, _arr.shape[0] // 300)][:300]
                    _p = os.path.join(os.path.dirname(self.CALIB_FILE), "calib_plate_ch%d.bin" % _ch)
                    _keep.astype("<i2").tofile(_p)
                    logsetup.get().info("铜板波形已保存: %s (%d 道)",
                                        _p, _keep.shape[0])
                with open(os.path.join(os.path.dirname(self.CALIB_FILE), "calib_plate.json"), "w",
                          encoding="utf-8") as _f:
                    import json as _json
                    _json.dump({
                        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "windows": {str(k): [int(v[0]), int(v[1])]
                                    for k, v in found.items()},
                        "a_cu": {str(k): float(v[2]) for k, v in found.items()},
                        "n_traces": {str(k): int(v[3]) for k, v in found.items()},
                        "time_window_ns": [float(x) for x in
                                           cfg.read_time_windows(cfg.find_ini())],
                        "scan_len": int(SCAN_LEN),
                        "antenna_height_m": float(cfg.ANTENNA_HEIGHT_M),
                        "surface_time_ns": float(cfg.surface_time_ns()),
                    }, _f, ensure_ascii=False, indent=2)
            except Exception:
                logsetup.get().warning("保存铜板波形失败", exc_info=True)

            lo0, hi0, a0, n0 = found[0]
            old_win = (PEAK_LO, PEAK_HI)
            PEAK_LO, PEAK_HI = lo0, hi0
            # 必须同时写回 settings 和 cfg，否则下次启动 apply_settings 会改回旧值，
            # 导致标定被判定失效（这个坑实际踩过）
            cfg.PEAK_LO, cfg.PEAK_HI = PEAK_LO, PEAK_HI
            self.settings["peak_lo"] = PEAK_LO
            self.settings["peak_hi"] = PEAK_HI
            auto_msg = " [窗 %d-%d 自动]" % (PEAK_LO, PEAK_HI)
            logsetup.get().info("标定自动定窗: %s -> (%d,%d)", old_win, PEAK_LO, PEAK_HI)

            # 保存真实分布统计，不能用一个中位数代替全部标定道。
            peaks = np.abs(np.vstack(samples[0])[:, lo0:hi0].astype(np.int32)).max(axis=1).tolist()
            self.a_cu = a0
            self._calib_n0 = n0

            # ---- 可信度检查：标定值应明显高于噪声 ----
            # 独立估一次噪声，不依赖定窗是否成功（定窗失败时 info 里没有 noise_floor）
            try:
                _env = np.abs(np.vstack(samples[0]).astype(np.int32)).mean(axis=0)
                _nf = float(np.percentile(_env, 20))
                if _nf > 0 and self.a_cu < 5.0 * _nf:
                    self._calib_warn = (
                        "标定值可疑：A_cu=%.0f 只有噪声(%.0f)的 %.1f 倍；"
                        "建议用 tools/diagnose_window.py 手动定窗并在 settings.json 设 peak_manual=true"
                        % (self.a_cu, _nf, self.a_cu / _nf))
                    logsetup.get().warning(self._calib_warn)
            except Exception:
                logsetup.get().warning("标定可信度检查失败", exc_info=True)

            # CH1 明显没信号时提醒（通常是 600 MHz 天线没接或铜板不在它下方）
            if 1 in found and self.a_cu > 0:
                self.a_cu_ch1 = found[1][2]
                if self.a_cu_ch1 < 0.15 * self.a_cu:
                    _w = ("CH1 标定值明显偏小（A_cu=%.0f，只有 CH0 的 %.0f%%）。"
                          "通常是 CH1 天线没接好，或铜板没有覆盖到它的照射范围；"
                          "请独立复核 CH1 标定。" % (self.a_cu_ch1,
                                                 100.0 * self.a_cu_ch1 / self.a_cu))
                    logsetup.get().warning(_w)
                    self._calib_warn = ((self._calib_warn or "") + "  " + _w).strip()

            if not auto_msg.startswith(" [手动"):
                # 自动定窗失败也要提示（此时窗口没变过）
                if PEAK_LO == 120 and PEAK_HI == 1200 and not self._calib_warn:
                    self._calib_warn = ("自动定窗可能失败（窗口仍为默认 120-1200），"
                                        "建议跑 tools/diagnose_window.py 核对")
            if 1 in found:
                _, _, a1, _n1 = found[1]
                self.a_cu_ch1 = a1
                self.win_ch1 = [found[1][0], found[1][1]]
            else:
                self.a_cu_ch1 = None
                self.win_ch1 = None
            self.calib_stale = False
            self.settings.pop("recalibrate_required", None)
            try:
                if not save_settings(self.settings):
                    raise RuntimeError(T("无法保存峰值窗口", "Cannot save peak window"))
                self.save_calibration(peaks, n_traces=getattr(self, "_calib_n0", None))
            except Exception:
                (PEAK_LO, PEAK_HI, self.a_cu, self.a_cu_ch1, self.win_ch1,
                 self.calib_stale, self.calib_meta, self.settings) = previous
                cfg.PEAK_LO, cfg.PEAK_HI = PEAK_LO, PEAK_HI
                if not save_settings(self.settings):
                    logsetup.get().error("标定失败，无法回退 settings")
                raise
            extra = ("  CH1 A_cu=%.0f" % self.a_cu_ch1) if self.a_cu_ch1 else ""
            _cn0 = n0
            if getattr(self, "_calib_warn", None):
                extra += "  ⚠ " + self._calib_warn
            self.status("标定完成: CH0 A_cu=%.0f  (%d 道)%s%s" %
                        (self.a_cu, n0, extra, auto_msg),
                        "Calibration done: CH0 A_cu=%.0f (%d traces)%s%s" %
                        (self.a_cu, n0, "  CH1 A_cu=%.0f" % self.a_cu_ch1
                         if self.a_cu_ch1 else "",
                         " [auto window]" if auto_msg else ""))
            # ---- 明确显示成功 ----
            _lines = ["CH0:  A_cu = %.0f    窗口 %d-%d    %d 道"
                      % (self.a_cu, PEAK_LO, PEAK_HI, _cn0)]
            if self.a_cu_ch1 is not None:
                _w1 = ("%d-%d" % tuple(self.win_ch1)) if self.win_ch1 else "默认"
                _ch1 = "CH1:  A_cu = %.0f    窗口 %s" % (self.a_cu_ch1, _w1)
                if self.a_cu and self.a_cu_ch1 < 0.15 * self.a_cu:
                    _ch1 += "    (疑似无信号)"
                _lines.append(_ch1)
            _lines.append(self.S("已保存 calibration.json", "Saved calibration.json"))
            if getattr(self, "_calib_warn", None):
                _lines.append("")
                _lines.append(self.S("提醒：", "Note: ") + self._calib_warn)
            _lines.append("")
            _lines.append(self.S("下一步：撤走铜板，点『开始』采集。",
                                 "Next: remove the plate and press Start."))
            self._close_calib_dlg_ok("\n".join(_lines))
        except Exception as e:
            logsetup.get().error("标定失败: %s", e)
            self.status("标定失败: %s" % e, "Calibration failed: %s" % e)
            self._close_calib_dlg_fail(str(e))
        finally:
            try:
                if radar:
                    radar.StopRadar()
                    radar.CloseRadar()
            except Exception:
                logsetup.get().warning("标定结束关闭雷达失败", exc_info=True)
            if isinstance(radar, IsolatedRadarDLL):
                try:
                    radar.shutdown()
                except Exception:
                    logsetup.get().exception("回收标定驱动失败")
            self.state = STATE_IDLE

    # ---------- 检查 ----------
    def on_check(self):
        if self.offline or self.workers_busy or self.state != STATE_IDLE or self.job:
            return
        zh, en = [], []
        ok_all = True

        local_ip = None
        try:
            import socket
            u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            u.settimeout(0.5)
            u.connect((RADAR_IP, RADAR_PORT))
            local_ip = u.getsockname()[0]
            u.close()
        except Exception:
            pass

        if self.state == STATE_RUNNING and self.radar and self.radar.state == STATE_RUNNING:
            zh.append("✅ 雷达: 采集中，已连接")
            en.append("✅ Radar: connected (acquiring)")
        elif not local_ip or not local_ip.startswith("192.168.1."):
            zh.append("❌ 雷达: 网线没插 / 网卡没配好")
            zh.append("    本机到 %s 的出口是 %s" % (RADAR_IP, local_ip or "无"))
            en.append("❌ Radar: cable unplugged / NIC not configured")
            en.append("    Route to %s goes via %s" % (RADAR_IP, local_ip or "none"))
            ok_all = False
        else:
            reachable = False
            try:
                import subprocess
                r = subprocess.run(["ping", "-n", "1", "-w", "1200", RADAR_IP],
                                   capture_output=True, timeout=6, creationflags=subprocess.CREATE_NO_WINDOW)
                reachable = (r.returncode == 0)
            except Exception:
                pass
            if reachable:
                # 注意：这里**不要**主动去连 5000 端口。
                # 这台雷达只接受一个连接，随手探测会把它的会话占住，
                # 反而导致后面「开始」采不到数据。
                zh.append("✅ 雷达: %s → %s 有回应（网络通）" % (local_ip, RADAR_IP))
                zh.append("   真正的采集连接在点「开始」时才建立")
                en.append("✅ Radar: %s → %s replies (network OK)" % (local_ip, RADAR_IP))
                en.append("   The acquisition connection opens when you press Start")
            else:
                zh.append("❌ 雷达: 网线通了但雷达没回应 ping")
                zh.append("    检查雷达电源，或网线没插紧")
                en.append("❌ Radar: link up but no ping reply")
                en.append("    Check radar power / cable seating")
                ok_all = False

        try:
            from serial.tools import list_ports
            ports = list(list_ports.comports())
            tgt = next((p for p in ports if p.device.upper() == PORT.upper()), None)
            if tgt is None:
                zh.append("❌ 编码器: 没插（找不到 %s）" % PORT)
                zh.append("    当前串口: %s" % (", ".join(p.device for p in ports) or "无"))
                en.append("❌ Encoder: not plugged in (%s not found)" % PORT)
                en.append("    Ports: %s" % (", ".join(p.device for p in ports) or "none"))
                ok_all = False
            elif self.enc and self.enc.valid:
                sn = self.enc.snapshot()
                zh.append("✅ 编码器: %s 在线，%d 行有效数据" % (PORT, sn["lines"]))
                en.append("✅ Encoder: %s online, %d valid lines" % (PORT, sn["lines"]))
            elif self.state in (STATE_RUNNING, STATE_PAUSED):
                # 采集中端口已被会话占用，不能抢
                zh.append("⚠️ 编码器: 采集中但没收到数据（检查线序或供电）")
                en.append("⚠️ Encoder: session running but no data")
                ok_all = False
            else:
                # 空闲时直接探测端口，别只看会话状态
                ok_enc, detail = probe_encoder(PORT)
                if ok_enc:
                    zh.append("✅ 编码器: %s 在线（%s）" % (PORT, detail))
                    en.append("✅ Encoder: %s online (%s)" % (PORT, detail))
                else:
                    zh.append("❌ 编码器: %s" % detail)
                    zh.append("    检查：Arduino 是否烧了固件 / 编码器 5V 供电 / 绿白是否接 D2D3")
                    en.append("❌ Encoder: %s" % detail)
                    en.append("    Check firmware, 5V supply, A->D2 B->D3 wiring")
                    ok_all = False
        except Exception as e:
            zh.append("❌ 编码器检查失败: %s" % e)
            en.append("❌ Encoder check failed: %s" % e)
            ok_all = False

        if self.a_cu:
            zh.append("ℹ️ 铜板标定: A_cu = %.0f（%s）" % (self.a_cu, (self.calib_meta or {}).get("created", "?")))
            en.append("ℹ️ Calibration: A_cu = %.0f (%s)" % (self.a_cu, (self.calib_meta or {}).get("created", "?")))
        else:
            zh.append("ℹ️ 铜板标定: 还没做，采集前建议先标定")
            en.append("ℹ️ Calibration: not done yet (recommended before acquisition)")

        head_zh = "全部就绪，可以开始。\n\n" if ok_all else "有问题需要处理：\n\n"
        head_en = "All good, ready to start.\n\n" if ok_all else "Issues found:\n\n"
        self.status("检查通过" if ok_all else "检查未通过",
                    "Check passed" if ok_all else "Check failed")
        messagebox.showinfo(self.S("连接检查", "Connection check"),
                            head_zh + "\n".join(zh) if self.lang == "zh" else head_en + "\n".join(en))

    # ---------- 采集 ----------
    def _no_radar(self):
        self.monitor.refresh()
        self.status("未检测到探地雷达信号", "No radar signal detected")
        messagebox.showwarning(
            T("未检测到探地雷达信号", "No radar signal detected"),
            T("请检查雷达电源、网线和电脑的网络设置。\n"
              "连接恢复后，请重新开始。\n\n雷达地址  ",
              "Check radar power, the network cable and network settings.\n"
              "Try again once the connection is restored.\n\nRadar address  ") + str(RADAR_IP),
            parent=self.root)

    def on_start(self):
        if self.offline or self.workers_busy:
            return
        if self.state != STATE_IDLE or self.job or self._exit_requested:
            return
        # 复用后台网络检测，避免占用只支持单连接的雷达端口。
        if self.codes[0] in ("offline", "error", "stalled"):
            return self._no_radar()
        if self.monitor.enabled and self.codes[0] not in ("reachable", "connected"):
            self.state = STATE_CHECKING
            self._check_until = time.monotonic() + 4
            self.status("正在检测探地雷达…", "Checking the radar…")
            return
        self._begin_recording()

    def _checked_start(self):
        if self.state != STATE_CHECKING:
            return
        code = self.codes[0]
        if code in ("checking", "unknown") and time.monotonic() < self._check_until:
            return
        self.state = STATE_IDLE
        self.invalidate()
        if code != "reachable":
            return self._no_radar()
        self._begin_recording()

    def _begin_recording(self):
        base = self.var_dir.get().strip()
        if not base:
            messagebox.showwarning(self.S("提示", "Info"),
                                   self.S("请先选择保存目录", "Choose a save folder first"))
            return

        _lt = time.localtime()
        # 冒号在 Windows 文件夹名里非法，用点号代替
        stamp = "%d.%d.%d.%d.%02d" % (_lt.tm_year, _lt.tm_mon, _lt.tm_mday,
                                      _lt.tm_hour, _lt.tm_min)
        out_dir = os.path.join(base, stamp)
        n = 2
        while os.path.exists(out_dir):
            out_dir = os.path.join(base, "%s_%d" % (stamp, n))
            n += 1
        # 记住保存路径（点开始时再强制存一次，确保目录不存在也能记住）
        self.settings["last_dir"] = base
        save_settings(self.settings)

        self._eps_count = 0
        self._start_error = None
        self.session = Session(out_dir, create_on_data=True)
        self.session.start_context = {
            "time_window_ns": list(self.time_windows),
            "calibration": {"a_cu": self.a_cu, "window": [PEAK_LO, PEAK_HI],
                            "a_cu_ch1": self.a_cu_ch1, "window_ch1": self.win_ch1},
        }
        self.session.track_error = None
        self.peak_q = []
        self.eps = None
        self.eps_reason_zh = self.eps_reason_en = ""
        self._spd = 0.0
        self._spd_mm = 0.0
        self._spd_t = time.time()
        self._last_track = 0.0
        self._track_fp = None
        self._track_w = None

        logsetup.get().info("开始采集: %s", out_dir)
        self.state = STATE_CONNECTING
        self.status("正在连接雷达，等待首道数据…", "Connecting and waiting for the first trace…")
        self._connect_until = time.monotonic() + 40
        self.radar = self.enc = None
        try:
            self.radar = RadarWorker(self.session, self._ui_error)
            self.radar.start()
            self.radar.post("start")
            self.enc = EncoderWorker(self.session, self._ui_error, self._ui_info)
            self.enc.start()
        except Exception as exc:
            logsetup.get().exception("启动设备线程失败")
            self._start_error = str(exc)
            return self.on_finish()
        self._ready_timer = self.root.after(80, self._poll_ready)

    def _poll_ready(self):
        self._ready_timer = None
        if self.state != STATE_CONNECTING or not self.radar:
            return
        if self.radar.state == STATE_RUNNING:
            self.session.start_recording()
            self.state = STATE_RUNNING
            self.status("采集中，可以推车了（段 %d）" % self.session.segment,
                        "Recording. You can move the cart now (segment %d)" % self.session.segment)
            return
        if (self.radar.state == STATE_ERROR or not self.radar.is_alive()
                or time.monotonic() >= self._connect_until):
            self._start_error = self.radar.error or T("连接超时", "Connection timed out")
            self.on_finish()
            return
        self._ready_timer = self.root.after(80, self._poll_ready)

    def _ui_info(self, msg):
        self._uiq.put(("info", msg))

    def _ui_error(self, msg):
        logsetup.get().error("%s", msg)

        self._uiq.put(("error", msg))

    def on_pause(self):
        if self.state == STATE_RUNNING:
            self.session.pause()
            self.state = STATE_PAUSED
            self.status("已暂停（停止写盘，画面继续刷新）",
                        "Paused (no disk writes, display continues)")
        elif self.state == STATE_PAUSED:
            self.session.start_recording()
            self.state = STATE_RUNNING
            self.status("继续采集（段 %d）" % self.session.segment,
                        "Resumed (segment %d)" % self.session.segment)

    def on_finish(self):
        if self.state in (STATE_IDLE, STATE_STOPPING, STATE_CALIB):
            return
        if self.state == STATE_CHECKING:
            self.state = STATE_IDLE
            self.status("已取消检测", "Check cancelled")
            return
        if self._ready_timer is not None:
            self.root.after_cancel(self._ready_timer)
            self._ready_timer = None
        self.state = STATE_STOPPING
        self.status("正在关闭设备并保存数据…", "Closing devices and saving…")
        if self.session:
            self.session.pause()
        for worker in (self.radar, self.enc):
            if worker:
                worker.stop_flag.set()
        if self.radar:
            self.radar.post("stop")
        self._stop_warn_at = time.monotonic() + getattr(self.radar, "JOIN_TIMEOUT", 10.0)
        self._poll_stopped()

    def _poll_stopped(self):
        # Tk 主线程绝不 join。待两个写入者都退出后，才能收尾和允许下一次采集。
        if self.state != STATE_STOPPING:
            return
        if self.workers_busy:
            if time.monotonic() >= self._stop_warn_at:
                self._stop_warn_at = float("inf")
                self._ui_error("device thread did not exit promptly")
                self.status("设备仍在释放连接，请稍候…", "Waiting for devices to disconnect…")
            self.root.after(45, self._poll_stopped)
            return
        error, self._start_error = self._start_error, None
        try:
            if self.session and self.session.prepared:
                self._save_finished_run()
            else:
                self.session = self.radar = self.enc = None
                self.status("已取消采集，未创建项目", "Recording cancelled. No project created.")
        except Exception as exc:
            logsetup.get().exception("采集收尾失败")
            error = str(exc)
        finally:
            self.state = STATE_IDLE
            self.monitor.refresh()
            if self.monitor.enabled:
                self.codes = ("checking", "checking")
            self.invalidate()
        if error:
            self._exit_requested = False
        if self._exit_requested:
            return self._close_idle()
        if error:
            if "No radar frames" in error or "connect timeout" in error:
                return self._no_radar()
            self.status("采集未正常完成", "Acquisition did not complete")
            messagebox.showwarning(T("采集未正常完成", "Acquisition did not complete"),
                T("请检查雷达连接和保存路径后重试。", "Check the radar connection and save location.") +
                "\n\n" + error, parent=self.root)

    def request_close(self):
        if self.state == STATE_CALIB or self.job:
            self.flash(T("请等待当前任务结束", "Wait for the current task to finish"))
            return
        self._exit_requested = True
        if self.state == STATE_CHECKING:
            self.on_finish()
        if self.state == STATE_IDLE:
            self._close_idle()
        elif self.state != STATE_STOPPING:
            self.on_finish()

    def _close_idle(self):
        self._closing = True
        try:
            self._commit_dir(force=True)
        finally:
            self.root.destroy()

    def _save_finished_run(self):
        try:
            if self._track_fp:
                self._track_fp.close()
        except Exception as exc:
            self.session.track_error = str(exc)
            logsetup.get().exception("track.csv close failed")
        self._track_fp = None
        self._track_w = None

        _sn = self.radar.snapshot() if self.radar else {"bytes": [0, 0]}
        logsetup.get().info("采集结束: ch0=%d B, ch1=%d B",
                            _sn["bytes"][0], _sn["bytes"][1])

        self.update_measurement()
        state = self.write_meta()
        if state != "complete":
            self.status("保存了未完整项目，请在数据存储中检查与恢复", "Incomplete survey. Inspect in Library.")
            if self.radar and self.radar.error:
                raise RuntimeError(self.radar.error)
            self._exit_requested = False
            return
        if not self._exit_requested and self._has_data():
            run = self.session
            self.root.after(120, lambda: self.ask_rename_project() if self.session is run else None)

        sn = self.radar.snapshot() if self.radar else {"written": [0, 0], "received": [0, 0]}
        enc = self.enc.snapshot() if self.enc else {"mm": 0.0}
        self.status("已完成：写入 %d/%d 道，距离 %.2f m，目录 %s" %
                    (sn["written"][0], sn["written"][1], enc.get("mm", 0) / 1000.0,
                     os.path.basename(self.session.out_dir) if self.session else "-"),
                    "Done: %d/%d traces written, distance %.2f m, dir %s" %
                    (sn["written"][0], sn["written"][1], enc.get("mm", 0) / 1000.0,
                     os.path.basename(self.session.out_dir) if self.session else "-"))

    def write_meta(self):
        if not self.session:
            return
        sn = self.radar.snapshot() if self.radar else {"written": [0, 0], "received": [0, 0], "bytes": [0, 0]}
        en = self.enc.snapshot() if self.enc else {}
        expected = [sn["written"][0] * SCAN_BYTES, sn["written"][1] * SCAN_BYTES]
        # 状态判定：以"磁盘上的实际字节数 == 记录的成功写入字节数"为准。
        # 不能用 received != written —— 暂停期间仍在读但没写，那属于正常。
        status = "complete"
        actual_sizes = []
        for ch in (0, 1):
            fp = os.path.join(self.session.out_dir, "radar_ch%d.bin" % ch)
            try:
                actual_sizes.append(os.path.getsize(fp))
            except Exception:
                actual_sizes.append(0)
            if actual_sizes[ch] != sn["bytes"][ch]:
                status = "partial"
        if getattr(self.session, "track_error", None):
            status = "partial"
        if self.radar and self.radar.error:
            status = "error"

        meta = {
            "app": "GPR Acquisition Assistant",
            "app_version": VERSION,
            "status": status,
            "error": self.radar.error if self.radar else None,
            "started_at_wall": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.session.wall_start)),
            "duration_wall_s": round(self.session.t_wall(), 2),
            "duration_recording_s": round(self.session.t_rec(), 2),
            "segments": self.session.segment,
            "scans_written": sn["written"],
            "scans_received": sn["received"],
            "bytes_written": sn.get("bytes", [0, 0]),
            "bytes_expected": expected,
            "bytes_on_disk": actual_sizes,
            "scan_len": SCAN_LEN,
            "bytes_per_scan": SCAN_BYTES,
            "dtype": "<i2",
            "time_window_ns": list(getattr(self, "time_windows", [12.0, 12.0])),
            "encoder": {"port": PORT, "baud": BAUD,
                        "port_open": en.get("port_open"), "valid": en.get("valid"),
                        "lines": en.get("lines"), "bad_lines": en.get("bad"),
                        "pulses": en.get("pulses"), "distance_mm": en.get("mm")},
            "mm_per_pulse": MM_PER_PULSE,
            "pulses_per_rev": PPR,
            "wheel_circumference_mm": WHEEL_MM,
            "calibration": {
                "a_cu": self.a_cu,
                "window": [PEAK_LO, PEAK_HI],
                "a_cu_ch1": getattr(self, "a_cu_ch1", None),
                "window_ch1": getattr(self, "win_ch1", None),
                "file": self.CALIB_FILE,
            },
            "radar_backend": cfg.RADAR_BACKEND,
            "track_error": getattr(self.session, "track_error", None),
            "radar_dll": DLL_PATH,
            "radar_dll_sha256": sha256(DLL_PATH),
            "radar_ini": INI_PATH,
            "radar_loadparams_ok": (self.radar.loadparams_ok if self.radar else None),
            "radar_reconnects": (self.radar.reconnects if self.radar else 0),
            "eps_last": self.eps,
        }
        return integrity.finish_capture(self.session.out_dir, meta)

    def _has_data(self):
        """这次采集是否真的写下了数据（用于决定要不要弹重命名）"""
        if not self.session:
            return False
        for ch in (0, 1):
            fp = os.path.join(self.session.out_dir, "radar_ch%d.bin" % ch)
            try:
                if os.path.getsize(fp) > 0:
                    return True
            except Exception:
                pass
        return False

    def ask_rename_project(self):
        if self.session and self.state == STATE_IDLE and not self._closing:
            from pathlib import Path
            self.rename(Path(self.session.out_dir))

    def update_track(self):
        if not (self.session and self.radar and self.session.recording):
            return
        sn = self.radar.snapshot()
        en = self.enc.snapshot() if self.enc else {"mm": 0.0, "pulses": 0, "fresh": False}
        t = self.session.t_rec()
        if t - self._last_track >= 0.1:
            self._last_track = t
            try:
                if self._track_fp is None:
                    path = os.path.join(self.session.out_dir, "track.csv")
                    new = not os.path.exists(path) or os.path.getsize(path) == 0
                    self._track_fp = open(path, "a", newline="", encoding="utf-8")
                    self._track_w = csv.writer(self._track_fp)
                    if new:
                        self._track_w.writerow(["t_rec_s", "t_wall_s", "segment",
                                                "written_ch0", "written_ch1",
                                                "pulses", "distance_mm", "enc_valid"])
                self._track_w.writerow(["%.3f" % t, "%.3f" % self.session.t_wall(),
                                        self.session.segment, sn["written"][0], sn["written"][1],
                                        en.get("pulses"), "%.2f" % en.get("mm", 0.0),
                                        1 if en.get("fresh") else 0])
                self._track_fp.flush()
            except Exception as e:
                if not getattr(self.session, "track_error", None):
                    self._ui_error("track.csv write failed: %s" % e)
                self.session.track_error = str(e)

    def _update_eps(self, data):
        if not self.a_cu:
            self.eps = None
            return
        try:
            seg = np.abs(data[:, PEAK_LO:PEAK_HI].astype(np.int32))
            peaks = seg.max(axis=1)
            self.peak_q.extend(peaks.tolist())
            if len(self.peak_q) > 400:
                self.peak_q = self.peak_q[-400:]
            if len(self.peak_q) < 20:
                self.eps = None
                self.eps_reason_zh = "样本不足"
                self.eps_reason_en = "not enough samples"
                return
            amp = float(np.median(self.peak_q[-60:]))
            self.amp_now = amp
            rho = amp / self.a_cu
            if rho <= 0.02:
                self.eps = None
                self.eps_reason_zh = "ρ=%.3f 过小，无效" % rho
                self.eps_reason_en = "ρ=%.3f too small, invalid" % rho
            elif rho >= 0.98:
                self.eps = None
                self.eps_reason_zh = "ρ=%.3f ≥0.98，需重标定" % rho
                self.eps_reason_en = "ρ=%.3f ≥0.98, recalibrate" % rho
            else:
                self.eps = ((1 + rho) / (1 - rho)) ** 2
                self.eps_reason_zh = self.eps_reason_en = ""
        except Exception:
            self.eps = None
            self.eps_reason_zh = "计算异常"
            self.eps_reason_en = "compute error"


def run_selftest():
    """不依赖硬件的自检：验证安装完整、依赖齐全、核心算法可用

    结果写到程序目录的 selftest.txt，返回 (通过数, 总数, 文本)
    """
    import platform
    import tempfile
    checks = []

    def chk(name, fn):
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = False, "%s: %s" % (type(e).__name__, e)
        checks.append((bool(ok), name, str(detail)))

    chk("Python 版本", lambda: (sys.version_info >= (3, 10), platform.python_version()))
    chk("64 位解释器", lambda: (sys.maxsize > 2 ** 32, str(sys.maxsize > 2 ** 32)))

    def dep_check():
        import xlrd
        from openpyxl import Workbook
        from gprlib.table_analysis import analyze_table
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "selfcheck.xlsx"
            wb = Workbook()
            wb.active.append(["A", "A_cu"])
            wb.active.append([10, 30])
            wb.save(path)
            wb.close()
            _, result = analyze_table(path, {})
            return (abs(result["eps_r"] - 4) < 1e-9,
                    "numpy / Pillow / XLSX 读写 / xlrd " + xlrd.__version__)

    chk("核心依赖", dep_check)

    def serial_check():
        import importlib.util as iu
        return (iu.find_spec("serial") is not None,
                "已安装" if iu.find_spec("serial") else "缺失（仅影响编码器）")

    chk("pyserial", serial_check)

    def driver_process_check():
        # 只在模拟设备上检查打包后的子进程和数据传输，不加载厂商 DLL。
        from gprlib.simulate import ScenarioRadar
        device = IsolatedRadarDLL(ScenarioRadar)
        try:
            device.LoadParams()
            device.OpenRadar()
            device.StartRadar()
            data, n = device.read(0)
            return n > 0 and len(data) == n * SCAN_BYTES, "模拟雷达 %d 道" % n
        finally:
            try:
                device.StopRadar()
                device.CloseRadar()
            finally:
                device.shutdown()

    chk("独立驱动进程", driver_process_check)
    chk("RadarObject.dll", lambda: (os.path.exists(DLL_PATH),
                                    DLL_PATH if os.path.exists(DLL_PATH)
                                    else "未找到，见 vendor/README.md"))
    chk("RadarParam.ini", lambda: (os.path.exists(INI_PATH),
                                   INI_PATH if os.path.exists(INI_PATH)
                                   else "未找到（时窗将用默认 12 ns）"))

    def font_check():
        f = get_font(14)
        return (f.__class__.__name__ != "ImageFont", f.__class__.__name__)

    chk("中文字体", font_check)

    def settings_check():
        d = os.path.join(tempfile.gettempdir(), "gpr_selftest_settings.json")
        ok = cfg.save_settings({"selftest": True}, path=d)
        return (ok, d if ok else "写入失败")

    chk("配置可写", settings_check)

    def segy_check():
        import numpy as np
        from gprlib import segy as _s
        d = os.path.join(tempfile.gettempdir(), "gpr_selftest.segy")
        arr = np.arange(4096, dtype=np.int16).reshape(2, 2048)
        _s.write_segy(d, arr, dt_ns=6, distances_mm=[0, 100])
        meta, back = _s.read_segy(d)
        ok = (back.shape == arr.shape and (back == arr).all()
              and meta["dt_ns"] == 6)
        try:
            os.remove(d)
        except OSError:
            pass
        return (ok, "往返一致" if ok else "数据不一致")

    chk("SEG-Y 读写", segy_check)

    def math_check():
        from gprlib import analysis as _a
        eps = _a.rho_to_eps(0.5)
        return (abs(eps - 9.0) < 1e-9, "rho=0.5 -> eps=%.4f" % eps)

    chk("介电常数公式", math_check)

    def detect_check():
        import numpy as np
        from gprlib import analysis as _a
        t = np.zeros((50, 2048), dtype=np.int16)
        t[:, 307:331] = 5000
        lo, hi, info = _a.detect_surface_window(t, mode="peak")
        return (info.get("ok") and lo <= 307 < hi,
                "判定 onset=%s 窗=%d-%d" % (info.get("onset"), lo, hi))

    chk("表面反射检测", detect_check)

    def log_check():
        logsetup.get().info("自检写入日志")
        return (True, os.path.join(cfg.LOG_DIR, "app.log"))

    chk("日志可写", log_check)

    passed = sum(1 for ok, _, _ in checks if ok)
    lines = ["GPR 采集助手 自检报告",
             "版本: %s" % VERSION,
             "程序目录: %s" % cfg.BASE_DIR,
             "时间: %s" % time.strftime("%Y-%m-%d %H:%M:%S"),
             ""]
    for ok, name, detail in checks:
        lines.append("[%s] %-14s %s" % ("PASS" if ok else "FAIL", name, detail))
    lines.append("")
    lines.append("结果: %d/%d 通过" % (passed, len(checks)))
    if passed < len(checks):
        lines.append("")
        lines.append("失败项请对照 README 的「运行环境细节」与「重要声明」处理。")

    text = "\n".join(lines)
    try:
        with open(os.path.join(cfg.BASE_DIR, "selftest.txt"), "w",
                  encoding="utf-8") as f:
            f.write(text)
    except Exception:
        pass
    return passed, len(checks), text


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    _log = logsetup.setup()
    _log.info("版本 %s", VERSION)

    from gprlib.quality import run_cli
    _cli = run_cli(sys.argv[1:])
    if _cli is not None:
        sys.exit(_cli)

    if "--analyze" in sys.argv:
        from gprlib.archive import resolve_input
        from gprlib.table_analysis import analyze_table
        _rc = 0
        try:
            _folder = resolve_input(os.path.abspath(sys.argv[sys.argv.index("--analyze") + 1]))
            _ch = int(sys.argv[sys.argv.index("--channel") + 1]) if "--channel" in sys.argv else 0
            if _ch not in (0, 1):
                raise ValueError("仅支持 --channel 0 或 1")
            _mat = {"name": "命令行", "_channel": _ch}
            if _folder.is_file():
                _out, _res = analyze_table(_folder, _mat)
            else:
                integrity.require_readable(_folder)
                _out, _res = analyze_folder(str(_folder), _mat)
            if "eps_r" in _res:
                _out += "\n\neps_r = %.3f" % _res["eps_r"]
        except Exception as _e:
            _out = "失败: %s: %s" % (type(_e).__name__, _e)
            _rc = 1
        if sys.stdout:
            sys.stdout.write(_out + "\n")
        try:
            with open(os.path.join(cfg.BASE_DIR, "analyze_out.txt"), "w", encoding="utf-8") as _f:
                _f.write(_out)
        except OSError:
            _log.exception("分析报告写入失败")
            _rc = 1
        sys.exit(_rc)

    if "--selftest" in sys.argv:
        _p, _t, _text = run_selftest()
        try:
            sys.stdout.write(_text + "\n")
        except Exception:
            pass
        _log.info("自检结果 %d/%d", _p, _t)
        sys.exit(0 if _p == _t else 1)

    if os.name == "nt":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    root = tk.Tk()
    _apply_app_icon(root)
    app = App(root)

    def handle_ui_error(kind, exc, traceback):
        _log.error("UI callback error", exc_info=(kind, exc, traceback))
        if not app._closing:
            app.flash(T("操作未完成，请检查日志。", "Operation failed. See logs."))

    root.report_callback_exception = handle_ui_error

    from gprlib.windrop import bind_drop
    app.offline = "--offline" in sys.argv
    app.monitor.enabled = not app.offline
    app.invalidate()
    bind_drop(root, app.on_drop)

    root.protocol("WM_DELETE_WINDOW", app.request_close)

    if "--auto" in sys.argv and not app.offline:
        try:
            n = float(sys.argv[sys.argv.index("--auto") + 1])
        except Exception:
            n = 15.0
        root.after(800, app.on_start)
        root.after(int(800 + n * 1000), app.on_finish)

    root.mainloop()
