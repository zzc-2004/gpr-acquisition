"""SEG-Y rev1 大端定长 int16。时轴必须结合文本头及导出清单读取。

项目导出保留旧版整数头值（按皮秒取整，最小为 1，支持手动覆盖），
这是私有约定。真实采样间隔按每通道时窗除以采样点数计算，以 ns 记入文本头。
直接调用 write_segy 仍接受 ns。道头偏移距为沿线里程 mm。
"""

import math
import os
import re
import struct
import tempfile

import numpy as np

from . import config
from .segy_quality import TraceSource, export_folder, read_tracks, verify_manifest

__all__ = [
    "distance_for_traces",
    "export_folder",
    "load_tracks",
    "read_segy",
    "verify_manifest",
    "write_segy",
]

TEXT_HDR_LEN = 3200
BIN_HDR_LEN = 400
TRC_HDR_LEN = 240

FMT_INT16 = 3

# trace header 字段偏移（0 基）
TH_SEQ_LINE = 0  # 1-4   道序号（测线内）
TH_SEQ_FILE = 4  # 5-8   道序号（文件内）
TH_CDP = 20  # 21-24
TH_TRACE_ID = 28  # 29-30 道识别码
TH_OFFSET = 36  # 37-40 偏移距（这里存里程 mm）
TH_DELAY = 108  # 109-112 记录延迟
TH_NS = 114  # 115-116 采样点数
TH_DT = 116  # 117-118 采样间隔


def _text_header(lines):
    """构造 3200 字节文本头：40 行 x 80 字符"""
    out = []
    for i in range(40):
        s = lines[i] if i < len(lines) else ""
        s = str(s).encode("ascii", "replace").decode("ascii")
        out.append((f"C{i + 1:02d} " + s)[:80].ljust(80, " "))
    return "".join(out).encode("ascii", "replace")


def _binary_header(nsamples, dt_ns, format_code=FMT_INT16, revision=0x0100):
    buf = bytearray(BIN_HDR_LEN)
    struct.pack_into(">i", buf, 0, 1)  # 3201 job id
    struct.pack_into(">i", buf, 4, 1)  # 3205 line number
    struct.pack_into(">i", buf, 8, 1)  # 3209 reel number
    struct.pack_into(">h", buf, 12, 1)  # 3213 traces per ensemble
    struct.pack_into(">h", buf, 16, int(dt_ns))  # 3217 sample interval
    struct.pack_into(">h", buf, 18, int(dt_ns))  # 3219 original
    struct.pack_into(">h", buf, 20, int(nsamples))  # 3221 samples per trace
    struct.pack_into(">h", buf, 22, int(nsamples))  # 3223 original
    struct.pack_into(">h", buf, 24, format_code)  # 3225 data format
    struct.pack_into(">h", buf, 26, 1)  # 3227 ensemble fold
    struct.pack_into(">h", buf, 28, 1)  # 3229 sorting: as recorded
    struct.pack_into(">h", buf, 30, 1)  # 3231 vertical sum
    struct.pack_into(">h", buf, 52, 1)  # 3253 measurement system: meters
    struct.pack_into(">h", buf, 300, revision)  # 3501-3502 SEG-Y revision
    struct.pack_into(">h", buf, 302, 1)  # fixed-length traces
    return bytes(buf)


def load_tracks(folder, channel=0):
    """读指定通道有效的 (写入道数, 里程 mm)，默认仍为 CH0。"""
    return read_tracks(folder, channel)[0]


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


