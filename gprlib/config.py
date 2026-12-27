# -*- coding: utf-8 -*-
"""配置、路径、设置与材料参数的读写（纯逻辑，无 UI 依赖）"""
import hashlib
import json
import os
import re
import sys

# ---------------- 数据格式常量（设备相关，改动需重标定） ----------------
APP_VERSION = "2.2.0"            # 与 gpr_viewer 保持一致

SCAN_LEN = 2048                 # 每道采样点
# 前 4 个采样不是数据：第0个恒为 32767（硬件标记），第1个恒为 0
# 雷达后端："dll" 用厂商 RadarObject.dll；"pure" 用纯 Python 协议实现
RADAR_BACKEND = "dll"

SKIP_SAMPLES = 4

# 天线离地高度（米）。地面反射双程时间 = 2*高度/0.3 m/ns
# 27 cm 悬空 -> 1.8 ns；如果把天线放低，改成实际高度
ANTENNA_HEIGHT_M = 0.27
# 实测的表面反射时间（ns）。<=0 表示按天线高度自动算。
# 有的雷达第一次反射被天线自身振铃淹没，二次反射才清楚，
# 这时把实测值填在这里（见 tools/find_surface.py）。
SURFACE_TIME_NS = 0.0
# 在预期时间前后这个范围内找地面反射（纳秒）
SURFACE_TOL_NS = 0.35

SCAN_BYTES = SCAN_LEN * 2       # 每道字节(int16)
BUFLEN = 0x12000                # 一次读取的缓冲区(18 道)
WHEEL_MM = 565.5                # 测距轮周长
PPR = 500                       # 编码器线数
# 编码器方向：推车前进时里程应增大。若相反，把这个设成 True（或用界面按钮）
ENCODER_INVERT = False

MM_PER_PULSE = WHEEL_MM / PPR   # 1.131 mm

# 表面反射搜索窗（可被 settings.json 覆盖）
PEAK_LO, PEAK_HI = 120, 1200

# ---------------- 运行期可覆盖的设备参数 ----------------
PORT = "COM4"
RADAR_IP = "192.168.1.3"
RADAR_PORT = 5000
BAUD = 115200


