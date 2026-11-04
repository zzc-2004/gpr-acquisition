# -*- coding: utf-8 -*-
"""SEG-Y 导出（rev1，大端，int16）

说明
----
SEG-Y 的"采样间隔"字段单位是**微秒**且为 16 位整数。探地雷达的采样间隔通常在
皮秒~纳秒量级（12 ns / 2048 点 = 5.86 ps），整数微秒存不下。

因此本实现按 GPR 领域惯例：
  * 二进制头 / 道头的采样间隔字段**存纳秒(ns)**，取整
  * 在 3200 字节文本头里显式写明 "SAMPLE INTERVAL UNIT: NANOSECONDS"
ReflexW / RADAN 等软件导入 GPR 数据时通常按此约定处理。

里程放在道头的 offset 字段（字节 37-40），单位 **毫米**，同样在文本头注明。
"""
import csv
import os
import struct

import numpy as np

from . import config

TEXT_HDR_LEN = 3200
BIN_HDR_LEN = 400
TRC_HDR_LEN = 240

FMT_INT16 = 3

# trace header 字段偏移（0 基）
TH_SEQ_LINE = 0        # 1-4   道序号（测线内）
TH_SEQ_FILE = 4        # 5-8   道序号（文件内）
TH_CDP = 20            # 21-24
TH_TRACE_ID = 28       # 29-30 道识别码
TH_OFFSET = 36         # 37-40 偏移距（这里存里程 mm）
TH_DELAY = 108         # 109-112 记录延迟
TH_NS = 114            # 115-116 采样点数
TH_DT = 116            # 117-118 采样间隔


def _text_header(lines):
    """构造 3200 字节文本头：40 行 x 80 字符"""
    out = []
    for i in range(40):
        s = lines[i] if i < len(lines) else ""
        s = str(s).encode("ascii", "replace").decode("ascii")
        out.append(("C%02d " % (i + 1) + s)[:80].ljust(80, " "))
    return "".join(out).encode("ascii", "replace")


def _binary_header(nsamples, dt_ns, format_code=FMT_INT16, revision=0x0100):
    buf = bytearray(BIN_HDR_LEN)
    struct.pack_into(">i", buf, 0, 1)          # 3201 job id
    struct.pack_into(">i", buf, 4, 1)          # 3205 line number
    struct.pack_into(">i", buf, 8, 1)          # 3209 reel number
    struct.pack_into(">h", buf, 12, 1)         # 3213 traces per ensemble
    struct.pack_into(">h", buf, 16, int(dt_ns))    # 3217 sample interval
    struct.pack_into(">h", buf, 18, int(dt_ns))    # 3219 original
    struct.pack_into(">h", buf, 20, int(nsamples))  # 3221 samples per trace
    struct.pack_into(">h", buf, 22, int(nsamples))  # 3223 original
    struct.pack_into(">h", buf, 24, format_code)    # 3225 data format
    struct.pack_into(">h", buf, 26, 1)         # 3227 ensemble fold
    struct.pack_into(">h", buf, 28, 1)         # 3229 sorting: as recorded
    struct.pack_into(">h", buf, 30, 1)         # 3231 vertical sum
    struct.pack_into(">h", buf, 52, 1)         # 3253 measurement system: meters
    struct.pack_into(">h", buf, 300, revision)  # 3501-3502 SEG-Y revision
    return bytes(buf)


def _trace_header(seq, nsamples, dt_ns, distance_mm):
    buf = bytearray(TRC_HDR_LEN)
    struct.pack_into(">i", buf, TH_SEQ_LINE, seq)
    struct.pack_into(">i", buf, TH_SEQ_FILE, seq)
    struct.pack_into(">i", buf, TH_CDP, seq)
    struct.pack_into(">h", buf, TH_TRACE_ID, 1)         # 1 = seismic data
    struct.pack_into(">h", buf, 30, 1)                  # data use: production
    struct.pack_into(">i", buf, TH_OFFSET, int(distance_mm or 0))
    struct.pack_into(">h", buf, TH_NS, int(nsamples))
    struct.pack_into(">h", buf, TH_DT, int(dt_ns))
    return bytes(buf)


