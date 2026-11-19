# -*- coding: utf-8 -*-
"""假雷达服务器：在本机模拟雷达，记录客户端发来的命令包

    python fake_probe.py [--port 5000] [--seconds 10]

只在本机监听 TCP 端口，把收到的字节按已知命令前缀分组打印，
用来离线核对客户端实现（例如 tools/pure_radar_client.py）——
不需要真雷达，也不依赖任何厂商 DLL。
"""
import argparse
import socket
import time

KNOWN = {
    b"\xAA\xA0": 20,
    b"\xAA\xA1": 20,
    b"\xAA\xA2": 20,
    b"\xBB\xA0": 6,
    b"\xBB\x00": 2,
    b"\xBB\x01": 2,
}


def split_packets(raw):
    """按已知前缀切包；未知字节按 1 字节处理，便于发现新命令。"""
    out, i = [], 0
    while i < len(raw):
        size = KNOWN.get(raw[i:i + 2], 1)
        out.append(raw[i:i + size])
        i += size
    return out


def main():
    ap = argparse.ArgumentParser(description="假雷达服务器（只记录，不模拟数据）")
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--seconds", type=float, default=10.0)
    args = ap.parse_args()

    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", args.port))
    srv.listen(1)
    srv.settimeout(args.seconds)
    print("监听 127.0.0.1:%d，最长 %.0f 秒 ..." % (args.port, args.seconds))
    try:
        conn, _ = srv.accept()
    except socket.timeout:
        print("没有客户端连接")
        return
    conn.settimeout(0.2)
    raw = bytearray()
    t0 = time.time()
    while time.time() - t0 < args.seconds:
        try:
            data = conn.recv(65536)
        except socket.timeout:
            continue
        except OSError:
            break
        if not data:
            break
        raw.extend(data)
    conn.close()
    srv.close()

    print("收到 %d 字节" % len(raw))
    for i, pkt in enumerate(split_packets(bytes(raw))):
        print("  %2d  %3d  %s" % (i, len(pkt), " ".join("%02X" % b for b in pkt)))


if __name__ == "__main__":
    main()
