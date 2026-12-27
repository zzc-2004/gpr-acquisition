"""Capture transaction, read-only survey audit and non-destructive recovery.

The hot path does not scan previous data. A durable layout record is written
before the first batch. Only user-requested audits stream the whole CSV index
and verify checksums for recovered data.
"""
import csv
import hashlib
import json
import math
import os
import stat
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from . import archive, config
from .i18n import T

_PENDING = ".gpr-pending.json"
_RAW = ("radar_ch0.bin", "radar_ch1.bin")
_INDEX = "radar_index.csv"
_FILES = (*_RAW, "meta.json", _PENDING, "meta.json.tmp", _INDEX, "track.csv", "encoder_raw.csv")
_HEADER = ("channel", "batch_seq", "t_wall_s", "t_rec_s", "segment",
           "scans_in_batch", "file_scan_start", "file_byte_offset")
_MAX_JSON = 2 * 1024 * 1024
_BLOCK = 1024 * 1024


def check_batch(ch, data, scans, scan_bytes):
    """Reject a corrupt batch before it can be counted, displayed or appended."""
    size = 0 if data is None else len(data)
    if (ch not in (0, 1) or type(scans) is not int or scans < 0
            or scan_bytes <= 0 or size != scans * scan_bytes):
        raise ValueError(f"CH{ch} " + T("雷达帧不完整", "Invalid trace batch")
                         + f" ({size} B, {scans} × {scan_bytes} B)")


def write_batch(stream, data):
    written = stream.write(data)
    if written != len(data):
        raise OSError(T("数据未全部写入", "Short radar write") + f" ({written}/{len(data)} B)")
    stream.flush()


def _publish_json(path, data):
    """Write and sync before publishing. Never replace another session's file."""
    payload = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    if len(payload) > _MAX_JSON:
        raise ValueError(T("元数据过大", "Metadata too large"))
    staged = None
    try:
        with NamedTemporaryFile(prefix=".gpr-meta-", dir=path.parent, delete=False) as temp:
            staged = Path(temp.name)
            write_batch(temp, payload)
            os.fsync(temp.fileno())
        if os.name == "nt":
            staged.rename(path)  # Windows fails on collision.
            staged = None
        else:
            os.link(staged, path)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def _json(path):
    with path.open("rb") as src:
        data = src.read(_MAX_JSON + 1)
    if len(data) > _MAX_JSON:
        raise ValueError(T("元数据过大", "Metadata too large"))
    obj = json.loads(data.decode("utf-8-sig"))
    if not isinstance(obj, dict):
        raise TypeError(T("元数据应为对象", "Expected a metadata object"))
    return obj


def _layout(meta, *, legacy=False):
    ns = meta.get("scan_len", config.SCAN_LEN if legacy else None)
    if legacy and isinstance(ns, str) and ns.isascii() and ns.isdecimal():
        ns = int(ns)
    if (type(ns) is not int or not 0 < ns <= 65535
            or meta.get("dtype", "<i2") not in ("<i2", "int16", "int16_le")
            or meta.get("bytes_per_scan", ns * 2) != ns * 2):
        raise ValueError(T("道长、数据类型或每道字节数无效，无法确定帧边界。",
                           "Cannot establish trace boundaries. Check scan_len, dtype and bytes_per_scan."))
    return ns


def _snapshot(folder):
    """Only regular files, no linked survey components or implicit recursion."""
    result = {}
    for name in _FILES:
        path = folder / name
        try:
            if not stat.S_ISREG(archive._mode(path)):
                raise ValueError(T("采集文件类型无效 ", "Invalid capture file ") + name)
            st = path.lstat()
        except FileNotFoundError:
            continue
        result[name] = [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]
    return result


def _unchanged(folder, snapshot):
    if archive._path(folder) != folder or _snapshot(folder) != snapshot:
        raise ValueError(T("检查期间文件有变化，请停止采集后重试。",
                           "Files changed. Stop acquisition and check again."))


