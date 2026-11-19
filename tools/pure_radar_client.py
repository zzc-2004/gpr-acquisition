# -*- coding: utf-8 -*-
"""
纯 Python 雷达客户端（不依赖 RadarObject.dll）
==============================================
这是协议的参考实现，用来证明：只要知道协议，就完全可以不用厂商 DLL。

协议要点（见 docs/protocol_re_notes.md）：

    1. TCP 连 192.168.1.3:5000（DLL 是客户端，雷达是服务端）
    2. 发送 5 个初始化包（68 字节），**不要发 BB 01**
    3. 雷达随即持续推送 1024 字节的数据帧
    4. 帧结构：512 个 int16
         [0] 上一帧最后一个采样
         [1] 0x7FFF  同步字
         [2] 0x0000  固定
         [3] 通道号  1 或 2
         [4] 序号    逐帧递增
         [5..511]    507 个采样（int16 小端）

重要：
    * 雷达只接受**一个**连接。异常断开会让它卡住（表现为 ping 通、端口拒绝），
      需要断电 10 秒重启。
    * 实测发 `BB 01` 会让数据流停止，所以**不要发**。
    * 真正替换 DLL 前请先跑本脚本验证链路。

用法：
    python pure_radar_client.py                  # 采 10 秒，统计并保存
    python pure_radar_client.py --seconds 30     # 采 30 秒
    python pure_radar_client.py --raw dump.bin   # 原始字流落盘
"""
import argparse
import socket
import struct
import sys
import time

RADAR_IP = "192.168.1.3"
RADAR_PORT = 5000

INIT_PACKETS = [
    bytes.fromhex("BB A0 00 01 00 09"),
    # 第 6-7 字节 = 每帧采样数（大端）：0x0800=2048 与厂商 DLL 一致；
    # 0x0200=512 是设备的低速模式（帧 1024 字节，速率只有 1/4）
    bytes.fromhex("AA A0 00 01 00 09 08 00 00 02 D4 02 00 00 00 00 00 00 00 00"),
    bytes.fromhex("AA A1 00 00 D7 A0 00 00 00 64 00 00 00 00 00 00 00 00 00 00"),
    bytes.fromhex("AA A2 0A 3D 3C 37 1D 9F 00 00 0A 3D 3C 37 1D 9F 00 00 00 00"),
    bytes.fromhex("BB 00"),
]

FRAME_BYTES = 4096          # 2048 采样/帧时
FRAME_VALUES = 2048
SAMPLES_PER_FRAME = 2043
SYNC = 0x7FFF


def parse_frames(raw):
    """从字节流里切出数据帧，返回 [(channel, seq, samples_tuple), ...]"""
    frames = []
    i = 0
    n = len(raw)
    while True:
        j = raw.find(b"\xFF\x7F", i)
        if j < 0 or j + FRAME_BYTES > n:
            break
        base = j - 2
        if base < 0:
            i = j + 2
            continue
        prev, sync, zero, ch, seq = struct.unpack_from("<5h", raw, base)
        if sync != SYNC or zero != 0 or ch not in (1, 2):
            i = j + 2
            continue
        samples = struct.unpack_from("<%dh" % SAMPLES_PER_FRAME, raw, base + 10)
        frames.append((ch, seq, samples))
        i = base + FRAME_BYTES
    return frames


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--raw", default=None, help="原始字流另存为文件")
    ap.add_argument("--out-prefix", default="pure")
    args = ap.parse_args()

    print("连接 %s:%d ..." % (RADAR_IP, RADAR_PORT))
    s = socket.create_connection((RADAR_IP, RADAR_PORT), timeout=5)
    s.settimeout(0.5)
    print("  已连接")

    for p in INIT_PACKETS:
        s.sendall(p)
        time.sleep(0.03)
    print("  初始化包已发完（%d 字节），开始接收" % sum(map(len, INIT_PACKETS)))

    buf = bytearray()
    t0 = time.time()
    while time.time() - t0 < args.seconds:
        try:
            d = s.recv(262144)
        except socket.timeout:
            continue
        except Exception as e:
            print("  读异常: %s" % e)
            break
        if not d:
            print("  设备关闭了连接")
            break
        buf.extend(d)
    el = time.time() - t0

    # 优雅关闭：先 shutdown 再 close，减少把设备卡住的概率
    try:
        s.shutdown(socket.SHUT_RDWR)
    except Exception:
        pass
    s.close()

    print("")
    print("接收 %.2f 秒，共 %d 字节（%.1f KB/s）"
          % (el, len(buf), len(buf) / 1024 / max(el, 1e-9)))

    raw = bytes(buf)
    if args.raw:
        with open(args.raw, "wb") as f:
            f.write(raw)
        print("原始流已保存: %s" % args.raw)

    frames = parse_frames(raw)
    print("解析出 %d 帧（%.1f 帧/秒）" % (len(frames), len(frames) / max(el, 1e-9)))
    if not frames:
        print("没有解析到有效帧")
        return 1

    for ch in (1, 2):
        seqs = [sq for c, sq, _ in frames if c == ch]
        if not seqs:
            continue
        gaps = [seqs[k + 1] - seqs[k] for k in range(len(seqs) - 1)]
        lost = sum(1 for g in gaps if g != 1)
        print("  CH%d: %d 帧  序号 %d..%d  断点 %d 处"
              % (ch, len(seqs), min(seqs), max(seqs), lost))

        data = []
        for c, _sq, smp in frames:
            if c == ch:
                data.extend(smp)
        path = "%s_ch%d.bin" % (args.out_prefix, ch - 1)
        with open(path, "wb") as f:
            f.write(struct.pack("<%dh" % len(data), *data))
        import numpy as np
        a = np.array(data, dtype=np.int16)
        print("      %d 采样 -> %s   峰值=%d 均值=%.0f"
              % (len(data), path, int(abs(a).max()), float(abs(a).mean())))

    print("")
    print("完成：全程未加载 RadarObject.dll")
    return 0


if __name__ == "__main__":
    sys.exit(main())
