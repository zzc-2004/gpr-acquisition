"""只读项目体检，保存独立批次表。所有统计明确排除头尾，不改原始道。"""

import csv
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

import numpy as np

from . import analysis, archive, config, integrity, segy
from .i18n import T

COLUMNS = (
    "project",
    "channel",
    "quality",
    "capture_status",
    "traces",
    "zero_traces",
    "constant_traces",
    "clipped_samples",
    "signal_samples",
    "rms_counts",
    "sample_start",
    "sample_stop",
    "window_ns",
    "eps_r",
    "window_source",
    "sha256",
    "notes",
    "app_version",
)
CANCEL = T("已取消", "Cancelled")


def surveys(root):
    root = archive._path(root)
    if not root.is_dir():
        raise ValueError(T("请选择项目或上一级目录", "Choose a survey or its parent"))

    def looks_like(p):
        return any(
            (p / n).exists()
            for n in (
                "meta.json",
                ".gpr-pending.json",
                "radar_ch0.bin",
                "radar_ch1.bin",
            )
        )

    if looks_like(root):
        return [root]
    candidates = []
    for p in sorted(root.iterdir(), key=lambda s: s.name.casefold()):
        if p.name.startswith("."):
            continue
        try:
            archive._mode(p)
        except ValueError:
            continue
        if p.is_dir() and looks_like(p):
            candidates.append(p)
    if not candidates:
        raise ValueError(
            T(
                "当前目录和直属子目录中没有采集项目",
                "No surveys in this folder or its immediate children",
            )
        )
    return candidates


def check_cancel(stop):
    if stop is not None and stop.is_set():
        raise InterruptedError(CANCEL)


