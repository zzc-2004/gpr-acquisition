# -*- coding: utf-8 -*-
"""
表面反射窗诊断脚本
==================
用途：不确定峰值窗该设多少时，先跑这个脚本，让**数据自己说话**。

它会：
  1. 读一个采集目录的 radar_ch0.bin / radar_ch1.bin
  2. 对每个通道计算能量包络，判断表面反射在第几个采样点
  3. 给出建议窗口，并与当前 settings.json 里的窗口对比
  4. 加 --apply 才写回 settings.json（默认只看不动）

用法
----
    python diagnose_window.py <采集目录>
    python diagnose_window.py <采集目录> --apply
    python diagnose_window.py <采集目录> --json

判断依据
--------
表面回波的特征是"**第一个显著高于噪声基底的持续上升**"，
而不是"全局最大"——深层钢筋/含水层的幅度可能比地表回波还大。
"""
import argparse
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gprlib import analysis, config


def load_bin(folder, ch, scan_len):
    path = os.path.join(folder, "radar_ch%d.bin" % ch)
    if not os.path.exists(path):
        return None
    raw = np.fromfile(path, dtype="<i2")
    if raw.size % scan_len:
        raw = raw[: raw.size - raw.size % scan_len]
    if raw.size == 0:
        return None
    return raw.reshape(-1, scan_len)


def analyse_channel(folder, ch, scan_len, max_traces=2000):
    tr = load_bin(folder, ch, scan_len)
    if tr is None:
        return None
    # 太多道时抽样，够统计就行
    if tr.shape[0] > max_traces:
        step = tr.shape[0] // max_traces
        tr = tr[::step]
    # 两种判断都给出来：
    #   first = 第一个显著事件（通常是直达波）
    #   peak  = 最强峰（铜板标定场景应该用这个）
    lo_f, hi_f, info_f = analysis.detect_surface_window(tr, mode="first")
    lo_p, hi_p, info_p = analysis.detect_surface_window(tr, mode="peak")

    # 默认建议：有铜板特征（peak 与 first 相差很远且 peak 更强）时用 peak
    use_peak = bool(info_p.get("ok")) and (
        not info_f.get("ok") or abs(info_p.get("onset", 0) - info_f.get("onset", 0)) > 40)
    lo, hi = (lo_p, hi_p) if use_peak else (lo_f, hi_f)
    info = info_p if use_peak else info_f

    return {"channel": ch, "traces": int(tr.shape[0]),
            "lo": int(lo), "hi": int(hi), "ok": info.get("ok"),
            "reason": info.get("reason"), "onset": info.get("onset"),
            "noise_floor": info.get("noise_floor"),
            "threshold": info.get("threshold"),
            "global_max": info.get("global_max"),
            "mode_used": "peak" if use_peak else "first",
            "onset_first": info_f.get("onset"), "ok_first": info_f.get("ok"),
            "onset_peak": info_p.get("onset"), "ok_peak": info_p.get("ok"),
            "window_first": [int(lo_f), int(hi_f)],
            "window_peak": [int(lo_p), int(hi_p)]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--apply", action="store_true", help="把结果写进 settings.json")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    folder = args.folder
    meta_path = os.path.join(folder, "meta.json")
    if not os.path.exists(meta_path):
        print("错误：%s 里没有 meta.json，不是采集目录" % folder)
        return 2
    with open(meta_path, encoding="utf-8") as f:
        meta = json.load(f)
    scan_len = int(meta.get("scan_len") or config.SCAN_LEN)

    results = []
    for ch in (0, 1):
        r = analyse_channel(folder, ch, scan_len)
        if r:
            results.append(r)

    if not results:
        print("错误：没有可读的 radar_ch*.bin")
        return 2

    cur = config.load_settings()
    cur_lo = cur.get("peak_lo", config.PEAK_LO)
    cur_hi = cur.get("peak_hi", config.PEAK_HI)
    cal_win = (meta.get("calibration") or {}).get("window")

    if args.json:
        print(json.dumps({"results": results,
                          "settings_window": [cur_lo, cur_hi],
                          "calibration_window": cal_win}, ensure_ascii=False, indent=2))
    else:
        print("数据目录 : %s" % folder)
        print("每道点数 : %d" % scan_len)
        print("采集时窗 : %s ns" % (meta.get("time_window_ns") or "未记录"))
        print("当前设置 : 峰值窗 %s-%s" % (cur_lo, cur_hi))
        if cal_win:
            print("标定窗口 : %s  （分析会优先使用它）" % (cal_win,))
        print("")
        for r in results:
            print("---- CH%d ----" % r["channel"])
            print("  参与判断: %d 道" % r["traces"])
            if not r["ok"]:
                print("  未能判定: %s（建议沿用当前窗口）" % r["reason"])
                continue
            print("  噪声基底: %.1f" % (r["noise_floor"] or 0))
            print("  判定阈值: %.1f" % (r["threshold"] or 0))
            print("  最大包络: %.1f" % (r["global_max"] or 0))
            print("  首个显著事件(可能含直达波): onset=%s  窗=%s"
                  % (r["onset_first"], r["window_first"]))
            print("  最强峰(铜板标定用这个):     onset=%s  窗=%s"
                  % (r["onset_peak"], r["window_peak"]))
            print("  >> 采用: %s 模式，窗口 %d - %d"
                  % ("peak" if r["mode_used"] == "peak" else "first", r["lo"], r["hi"]))
            if cal_win and list(cal_win) != [r["lo"], r["hi"]]:
                print("  注意: 与标定记录的窗口 %s 不同；分析会以标定窗为准"
                      % (cal_win,))

    if args.apply:
        ch0 = next((r for r in results if r["channel"] == 0 and r["ok"]), None)
        if not ch0:
            print("\n未写回：CH0 没有可用判定")
            return 1
        cur["peak_lo"] = ch0["lo"]
        cur["peak_hi"] = ch0["hi"]
        cur["peak_manual"] = True      # 让标定直接用这个窗口，不再自动判断
        if config.save_settings(cur):
            print("\n已写回 settings.json: peak_lo=%d peak_hi=%d  peak_manual=true"
                  % (ch0["lo"], ch0["hi"]))
            print("注意：改了窗口必须重新做铜板标定（程序会自动作废旧标定）")
        else:
            print("\n写回失败（settings.json 不可写？）")
            return 1
    else:
        print("\n（未加 --apply，settings.json 未改动）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
