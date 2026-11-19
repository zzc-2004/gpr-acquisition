# -*- coding: utf-8 -*-
"""校验 exe 内嵌图标的四角透明度（圆角判定）"""
import sys, io
import pefile
from PIL import Image


def main(exe):
    pe = pefile.PE(exe)
    rows = []
    for entry in pe.DIRECTORY_ENTRY_RESOURCE.entries:
        if entry.id != 3:      # RT_ICON
            continue
        for e in entry.directory.entries:
            for lang in e.directory.entries:
                d = lang.data.struct
                blob = pe.get_data(d.OffsetToData, d.Size)
                if blob[:8] != b"\x89PNG\r\n\x1a\n":
                    continue
                im = Image.open(io.BytesIO(blob)).convert("RGBA")
                w, h = im.size
                a = [im.getpixel((0, 0))[3], im.getpixel((w - 1, 0))[3],
                     im.getpixel((0, h - 1))[3], im.getpixel((w - 1, h - 1))[3]]
                rows.append((w, h, len(blob), a))
    if not rows:
        print("没有找到 RT_ICON 资源")
        return 1
    rows.sort()
    ok = True
    for w, h, n, a in rows:
        good = max(a) <= 8          # 允许极轻微的边缘不透明度
        ok = ok and good
        print("  %3dx%-3d %6d bytes  四角alpha=%s  %s"
              % (w, h, n, a, "圆角 OK" if good else "不透明 -> 方形"))
    print("结论:", "圆角图标已正确嵌入" if ok else "图标仍是方的")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
