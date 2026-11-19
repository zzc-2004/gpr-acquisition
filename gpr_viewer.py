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

import os, sys, time, json, csv, threading, queue, re
import ctypes

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageTk
import tkinter as tk

# ---------------- 核心层（可单元测试，见 gprlib/ 与 tests/） ----------------
from gprlib import config as cfg
from gprlib import analysis as _analysis
from gprlib import segy as _segy
from gprlib import logging_setup as logsetup
from gprlib.i18n import T, set_lang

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

from tkinter import ttk, filedialog, messagebox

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
        bases += [here, os.path.join(here, "_internal"), os.getcwd()]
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

    顺序: PyInstaller 解包目录 -> 程序目录 -> 程序目录/vendor
          -> 当前工作目录 -> 当前工作目录/vendor
    都找不到就返回程序目录，让 CDLL 抛出带路径的明确错误。
    """
    here = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
    cands = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cands.append(meipass)
    cands += [here,
              os.path.join(here, "vendor"),
              os.getcwd(),
              os.path.join(os.getcwd(), "vendor")]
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


class RadarDLL:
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
        whole = (n // SCAN_BYTES) * SCAN_BYTES
        if whole <= 0:
            return None, 0
        return bytes(self._buf[:whole]), whole // SCAN_BYTES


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
    def __init__(self, out_dir):
        self.out_dir = out_dir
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
    JOIN_TIMEOUT = 10.0       # 停止时等待线程退出的上限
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
                time.sleep(1.0)
                if self.radar.IsConnect() == 1:
                    ok = True
                    break
            if not ok:
                raise RuntimeError("radar connect timeout (40s)")

            # 探测雷达实际通道数（GetScanLen 对不存在的通道返回 0）
            try:
                self.n_channels = 2 if (self.radar.GetScanLen(1) or 0) > 0 else 1
            except Exception:
                self.n_channels = 1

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
            time.sleep(0.5)
            if self.radar.IsWorking() != 1:
                raise RuntimeError("radar not working")

            self.f0 = open(os.path.join(self.session.out_dir, "radar_ch0.bin"), "wb")
            self.f1 = open(os.path.join(self.session.out_dir, "radar_ch1.bin"), "wb")
            self.idx_file = open(os.path.join(self.session.out_dir, "radar_index.csv"),
                                 "w", newline="", encoding="utf-8")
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
        for ch in (0, 1):
            if self.stop_flag.is_set():
                return got_any
            data, scans = self.radar.read(ch)
            if not data:
                continue
            got_any = True
            with self.counters_lock:
                self.received[ch] += scans

            self._push_frames(ch, data)

            if self.session.recording:
                f = self.f0 if ch == 0 else self.f1
                try:
                    f.write(data)
                    f.flush()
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
                time.sleep(1.0)
                if self.radar.IsConnect() == 1:
                    if self.radar.StartRadar() == 1:
                        time.sleep(0.3)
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
        for f in (self.f0, self.f1, self.idx_file):
            try:
                if f:
                    f.close()
            except Exception:
                # 关不上说明数据可能没落盘，必须记录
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
            time.sleep(1.2)
            ser.reset_input_buffer()

            self.raw = open(os.path.join(self.session.out_dir, "encoder_raw.csv"),
                            "w", newline="", encoding="utf-8")
            rw = csv.writer(self.raw)
            rw.writerow(["t_wall_s", "t_rec_s", "raw_line"])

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

    def __init__(self, master, materials, on_pick):
        super().__init__(master)
        self.title(T("材料参数", "Material parameters"))
        self.geometry("720x460")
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
        ttk.Button(btns, text=T("用此参数分析 ▶", "Analyze with this ▶"),
                   command=self._pick).pack(side=tk.RIGHT, padx=3)

        self._reload()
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
                    float(d[k])
                except Exception:
                    raise ValueError(T("字段 %s 不是数字: %s" % (k, d[k]),
                                       "Field %s is not a number: %s" % (k, d[k])))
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
        try:
            save_material(d)
        except Exception:
            pass
        # 把选择的通道带给分析流程（不写入材料文件）
        d["_channel"] = 1 if self.var_channel.get().endswith("1") else 0
        self.destroy()
        self.on_pick(d)


class ResultDialog(tk.Toplevel):
    def __init__(self, master, text, folder):
        super().__init__(master)
        self.title(T("分析结果", "Analysis result"))
        self.geometry("760x520")
        self.transient(master)
        self.grab_set()
        self.saved = False
        self.text = text
        self.folder = folder

        body = ttk.Frame(self, padding=8)
        body.pack(fill=tk.BOTH, expand=True)
        txt = tk.Text(body, wrap=tk.WORD, font=("Consolas", 10))
        txt.insert("1.0", text)
        txt.config(state=tk.DISABLED)
        txt.pack(fill=tk.BOTH, expand=True)

        bar = ttk.Frame(self, padding=8)
        bar.pack(fill=tk.X)
        ttk.Button(bar, text=T("保存 output.txt", "Save output.txt"),
                   command=self._save).pack(side=tk.RIGHT, padx=4)
        ttk.Button(bar, text=T("取消", "Cancel"),
                   command=self.destroy).pack(side=tk.RIGHT, padx=4)
        self.wait_window(self)

    def _save(self):
        try:
            path = os.path.join(self.folder, "output.txt")
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.text)
            self.saved = True
            messagebox.showinfo(T("已保存", "Saved"),
                                T("结果已写入:\n%s" % path, "Result written to:\n%s" % path),
                                parent=self)
            self.destroy()
        except Exception as e:
            messagebox.showerror(T("保存失败", "Save failed"), str(e), parent=self)

# ---------------- 主界面 ----------------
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

        self.lbl_state = ttk.Label(pad, font=("Microsoft YaHei UI", 14, "bold"))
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
            self.geometry("%dx%d" % (w, h))
        except Exception:
            pass

    def _schedule(self):
        try:
            self._tick = self.after(80, self._drain)
        except Exception:
            self._tick = None

    def _drain(self):
        try:
            while True:
                item = self._q.get_nowait()
                self._apply(item)
        except queue.Empty:
            pass
        except Exception:
            pass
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
            self.lbl_state.config(text="⏳ " + T("进行中", "IN PROGRESS"),
                                  foreground="#0969da")
            self.lbl_phase.config(text=phase)
            self.bar["value"] = max(0.0, min(100.0, frac * 100.0))
            self.lbl_detail.config(text=detail)
        elif kind == "ok":
            self._done = True
            self.bar["value"] = 100
            self.lbl_phase.config(text=T("标定成功", "Calibration succeeded"))
            self.lbl_state.config(text="✅ " + T("成功", "SUCCESS"),
                                  foreground="#1a7f37")
            self.lbl_detail.config(text=item[1])
            self.btn_close.config(state=tk.NORMAL)
            self.protocol("WM_DELETE_WINDOW", self._close)
            self._fit()
        elif kind == "fail":
            self._done = True
            self.lbl_phase.config(text=T("标定失败", "Calibration failed"))
            self.lbl_state.config(text="❌ " + T("失败", "FAILED"),
                                  foreground="#b42318")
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


class App:
    def __init__(self, root):
        self.root = root
        self.lang = "zh"
        self._closing = False
        self.settings = load_settings()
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
        self._texts = []          # (widget, zh, en)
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

    # ---------- 语言 ----------
    def S(self, zh, en):
        return zh if self.lang == "zh" else en

    def _set_lang_global(self):
        set_lang(self.lang)

    def set_text(self, widget, zh, en):
        self._texts.append((widget, zh, en))
        widget.config(text=zh)

    def apply_lang(self):
        for w, zh, en in self._texts:
            try:
                w.config(text=zh if self.lang == "zh" else en)
            except Exception:
                pass
        self.root.title(self.S("GPR 采集助手 v%s" % VERSION,
                                   "GPR Acquisition Assistant v%s" % VERSION))
        self.btn_lang.config(text=self.S("EN", "中文"))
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

    # ---------- UI ----------
    def _build_ui(self):
        self.root.rowconfigure(1, weight=1)
        self.root.columnconfigure(0, weight=1)
        self.root.geometry("1280x800")

        top = ttk.Frame(self.root, padding=6)
        top.grid(row=0, column=0, sticky="ew")

        self.btn_start = ttk.Button(top, command=self.on_start, width=10)
        self.btn_pause = ttk.Button(top, command=self.on_pause, width=10, state=tk.DISABLED)
        self.btn_stop = ttk.Button(top, command=self.on_finish, width=10, state=tk.DISABLED)
        self.btn_cal = ttk.Button(top, command=self.on_calibrate, width=10)
        self.set_text(self.btn_start, "▶ 开始", "▶ Start")
        self.set_text(self.btn_pause, "⏸ 暂停", "⏸ Pause")
        self.set_text(self.btn_stop, "⏹ 完成", "⏹ Finish")
        self.set_text(self.btn_cal, "■ 标定", "Calibrate")
        for w in (self.btn_start, self.btn_pause, self.btn_stop):
            w.pack(side=tk.LEFT, padx=3)
        self.btn_cal.pack(side=tk.LEFT, padx=(14, 3))

        self.btn_analyze = ttk.Button(top, command=self.on_analyze, width=10)
        self.set_text(self.btn_analyze, "📊 分析", "📊 Analyze")
        self.btn_analyze.pack(side=tk.LEFT, padx=(10, 3))

        self.btn_export = ttk.Button(top, command=self.on_export, width=10)
        self.set_text(self.btn_export, "⤓ 导出", "⤓ Export")
        self.btn_export.pack(side=tk.LEFT, padx=(4, 3))

        self.btn_check = ttk.Button(top, command=self.on_check, width=13)
        self.set_text(self.btn_check, "🔍 检查连接", "🔍 Check")
        self.btn_check.pack(side=tk.RIGHT, padx=(3, 6))

        self.btn_dir = ttk.Button(top, command=self.toggle_encoder_dir, width=8)
        self.set_text(self.btn_dir, "⇄ 反向", "⇄ Invert")
        self.btn_dir.pack(side=tk.RIGHT, padx=(3, 2))

        self.btn_lang = ttk.Button(top, command=self.toggle_lang, width=6)
        self.btn_lang.pack(side=tk.RIGHT, padx=(3, 6))

        ttk.Separator(top, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=10)
        lbl = ttk.Label(top)
        self.set_text(lbl, "保存到:", "Save to:")
        lbl.pack(side=tk.LEFT)

        self.var_dir = tk.StringVar(value=self.settings.get("last_dir") or DEFAULT_DIR)
        self._dir_timer = None
        self.var_dir.trace_add("write", self._on_dir_change)
        ttk.Entry(top, textvariable=self.var_dir, width=48).pack(side=tk.LEFT, padx=4)
        btn_browse = ttk.Button(top, command=self.pick_dir)
        self.set_text(btn_browse, "浏览...", "Browse...")
        btn_browse.pack(side=tk.LEFT)

        self.canvas = tk.Canvas(self.root, bg="#1a1a1e", highlightthickness=0)
        self.canvas.grid(row=1, column=0, sticky="nsew", padx=6, pady=4)
        self._img_id = None
        self._tk_img = None

        bar = ttk.Frame(self.root, padding=(8, 4))
        bar.grid(row=2, column=0, sticky="ew")
        self.var_status = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self.var_status, anchor=tk.W).pack(side=tk.LEFT)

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
    def pick_dir(self):
        d = filedialog.askdirectory(initialdir=self.var_dir.get())
        if d:
            self.var_dir.set(d)

    # ---------- 标定 ----------
    def load_calibration(self):
        self.calib_stale = False
        try:
            if os.path.exists(self.CALIB_FILE):
                with open(self.CALIB_FILE, "r", encoding="utf-8") as f:
                    d = json.load(f)
                win = d.get("window")
                if win and list(win) != [PEAK_LO, PEAK_HI]:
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
            with open(self.CALIB_FILE, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=2)
            self.calib_meta = d
        except Exception as e:
            self.status("标定结果保存失败: %s" % e, "Failed to save calibration: %s" % e)

    def on_calibrate(self):
        if self.state != STATE_IDLE:
            messagebox.showinfo(self.S("提示", "Info"),
                                self.S("请先完成/停止当前采集", "Finish the current run first"))
            return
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
        if not messagebox.askokcancel(self.S("铜板标定（论文 6.1.2 流程）",
                                             "Copper plate calibration (thesis 6.1.2)"),
                                      self.S(msg_zh, msg_en)):
            return
        self.state = STATE_CALIB
        self.btn_start.config(state=tk.DISABLED)
        self.btn_cal.config(state=tk.DISABLED)

        total = (float(getattr(self, "_calib_warmup_s", 30.0))
                 + float(getattr(self, "_calib_record_s", 65.0)))
        try:
            self._calib_dlg = CalibrationDialog(self.root, total)
        except Exception:
            self._calib_dlg = None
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
                n0 = len(samples[0]) * 2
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
                    _p = os.path.join(cfg.BASE_DIR, "calib_plate_ch%d.bin" % _ch)
                    _keep.astype("<i2").tofile(_p)
                    logsetup.get().info("铜板波形已保存: %s (%d 道)",
                                        _p, _keep.shape[0])
                with open(os.path.join(cfg.BASE_DIR, "calib_plate.json"), "w",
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
            try:
                cfg.PEAK_LO, cfg.PEAK_HI = PEAK_LO, PEAK_HI
                self.settings["peak_lo"] = PEAK_LO
                self.settings["peak_hi"] = PEAK_HI
                save_settings(self.settings)
            except Exception:
                logsetup.get().warning("自动定窗写回 settings 失败", exc_info=True)
            auto_msg = " [窗 %d-%d 自动]" % (PEAK_LO, PEAK_HI)
            logsetup.get().info("标定自动定窗: %s -> (%d,%d)", old_win, PEAK_LO, PEAK_HI)

            peaks = [a0] * 1      # 兼容旧接口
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
            if self.a_cu_ch1 is not None and self.a_cu > 0:
                if self.a_cu_ch1 < 0.15 * self.a_cu:
                    _w = ("CH1 标定值明显偏小（A_cu=%.0f，只有 CH0 的 %.0f%%）。"
                          "通常是 CH1 天线没接好，或铜板没有覆盖到它的照射范围；"
                          "CH1 分析将不可用。" % (self.a_cu_ch1,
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
            self.save_calibration(peaks, n_traces=getattr(self, "_calib_n0", None))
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
            self.status("❌ 标定失败: %s" % e, "❌ Calibration failed: %s" % e)
            self._close_calib_dlg_fail(str(e))
        finally:
            try:
                if radar:
                    radar.StopRadar()
                    radar.CloseRadar()
            except Exception:
                logsetup.get().warning("标定结束关闭雷达失败", exc_info=True)
            self.state = STATE_IDLE
            self.btn_start.config(state=tk.NORMAL)
            self.btn_cal.config(state=tk.NORMAL)

    # ---------- 检查 ----------
    def on_check(self):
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
                                   capture_output=True, text=True, timeout=6)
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
    def on_start(self):
        if self.state != STATE_IDLE:
            return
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
        os.makedirs(out_dir, exist_ok=True)

        # 记住保存路径（点开始时再强制存一次，确保目录不存在也能记住）
        self.settings["last_dir"] = base
        save_settings(self.settings)

        self.session = Session(out_dir)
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
        self.btn_start.config(state=tk.DISABLED)
        self.btn_cal.config(state=tk.DISABLED)
        self.btn_pause.config(state=tk.DISABLED)
        self.btn_stop.config(state=tk.NORMAL)
        self.status("连接雷达中 ... 最多等 40 秒", "Connecting to radar ... up to 40 s")

        self.radar = RadarWorker(self.session, self._ui_error)
        self.radar.start()
        self.radar.post("start")

        self.enc = EncoderWorker(self.session, self._ui_error, self._ui_info)
        self.enc.start()

        self.root.after(600, self._poll_ready)

    def _poll_ready(self):
        if self.state != STATE_CONNECTING or not self.radar:
            return
        if self.radar.state == STATE_RUNNING:
            self.session.start_recording()
            self.state = STATE_RUNNING
            self.btn_pause.config(state=tk.NORMAL)
            self.status("采集中 —— 可以推车了（段 %d）" % self.session.segment,
                        "Acquiring — push the cart now (segment %d)" % self.session.segment)
            return
        if self.radar.state == STATE_ERROR:
            self.state = STATE_ERROR
            self.status("❌ 雷达启动失败: %s" % (self.radar.error or ""),
                        "❌ Radar start failed: %s" % (self.radar.error or ""))
            self.btn_stop.config(state=tk.NORMAL)
            return
        self.root.after(400, self._poll_ready)

    def _ui_info(self, msg):
        """非致命提示：比如编码器没插，自动进时间模式"""
        def show():
            now = time.time()
            if now - self.last_ui_error > 3:
                self.last_ui_error = now
                self.var_status.set("ℹ️ " + msg)
        try:
            self.root.after(0, show)
        except Exception:
            pass
    def _ui_error(self, msg):
        logsetup.get().error("%s", msg)

        self._uiq.put(("error", "❌ " + msg))

    def on_pause(self):
        if self.state == STATE_RUNNING:
            self.session.pause()
            self.state = STATE_PAUSED
            self.btn_pause.config(text=self.S("▶ 继续", "▶ Resume"))
            self.status("已暂停（停止写盘，画面继续刷新）",
                        "Paused (no disk writes, display continues)")
        elif self.state == STATE_PAUSED:
            self.session.start_recording()
            self.state = STATE_RUNNING
            self.btn_pause.config(text=self.S("⏸ 暂停", "⏸ Pause"))
            self.status("继续采集（段 %d）" % self.session.segment,
                        "Resumed (segment %d)" % self.session.segment)

    def on_finish(self):
        if self.state in (STATE_IDLE, STATE_STOPPING):
            return
        self.state = STATE_STOPPING
        self.btn_pause.config(state=tk.DISABLED)
        self.btn_stop.config(state=tk.DISABLED)
        self.status("正在停止 ...", "Stopping ...")

        try:
            if self.session:
                self.session.pause()
        except Exception:
            pass

        if self.radar:
            self.radar.stop_flag.set()
            self.radar.post("stop")
            _jt = getattr(self.radar, "JOIN_TIMEOUT", 10.0)
            self.radar.join(timeout=_jt)
            if self.radar.is_alive():
                logsetup.get().error("雷达线程 %.1f s 内未退出（DLL 可能阻塞）", _jt)
                self._ui_error("radar thread did not exit within %.1f s" % _jt)

        if self.enc:
            self.enc.stop_flag.set()
            self.enc.join(timeout=3)

        try:
            if self._track_fp:
                self._track_fp.close()
        except Exception:
            pass
        self._track_fp = None
        self._track_w = None

        _sn = self.radar.snapshot() if self.radar else {"bytes": [0, 0]}
        logsetup.get().info("采集结束: ch0=%d B, ch1=%d B",
                            _sn["bytes"][0], _sn["bytes"][1])

        self.write_meta()
        if not getattr(self, "_closing", False) and self._has_data():
            self.root.after(120, self.ask_rename_project)
        self.state = STATE_IDLE
        self.btn_start.config(state=tk.NORMAL)
        self.btn_cal.config(state=tk.NORMAL)
        self.btn_pause.config(state=tk.DISABLED)
        self.btn_pause.config(text=self.S("⏸ 暂停", "⏸ Pause"))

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
            "radar_dll": DLL_PATH,
            "radar_dll_sha256": sha256(DLL_PATH),
            "radar_ini": INI_PATH,
            "radar_loadparams_ok": (self.radar.loadparams_ok if self.radar else None),
            "radar_reconnects": (self.radar.reconnects if self.radar else 0),
            "eps_last": self.eps,
        }
        try:
            tmp = os.path.join(self.session.out_dir, "meta.json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)
            os.replace(tmp, os.path.join(self.session.out_dir, "meta.json"))
        except Exception as e:
            logsetup.get().error("meta.json 写入失败: %s", e)
            self._ui_error("meta.json write failed: %s" % e)

    # ---------- 导出 SEG-Y ----------
    def on_export(self):
        if self.state != STATE_IDLE:
            messagebox.showinfo(T("提示", "Info"),
                                T("请先完成当前采集再导出", "Finish the current run first"))
            return
        folder = filedialog.askdirectory(title=T("选择要导出的采集目录",
                                                 "Choose a folder to export"),
                                         initialdir=self.var_dir.get())
        if not folder:
            return
        try:
            dt_field = self.settings.get("segy_dt_field")
            try:
                dt_field = int(dt_field) if dt_field is not None else None
            except Exception:
                dt_field = None
            results = _segy.export_folder(folder, dt_field=dt_field)
        except Exception as e:
            logsetup.get().error("SEG-Y 导出失败: %s", e)
            messagebox.showerror(T("导出失败", "Export failed"),
                                 T(str(e), str(e)))
            return

        lines = []
        for ch, path, n in results:
            lines.append("CH%d: %s  (%d 道)" % (ch, os.path.basename(path), n))
            logsetup.get().info("导出 SEG-Y: %s (%d 道)", path, n)
        msg = T("已导出到采集目录：\n\n%s" % "\n".join(lines),
                "Exported into the acquisition folder:\n\n%s" % "\n".join(lines))
        messagebox.showinfo(T("导出完成", "Export done"), msg)
        self.status(T("SEG-Y 导出完成（%d 个通道）" % len(results),
                      "SEG-Y exported (%d channels)" % len(results)))

    # ---------- 分析 ----------
    @staticmethod
    def _resolve_session_dir(folder):
        """如果选的目录里没有 meta.json，就在子目录里找最新的一个

        返回 (实际目录, 是否自动下钻)。找不到就原样返回。
        """
        if os.path.exists(os.path.join(folder, "meta.json")):
            return folder, False
        try:
            subs = [os.path.join(folder, d) for d in os.listdir(folder)
                    if os.path.isdir(os.path.join(folder, d))]
        except OSError:
            return folder, False
        with_meta = [d for d in subs
                     if os.path.exists(os.path.join(d, "meta.json"))]
        if not with_meta:
            return folder, False
        with_meta.sort(key=lambda d: os.path.getmtime(d), reverse=True)
        return with_meta[0], True

    def on_analyze(self):
        if self.state != STATE_IDLE:
            messagebox.showinfo("提示", "请先完成当前采集再分析")
            return
        MaterialDialog(self.root, load_materials(), self._analysis_with_material)

    def _analysis_with_material(self, material):
        folder = filedialog.askdirectory(title="选择要分析的采集目录",
                                         initialdir=self.var_dir.get())
        if not folder:
            return
        folder, auto = self._resolve_session_dir(folder)
        if auto:
            messagebox.showinfo(
                "自动选择会话",
                "你选的是上层目录，已自动改用里面最新的采集中：\n\n"
                + os.path.basename(folder))
        try:
            text, data = analyze_folder(folder, material)
        except Exception as first_err:
            # 数据集里存的是采集当时的标定；如果它失效了（例如后来重做过标定），
            # 用当前标定重算一次
            cal = {}
            if self.a_cu:
                cal["a_cu"] = self.a_cu
                cal["window"] = [PEAK_LO, PEAK_HI]
            if self.a_cu_ch1:
                cal["a_cu_ch1"] = self.a_cu_ch1
                if getattr(self, "win_ch1", None):
                    cal["window_ch1"] = list(self.win_ch1)
            if not cal:
                messagebox.showerror("无法分析", str(first_err))
                return
            note = ("\n\n【注意】数据集自带的标定失效，已改用当前标定重算：\n"
                    "  A_cu = %.0f   窗口 %d-%d" % (self.a_cu, PEAK_LO, PEAK_HI))
            try:
                text, data = analyze_folder(folder, material, cal_override=cal)
                text = text + note
                data["cal_override"] = True
            except Exception as e2:
                messagebox.showerror("无法分析", str(e2))
                return
        dlg = ResultDialog(self.root, text, folder)
        if dlg.saved:
            self.status("分析结果已保存到 output.txt",
                        "Analysis saved to output.txt")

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

    # ---------- 完成后重命名 ----------
    def ask_rename_project(self):
        if not self.session or getattr(self, "_closing", False):
            return
        cur = self.session.out_dir
        if not os.path.isdir(cur):
            return
        dlg = tk.Toplevel(self.root)
        dlg.title(T("命名这个项目", "Name this project"))
        dlg.geometry("480x150")
        dlg.transient(self.root)
        dlg.grab_set()
        ttk.Label(dlg,
                  text=T("给刚采集的项目起个名字（留空或点跳过则保持时间名）",
                         "Name this acquisition (leave empty or Skip to keep the timestamp)"),
                  padding=10).pack(anchor=tk.W)
        var = tk.StringVar(value=os.path.basename(cur))
        e = ttk.Entry(dlg, textvariable=var, width=50)
        e.pack(padx=12, pady=4, fill=tk.X)
        e.focus_set()
        e.select_range(0, tk.END)
        res = {"ok": False}

        def ok():
            res["ok"] = True
            dlg.destroy()

        bar = ttk.Frame(dlg, padding=10)
        bar.pack(fill=tk.X, side=tk.BOTTOM)
        ttk.Button(bar, text=T("确定", "OK"), command=ok).pack(side=tk.RIGHT, padx=4)
        ttk.Button(bar, text=T("跳过", "Skip"), command=dlg.destroy).pack(side=tk.RIGHT, padx=4)
        dlg.bind("<Return>", lambda ev: ok())
        dlg.wait_window(dlg)
        if not res["ok"]:
            return
        name = re.sub(r'[\\/:*?"<>|]', "_", var.get().strip()).strip(" .")
        if not name:
            return
        target = os.path.join(os.path.dirname(cur), name)
        if os.path.abspath(target) == os.path.abspath(cur):
            return
        if os.path.exists(target):
            messagebox.showwarning(T("重名", "Duplicate name"),
                                   T("已存在同名文件夹『%s』，保持原名" % name,
                                     "Folder '%s' already exists; keeping the old name" % name))
            return
        try:
            os.rename(cur, target)
            self.session.out_dir = target
            self.status("已重命名为 %s" % name, "Renamed to %s" % name)
        except Exception as ex:
            messagebox.showerror(T("重命名失败", "Rename failed"), str(ex))

    # ---------- 刷新 ----------
    def tick(self):
        try:
            self.update_track()
            self.redraw()
        except Exception:
            logsetup.get().exception("UI 刷新异常")
        self.root.after(150, self.tick)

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
                self._ui_error("track.csv write failed: %s" % e)

    def redraw(self):
        W = max(self.canvas.winfo_width(), 400)
        H = max(self.canvas.winfo_height(), 260)
        img = Image.new("RGB", (W, H), (26, 26, 30))
        d = ImageDraw.Draw(img)
        f14 = get_font(14)
        f13 = get_font(13)
        f12 = get_font(12)

        en = self.enc.snapshot() if self.enc else None
        sn = self.radar.snapshot() if self.radar else {"written": [0, 0], "received": [0, 0]}
        mm = en["mm"] if en else 0.0

        now = time.time()
        if now - self._spd_t > 1.0:
            self._spd = (mm - self._spd_mm) / 1000.0 / (now - self._spd_t)
            self._spd_t = now
            self._spd_mm = mm

        t_rec = self.session.t_rec() if self.session else 0.0
        enc_ok = bool(en and en.get("port_open"))
        _paused = not (self.session and self.session.recording)
        if _paused:
            line1 = self.S("已暂停    已写 %d / 共收到 %d 道    距离 %.3f m    有效采集 %.1f s"
                           % (sn["written"][0], sn["received"][0], mm / 1000.0, t_rec),
                           "PAUSED    written %d / received %d    distance %.3f m    rec %.1f s"
                           % (sn["written"][0], sn["received"][0], mm / 1000.0, t_rec))
        elif enc_ok:
            line1 = self.S("写入 %d / %d 道    距离 %.3f m    速度 %.2f m/s    有效采集 %.1f s"
                           % (sn["written"][0], sn["received"][0], mm / 1000.0, self._spd, t_rec),
                           "written %d / %d traces    distance %.3f m    speed %.2f m/s    rec %.1f s"
                           % (sn["written"][0], sn["received"][0], mm / 1000.0, self._spd, t_rec))
        else:
            line1 = self.S("写入 %d / %d 道    距离 -- (无编码器)    有效采集 %.1f s"
                           % (sn["written"][0], sn["received"][0], t_rec),
                           "written %d / %d traces    distance -- (no encoder)    rec %.1f s"
                           % (sn["written"][0], sn["received"][0], t_rec))
        d.text((12, 8), line1, fill=(235, 235, 235), font=f14)

        if en and en.get("fresh"):
            etxt = self.S("编码器: 正常  (%d 行%s)" % (en["lines"], "" if en["bad"] == 0 else ", %d 行异常" % en["bad"]),
                          "Encoder: OK  (%d lines%s)" % (en["lines"], "" if en["bad"] == 0 else ", %d bad" % en["bad"]))
            ecol = (120, 220, 120)
        elif en and en.get("port_open"):
            etxt = self.S("编码器: 端口打开，暂无有效数据", "Encoder: port open, no valid data yet")
            ecol = (235, 185, 90)
        else:
            etxt = self.S("编码器: 未连接（时间模式，不影响雷达采集）",
                              "Encoder: not connected (time mode, radar unaffected)")
            ecol = (235, 110, 110)

        if self.a_cu:
            if self.eps is not None:
                ptxt = self.S("εr ≈ %.2f  (A=%.0f / A_cu=%.0f)" % (self.eps, self.amp_now, self.a_cu),
                              "εr ≈ %.2f  (A=%.0f / A_cu=%.0f)" % (self.eps, self.amp_now, self.a_cu))
                pcol = (120, 200, 255)
            else:
                ptxt = self.S("εr: %s" % (self.eps_reason_zh or "无有效值"),
                              "εr: %s" % (self.eps_reason_en or "no valid value"))
                pcol = (235, 185, 90)
        else:
            if self.calib_stale:
                ptxt = self.S("峰值窗已改为 %d-%d，旧标定作废 —— 请重做标定" % (PEAK_LO, PEAK_HI),
                              "Peak window changed to %d-%d — old calibration void, please redo" % (PEAK_LO, PEAK_HI))
            else:
                ptxt = self.S("未做铜板标定 —— 点『铜板标定』",
                              "No calibration yet — click 'Cu Calibration'")
            pcol = (235, 175, 95)

        d.text((12, 30), etxt, fill=ecol, font=f13)
        d.text((12, 52), ptxt, fill=pcol, font=f13)

        st_map = {"idle": ("空闲", "Idle"), "connecting": ("连接中", "Connecting"),
                  "running": ("采集中", "Recording"), "paused": ("已暂停", "Paused"),
                  "stopping": ("停止中", "Stopping"), "error": ("错误", "Error"),
                  "calibrating": ("标定中", "Calibrating")}
        zh_st, en_st = st_map.get(self.state, (self.state, self.state))
        d.text((W - 150, 8), self.S(zh_st, en_st), fill=(200, 200, 200), font=f13)
        if self.session:
            d.text((W - 150, 30), self.S("段 %d" % self.session.segment, "seg %d" % self.session.segment),
                   fill=(170, 170, 170), font=f12)

        left, right, top, bottom = 64, 14, 80, 46
        pw, ph = W - left - right, H - top - bottom
        if pw < 50 or ph < 50:
            self._show(img)
            return

        frames_by_ch = self.radar.grab_frames() if self.radar else {}
        if not frames_by_ch:
            d.text((left, top + ph / 2 - 8),
                   self.S("等待数据 —— 点『开始』", "Waiting for data — click 'Start'"),
                   fill=(160, 160, 160), font=f14)
            d.rectangle([left, top, left + pw, top + ph], outline=(80, 80, 80))
            self._show(img)
            return

        # 按实际有数据的通道数分屏：1 个通道占满，2 个上下并列
        chans = sorted(frames_by_ch.keys())
        n_panel = max(1, len(chans))
        gap = 8
        panel_h = max(60, int((ph - gap * (n_panel - 1)) / n_panel))

        for idx, ch in enumerate(chans):
            y0 = top + idx * (panel_h + gap)
            frames = frames_by_ch[ch]
            if not frames:
                continue
            data = np.stack(frames[-900:])
            step = max(1, data.shape[0] // 800)
            data = data[::step]
            sub = data[:, ::4].astype(np.float32)
            # 每道去直流(axis=1)。不要用 axis=0 —— 那是按深度做背景去除，
            # 会把水平连续的地层反射一起减掉，导致分层结构看不见。
            sub -= sub.mean(axis=1, keepdims=True)
            sc = np.percentile(np.abs(sub), 98) or 1
            sub = np.clip(sub / sc, -1, 1)
            g = ((sub + 1) * 127.5).astype(np.uint8).T
            im = Image.fromarray(g, mode="L").convert("RGB").resize((pw, panel_h), Image.BILINEAR)
            img.paste(im, (left, y0))
            d.rectangle([left, y0, left + pw, y0 + panel_h], outline=(90, 90, 90))
            # 面板标签
            d.text((left + 6, y0 + 4), "CH%d" % ch, fill=(120, 220, 255), font=f12)
            d.text((left + 52, y0 + 4),
                   self.S("%d 道" % data.shape[0], "%d traces" % data.shape[0]),
                   fill=(175, 175, 175), font=f12)
            # 该通道是否在记录
            d.text((left + pw - 120, y0 + 4),
                   self.S("记录中" if self.session and self.session.recording else "",
                          "REC" if self.session and self.session.recording else ""),
                   fill=(120, 220, 120), font=f12)

        # 横轴：有编码器就标米，否则标道号
        written0 = sn["written"][0] if sn else 0
        mm = en["mm"] if en else 0.0
        use_meter = bool(en and en.get("fresh") and written0 > 0 and mm > 0)
        n_show = max(1, min(900, len(frames_by_ch.get(0, [])) or 1))
        if use_meter:
            mm_per_trace = mm / float(written0)
            start_trace = max(0, written0 - n_show)
            for k in range(5):
                frac = k / 4.0
                x = left + int(pw * frac)
                tr = start_trace + n_show * frac
                dist_m = tr * mm_per_trace / 1000.0
                d.line([x, top + ph + 2, x, top + ph + 8], fill=(110, 110, 110))
                d.text((x - 16, H - 40), "%.1f" % dist_m, fill=(150, 150, 150), font=f12)
            d.text((left, H - 26),
                   self.S("横轴: 距离 (m)   总长 %.2f m    纵轴: 采样点" % (mm / 1000.0),
                          "X: distance (m), total %.2f m    Y: sample" % (mm / 1000.0)),
                   fill=(200, 200, 200), font=f12)
        else:
            for k in range(5):
                frac = k / 4.0
                x = left + int(pw * frac)
                tr = int(n_show * frac)
                d.line([x, top + ph + 2, x, top + ph + 8], fill=(110, 110, 110))
                d.text((x - 12, H - 40), "%d" % tr, fill=(150, 150, 150), font=f12)
            d.text((left, H - 26),
                   self.S("横轴: 道号（未接编码器，无距离）    纵轴: 采样点",
                          "X: trace index (no encoder, no distance)    Y: sample"),
                   fill=(200, 200, 200), font=f12)
        d.text((left + pw - 200, H - 26),
               self.S("%d 通道并列显示" % len(chans),
                      "%d channel(s) stacked" % len(chans)),
               fill=(160, 160, 160), font=f12)

        # εr 统一用 CH0 计算（两条通道若为不同频率，振幅不可混用）
        if 0 in frames_by_ch and frames_by_ch[0]:
            d0 = np.stack(frames_by_ch[0][-900:])
            st = max(1, d0.shape[0] // 800)
            self._update_eps(d0[::st])
        self._show(img)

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

    def _show(self, pil_img):
        self._tk_img = ImageTk.PhotoImage(pil_img)
        if self._img_id is None:
            self._img_id = self.canvas.create_image(0, 0, anchor=tk.NW, image=self._tk_img)
        else:
            self.canvas.itemconfig(self._img_id, image=self._tk_img)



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

    chk("Python 版本", lambda: (sys.version_info >= (3, 8), platform.python_version()))
    chk("64 位解释器", lambda: (sys.maxsize > 2 ** 32, str(sys.maxsize > 2 ** 32)))

    def dep_check():
        import importlib.util as iu
        missing = [m for m in ("numpy", "PIL") if iu.find_spec(m) is None]
        return (not missing, "缺失: %s" % missing if missing else "numpy / Pillow 就绪")

    chk("核心依赖", dep_check)

    def serial_check():
        import importlib.util as iu
        return (iu.find_spec("serial") is not None,
                "已安装" if iu.find_spec("serial") else "缺失（仅影响编码器）")

    chk("pyserial", serial_check)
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
    _log = logsetup.setup()
    _log.info("版本 %s", VERSION)

    if "--analyze" in sys.argv:
        # 命令行分析：gpr_viewer.exe --analyze <目录> [--channel 0]
        try:
            _i = sys.argv.index("--analyze")
            _folder = sys.argv[_i + 1]
        except Exception:
            _folder = ""
        if not _folder or not os.path.isdir(_folder):
            print("用法: --analyze <采集目录> [--channel 0|1]")
            sys.exit(2)
        _ch = 0
        if "--channel" in sys.argv:
            try:
                _ch = int(sys.argv[sys.argv.index("--channel") + 1])
            except Exception:
                _ch = 0
        _lines = ["分析: %s   通道 CH%d" % (_folder, _ch)]
        try:
            from gprlib import analysis as _an
            import importlib as _il
            _il.reload(_an)
            _cal = None
            _cf = os.path.join(cfg.BASE_DIR, "calibration.json")
            if os.path.exists(_cf):
                import json as _json
                with open(_cf, encoding="utf-8") as _f:
                    _c = _json.load(_f)
                _cal = {"a_cu": _c.get("a_cu"),
                        "window": _c.get("window"),
                        "a_cu_ch1": _c.get("a_cu_ch1"),
                        "window_ch1": _c.get("window_ch1")}
            _lines.append("标定: %s" % (_cal or "无"))
            # 走和界面完全相同的包装函数，保证命令行的验证对界面有效
            _text, _res = analyze_folder(
                _folder, {"name": "命令行", "_channel": _ch},
                cal_override=_cal)
            _lines.append(_text)
            _lines.append("")
            _lines.append("eps_r = %.3f" % _res["eps_r"])
        except Exception as _e:
            _lines.append("失败: %s: %s" % (type(_e).__name__, _e))
        _out = "\n".join(_lines)
        try:
            sys.stdout.write(_out + "\n")
        except Exception:
            pass
        try:
            with open(os.path.join(cfg.BASE_DIR, "analyze_out.txt"), "w",
                      encoding="utf-8") as _f:
                _f.write(_out)
        except Exception:
            pass
        sys.exit(0)

    if "--selftest" in sys.argv:
        _p, _t, _text = run_selftest()
        try:
            sys.stdout.write(_text + "\n")
        except Exception:
            pass
        _log.info("自检结果 %d/%d", _p, _t)
        sys.exit(0 if _p == _t else 1)

    root = tk.Tk()
    _apply_app_icon(root)
    app = App(root)

    def on_close():
        app._closing = True
        # 尽力关闭雷达连接：留下没关的会话可能让雷达拒绝后续连接
        try:
            r = getattr(app, "radar", None)
            if r is not None and r.is_alive():
                try:
                    r.radar.StopRadar()
                except Exception:
                    pass
                try:
                    r.radar.CloseRadar()
                except Exception:
                    pass
        except Exception:
            pass
        try:
            app._commit_dir(force=True)
        except Exception:
            pass
        try:
            if app.state in (STATE_RUNNING, STATE_PAUSED, STATE_CONNECTING):
                app.on_finish()
        except Exception:
            pass
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)

    if "--auto" in sys.argv:
        try:
            n = float(sys.argv[sys.argv.index("--auto") + 1])
        except Exception:
            n = 15.0
        root.after(800, app.on_start)
        root.after(int(800 + n * 1000), app.on_finish)

    root.mainloop()