def trace_stats(data, stop=None):
    n, ns = data.shape
    start, end = (4, 2040) if ns == 2048 else (0, ns)
    if n == 0 or ns == 0:
        raise ValueError("Empty survey")
    zero = flat = clip = 0
    power = 0.0
    sha = hashlib.sha256()
    # 即使是非标准长记录，单块也不超过约 100 万个采样。
    block = max(1, 1048576 // ns)
    for i in range(0, n, block):
        check_cancel(stop)
        buf = np.ascontiguousarray(data[i : i + block], dtype="<i2")
        sha.update(memoryview(buf).cast("B"))
        z = buf[:, start:end]
        low, high = z.min(axis=1), z.max(axis=1)
        zero += int(((low == 0) & (high == 0)).sum())
        flat += int((low == high).sum())
        clip += int(((z == -32768) | (z == 32767)).sum())
        power += float(np.square(z, dtype=np.float64).sum())
    count = n * (end - start)
    return {
        "traces": n,
        "sample_start": start,
        "sample_stop": end,
        "zero_traces": zero,
        "constant_traces": flat,
        "clipped_samples": clip,
        "signal_samples": count,
        "rms_counts": round((power / count) ** 0.5, 6),
        "sha256": sha.hexdigest(),
    }


def project_rows(folder, stop=None):
    base = {
        "project": folder.name,
        "quality": "ERROR",
        "app_version": config.APP_VERSION,
    }
    try:
        report = integrity.inspect_capture(folder)
        base.update(capture_status=report["status"])
        if not report["ok"]:
            return [dict(base, notes=" | ".join(report["issues"]))]
        rows = []
        for entry in report["channels"]:
            if not entry["traces"]:
                continue
            check_cancel(stop)
            ch = entry["channel"]
            rec = dict(base, channel=ch)
            notes = list(report["warnings"])
            meta, data = analysis.load_folder(folder, channel=ch)
            rec.update(trace_stats(data, stop))
            del data
            if rec["clipped_samples"]:
                notes.append(T("存在满量程采样", "Full-scale samples"))
            if rec["constant_traces"]:
                notes.append(T("存在恒值道", "Constant traces"))
            try:
                windows = meta.get("time_window_ns")
                if (
                    not isinstance(windows, list)
                    or len(windows) <= ch
                    or not 0 < float(windows[ch]) < float("inf")
                ):
                    raise ValueError(
                        T("时窗缺失或无效", "Missing or invalid time window")
                    )
                rec["window_ns"] = float(windows[ch])
                if rec["constant_traces"] == rec["traces"]:
                    raise ValueError(T("整通道无有效信号", "No usable signal"))
                _, result = analysis.analyze_folder(str(folder), {}, channel=ch)
                rec.update(
                    eps_r=round(result["eps_r"], 7),
                    window_source=result["window_source"],
                )
                if result["window_source"] == "auto":
                    notes.append(T("自动峰值窗，须复核", "Verify automatic window"))
                if result.get("warning"):
                    notes.append(result["warning"])
            except (ValueError, TypeError, IndexError, OverflowError) as exc:
                notes.append(T("未反演 ", "No inversion ") + str(exc).splitlines()[0])
            rec.update(notes=" | ".join(notes), quality="REVIEW" if notes else "OK")
            if rec["constant_traces"] == rec["traces"]:
                rec["quality"] = "ERROR"
            rows.append(rec)
        if report["revision"] != integrity.inspect_capture(folder)["revision"]:
            raise ValueError(T("质检时项目内容改变，请重试", "Survey changed. Retry."))
        return rows
    except InterruptedError:
        raise
    except (OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError, OverflowError) as exc:
        return [dict(base, notes=str(exc))]


def csv_cell(v):
    if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + v
    return v


def save_new(dest, write):
    """仅提交完整报告。任何已存在的用户文件都必须保留。"""
    dest = Path(dest)
    if dest.exists():
        raise FileExistsError(
            T("文件已存在，请使用新文件名", "File already exists. Choose a new name.")
        )
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        write(tmp)
        if os.name == "nt":
            tmp.rename(dest)
        else:
            os.link(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def batch(root, dest, *, stop=None, progress=None):
    folders = surveys(root)
    rows = []
    for i, folder in enumerate(folders):
        check_cancel(stop)
        if progress:
            progress(i + 1, len(folders), folder.name)
        rows.extend(project_rows(folder, stop))
    check_cancel(stop)

    def write(path):
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, COLUMNS)
            w.writeheader()
            for row in rows:
                check_cancel(stop)
                w.writerow({k: csv_cell(v) for k, v in row.items()})

    save_new(dest, write)
    return {
        "projects": len(folders),
        "rows": len(rows),
        "review": sum(r["quality"] == "REVIEW" for r in rows),
        "errors": sum(r["quality"] == "ERROR" for r in rows),
        "report": str(dest),
    }


def run_cli(argv):
    """窗口版也能用的自动化命令。输出文件只允许新建。"""
    opts = ["--qc", "--inspect", "--recover", "--verify-export", "--segy"]
    modes = [s for s in opts if s in argv]
    if not modes:
        return None
    rc = 0
    to = None
    try:
        if len(modes) != 1:
            raise ValueError("Choose one operation")
        mode = modes[0]
        if len(argv) < 2 or argv[0] != mode or argv[1].startswith("--"):
            raise ValueError(mode + " requires an input path")
        root = Path(os.path.abspath(argv[1]))
        options = argv[2:]
        flags = []
        if mode == "--segy" and "--trim" in options:
            flags.append("--trim")
            options = options.copy()
            options.remove("--trim")
        if options:
            if len(options) != 2 or options[0] != "--out":
                raise ValueError("Expected --out PATH")
            to = Path(options[1])
        if mode == "--qc":
            if to is None or to.suffix.lower() != ".csv":
                raise ValueError("Expected --out NEW.csv")
            info = batch(root, to)
            rc = 2 if info["errors"] else 0
        elif mode == "--segy":
            if to is None or not to.is_dir():
                raise ValueError("Expected --out EXISTING_DIRECTORY")
            integrity.require_readable(root)
            outputs = segy.export_folder(str(root), out_dir=str(to), trim=bool(flags))
            info = {
                "manifest": str(outputs.manifest_path),
                "warnings": outputs.warnings,
            }
        else:
            if to and (to.exists() or to.suffix.lower() != ".json"):
                raise ValueError("Expected a NEW .json report path")
            if mode == "--inspect":
                info = integrity.inspect_capture(root)
                rc = 0 if info["ok"] else 2
            elif mode == "--recover":
                info = {"copy": str(integrity.recover_capture(root))}
            else:
                info = segy.verify_manifest(root)
            if to:
                config.atomic_json(to, info, replace=False)
        msg = json.dumps(info, ensure_ascii=False, indent=2)
    except (OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError, OverflowError) as exc:
        from .logging_setup import get

        get().exception("CLI")
        msg = str(exc)
        rc = 1
    if sys.stdout is not None:
        print(msg)
    return rc
