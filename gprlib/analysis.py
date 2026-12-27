# -*- coding: utf-8 -*-
"""探地雷达数据处理：RA 法介电常数 + CRIM 孔隙率/密度估算

纯函数，不依赖 UI，可单元测试。
"""
import json
import os

import numpy as np

from . import config


class AnalysisError(ValueError):
    """数据不足或参数不自洽时抛出，消息面向用户"""


def load_folder(folder, channel=0):
    """读一个采集目录，返回 (meta, 二维数组)。channel=0/1"""
    meta_path = os.path.join(folder, "meta.json")
    if not os.path.exists(meta_path):
        raise AnalysisError("目录里没有 meta.json（不是本采集程序的输出目录）")
    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
    except Exception as e:
        raise AnalysisError("meta.json 读取失败：%s" % e)

    if not isinstance(meta, dict) or channel not in (0, 1):
        raise AnalysisError("元数据或通道无效")
    if meta.get("status", "legacy") not in ("legacy", "complete", "recovered") or os.path.exists(
            os.path.join(folder, ".gpr-pending.json")):
        raise AnalysisError("项目未完整收尾，请先在数据存储中检查与恢复 / Inspect this incomplete survey first")
    if meta.get("dtype", "<i2") not in ("<i2", "int16", "int16_le"):
        raise AnalysisError("数据格式不受支持 / Unsupported sample format")
    if meta.get("status") == "recovered" or "capture_issues" in meta:
        from .integrity import require_readable
        require_readable(folder)
    bin_path = os.path.join(folder, "radar_ch%d.bin" % int(channel))
    if not os.path.exists(bin_path):
        raise AnalysisError("目录里没有 radar_ch%d.bin" % int(channel))

    scan_len = int(meta.get("scan_len") or config.SCAN_LEN)
    size = os.path.getsize(bin_path)
    if not 8 < scan_len <= 65535 or size % (2 * scan_len):
        raise AnalysisError("道长异常或包含残缺道，请先检查与恢复 / Incomplete trace")
    n_tr = size // (scan_len * 2)
    for key, expected in (("scans_written", n_tr), ("bytes_written", size)):
        values = meta.get(key)
        if values is not None and (not isinstance(values, list) or len(values) <= channel
                                   or values[channel] != expected):
            raise AnalysisError("通道与记录不符 / Metadata mismatch: " + key)
    if n_tr <= 0:
        raise AnalysisError("数据文件是空的")
    # memmap：只映射不读入，几百 MB 的文件也不会撑爆内存
    arr = np.memmap(bin_path, dtype="<i2", mode="r", shape=(n_tr, scan_len))
    return meta, arr


