# -*- coding: utf-8 -*-
"""
雷达连接角色探测 + 数据抓取
============================
核心问题：**是雷达连我们，还是我们连雷达？**

本工具不猜，按固定顺序实测：

    (1) 先试"我们连雷达"(client)  —— 3 秒超时
         成功 -> 角色 = client，继续看对方会不会自己吐数据
    (2) 失败则试"雷达连我们"(server) —— 监听 8 秒
         有设备连入 -> 角色 = server
    ③ 都不行 -> 报告 unknown，并给出下一步建议

用法
----
    python capture_probe.py                      # 全自动（推荐）
    python capture_probe.py --ip 192.168.1.3 --port 5000 --seconds 20
    python capture_probe.py --mode client        # 只测客户端
    python capture_probe.py --mode server        # 只测服务端

输出
----
    capture_YYYYmmdd_HHMMSS/
        role.txt        角色判定的时间线证据
        data.bin        收到的原始字节
        report.txt      结论 + 帧长分析
"""

import argparse
import datetime
import os
import socket
import time

FRAME_CANDIDATES = (4096, 2048, 8192, 1024, 16384, 512, 256, 128, 64, 32, 16)


def hexdump(data, limit=256):
    lines = []
    for off in range(0, min(len(data), limit), 16):
        chunk = data[off:off + 16]
        hexs = " ".join("%02X" % b for b in chunk)
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append("  %08X  %-47s  %s" % (off, hexs, text))
    if len(data) > limit:
        lines.append("  ... 共 %d 字节，仅显示前 %d" % (len(data), limit))
    return "\n".join(lines)