def load_tracks(folder):
    """读 track.csv，返回 [(written_ch0, distance_mm)]"""
    path = os.path.join(folder, "track.csv")
    pts = []
    if not os.path.exists(path):
        return pts
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                try:
                    w = int(row.get("written_ch0") or 0)
                    d = float(row.get("distance_mm") or 0.0)
                except (TypeError, ValueError):
                    continue
                if w > 0:
                    pts.append((w, d))
    except Exception:
        return []
    pts.sort()
    return pts


def distance_for_traces(pts, n_traces):
    """把 (道数, 里程) 采样点线性插值成每道的里程(mm)"""
    out = np.zeros(n_traces, dtype=np.float64)
    if not pts or n_traces <= 0:
        return out
    xs = np.array([p[0] for p in pts], dtype=np.float64)
    ys = np.array([p[1] for p in pts], dtype=np.float64)
    idx = np.arange(1, n_traces + 1, dtype=np.float64)
    out = np.interp(idx, xs, ys, left=ys[0], right=ys[-1])
    return out


def write_segy(path, traces, dt_ns, channel=0, distances_mm=None,
               extra_lines=None, dt_field=None):
    """把 (道数 x 采样点) 的 int16 数组写成 SEG-Y

    返回写入的道数
    """
    if not isinstance(traces, np.ndarray):
        traces = np.asarray(traces)
    if traces.ndim != 2:
        raise ValueError("traces 必须是二维数组 (道数 x 采样点数)")
    n_tr, ns = traces.shape
    dt_ns = max(1, int(round(dt_ns)))
    # dt_field: 实际写进头里的整数。默认等于 dt_ns；
    # 某些软件按微秒解析时可以把这里改成 1 之类的值，真实时窗看文本头。
    if dt_field is None:
        dt_field = dt_ns
    dt_field = max(1, int(dt_field))
    if n_tr == 0:
        raise ValueError("没有数据可导出")
    if traces.dtype != np.int16:
        traces = np.clip(traces, -32768, 32767).astype(np.int16)

    head = [
        "GPR ACQUISITION ASSISTANT %s" % getattr(config, "APP_VERSION", "1.0.0"),
        "CHANNEL: CH%d" % int(channel),
        "SAMPLES PER TRACE: %d" % ns,
        "SAMPLE INTERVAL: %d ns per sample (header field = %d)  UNIT: NANOSECONDS"
        % (int(dt_ns), int(dt_field)),
        "DATA FORMAT: 3 = 2-BYTE INTEGER (int16, big-endian)",
        "TRACE OFFSET FIELD (BYTES 37-40) = DISTANCE ALONG LINE, UNIT: MILLIMETER",
        "BYTE ORDER: BIG-ENDIAN",
        "",
    ]
    if extra_lines:
        head.extend(extra_lines)

    with open(path, "wb") as f:
        f.write(_text_header(head))
        f.write(_binary_header(ns, dt_field))
        for i in range(n_tr):
            d = int(distances_mm[i]) if distances_mm is not None and i < len(distances_mm) else 0
            f.write(_trace_header(i + 1, ns, dt_field, d))
            f.write(traces[i].astype(">i2", copy=False).tobytes())
    return n_tr