def app_base_dir():
    """程序所在目录（打包后是 exe 目录，源码运行时是本文件上级）"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


BASE_DIR = app_base_dir()
SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")
MATERIAL_DIR = os.path.join(BASE_DIR, "materials")
LOG_DIR = os.path.join(BASE_DIR, "logs")
DEFAULT_DIR = os.path.join(os.path.expanduser("~"), "Desktop", "GPR_data")


# ---------------- 设置 ----------------
def load_settings():
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        return {}


def save_settings(d, path=None):
    """原子写入，失败保留上一次设置。"""
    try:
        atomic_json(path or SETTINGS_FILE, d)
        return True
    except (OSError, TypeError, ValueError):
        return False


def atomic_json(path, data, *, replace=True):
    import tempfile
    with tempfile.NamedTemporaryFile(dir=os.path.dirname(os.path.abspath(path)),
                                     delete=False, mode="w", encoding="utf-8") as f:
        tmp = f.name
        try:
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            if replace:
                os.replace(tmp, path)
            elif os.name == "nt":
                os.rename(tmp, path)
            else:
                os.link(tmp, path)
        finally:
            f.close()
            if os.path.exists(tmp):
                os.unlink(tmp)


def apply_settings(s):
    """把 settings 里的设备参数写入模块全局，返回实际生效的项"""
    global PORT, RADAR_IP, RADAR_PORT, PEAK_LO, PEAK_HI, ENCODER_INVERT, \
        SURFACE_TIME_NS, RADAR_BACKEND
    applied = {}
    try:
        if s.get("com_port"):
            PORT = str(s["com_port"]).strip()
            applied["com_port"] = PORT
        if s.get("radar_ip"):
            RADAR_IP = str(s["radar_ip"]).strip()
            applied["radar_ip"] = RADAR_IP
        if s.get("radar_port"):
            RADAR_PORT = int(s["radar_port"])
            applied["radar_port"] = RADAR_PORT
        if s.get("surface_time_ns") is not None:
            SURFACE_TIME_NS = float(s["surface_time_ns"])
            applied["surface_time_ns"] = SURFACE_TIME_NS
        if s.get("radar_backend"):
            RADAR_BACKEND = str(s["radar_backend"]).strip().lower()
            applied["radar_backend"] = RADAR_BACKEND
        if "encoder_invert" in s:
            ENCODER_INVERT = bool(s["encoder_invert"])
            applied["encoder_invert"] = ENCODER_INVERT
        lo, hi = s.get("peak_lo"), s.get("peak_hi")
        if lo is not None and hi is not None:
            lo, hi = int(lo), int(hi)
            if 0 <= lo < hi <= SCAN_LEN:
                PEAK_LO, PEAK_HI = lo, hi
                applied["peak"] = (lo, hi)
    except Exception:
        pass
    return applied


# ---------------- 材料参数 ----------------
MATERIAL_FIELDS = [
    ("name", "材料名称", "Name", "新建材料", ""),
    ("kind", "类型", "Type", "沥青", ""),
    ("eps_s", "集料介电常数", "Aggregate er", "6.5", ""),
    ("Gmm", "最大理论密度", "Gmm", "2.45", "g/cm3"),
    ("Pb", "油石比", "Binder %", "5.0", "%"),
    ("Gsb", "集料毛体积密度", "Gsb", "2.70", "g/cm3"),
    ("Gb", "沥青密度", "Gb", "1.03", "g/cm3"),
    ("eps_override", "指定介电常数(可空)", "Override er", "", ""),
    ("note", "备注", "Note", "", ""),
]


def safe_filename(name):
    s = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", (name or "").strip())
    s = s.strip(" .")
    return s or "material"


def load_materials(material_dir=None):
    d = material_dir or MATERIAL_DIR
    out = []
    try:
        os.makedirs(d, exist_ok=True)
        for fn in sorted(os.listdir(d)):
            if not fn.lower().endswith(".json"):
                continue
            try:
                with open(os.path.join(d, fn), "r", encoding="utf-8") as f:
                    obj = json.load(f)
                if isinstance(obj, dict):
                    obj["_file"] = fn
                    out.append(obj)
            except Exception:
                continue
    except Exception:
        pass
    return out


def _material_file(fn):
    return (isinstance(fn, str) and fn.lower().endswith(".json")
            and fn == os.path.basename(fn) and fn == safe_filename(fn)
            and not fn.startswith("."))


def save_material(obj, material_dir=None):
    """按 name 落盘；改名时删除旧文件。返回写入路径"""
    d = material_dir or MATERIAL_DIR
    os.makedirs(d, exist_ok=True)
    name = (obj.get("name") or "material").strip() or "material"
    fn = safe_filename(name) + ".json"
    path = os.path.join(d, fn)
    old = obj.get("_file")
    payload = {k: v for k, v in obj.items() if not k.startswith("_")}
    payload["name"] = name
    from .archive import _validate_name
    _validate_name(fn)
    same = (_material_file(old) and os.path.normcase(old) == os.path.normcase(fn))
    if not same and os.path.lexists(path):
        raise FileExistsError("材料同名，请更换名称 / Material already exists")
    atomic_json(path, payload, replace=same)
    if _material_file(old) and not same:
        try:
            os.remove(os.path.join(d, old))
        except FileNotFoundError:
            pass
    obj["_file"] = fn
    return path


def delete_material(obj, material_dir=None):
    d = material_dir or MATERIAL_DIR
    fn = obj.get("_file")
    if not _material_file(fn):
        return False
    try:
        os.remove(os.path.join(d, fn))
        return True
    except OSError:
        return False


# ---------------- 杂项 ----------------
def sha256(path):
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return None


def find_ini():
    """按与 DLL 相同的优先级查找 RadarParam.ini（打包后在 _MEIPASS 里）"""
    cands = []
    mp = getattr(sys, "_MEIPASS", None)
    if mp:
        cands.append(mp)
    cands += [BASE_DIR, os.path.join(BASE_DIR, "vendor")]
    for d in cands:
        p = os.path.join(d, "RadarParam.ini")
        if os.path.exists(p):
            return p
    return os.path.join(BASE_DIR, "RadarParam.ini")


def read_time_windows(ini_path, default=(12.0, 12.0)):
    """按通道读时窗：返回 [ch0, ch1]

    RadarParam.ini 里 [Chan1Param] 对应通道0，[Chan2Param] 对应通道1，
    实测两者可以不同（例如 12 ns 与 40 ns）。
    """
    out = [float(default[0]), float(default[1])]
    if not ini_path or not os.path.exists(ini_path):
        return out
    for enc in ("gbk", "utf-8", "latin-1"):
        try:
            section = -1
            with open(ini_path, "r", encoding=enc) as f:
                for line in f:
                    s = line.strip()
                    low = s.lower()
                    if low.startswith("[chan1param]"):
                        section = 0
                        continue
                    if low.startswith("[chan2param]"):
                        section = 1
                        continue
                    if s.startswith("[") and s.endswith("]"):
                        section = -1
                        continue
                    if section in (0, 1) and low.startswith("timewindow"):
                        try:
                            out[section] = float(s.split("=", 1)[1].strip())
                        except (IndexError, ValueError):
                            pass
            return out
        except Exception:
            continue
    return out


def read_time_window_ns(ini_path, default=12.0):
    """兼容旧接口：返回通道0的时窗"""
    for enc in ("gbk", "utf-8", "latin-1"):
        try:
            with open(ini_path, "r", encoding=enc) as f:
                for line in f:
                    s = line.strip()
                    if s.lower().startswith("timewindow"):
                        return float(s.split("=", 1)[1].strip())
        except FileNotFoundError:
            return default
        except Exception:
            continue
    return default


def surface_time_ns():
    """地面反射的双程时间（ns）：优先用实测值，否则按高度算"""
    if float(SURFACE_TIME_NS) > 0:
        return float(SURFACE_TIME_NS)
    return 2.0 * float(ANTENNA_HEIGHT_M) / 0.3


def surface_sample_range(tw_ns, scan_len=None):
    """把理论时间换成采样点范围 (lo, hi)，用于限定搜索区间"""
    n = int(scan_len or SCAN_LEN)
    tw = max(0.1, float(tw_ns))
    t0 = surface_time_ns()
    tol = float(SURFACE_TOL_NS)
    lo = int(max(0, (t0 - tol) / tw * n))
    hi = int(min(n, (t0 + tol) / tw * n))
    if hi - lo < 8:
        mid = int(t0 / tw * n)
        lo, hi = max(0, mid - 4), min(n, mid + 4)
    return lo, hi