def autocorr(data, period, span=200000):
    """给定周期，算重复率：相隔 period 的 32 字节块相同的比例"""
    n = min(len(data), span)
    if n < period * 3:
        return 0.0
    hit = total = 0
    for off in range(0, n - period - 32, max(period // 2, 1)):
        total += 1
        if data[off:off + 32] == data[off + period:off + period + 32]:
            hit += 1
    return (hit / total) if total else 0.0


def find_frame_period(data):
    rows = []
    for p in FRAME_CANDIDATES:
        r = autocorr(data, p)
        if r > 0.3:
            rows.append((p, r))
    rows.sort(key=lambda x: -x[1])
    return rows


def read_stream(sock, seconds, log):
    """读指定时长，返回 bytes；顺带记录每次 recv 的时长"""
    sock.settimeout(1.0)
    chunks, stamps = [], []
    t0 = time.time()
    while time.time() - t0 < seconds:
        try:
            d = sock.recv(65536)
        except socket.timeout:
            continue
        except Exception as e:
            log.append("  recv 异常: %s" % e)
            break
        if not d:
            log.append("  对端关闭了连接")
            break
        chunks.append(d)
        stamps.append((round(time.time() - t0, 3), len(d)))
    data = b"".join(chunks)
    log.append("  收到 %d 字节 / %d 次 recv，用时 %.1f s"
               % (len(data), len(chunks), time.time() - t0))
    if stamps:
        log.append("  单次 recv 长度: min=%d max=%d avg=%.0f"
                   % (min(n for _, n in stamps), max(n for _, n in stamps),
                      sum(n for _, n in stamps) / len(stamps)))
        log.append("  前 8 次: %s" % stamps[:8])
        if len(data) and (time.time() - t0) > 0:
            log.append("  吞吐: %.1f KB/s" % (len(data) / (time.time() - t0) / 1024))
    return data


def as_client(ip, port, seconds, log, connect_timeout=3.0):
    log.append("(1) 尝试主动连接 %s:%d ..." % (ip, port))
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(connect_timeout)
    t0 = time.time()
    try:
        s.connect((ip, port))
    except Exception as e:
        log.append("   [FAIL] 连接失败: %s" % e)
        s.close()
        return None, None
    log.append("   [OK] 连接成功，耗时 %.0f ms" % ((time.time() - t0) * 1000))
    data = read_stream(s, seconds, log)
    return s, data


def as_server(port, seconds, log, listen_wait=8.0, bind_ip="0.0.0.0"):
    log.append("(2) 尝试在 %s:%d 监听，等 %d 秒 ..." % (bind_ip, port, listen_wait))
    if bind_ip == "0.0.0.0":
        log.append("    注意: 监听所有网卡。若本机连着公网, 建议用 --bind 指定雷达侧网卡地址")
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind((bind_ip, port))
        srv.listen(2)
    except Exception as e:
        log.append("   [FAIL] 绑定失败: %s（端口被占用？先关掉其它雷达软件）" % e)
        srv.close()
        return None, None
    srv.settimeout(listen_wait)
    try:
        conn, addr = srv.accept()
    except socket.timeout:
        log.append("   [FAIL] 超时：没有任何设备连进来")
        srv.close()
        return None, None
    log.append("   [OK] 有设备连入: %s:%d" % addr)
    data = read_stream(conn, seconds, log)
    srv.close()
    return conn, data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default="192.168.1.3")
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--seconds", type=float, default=15, help="判定成功后的采样时长")
    ap.add_argument("--mode", choices=["auto", "client", "server"], default="auto")
    ap.add_argument("--bind", default="0.0.0.0",
                    help="server 模式下监听的本地地址, 建议填雷达侧网卡 IP")
    args = ap.parse_args()

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    outdir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "probe_" + stamp)
    os.makedirs(outdir, exist_ok=True)

    log = []
    report = []
    report.append("雷达连接角色探测    %s" % stamp)
    report.append("目标 %s:%d   采样 %.0f s   模式 %s"
                   % (args.ip, args.port, args.seconds, args.mode))
    report.append("")

    role = "unknown"
    data = b""
    sock = None

    if args.mode in ("auto", "client"):
        sock, data = as_client(args.ip, args.port, args.seconds, log)
        if sock is not None:
            role = "client"

    if role == "unknown" and args.mode in ("auto", "server"):
        sock, data = as_server(args.port, args.seconds, log, bind_ip=args.bind)
        if sock is not None:
            role = "server"

    # ---------- 结论 ----------
    report.extend(log)
    report.append("")
    report.append("=" * 60)
    if role == "client":
        report.append("结论：**雷达是服务端，我们是客户端**")
        report.append("      -> 驱动实现成 TCP 客户端，连 %s:%d" % (args.ip, args.port))
        if not data:
            report.append("      但连上后对方没有主动发数据 —— 说明需要先发命令")
            report.append("      下一步：抓 DLL 在 StartRadar 时发了什么")
    elif role == "server":
        report.append("结论：**雷达是客户端，主动连我们**")
        report.append("      -> 驱动实现成 TCP 服务端，监听 %d 等它连入" % args.port)
    else:
        report.append("结论：两种方式都失败")
        report.append("      可能原因：")
        report.append("        - 雷达没通电 / 网线不通")
        report.append("        - 端口不是 %d" % args.port)
        report.append("        - 需要先建立另一种连接（如 UDP 探测）")
        report.append("      下一步：用 Wireshark 抓 DLL 的真实行为")

    if data:
        report.append("")
        report.append("数据大小: %d 字节" % len(data))
        report.append("前 256 字节:")
        report.append(hexdump(data))
        periods = find_frame_period(data)
        report.append("")
        if periods:
            # 大周期是小周期的整数倍时会同时命中，取"最大的高匹配周期"作为主判据
            strong = [p for p, r in periods if r > 0.9]
            primary = max(strong) if strong else periods[0][0]
            report.append("帧长自相关（周期, 匹配率）:")
            for p, r in sorted(periods, key=lambda x: -x[0])[:6]:
                tag = ""
                if p == primary:
                    tag = "   <-- 主判据"
                elif primary % p == 0:
                    tag = "   （是主周期的整数分之一，属正常）"
                report.append("    %6d 字节  %.1f%%%s" % (p, r * 100, tag))

            report.append("")
            if primary % 4096 == 0:
                report.append("[*] 主周期 %d = 4096 x %d -> 数据是裸的" % (primary, primary // 4096))
                report.append("    每 4096 字节就是一道(2048xint16)，客户端只需 recv 累积后切分")
            elif primary > 4096:
                report.append("[*] 主周期 %d 不是 4096 的整数倍 -> 存在额外包头" % primary)
                report.append("    包头长度约 %d 字节/帧" % (primary % 4096))
            else:
                report.append("[*] 主周期 %d 小于 4096，数据量可能不足，建议加大 --seconds" % primary)
        else:
            report.append("未发现明显周期 —— 数据量不足或需要更长采样")
            if len(data):
                report.append("（可加大 --seconds 再试）")

        with open(os.path.join(outdir, "data.bin"), "wb") as f:
            f.write(data)
        report.append("")
        report.append("原始数据: data.bin")

    report.append("=" * 60)

    text = "\n".join(report)
    with open(os.path.join(outdir, "report.txt"), "w", encoding="utf-8") as f:
        f.write(text)
    with open(os.path.join(outdir, "role.txt"), "w", encoding="utf-8") as f:
        f.write("role=%s\n" % role)
        f.write("\n".join(log))

    print(text)
    print("\n报告目录: %s" % outdir)

    for s in (sock,):
        try:
            if s:
                s.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