# ---------------- 读取（用于自测与第三方校验） ----------------
def read_segy(path):
    """最小 SEG-Y 读取器，返回 (元信息, 二维 int16 数组)"""
    with open(path, "rb") as f:
        raw = f.read()
    if len(raw) < TEXT_HDR_LEN + BIN_HDR_LEN:
        raise ValueError("文件太短，不是 SEG-Y")
    bin_hdr = raw[TEXT_HDR_LEN:TEXT_HDR_LEN + BIN_HDR_LEN]
    dt = struct.unpack_from(">h", bin_hdr, 16)[0]
    ns = struct.unpack_from(">h", bin_hdr, 20)[0]
    fmt = struct.unpack_from(">h", bin_hdr, 24)[0]
    if fmt != FMT_INT16:
        raise ValueError("只支持 int16 (格式码 3)，实际 %d" % fmt)
    if ns <= 0:
        raise ValueError("采样点数非法: %d" % ns)

    rec = TRC_HDR_LEN + ns * 2
    body = raw[TEXT_HDR_LEN + BIN_HDR_LEN:]
    n_tr = len(body) // rec
    if len(body) % rec:
        raise ValueError("数据区长度不是整道数")
    data = np.zeros((n_tr, ns), dtype=np.int16)
    dists = np.zeros(n_tr, dtype=np.int64)
    for i in range(n_tr):
        off = i * rec
        th = body[off:off + TRC_HDR_LEN]
        dists[i] = struct.unpack_from(">i", th, TH_OFFSET)[0]
        trc_ns = struct.unpack_from(">h", th, TH_NS)[0]
        if trc_ns != ns:
            raise ValueError("第 %d 道采样点数不一致 (%d != %d)" % (i + 1, trc_ns, ns))
        data[i] = np.frombuffer(body[off + TRC_HDR_LEN: off + rec], dtype=">i2")
    meta = {"dt_ns": dt, "nsamples": ns, "n_traces": n_tr,
            "format": fmt, "distances_mm": dists,
            "text": raw[:TEXT_HDR_LEN].decode("ascii", "replace")}
    return meta, data


# ---------------- 目录导出 ----------------
def export_folder(folder, out_dir=None, dt_ns=None, channels=(0, 1),
                  dt_field=None):
    """导出一个采集目录的所有通道，返回 [(通道, 路径, 道数)]"""
    meta_path = os.path.join(folder, "meta.json")
    if not os.path.exists(meta_path):
        raise ValueError("目录里没有 meta.json，不是本程序的采集目录")
    import json
    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f)

    ns = int(meta.get("scan_len") or config.SCAN_LEN)

    # 时窗：优先用采集时写进 meta 的值，其次读 ini，最后退回默认
    tws = meta.get("time_window_ns")
    if isinstance(tws, (int, float)):
        tws = [float(tws), float(tws)]
    elif isinstance(tws, (list, tuple)) and len(tws) >= 2:
        tws = [float(tws[0]), float(tws[1])]
    else:
        tws = config.read_time_windows(config.find_ini())

    tracks = load_tracks(folder)
    out_dir = out_dir or folder
    results = []
    for ch in channels:
        bin_path = os.path.join(folder, "radar_ch%d.bin" % ch)
        if not os.path.exists(bin_path):
            continue
        size = os.path.getsize(bin_path)
        n_tr = size // (ns * 2)
        if n_tr <= 0:
            continue
        # 用 memmap 而不是 fromfile：几个 GB 的数据也不会一次性占满内存
        traces = np.memmap(bin_path, dtype="<i2", mode="r", shape=(n_tr, ns))
        dists = distance_for_traces(tracks, n_tr)
        out = os.path.join(out_dir, "gpr_ch%d.segy" % ch)
        if os.path.exists(out):
            # 不静默覆盖：加序号
            k = 2
            while True:
                cand = os.path.join(out_dir, "gpr_ch%d_%d.segy" % (ch, k))
                if not os.path.exists(cand):
                    out = cand
                    break
                k += 1
        if dt_ns is None:
            this_dt = max(1, int(round(tws[ch] * 1000.0 / ns)))
        else:
            this_dt = int(dt_ns)
        n = write_segy(out, traces, this_dt, channel=ch, distances_mm=dists,
                       dt_field=dt_field,
                       extra_lines=["SOURCE DIR: %s" % os.path.basename(folder),
                                    "TRACES: %d" % traces.shape[0]])
        results.append((ch, out, n))
    if not results:
        raise ValueError("目录里没有可导出的 radar_ch*.bin")
    return results