def begin_capture(folder, scan_len, n_channels, version, *, context=None):
    folder = archive._path(folder)
    if not folder.is_dir() or _snapshot(folder):
        raise FileExistsError(T("该目录已有采集数据，请使用新目录。", "Choose a fresh survey directory."))
    if n_channels not in (1, 2):
        raise ValueError(T("无效通道数", "Invalid channel count"))
    meta = {
        "app": "GPR Acquisition Assistant", "app_version": version,
        "started_at_wall": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "scan_len": scan_len, "bytes_per_scan": 2 * scan_len, "dtype": "<i2",
        "channel_count": n_channels, "status": "recording",
    }
    for key in ("time_window_ns", "calibration"):
        if context and key in context:
            meta[key] = context[key]
    _layout(meta)
    _publish_json(folder / _PENDING, meta)


def _channels(meta, files, ns, issues):
    out = []
    for ch, name in enumerate(_RAW):
        size = files[name][2] if name in files else 0
        count, tail = divmod(size, ns * 2)
        if tail:
            issues.append(f"CH{ch} " + T("末尾残留字节 ", "Partial trailing bytes ") + str(tail))
        if meta.get("channel_count") in (1, 2) and ch < meta["channel_count"] and not count:
            issues.append(f"CH{ch} " + T("预期通道无完整道", "Expected channel has no complete traces"))
        for key in ("scans_written", "bytes_written", "bytes_expected", "bytes_on_disk"):
            if key not in meta:
                continue
            values = meta[key]
            expected = count if key == "scans_written" else size
            if (not isinstance(values, list) or len(values) > 2 or not values
                    or (ch >= len(values) and expected)
                    or (ch < len(values) and (type(values[ch]) is not int or values[ch] != expected))):
                issues.append(f"CH{ch} {key} " + T("与文件不符", "does not match disk"))
        out.append({"channel": ch, "file": name, "bytes": size, "traces": count, "tail_bytes": tail})
    if not any(c["traces"] for c in out):
        issues.append(T("没有完整雷达道", "No complete traces"))
    return out


def finish_capture(folder, meta):
    """Commit a durable status. Does not turn a clean stop into a clean data claim."""
    folder = archive._path(folder)
    files = _snapshot(folder)
    pending = _json(folder / _PENDING)
    ns = _layout(pending)
    if ns != _layout(meta):
        raise ValueError(T("采集时道长已改变，请检查项目。", "Trace length changed during acquisition."))
    entry = dict(meta, channel_count=pending["channel_count"])
    issues = []
    _channels(entry, files, ns, issues)
    if _INDEX not in files or not files[_INDEX][2]:
        issues.append(T("缺少批次索引", "Missing batch index"))
    if entry.get("error") or entry.get("status") == "error":
        entry["status"] = "error"
    elif issues or entry.get("track_error") or entry.get("status") != "complete":
        entry["status"] = "partial"
    entry["capture_issues"] = issues
    _publish_json(folder / "meta.json", entry)
    (folder / _PENDING).unlink()
    return entry["status"]


def _check_index(path, ns, counts):
    """Check both streams independently. Their batch counts need not agree."""
    totals, seq = [0, 0], [0, 0]
    last_segment, last_time = 0, 0.
    with path.open("r", encoding="utf-8-sig", newline="") as src:
        rows = csv.reader(src, strict=True)
        if tuple(next(rows, ())) != _HEADER:
            raise ValueError(T("索引列名不正确", "Invalid index header"))
        for row in rows:
            try:
                ch, batch, wall, rec, seg, n, start, offset = row
                ch, batch, seg, n, start, offset = map(int, (ch, batch, seg, n, start, offset))
                wall, rec = float(wall), float(rec)
                if (ch not in (0, 1) or batch != seq[ch] + 1 or n <= 0
                        or start != totals[ch] or offset != start * ns * 2
                        or start + n > counts[ch] or seg < max(last_segment, 1)
                        or not math.isfinite(wall) or not math.isfinite(rec)
                        or wall < last_time or rec < 0):
                    raise ValueError()
            except (ValueError, OverflowError):
                raise ValueError(T("批次、道号、时间或偏移错误，行 ", "Invalid batch, trace, time or offset at row ")
                                 + str(rows.line_num)) from None
            totals[ch] += n
            seq[ch] = batch
            last_segment, last_time = seg, wall
    if totals != counts:
        raise ValueError(T("索引道数与文件不符", "Indexed trace counts do not match files")
                         + f" {totals} / {counts}")