def detect_surface_window(traces, blank_frac=0.015,
                          pre=24, post=56, min_width=64,
                          noise_k=6.0, rel_frac=0.12, sustain=5,
                          mode="first", fallback=None, search=None):
    """从数据本身找出表面反射所在的采样窗

    为什么不用"全局最大值"：
        深层强反射体（钢筋、含水层、金属板）的幅度可能比地表回波还大，
        按全局最大值定阈会直接跳到深层去。地表回波的特征是
        **第一个显著高于噪声基底的持续上升**，所以用噪声基底判断。

    注意：
        窗口刻意做窄（默认 onset-24 .. onset+56）。直达波/天线耦合通常就在
        表面反射之前几十个采样点，窗口一宽就会把直达波算进幅度，使 ρ 偏大、
        εr 偏高——这是 RA 法最常见的系统误差来源。

    步骤：
      1. 逐采样点对全部道取平均绝对值，得到能量包络
      2. 平滑
      3. 用最前面一小段的"噪声基底 + kσ"和"全局最大值的 12%"取较大者作为阈值
      4. 找到第一个连续 sustain 个点都超过阈值的起始位置
      5. 以它为中心向两侧留余量

    返回 (lo, hi, info)
    """
    fallback = fallback or (config.PEAK_LO, config.PEAK_HI)
    traces = np.asarray(traces)
    if traces.ndim != 2 or traces.size == 0:
        return fallback[0], fallback[1], {"ok": False, "reason": "没有数据"}

    ns = traces.shape[1]
    # 分块做同一统计。常规 2048 点道长时，工作数组约 4 MiB。
    env = np.zeros(ns, dtype=np.float64)
    for k0 in range(0, traces.shape[0], 512):
        tmp = traces[k0:k0 + 512].astype(np.float64 if traces.dtype.kind == "f" else np.int32)
        env += np.abs(tmp, out=tmp).sum(axis=0, dtype=np.float64)
    env /= traces.shape[0]
    if not np.any(env > 0):
        return fallback[0], fallback[1], {"ok": False, "reason": "全零数据"}

    k = max(3, ns // 200)
    if k % 2 == 0:
        k += 1
    env_s = np.convolve(env, np.ones(k, dtype=np.float64) / k, mode="same")

    # 跳过硬件标记：第0个采样恒为 32767，不是数据
    blank = max(8, int(getattr(config, "SKIP_SAMPLES", 0)) + 1,
                int(ns * blank_frac))
    if ns <= blank + 32:
        return fallback[0], fallback[1], {"ok": False, "reason": "数据太短"}

    # 噪声基底用整条记录的分位数估计，而不是只看开头几十个点：
    # 早期反射（浅层或大时窗）如果落在开头，会把"噪声"估高，导致漏检。
    nf = float(np.percentile(env_s, 20))
    low = env_s[env_s <= nf]
    sg = float(np.std(low)) if low.size > 4 else max(nf * 0.2, 1e-9)
    sg = max(sg, nf * 0.05, 1e-9)

    seg = env_s[blank:]
    gmax = float(seg.max())
    if gmax <= nf * 3.0:
        return fallback[0], fallback[1], {
            "ok": False, "reason": "没有明显反射（最大包络仅噪声的 %.1f 倍）"
                                  % (gmax / max(nf, 1e-9))}

    thr = max(nf + noise_k * sg, rel_frac * gmax)

    onset = None
    if search is not None:
        # 限定在预期地面反射附近，并且**取最接近理论位置的局部峰**。
        # 直接取区间最大值会命中天线内部反射的拖尾——它通常比地面回波还强。
        s_lo, s_hi = int(search[0]), int(search[1])
        s_lo = max(blank + 1, min(ns - 2, s_lo))
        s_hi = max(s_lo + 2, min(ns - 1, s_hi))
        center = 0.5 * (s_lo + s_hi)
        floor = max(nf * 3.0, 2.0)
        cands = [i for i in range(s_lo, s_hi)
                 if env[i] >= env[i - 1] and env[i] > env[i + 1]
                 and env[i] > floor]
        if cands:
            onset = min(cands, key=lambda i: abs(i - center))
        else:
            onset = int(np.argmax(env[s_lo:s_hi])) + s_lo
    elif mode == "peak":
        # 标定场景：铜板是全反射体，记录里**最强的那个事件就是铜板回波**。
        # 直达波虽然更早，但幅度通常比全反射小得多。
        onset = int(np.argmax(seg)) + blank
    else:
        above = seg >= thr
        for i in range(len(above) - sustain):
            if above[i:i + sustain].all():
                onset = i + blank
                break
        if onset is None:
            onset = int(np.argmax(seg)) + blank

    # 关键：窗口必须窄，只罩住表面子波。
    # 直达波/天线耦合通常在 onset 之前几十个采样点，窗口一宽就会把它算进幅度，
    # 导致 ρ 被高估、εr 偏大（实测可差 30%）。
    lo = max(0, onset - pre)
    hi = min(ns, onset + post)
    if hi - lo < min_width:
        hi = min(ns, lo + min_width)
        lo = max(0, hi - min_width)

    info = {
        "ok": True,
        "onset": onset,
        "mode": mode,
        "noise_floor": nf,
        "noise_sigma": sg,
        "threshold": thr,
        "global_max": gmax,
        "env": env_s,
    }
    return lo, hi, info


def surface_amplitude(traces, lo, hi):
    """每道在 [lo,hi) 内的最大绝对振幅，取中位数作为代表值"""
    lo = max(0, min(int(lo), traces.shape[1] - 1))
    hi = max(lo + 1, min(int(hi), traces.shape[1]))
    n = traces.shape[0]
    if n > 5000:                      # 统计用不了这么多道，抽样即可
        step = n // 5000
        sub = traces[::step, lo:hi].astype(np.int32)
    else:
        sub = traces[:, lo:hi].astype(np.int32)
    return float(np.median(np.abs(sub).max(axis=1)))


def rho_to_eps(rho):
    """反射系数 -> 相对介电常数（RA 法）"""
    if not np.isfinite(rho) or rho <= 0 or rho >= 1:
        raise AnalysisError("反射系数 ρ=%.3f 超出 (0,1)，标定或数据有问题" % rho)
    return ((1.0 + rho) / (1.0 - rho)) ** 2


def crim_porosity(eps_r, eps_s):
    """CRIM 模型反算孔隙率。返回 (phi, 说明)。phi 为 None 表示参数不自洽"""
    if eps_s <= 1.0 or abs(eps_s ** 0.5 - 1.0) < 1e-9:
        return None, "集料介电常数无效"
    phi = (eps_s ** 0.5 - eps_r ** 0.5) / (eps_s ** 0.5 - 1.0)
    if phi < 0:
        return None, ("εr=%.2f 大于集料介电常数 %.2f，参数不自洽："
                      "请检查标定或调高集料介电常数" % (eps_r, eps_s))
    if phi > 0.5:
        return None, "反算孔隙率 %.0f%% 过大，参数很可能有误" % (phi * 100)
    return phi, ""


def analyze_folder(folder, material, ini_path=None, peak=None, time_window_ns=None,
                   channel=0, cal_override=None):
    """完整分析一个采集目录。

    返回 (文本报告, 结果字典)
    """
    meta, traces = load_folder(folder, channel=channel)

    # 允许用外部标定覆盖数据集自带的标定（数据集标定失效时的回退）
    if cal_override:
        _base = dict(meta.get("calibration") or {})
        _base.update(cal_override)
        meta["calibration"] = _base

    # 窗口优先级：标定时记录的窗口 > 显式传入 > 从数据自动检测
    # 窗口同样按通道取：两个通道时窗不同（12ns / 40ns），
    # 同一个"采样点范围"对应的物理时间完全不同，不能混用
    _cal = meta.get("calibration") or {}
    cal_win = _cal.get("window") if int(channel) == 0 else _cal.get("window_ch1")
    if isinstance(cal_win, (list, tuple)) and len(cal_win) == 2:
        lo, hi = int(cal_win[0]), int(cal_win[1])
        win_src = "calibration"
    elif peak:
        lo, hi = int(peak[0]), int(peak[1])
        win_src = "explicit"
    else:
        lo, hi, _info = detect_surface_window(traces, fallback=(config.PEAK_LO, config.PEAK_HI))
        win_src = "auto"
    if not 0 <= lo < hi <= traces.shape[1] or hi <= config.SKIP_SAMPLES:
        raise AnalysisError("反射窗超出有效范围 / Invalid reflection window")

    cal = meta.get("calibration") or {}
    # 双频天线的两个通道增益不同，标定值不能混用：
    # CH0 用 a_cu，CH1 必须用单独测的 a_cu_ch1。
    key = "a_cu" if int(channel) == 0 else "a_cu_ch1"
    try:
        a_cu = float(cal.get(key)) if cal.get(key) else None
    except Exception:
        a_cu = None
    if not a_cu or not np.isfinite(a_cu) or a_cu <= 0:
        if int(channel) == 0:
            raise AnalysisError("这组数据没有铜板标定值 A_cu，无法算介电常数")
        raise AnalysisError(
            "CH%d 没有单独的铜板标定值（a_cu_ch1）。\n"
            "双频两个通道天线增益不同，不能共用 CH0 的标定，\n"
            "请分别对每个天线做铜板标定。" % int(channel))

    # 前 SKIP_SAMPLES 个采样是硬件标记/空值，不能参与任何幅度统计
    skip = int(getattr(config, "SKIP_SAMPLES", 0))
    lo = max(lo, skip)
    hi = max(hi, lo + 1)
    amp = surface_amplitude(traces, lo, hi)
    rho = amp / a_cu
    if not (rho > 0.0) or not np.isfinite(rho):
        raise AnalysisError("反射系数异常（A=%.0f, A_cu=%.0f）" % (amp, a_cu))

    rho_warn = None
    if rho >= 1.0:
        # 铜板是全反射体，路面反射不可能比它更强。
        # 出现这种情况说明标定值偏低或窗口不对，此时任何 εr 都没有意义。
        raise AnalysisError(
            "反射系数 ρ=%.3f ≥ 1（路面反射 %.0f 不比铜板 %.0f 弱）。\n"
            "这不是软件算错，而是标定或窗口有问题：\n"
            "  1) 标定时铜板是否完全盖住了天线正下方？\n"
            "  2) 铜板是否尽量贴近地面（离地越远，回波越弱）？\n"
            "  3) 峰值窗是否框到了直达波？（用 tools/diagnose_window.py 核对）\n"
            "请重做一次铜板标定，标定完成后界面会显示 A_cu，"
            "它应该明显高于路面反射幅度。" % (rho, amp, a_cu))
    if rho > 0.9:
        rho_warn = ("反射系数 ρ=%.3f 偏高（接近全反射），"
                    "介电常数结果对误差很敏感，建议核对标定。" % rho)

    eps_r = rho_to_eps(rho)

    override = material.get("eps_override")
    try:
        if override not in (None, ""):
            eps_r = float(override)
        eps_s = float(material.get("eps_s") if material.get("eps_s") not in (None, "") else 6.5)
        gmm = float(material.get("Gmm") if material.get("Gmm") not in (None, "") else 2.45)
    except (TypeError, ValueError) as exc:
        raise AnalysisError("材料参数必须为数字 / Invalid material parameters") from exc
    if not all(np.isfinite([eps_s, gmm, eps_r])) or eps_r < 1 or eps_s <= 1 or gmm <= 0:
        raise AnalysisError("请检查材料参数 / Check εr ≥ 1, εs > 1, Gmm > 0")

    phi, phi_note = crim_porosity(eps_r, eps_s)

    v = 0.3 / (eps_r ** 0.5)                      # m/ns
    if time_window_ns:
        tw = float(time_window_ns)
    else:
        meta_tws = meta.get("time_window_ns")
        if isinstance(meta_tws, (list, tuple)) and len(meta_tws) >= 2:
            tw = float(meta_tws[int(channel)])
        else:
            tw = float(config.read_time_windows(
                ini_path or config.find_ini())[int(channel)])
    if tw <= 0 or not np.isfinite(tw):
        raise AnalysisError("时窗必须为正数 / Invalid time window")
    depth_max = v * tw / 2.0
    mm_per_sample = v * (tw / traces.shape[1]) / 2.0 * 1000.0

    lines = [
        "================ GPR 分析结果 ================",
        "数据目录 : %s" % folder,
        "采集时间 : %s" % meta.get("started_at_wall", "?"),
        "分析通道 : CH%d" % int(channel),
        "道数     : %d" % traces.shape[0],
        "采样点/道: %d   时窗: %.2f ns" % (traces.shape[1], tw),
        "",
        "---- 雷达测量 ----",
        "铜板参考 A_cu   : %.1f" % a_cu,
        "路面反射 A      : %.1f  (中位数, 窗 %d-%d, 来源=%s)"
        % (amp, lo, hi, win_src),
        "反射系数 ρ      : %.4f" % rho,
        "介电常数 εr     : %.3f" % eps_r,
        "电磁波速 v      : %.4f m/ns  (%.1f cm/ns)" % (v, v * 100),
        "每采样点深度    : %.3f mm" % mm_per_sample,
        "时窗等效深度    : %.3f m（均匀介质，未扣除时零，不代表实际探深）" % depth_max,
        "",
        "---- 材料参数 ----",
        "材料名称        : %s" % material.get("name", ""),
        "类型            : %s" % material.get("kind", ""),
        "集料介电常数    : %.2f" % eps_s,
        "最大理论密度Gmm : %.3f g/cm3" % gmm,
        "",
        "---- 换算结果 ----",
    ]
    if phi is None:
        lines += ["孔隙率          : 未计算 —— %s" % phi_note,
                  "毛体积密度 Gmb  : 未计算",
                  "压实度          : 未计算"]
    else:
        lines += ["孔隙率 φ        : %.2f %%" % (phi * 100),
                  "毛体积密度 Gmb  : %.3f g/cm3" % (gmm * (1.0 - phi)),
                  "压实度          : %.2f %%" % ((1.0 - phi) * 100)]
    if rho_warn:
        lines += ["", "⚠ 注意: " + rho_warn]

    if win_src == "auto":
        lines += ["",
                  "注意: 峰值窗是按数据自动推断的（未标定）。",
                  "      建议用 tools/diagnose_window.py 核对，或用铜板标定固定窗口。"]

    lines += ["",
              "注: 孔隙率按 CRIM 模型由介电常数反算，",
              "    密度由 Gmm×(1-φ) 估算，需与钻芯数据校核后方可用于验收。",
              "============================================="]

    result = {
        "folder": folder,
        "channel": int(channel),
        "window": [lo, hi],
        "window_source": win_src,
        "scans": traces.shape[0],
        "a_cu": a_cu,
        "amp": amp,
        "rho": rho,
        "eps_r": eps_r,
        "v_m_per_ns": v,
        "depth_max_m": depth_max,
        "mm_per_sample": mm_per_sample,
        "phi": phi,
        "Gmb": (gmm * (1.0 - phi)) if phi is not None else None,
        "material": material.get("name", ""),
        "warning": rho_warn,
    }
    return "\n".join(lines), result
