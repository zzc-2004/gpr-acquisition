# -*- coding: utf-8 -*-
"""
SEG-Y 采样间隔修补工具
======================
某些软件（ReflexW / RADAN）对采样间隔字段的解释不一样。
如果导入后时间轴不对，用这个脚本改掉文件里的 dt 字段，不用重新导出。

它会同时改：
    * 二进制头里的采样间隔（字节 3217-3218）
    * 每一道道头里的采样间隔（字节 117-118）

用法
----
    python fix_segy_dt.py <文件.segy>                # 只看当前值
    python fix_segy_dt.py <文件.segy> --set 1        # 改成 1
    python fix_segy_dt.py <文件.segy> --set 6 --dry  # 只看会改成什么

改之前会自动备份成 <文件>.segy.bak
"""
import argparse
import os
import struct
import sys

BIN_HDR = 3200
TRC_HDR = 240
AH_DT_OFF = 16        # 二进制头内偏移（对应 3217-3218）
TH_DT_OFF = 116       # 道头内偏移（对应 117-118）
TH_NS_OFF = 114


def read_heads(path):
    with open(path, "rb") as f:
        head = f.read(BIN_HDR + 400)
    bh = head[BIN_HDR:BIN_HDR + 400]
    ns = struct.unpack_from(">h", bh, 20)[0]
    dt = struct.unpack_from(">h", bh, AH_DT_OFF)[0]
    fmt = struct.unpack_from(">h", bh, 24)[0]
    text = head[:BIN_HDR].decode("ascii", "replace")
    return ns, dt, fmt, text


def patch(path, new_dt, dry=False):
    ns, dt, fmt, _text = read_heads(path)
    rec = TRC_HDR + ns * 2
    size = os.path.getsize(path)
    n_tr = (size - BIN_HDR - 400) // rec
    print("采样点数: %d   数据格式: %d   道数: %d" % (ns, fmt, n_tr))
    print("当前 dt 字段: %d" % dt)

    if new_dt is None:
        print("（未指定 --set，不改动）")
        return 0

    print("将改为: %d" % new_dt)
    if dry:
        print("（--dry：只预览）")
        return 0

    bak = path + ".bak"
    if not os.path.exists(bak):
        with open(path, "rb") as f:
            data = bytearray(f.read())
        with open(bak, "wb") as f:
            f.write(data)
        print("已备份: %s" % bak)
    else:
        with open(path, "rb") as f:
            data = bytearray(f.read())

    struct.pack_into(">h", data, BIN_HDR + AH_DT_OFF, int(new_dt))
    base = BIN_HDR + 400
    for i in range(n_tr):
        off = base + i * rec
        struct.pack_into(">h", data, off + TH_DT_OFF, int(new_dt))

    with open(path, "wb") as f:
        f.write(data)
    print("已修改 %d 道 + 1 个二进制头" % n_tr)
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--set", type=int, default=None, help="新的采样间隔字段值")
    ap.add_argument("--dry", action="store_true", help="只预览不写入")
    args = ap.parse_args()

    if not os.path.exists(args.path):
        print("文件不存在: %s" % args.path)
        return 2
    return patch(args.path, args.set, args.dry)


if __name__ == "__main__":
    sys.exit(main())