def _emit_records(stream, data, field, distances):
    """小批次转换字节序和头字段。内存开销与总道数无关。"""
    count, ns = data.shape
    record = np.dtype(
        {
            "names": ["line", "file", "cdp", "id", "stack", "offset", "ns", "dt", "samples"],
            "formats": [">i4", ">i4", ">i4", ">i2", ">i2", ">i4", ">i2", ">i2", (">i2", ns)],
            "offsets": [
                TH_SEQ_LINE,
                TH_SEQ_FILE,
                TH_CDP,
                TH_TRACE_ID,
                30,
                TH_OFFSET,
                TH_NS,
                TH_DT,
                TRC_HDR_LEN,
            ],
        }
    )
    block = max(1, 2_097_152 // record.itemsize)
    for start in range(0, count, block):
        stop = min(start + block, count)
        rows = np.zeros(stop - start, dtype=record)
        rows["line"] = rows["file"] = rows["cdp"] = np.arange(start + 1, stop + 1)
        rows["id"] = rows["stack"] = 1
        rows["ns"], rows["dt"] = ns, field
        if distances is not None:
            rows["offset"] = distances[start:stop]
        values = data[start:stop]
        if values.dtype != np.int16:
            if not np.isfinite(values).all():
                raise ValueError("Non-finite radar samples")
            values = np.clip(values, -32768, 32767)
        rows["samples"] = values
        stream.write(rows.tobytes())


def write_segy(
    path, traces, dt_ns, channel=0, distances_mm=None, extra_lines=None, dt_field=None, *, field_unit=None
):
    """单文件原子写入并返回道数。dt_ns 是真实间隔，dt_field 只覆盖整数头。"""
    if not isinstance(traces, TraceSource):
        traces = np.asarray(traces)
    if traces.ndim != 2 or traces.dtype.kind not in "iuf":
        raise ValueError("traces 必须是二维实数数组 (道数 x 采样点数)")
    n_tr, ns = traces.shape
    if not (0 < n_tr <= 2**31 - 1 and 0 < ns <= 32767):
        raise ValueError("没有数据或采样点数超出支持范围")
    dt_ns = float(dt_ns)
    if not math.isfinite(dt_ns) or dt_ns <= 0:
        raise ValueError("Invalid sample interval")
    if field_unit is None:
        field_unit = "NANOSECONDS" if dt_field is None else "MANUAL"
    if field_unit not in {"NANOSECONDS", "PICOSECONDS", "MANUAL"}:
        raise ValueError("Invalid header unit")
    if dt_field is None:
        dt_field = max(1, round(dt_ns))
    if not 1 <= int(dt_field) <= 32767 or int(dt_field) != float(dt_field):
        raise ValueError("dt_field must be an integer in 1..32767")
    if distances_mm is not None:
        distances_mm = np.asarray(distances_mm, dtype=np.float64)
        if (
            distances_mm.shape != (n_tr,)
            or not np.isfinite(distances_mm).all()
            or distances_mm.min() < -(2**31)
            or distances_mm.max() >= 2**31
        ):
            raise ValueError("Invalid trace distances")
    head = [
        f"GPR ACQUISITION ASSISTANT {config.APP_VERSION}",
        f"CHANNEL: CH{int(channel)}",
        f"SAMPLES PER TRACE: {ns}",
        f"TRUE SAMPLE INTERVAL: {dt_ns:.17g} NANOSECONDS",
        "DATA FORMAT: 3 = 2-BYTE INTEGER (int16, big-endian)",
        "TRACE OFFSET FIELD (BYTES 37-40) = DISTANCE ALONG LINE, UNIT: MILLIMETER",
        "BYTE ORDER: BIG-ENDIAN",
        f"HEADER DT: {int(dt_field)}  UNIT: {field_unit}  (PRIVATE, NOT MICROSECONDS)",
    ]
    if extra_lines:
        head.extend(extra_lines)

    partial = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=os.path.dirname(os.path.abspath(path)), prefix=".gpr-", suffix=".part", delete=False
        ) as tmp:
            partial = tmp.name
            tmp.write(_text_header(head))
            tmp.write(_binary_header(ns, dt_field))
            _emit_records(tmp, traces, dt_field, distances_mm)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(partial, path)
        partial = None
    finally:
        if partial and os.path.exists(partial):
            os.unlink(partial)
    return n_tr


def read_segy(path):
    """最小 SEG-Y 读取器，返回 (元信息, 二维 int16 数组)"""
    with open(path, "rb") as f:
        raw = f.read()
    if len(raw) < TEXT_HDR_LEN + BIN_HDR_LEN:
        raise ValueError("文件太短，不是 SEG-Y")
    bin_hdr = raw[TEXT_HDR_LEN : TEXT_HDR_LEN + BIN_HDR_LEN]
    dt = struct.unpack_from(">h", bin_hdr, 16)[0]
    ns = struct.unpack_from(">h", bin_hdr, 20)[0]
    fmt = struct.unpack_from(">h", bin_hdr, 24)[0]
    if fmt != FMT_INT16:
        raise ValueError(f"只支持 int16 (格式码 3)，实际 {fmt}")
    if ns <= 0:
        raise ValueError(f"采样点数非法: {ns}")

    rec = TRC_HDR_LEN + ns * 2
    body = raw[TEXT_HDR_LEN + BIN_HDR_LEN :]
    n_tr = len(body) // rec
    if not n_tr or len(body) % rec:
        raise ValueError("数据区长度不是整道数")
    data = np.zeros((n_tr, ns), dtype=np.int16)
    dists = np.zeros(n_tr, dtype=np.int64)
    for i in range(n_tr):
        off = i * rec
        th = body[off : off + TRC_HDR_LEN]
        dists[i] = struct.unpack_from(">i", th, TH_OFFSET)[0]
        trc_ns = struct.unpack_from(">h", th, TH_NS)[0]
        if trc_ns != ns:
            raise ValueError(f"第 {i + 1} 道采样点数不一致 ({trc_ns} != {ns})")
        if struct.unpack_from(">h", th, TH_DT)[0] != dt:
            raise ValueError(f"第 {i + 1} 道采样间隔不一致")
        data[i] = np.frombuffer(body[off + TRC_HDR_LEN : off + rec], dtype=">i2")

    text = raw[:TEXT_HDR_LEN].decode("ascii", "replace")
    match = re.search(r"TRUE SAMPLE INTERVAL: ([0-9.eE+-]+) NANOSECONDS", text)
    origin = re.search(r"TIME ORIGIN: ([0-9.eE+-]+) NANOSECONDS", text)
    unit = re.search(r"HEADER DT: [0-9]+  UNIT: ([A-Z]+)", text)
    # dt_ns 为旧 API 返回的整数头字段，不能将其作为真实物理采样间隔。
    meta = {
        "dt_ns": dt,
        "dt_field": dt,
        "dt_field_unit": unit.group(1) if unit else "UNKNOWN",
        "sample_interval_ns": float(match.group(1)) if match else None,
        "time_origin_ns": float(origin.group(1)) if origin else None,
        "nsamples": ns,
        "n_traces": n_tr,
        "format": fmt,
        "distances_mm": dists,
        "text": text,
    }
    return meta, data