def _hash(path):
    h = hashlib.sha256()
    with path.open("rb") as src:
        for block in iter(lambda: src.read(_BLOCK), b""):
            h.update(block)
    return h.hexdigest()


def _audit(folder):
    files = _snapshot(folder)
    issues, warnings = [], []
    meta = None
    for name in ("meta.json", _PENDING, "meta.json.tmp"):
        if name not in files:
            continue
        try:
            candidate = _json(folder / name)
            legacy = name == "meta.json" and _PENDING not in files and "meta.json.tmp" not in files
            ns = _layout(candidate, legacy=legacy)
        except (TypeError, ValueError, RecursionError):
            issues.append(name + T(" 无效", " is invalid"))
            continue
        meta = candidate
        if name != "meta.json":
            issues.append(T("未正常完成元数据写入", "Uncommitted metadata"))
        break
    if meta is None:
        raise ValueError(T("无可用的采集元数据。请保留原始文件，核实道长及格式后再处理。",
                           "No usable metadata. Keep originals and verify trace length and format."))
    if "scan_len" not in meta:
        warnings.append(T("旧项目未记录道长，按默认值检查，不支持自动恢复。",
                          "Default trace length assumed for legacy data. Recovery disabled."))
    if _PENDING in files and name == "meta.json":
        issues.append(T("存在未清理的采集标记", "Unresolved capture marker"))
    status = meta.get("status", "legacy")
    if status in ("legacy", "complete") and (meta.get("error") or meta.get("track_error")):
        issues.append(T("元数据中存在采集或轨迹写入错误。", "Metadata records capture or track errors."))
    if status not in ("legacy", "complete", "recovered"):
        issues.append(T("采集未正常完成 ", "Incomplete capture ") + str(status)[:64])
    channels = _channels(meta, files, ns, issues)
    counts = [c["traces"] for c in channels]
    if all(counts) and counts[0] != counts[1]:
        warnings.append(T("两通道道数不同，请按各自索引处理。", "Different channel lengths. Use each channel's own index."))
    index_ok = False
    if _INDEX in files:
        try:
            _check_index(folder / _INDEX, ns, counts)
            index_ok = True
        except (ValueError, csv.Error) as e:
            issues.append(_INDEX + " " + str(e)[:140])
    elif "capture_issues" in meta and status != "recovered":
        issues.append(T("缺少批次索引", "Missing batch index"))
    else:
        warnings.append(T("无批次索引，无法核对各批道号。", "No index. Batch offsets could not be checked."))
    if not meta.get("time_window_ns"):
        warnings.append(T("未记录时窗，请在定量分析前核实。", "Check the missing time window before analysis."))
    digest_ok = True
    if status == "recovered":
        recovery = meta.get("recovery")
        digests = recovery.get("sha256") if isinstance(recovery, dict) else None
        actual = {f: _hash(folder / f) for f in _RAW if f in files}
        digest_ok = digests == actual
        if not digest_ok:
            issues.append(T("恢复副本的校验值不符，请回到源目录重新恢复。",
                            "Checksum mismatch. Recover again from the original survey."))
        warnings.append(T("恢复副本仅保留整道，不保证采集连续性。", "Recovered full traces only. Continuity is unknown."))
    _unchanged(folder, files)
    return meta, files, {
        "ok": not issues, "status": status, "scan_len": ns, "channels": channels,
        "revision": hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
        "issues": issues, "warnings": warnings, "index_ok": index_ok,
        "recoverable": bool(issues and any(counts) and "scan_len" in meta and digest_ok),
    }


