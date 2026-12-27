"""Batch validation, staging and provenance for GPR SEG-Y project exports."""

import csv
import hashlib
import json
import math
import os
import re
import shutil
import stat
import struct
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from . import config
from .i18n import T


class ExportResults(list):
    """Keep (channel, path, traces) unpacking compatible with pre-2.2 clients."""

    def __init__(self, rows, manifest_path, warnings):
        super().__init__(rows)
        self.manifest_path = str(manifest_path)
        self.warnings = tuple(warnings)


def _snapshot(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (
        not stat.S_ISREG(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError(T("不能使用链接或特殊文件 ", "Not a regular file ") + path.name)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _digest(path):
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def read_tracks(folder, channel, n_traces=None):
    """Use the channel's own counters. A missing counter never borrows CH0 mileage."""
    path = Path(folder) / "track.csv"
    field = f"written_ch{channel}"
    pts = {}
    rejected = 0
    if path.is_file():
        try:
            with path.open(encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    try:
                        k = int(row.get(field, ""))
                        d = float(row.get("distance_mm", ""))
                        valid = str(row.get("enc_valid", "1")).strip().lower()
                        if (
                            k <= 0
                            or n_traces is not None
                            and k > n_traces
                            or not math.isfinite(d)
                            or not -(2**31) <= d < 2**31
                            or valid not in {"1", "true"}
                        ):
                            rejected += 1
                            continue
                        if k in pts:
                            rejected += 1
                        pts[k] = d
                    except (TypeError, ValueError):
                        rejected += 1
        except (csv.Error, UnicodeError) as exc:
            raise ValueError(
                T("无法读取 track.csv，请检查编码与表头", "Invalid track.csv encoding or format")
            ) from exc
    return sorted(pts.items()), rejected


def _integer(value, name):
    try:
        if not isinstance(value, bool) and int(value) == float(value):
            return int(value)
    except (ValueError, TypeError, OverflowError):
        pass
    raise ValueError(T("应为整数 ", "Expected an integer for ") + name)


def _window(meta, ch, warnings):
    value = meta.get("time_window_ns")
    source = "meta.json"
    if value is None:
        source = "ini_or_default"
        value = config.read_time_windows(config.find_ini())
        warnings.append(
            T(
                "项目缺少时窗，已用本机配置或默认值，请核实。",
                "Missing survey window. Check local settings or default.",
            )
        )
    if isinstance(value, (tuple, list)):
        value = value[ch] if ch < len(value) else None
    try:
        window = float(value)
    except (TypeError, ValueError, OverflowError):
        window = 0
    if isinstance(value, bool) or not math.isfinite(window) or window <= 0:
        raise ValueError(T("时窗无效 ", "Invalid time_window_ns ") + f"CH{ch}")
    return window, source


def _plan(meta, snapshots, channels, trim, dt_ns, dt_field, warnings):
    if not isinstance(meta, dict) or meta.get("status") not in (None, "complete", "recovered"):
        raise ValueError(
            T("项目未正常结束，请先检查或恢复。", "Check or recover the incomplete survey first.")
        )
    ns = _integer(meta.get("scan_len", config.SCAN_LEN), "scan_len")
    if not (1 <= ns <= 32767) or _integer(meta.get("bytes_per_scan", ns * 2), "bytes_per_scan") != ns * 2:
        raise ValueError(T("每道采样数或字节数无效", "Invalid scan length or byte count"))
    if "scan_len" not in meta:
        warnings.append(T("未记录每道采样数，使用设备默认值。", "Using default sample count."))
    if meta.get("dtype", "<i2") not in {"<i2", "int16", "int16_le"}:
        raise ValueError(T("仅支持小端 int16 数据", "Only little-endian int16 is supported"))
    if trim and ns != 2048:
        raise ValueError(
            T("裁剪仅适用于 2048 点原始硬件数据。", "Trimming requires 2,048 raw hardware samples.")
        )
    start, stop = (4, 2040) if trim else (0, ns)
    plan = []
    for ch in channels:
        name = f"radar_ch{ch}.bin"
        info = snapshots[name]
        count, remainder = divmod(info[2] if info else 0, ns * 2)
        if remainder:
            raise ValueError(
                name + T(" 存在不完整的道，请先恢复。", " contains a partial trace. Recover first.")
            )
        for key, expected in [
            ("scans_written", count),
            ("bytes_written", count * ns * 2),
            ("bytes_on_disk", count * ns * 2),
            ("bytes_expected", count * ns * 2),
        ]:
            values = meta.get(key)
            if values is None:
                continue
            if not isinstance(values, list) or ch >= len(values):
                if info is None and isinstance(values, list):
                    continue
                raise ValueError("meta.json " + key + T(" 格式错误", " is malformed"))
            declared = _integer(values[ch], key)
            if info is None and declared > 0 and not meta.get("status"):
                # Some legacy single-channel archives retain the original dual-channel counts.
                warnings.append(
                    name + T(" 缺失，仅导出存在的通道。", " is missing. Exporting available channels only.")
                )
            elif expected != declared:
                raise ValueError(name + T(" 与元数据不一致 ", " disagrees with metadata ") + key)
        if not count:
            continue
        if count > 2**31 - 1:
            raise ValueError(name + T(" 道数过多", " exceeds the maximum trace count"))
        tw, source = _window(meta, ch, warnings)
        interval = tw / ns
        if not math.isfinite(interval * 1000.0) or interval <= 0:
            raise ValueError(T("时窗超出范围", "Window out of range"))
        field = max(1, round(interval * 1000.0))
        unit = "PICOSECONDS"
        if dt_ns is not None:
            field = _integer(dt_ns, "dt_ns")
            unit = "MANUAL"
        if dt_field is not None:
            field = _integer(dt_field, "dt_field")
            unit = "MANUAL"
        if not 1 <= field <= 32767:
            raise ValueError(
                T("整数采样间隔超限，请设置 dt_field 为 1–32767。", "Set dt_field to an integer in 1–32767.")
            )
        plan.append(
            {
                "channel": ch,
                "source": name,
                "traces": count,
                "source_samples": ns,
                "source_bytes": info[2],
                "source_window_ns": tw,
                "window_source": source,
                "source_slice": [start, stop],
                "samples": stop - start,
                "sample_interval_ns": interval,
                "time_origin_ns": start * interval,
                "output_window_ns": (stop - start) * interval,
                "dt_field": field,
                "dt_field_unit": unit,
                "bytes": 3600 + count * (240 + 2 * (stop - start)),
            }
        )
    if not plan:
        raise ValueError(T("目录里没有可导出的 radar_ch*.bin", "No radar channel data to export"))
    if len({entry["traces"] for entry in plan}) > 1:
        warnings.append(
            T("通道道数不同，已逐通道导出，未对齐。", "Channel lengths differ. No realignment applied.")
        )
    if dt_ns is not None or dt_field is not None:
        warnings.append(
            T("采样间隔头已手动指定。真实时轴见清单。", "Manual interval field. Use manifest timing.")
        )
    return plan


def _check_header(header, entry, failure):
    """Use the physical text fields as independent evidence for manifest timing."""
    dt, ns = entry["dt_field"], entry["samples"]
    interval = entry["sample_interval_ns"]
    a, b = entry["source_slice"]
    lines = [
        f"CHANNEL: CH{entry['channel']}",
        f"TRUE SAMPLE INTERVAL: {interval:.17g} NANOSECONDS",
        f"HEADER DT: {dt}  UNIT: {entry['dt_field_unit']}  (PRIVATE, NOT MICROSECONDS)",
        f"SOURCE WINDOW: {entry['source_window_ns']:.17g} NANOSECONDS",
        f"SOURCE SAMPLES: [{a}, {b})  ZERO-BASED, END EXCLUSIVE",
        f"TIME ORIGIN: {entry['time_origin_ns']:.17g} NANOSECONDS",
        f"OUTPUT WINDOW: {entry['output_window_ns']:.17g} NANOSECONDS",
        f"TRACES: {entry['traces']}",
    ]
    actual = {header[i + 4 : i + 80].rstrip() for i in range(0, 3200, 80)}
    if (
        len(header) != 3600
        or struct.unpack_from(">5h", header, 3216) != (dt, dt, ns, ns, 3)
        or struct.unpack_from(">2h", header, 3500) != (0x0100, 1)
        or any(line.encode() not in actual for line in lines)
    ):
        raise ValueError(failure)


def _check_staged(path, source, entry, distances):
    """Read back all headers and samples in bounded blocks before any final name is visible."""
    ns = entry["samples"]
    raw_ns = entry["source_samples"]
    n = entry["traces"]
    dt = entry["dt_field"]
    rec = 240 + 2 * ns
    start, stop = entry["source_slice"]
    source_hash, output_hash = hashlib.sha256(), hashlib.sha256()
    failure = T("导出校验失败 ", "SEG-Y verification failed ") + path.name
    with path.open("rb") as f, source.open("rb") as raw:
        header = f.read(3600)
        output_hash.update(header)
        _check_header(header, entry, failure)
        step = max(1, 2_097_152 // rec)
        for i in range(0, n, step):
            size = min(step, n - i)
            chunk = f.read(size * rec)
            data = raw.read(size * raw_ns * 2)
            if len(chunk) != size * rec or len(data) != size * raw_ns * 2:
                raise ValueError(failure)
            source_hash.update(data)
            output_hash.update(chunk)
            original = np.frombuffer(data, "<i2").reshape(size, raw_ns)[:, start:stop]
            exported = np.ndarray((size, ns), ">i2", chunk, 240, (rec, 2))
            seq = np.arange(i + 1, i + size + 1)
            for offset, dtype, expected in (
                (0, ">i4", seq),
                (4, ">i4", seq),
                (20, ">i4", seq),
                (28, ">i2", 1),
                (36, ">i4", distances[i : i + size].astype(np.int32)),
                (114, ">i2", ns),
                (116, ">i2", dt),
            ):
                field = np.ndarray((size,), dtype, chunk, offset, (rec,))
                if not np.all(field == expected):
                    raise ValueError(failure + f" @{offset}")
            if not np.array_equal(original, exported):
                raise ValueError(failure + f" CH{entry['channel']}")
        if raw.read(1) or f.read(1):
            raise ValueError(failure)
    entry.update(
        source_sha256=source_hash.hexdigest(), sha256=output_hash.hexdigest(), verified_samples=n * ns
    )


class TraceSource:
    """Bounded reads avoid a live file mapping during error handling on Windows."""

    ndim = 2
    dtype = np.dtype("<i2")

    def __init__(self, stream, entry):
        self.stream = stream
        self.shape = (entry["traces"], entry["samples"])
        self.source_samples = entry["source_samples"]
        self.window = slice(*entry["source_slice"])

    def __getitem__(self, rows):
        expected = (rows.stop - rows.start) * self.source_samples * 2
        data = self.stream.read(expected)
        if len(data) != expected:
            raise ValueError(T("雷达数据不完整，请检查源文件。", "Incomplete radar data. Check the source."))
        return np.frombuffer(data, self.dtype).reshape(-1, self.source_samples)[:, self.window]


def _prepare_channel(folder, staged, entry, warnings):
    from . import segy

    ch = entry["channel"]
    count = entry["traces"]
    points, rejected = read_tracks(folder, ch, count)
    distances = segy.distance_for_traces(points, count)
    entry.update(
        track_column=f"written_ch{ch}",
        track_points=len(points),
        track_rejected=rejected,
        track_mode="linear_clamp_mm" if points else "zero_unknown",
        track_coverage=[points[0][0], points[-1][0]] if points else None,
    )
    if not points:
        warnings.append(f"CH{ch} " + T("无有效里程，偏移距置零。", "No valid mileage. Offsets set to zero."))
    elif rejected:
        warnings.append(
            f"CH{ch} "
            + T("已跳过无效或重复里程点 ", "Skipped invalid or duplicate mileage points ")
            + str(rejected)
        )
    source = folder / entry["source"]
    a, b = entry["source_slice"]
    extra = [
        f"SOURCE WINDOW: {entry['source_window_ns']:.17g} NANOSECONDS",
        f"SOURCE SAMPLES: [{a}, {b})  ZERO-BASED, END EXCLUSIVE",
        f"TIME ORIGIN: {entry['time_origin_ns']:.17g} NANOSECONDS",
        f"OUTPUT WINDOW: {entry['output_window_ns']:.17g} NANOSECONDS",
        f"TRACES: {count}",
        f"TRACK: {entry['track_mode'].upper()}",
        f"WINDOW SOURCE: {entry['window_source']}",
        "USE THE TRUE SAMPLE INTERVAL AND TIME ORIGIN ABOVE WHEN IMPORTING.",
    ]
    with source.open("rb") as stream:
        segy.write_segy(
            staged,
            TraceSource(stream, entry),
            entry["sample_interval_ns"],
            channel=ch,
            distances_mm=distances,
            dt_field=entry["dt_field"],
            field_unit=entry["dt_field_unit"],
            extra_lines=extra,
        )
    _check_staged(staged, source, entry, distances)


def _publish(source, target):
    """Atomic no-clobber publish from a temporary directory on the same volume."""
    if os.name == "nt":
        os.rename(source, target)  # On Windows an existing destination raises.
    else:
        os.link(source, target)


def _commit(stage, destination, files):
    created = []
    try:
        for name in files:
            current = _snapshot(stage / name)
            target = destination / name
            _publish(stage / name, target)
            created.append((target, current))
    except BaseException as error:
        blocked = []
        for target, original in reversed(created):
            try:
                if _snapshot(target) == original:
                    target.unlink()
                elif target.exists():
                    blocked.append(target.name)
            except (OSError, ValueError):
                blocked.append(target.name)
        if blocked:
            raise OSError(
                T("导出未完成。请检查残留文件 ", "Export not committed. Inspect files ") + ", ".join(blocked)
            ) from error
        raise


def _filenames(destination, plan):
    for number in range(1, 1_000_000):
        tag = "" if number == 1 else f"_{number}"
        manifest = f"gpr_export{tag}.json"
        names = [f"gpr_ch{ch}{tag}.segy" for ch in (0, 1)]
        if not any(os.path.lexists(destination / name) for name in [manifest, *names]):
            for item in plan:
                item["file"] = names[item["channel"]]
            return manifest
    raise FileExistsError(T("导出目录同名文件过多", "Too many exports in destination"))


def export_folder(folder, out_dir=None, dt_ns=None, channels=(0, 1), dt_field=None, *, trim=False):
    """Export available channels as one checked batch, publishing its manifest last.

    The legacy dt_ns argument overrides the integer field, as before. Physical
    sampling comes from time_window_ns / scan_len. trim=True retains samples
    [4, 2040) from 2048-point hardware traces without rescaling the time axis.
    """
    folder = Path(folder)
    destination = Path(out_dir) if out_dir else folder
    channels = tuple(_integer(ch, "channel") for ch in channels)
    if not channels or len(set(channels)) != len(channels) or not set(channels) <= {0, 1}:
        raise ValueError(T("请指定不重复的 CH0 或 CH1", "Expected unique channels 0 and/or 1"))
    inputs = ["meta.json", "track.csv", *[f"radar_ch{ch}.bin" for ch in channels]]
    snapshots = {name: _snapshot(folder / name) for name in inputs}
    if snapshots["meta.json"] is None:
        raise ValueError(T("目录里没有 meta.json，不是本程序的采集目录", "Missing project meta.json"))
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8-sig"))
    warnings = []
    plan = _plan(meta, snapshots, channels, trim, dt_ns, dt_field, warnings)
    destination.mkdir(parents=True, exist_ok=True)
    required = sum(entry["bytes"] for entry in plan) + 65536
    if shutil.disk_usage(destination).free < required:
        raise OSError(
            T("导出目录可用空间不足，需要字节数 ", "Insufficient free space. Required bytes ")
            + str(required)
        )
    manifest = _filenames(destination, plan)
    source_digests = {
        name: _digest(folder / name) for name in ("meta.json", "track.csv") if snapshots[name] is not None
    }
    with TemporaryDirectory(prefix=".gpr-export-", dir=destination) as temp:
        stage = Path(temp)
        for entry in plan:
            _prepare_channel(folder, stage / entry["file"], entry, warnings)
            if meta.get("status") == "recovered":
                recovery = meta.get("recovery")
                hashes = recovery.get("sha256") if isinstance(recovery, dict) else None
                saved = hashes.get(entry["source"]) if isinstance(hashes, dict) else None
                if saved != entry["source_sha256"]:
                    raise ValueError(
                        T("恢复副本校验失败 ", "Recovered channel checksum mismatch ") + entry["source"]
                    )
        warnings = list(dict.fromkeys(warnings))
        report = {
            "schema": "gpr.segy.export.v1",
            "app_version": config.APP_VERSION,
            "created_utc": datetime.now(timezone.utc).isoformat(),
            "source_status": meta.get("status", "unknown"),
            "source_digests": source_digests,
            "format": "SEG-Y rev1, int16 big endian, private dt field, offset mm",
            "trim": bool(trim),
            "warnings": warnings,
            "channels": plan,
        }
        with (stage / manifest).open("x", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, allow_nan=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        if any(_snapshot(folder / name) != before for name, before in snapshots.items()):
            raise ValueError(
                T("导出期间源数据发生变化，已取消。", "Source changed during export. Cancelled.")
            )
        _commit(stage, destination, [entry["file"] for entry in plan] + [manifest])
    rows = [(entry["channel"], str(destination / entry["file"]), entry["traces"]) for entry in plan]
    return ExportResults(rows, destination / manifest, warnings)


def verify_manifest(path, *, source_dir=None):
    """Recheck hashes after transfer. Optionally compare the original project too."""
    path = Path(path)
    report = json.loads(path.read_text(encoding="utf-8-sig"))
    invalid = T("导出清单无效", "Invalid export manifest")
    if not isinstance(report, dict) or report.get("schema") != "gpr.segy.export.v1":
        raise ValueError(invalid)
    entries = report.get("channels")
    if not isinstance(entries, list) or not 1 <= len(entries) <= 2:
        raise ValueError(invalid)
    seen = set()

    def check(file, digest, size=None):
        snapshot = _snapshot(file)
        if (
            not snapshot
            or size is not None
            and snapshot[2] != size
            or _digest(file) != digest
            or _snapshot(file) != snapshot
        ):
            raise ValueError(T("文件缺失或内容发生变化 ", "File missing or changed ") + file.name)

    for entry in entries:
        if not isinstance(entry, dict) or "sha256" not in entry:
            raise ValueError(invalid)
        ch = entry.get("channel")
        if type(ch) is not int or ch not in (0, 1) or ch in seen:
            raise ValueError(invalid)
        seen.add(ch)
        filename = entry.get("file")
        if not isinstance(filename, str) or not re.fullmatch(rf"gpr_ch{ch}(?:_[0-9]+)?\.segy", filename):
            raise ValueError(invalid)
        output = path.parent / filename
        check(output, entry.get("sha256"), entry.get("bytes"))
        try:
            traces, samples, raw = entry["traces"], entry["samples"], entry["source_samples"]
            if (
                entry["verified_samples"] != traces * samples
                or entry["bytes"] != 3600 + traces * (240 + 2 * samples)
                or entry["source_bytes"] != 2 * traces * raw
                or entry["source_slice"] != ([4, 2040] if report["trim"] else [0, raw])
                or entry["source"] != f"radar_ch{ch}.bin"
            ):
                raise ValueError(invalid)
            with output.open("rb") as handle:
                _check_header(handle.read(3600), entry, invalid)
        except (KeyError, TypeError, OverflowError) as exc:
            raise ValueError(invalid) from exc
        if source_dir is not None:
            check(
                Path(source_dir) / (f"radar_ch{ch}.bin"),
                entry.get("source_sha256"),
                entry.get("source_bytes"),
            )
    if source_dir is not None:
        digests = report.get("source_digests")
        if (
            not isinstance(digests, dict)
            or "meta.json" not in digests
            or not set(digests) <= {"meta.json", "track.csv"}
        ):
            raise ValueError(invalid)
        for name, digest in digests.items():
            check(Path(source_dir) / name, digest)
    return report