def _source(folder, active):
    folder = archive._path(folder)
    archive._protect(active, folder)
    if not folder.name or not folder.is_dir():
        raise ValueError(T("请指定采集目录", "Select a survey directory"))
    return folder


def inspect_capture(folder, *, active=None):
    """JSON-friendly, read-only structural report."""
    return _audit(_source(folder, active))[2]


def require_readable(folder):
    audit = inspect_capture(folder)
    if not audit["ok"]:
        raise ValueError(T("请在数据存储中选择“检查与恢复”。", "Use Check and recover in Library.")
                         + "\n" + "\n".join(audit["issues"][:4]))
    return audit


def _copy_prefix(source, dest, size):
    digest = hashlib.sha256()
    with source.open("rb") as src, dest.open("xb") as out:
        while size:
            block = src.read(min(size, _BLOCK))
            if not block:
                raise OSError(T("源文件提前结束", "Unexpected end of source file"))
            if out.write(block) != len(block):
                raise OSError(T("恢复副本写入不完整", "Short recovery write"))
            size -= len(block)
            digest.update(block)
        out.flush()
        os.fsync(out.fileno())
    return digest.hexdigest()


def recover_capture(folder, *, active=None, expected=None):
    """Publish a new, independently checked copy. Never edit the source data.

    Preserve independent channels; do not synthesise an empty partner or invent
    timestamps. Trajectory files remain with the source because a broken
    acquisition does not establish their correspondence with the retained data.
    """
    folder = _source(folder, active)
    meta, files, report = _audit(folder)
    if expected is not None and report != expected:
        raise ValueError(T("项目状态已变化，请重新检查。", "Survey changed. Inspect it again."))
    if not report["recoverable"]:
        raise ValueError(T("不适合自动恢复，请核对检查结果。", "This survey is not eligible for automatic recovery."))
    with TemporaryDirectory(prefix=".gpr-import-", dir=folder.parent) as tmp:
        stage = Path(tmp) / "survey"
        stage.mkdir()
        hashes, sizes, counts = {}, [], []
        for ch in report["channels"]:
            count, name = ch["traces"], ch["file"]
            size = count * report["scan_len"] * 2
            counts.append(count)
            sizes.append(size)
            if count:
                hashes[name] = _copy_prefix(folder / name, stage / name, size)
        if report["index_ok"]:
            digest = _copy_prefix(folder / _INDEX, stage / _INDEX, files[_INDEX][2])
            if _hash(stage / _INDEX) != digest:
                raise OSError(T("索引复制校验失败。", "Index copy checksum mismatch."))
        safe = {k: meta[k] for k in ("app", "app_version", "started_at_wall", "time_window_ns",
                                     "calibration", "scan_len") if k in meta}
        safe.update(status="recovered", dtype="<i2", scan_len=report["scan_len"],
                    bytes_per_scan=report["scan_len"] * 2,
                    scans_written=counts, bytes_written=sizes, bytes_on_disk=sizes, bytes_expected=sizes,
                    recovery={
                        "source_name": folder.name, "utc": datetime.now(timezone.utc).isoformat(),
                        "source_status": report["status"], "source_issues": report["issues"],
                        "source_channels": report["channels"], "sha256": hashes,
                        "index_preserved": report["index_ok"], "trajectory_preserved": False,
                    })
        _publish_json(stage / "meta.json", safe)
        require_readable(stage)  # Re-read the published bytes and compare SHA-256.
        _unchanged(folder, files)
        return archive._publish(folder.parent, stage, folder.name[:100] + "-recovered", active)
