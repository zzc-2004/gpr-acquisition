"""界面矢量图标、铜板摆放示意图。源图按屏幕像素重绘，无外部资源。"""

import math
from functools import lru_cache

from PIL import Image, ImageDraw

LIGHT = dict(
    bg="#ffffff",
    side="#f7f7f7",
    card="#ffffff",
    edge="#e5e5e5",
    text="#1b1b1b",
    sub="#555555",
    muted="#727272",
    tint="#e9e9e9",
    primary="#202020",
    on_primary="#ffffff",
    pressed="#3b3b3b",
    disabled="#999999",
    blue="#2265a7",
    green="#15704d",
    mint="#dff3e9",
    red="#af3936",
    pale="#fceeee",
    orange="#9a5218",
    grid="#dedede",
    hover="#eeeeee",
    track="#d5d5d5",
    soft="#f7f7f7",
    scan="#fafafa",
    tool="#282828",
    toolink="#fafafa",
)
DARK = dict(
    bg="#141414",
    side="#1c1c1c",
    card="#1c1c1c",
    edge="#353535",
    text="#f1f1f1",
    sub="#bebebe",
    muted="#a0a0a0",
    tint="#333333",
    primary="#ebebeb",
    on_primary="#181818",
    pressed="#d6d6d6",
    disabled="#808080",
    blue="#8ec3f3",
    green="#68c299",
    mint="#223830",
    red="#ed8982",
    pale="#412925",
    orange="#e9ac65",
    grid="#393939",
    hover="#2a2a2a",
    track="#515151",
    soft="#242424",
    scan="#191919",
    tool="#393939",
    toolink="#ffffff",
)


def resize(im, size):
    return im.resize(size, Image.Resampling.LANCZOS)


@lru_cache(maxsize=96)
def surface(w, h, radius, fill, edge, border):
    # 只为圆角做超采样，宽面板随窗口缩放时无需整块放大。
    r = min(w // 2, h // 2, radius)
    im = Image.new("RGBA", (w, h), fill)
    if border:
        ImageDraw.Draw(im).rectangle((0, 0, w - 1, h - 1), outline=edge, width=border)
    if r:
        corner = Image.new("RGBA", (8 * r, 8 * r))
        ImageDraw.Draw(corner).ellipse(
            (0, 0, 8 * r - 1, 8 * r - 1), fill=fill, outline=edge, width=4 * border
        )
        corner = resize(corner, (2 * r, 2 * r))
        for x in (0, 1):
            for y in (0, 1):
                im.paste(
                    corner.crop((x * r, y * r, (x + 1) * r, (y + 1) * r)),
                    (x * (w - r), y * (h - r)),
                )
    return im


@lru_cache(maxsize=192)
def icon(name, size, color):
    s = 5 * size / 24
    im = Image.new("RGBA", (size * 5, size * 5))
    d = ImageDraw.Draw(im)

    def line(*pts, c=color, w=1.65):
        lw = max(1, round(w * s))
        d.line([round(v * s) for v in pts], c, lw, joint="curve")
        for x, y in (pts[:2], pts[-2:]):
            r = lw / 2
            d.ellipse((x * s - r, y * s - r, x * s + r, y * s + r), fill=c)

    def circle(x, y, r, fill=None, c=color, w=1.65):
        d.ellipse(
            ((x - r) * s, (y - r) * s, (x + r) * s, (y + r) * s), fill, c, round(w * s)
        )

    def box(x, y, a, b, r=2, fill=None, c=color):
        d.rounded_rectangle(
            (x * s, y * s, a * s, b * s), r * s, fill, c, round(1.65 * s)
        )

    def poly(*pts, c=color):
        d.polygon([v * s for v in pts], c)

    if name == "logo":
        # 双曲线反射与地层剖面。
        for v in (3.5, 10.0):
            line(
                2,
                v + 6,
                6,
                v + 2.5,
                9,
                v + 0.6,
                12,
                v,
                15,
                v + 0.6,
                18,
                v + 2.5,
                22,
                v + 6,
                w=2.1,
            )
        line(2, 21, 22, 21, w=2.1)
    elif name == "panel":
        box(2, 4, 22, 20, 2.5)
        line(9, 4, 9, 20)
    elif name == "language":
        circle(12, 12, 9.5)
        line(3, 12, 21, 12)
        d.ellipse(
            (8 * s, 2.5 * s, 16 * s, 21.5 * s), outline=color, width=round(1.5 * s)
        )
    elif name == "layers":
        line(2, 7, 12, 2.5, 22, 7, 12, 11.5, 2, 7)
        for y in (12, 16.8):
            line(2, y, 12, y + 4.6, 22, y)
    elif name in ("pulse", "live"):
        line(2, 12, 6, 12, 9, 4, 13, 20, 16.5, 8, 18.5, 12, 22, 12)
    elif name == "check":
        circle(12, 12, 9.4)
        line(7.8, 12.1, 10.7, 15, 16.5, 9)
    elif name == "devices":
        box(2.5, 3.5, 21.5, 16.5)
        line(8, 20.5, 16, 20.5)
        line(12, 17, 12, 20)
        line(6, 10, 9, 10, 10.5, 7, 13, 13, 14.5, 10, 18, 10, w=1.45)
    elif name == "folder":
        line(
            2,
            8,
            2,
            5,
            3,
            4,
            9,
            4,
            11.5,
            7,
            20,
            7,
            22,
            9,
            22,
            18,
            20.5,
            20,
            3.5,
            20,
            2,
            18,
            2,
            8,
        )
    elif name in ("calc", "chart"):
        line(3, 3, 3, 20, 21, 20)
        for x, y in ((8, 12), (13, 5), (18, 9)):
            line(x, y, x, 16, w=2.3)
    elif name in ("export", "import"):
        t = 1 if name == "export" else -1
        line(3, 15, 3, 19, 4, 20, 20, 20, 21, 19, 21, 15)
        line(12, 3, 12, 15)
        line(7, 9 + t, 12, 9 + 6 * t, 17, 9 + t)
    elif name == "radar":
        circle(12, 12, 9.5)
        circle(12, 12, 5.6, w=1.45)
        circle(12, 12, 1.5, fill=color)
        line(12, 12, 20, 4)
    elif name == "wheel":
        circle(12, 12, 9.5)
        circle(12, 12, 3)
        for i in range(3):
            a = math.radians(30 + 120 * i)
            line(
                12 + 3 * math.cos(a),
                12 + 3 * math.sin(a),
                12 + 9 * math.cos(a),
                12 + 9 * math.sin(a),
            )
    elif name == "sun":
        circle(12, 12, 4.5)
        for i in range(8):
            a = i * math.pi / 4
            line(
                12 + 8 * math.cos(a),
                12 + 8 * math.sin(a),
                12 + 10 * math.cos(a),
                12 + 10 * math.sin(a),
            )
    elif name == "moon":
        circle(12, 12, 9.5, fill=color)
        circle(16, 7.4, 8, fill="#00000000", c="#00000000")
    elif name == "help":
        circle(12, 12, 9.6)
        d.arc((9 * s, 6.6 * s, 15 * s, 12.5 * s), 185, 448, color, round(1.65 * s))
        line(12, 12.5, 12, 13.5)
        circle(12, 17, 0.85, fill=color)
    elif name == "arrow":
        line(3.5, 12, 20, 12)
        line(14, 6, 20, 12, 14, 18)
    elif name == "right":
        line(9, 6, 15, 12, 9, 18)
    elif name == "left":
        line(15, 6, 9, 12, 15, 18)
    elif name == "down":
        line(6, 9, 12, 15, 18, 9)
    elif name == "clock":
        circle(12, 12, 9.5)
        line(12, 6.7, 12, 12, 16, 14)
    elif name == "play":
        poly(6, 3, 21, 12, 6, 21)
    elif name == "pause":
        for x in (8, 16):
            line(x, 5, x, 19, w=4)
    elif name == "stop":
        box(5, 5, 19, 19, 2, fill=color)
    elif name == "plus":
        line(12, 4, 12, 20)
        line(4, 12, 20, 12)
    elif name == "edit":
        line(4, 15, 16, 3, 21, 8, 9, 20, 3, 21, 4, 15)
        line(13, 6, 18, 11)
    elif name == "refresh":
        d.arc((3 * s, 3 * s, 21 * s, 21 * s), -35, 305, color, round(1.65 * s))
        line(13.5, 7, 19.5, 7, 19.5, 1.5)
    elif name == "search":
        circle(10, 10, 7)
        line(15.5, 15.5, 21, 21)
    elif name == "more":
        for x in (5, 12, 19):
            circle(x, 12, 1.35, fill=color)
    elif name in ("file", "sheet"):
        line(5, 3, 14, 3, 19, 8, 19, 21, 5, 21, 5, 3)
        line(14, 3, 14, 8, 19, 8)
        if name == "sheet":
            line(9.5, 11, 14.5, 17)
            line(9.5, 17, 14.5, 11)
        else:
            line(9, 12, 15, 12)
            line(9, 16, 13, 16)
    elif name == "swap":
        line(3, 8, 20, 8, 16, 4)
        line(21, 16, 4, 16, 8, 20)
    elif name == "target":
        circle(12, 12, 7.8)
        circle(12, 12, 2.2)
        for a, b in ((1, 6), (18, 23)):
            line(a, 12, b, 12)
            line(12, a, 12, b)
    elif name == "sliders":
        for y, x in ((7, 8), (17, 16)):
            line(3, y, x - 3, y)
            line(x + 3, y, 21, y)
            circle(x, y, 2.7)
    elif name == "grid":
        for x in (3, 14):
            for y in (3, 14):
                box(x, y, x + 7, y + 7, 1.5)
    elif name == "list":
        for y in (5, 12, 19):
            line(8, y, 21, y)
            circle(3, y, 1, fill=color)
    elif name == "open":
        line(10, 5, 4, 5, 4, 20, 19, 20, 19, 14)
        line(10, 14, 20, 4)
        line(13, 4, 20, 4, 20, 11)
    else:
        raise KeyError(name)
    return resize(im, (size, size))


@lru_cache(maxsize=16)
def folder_image(w, variant):
    """直边文件夹，采用哑光纸张分层，颜色区分文件类型。"""
    s = 4 * w / 76
    im = Image.new("RGBA", (w * 4, round(61 * s)))
    d = ImageDraw.Draw(im)
    spine, front = [
        ("#567997", "#8caec9"),
        ("#57897c", "#8db6a7"),
        ("#888585", "#b1aeae"),
        ("#b08747", "#dbb574"),
    ][variant]

    def shape(coords, fill):
        d.polygon([round(v * s) for v in coords], fill=fill)

    shape(
        [3, 6, 5, 4, 29, 4, 36, 11, 71, 11, 73, 13, 73, 54, 71, 56, 5, 56, 3, 54], spine
    )
    shape([9, 14, 67, 14, 67, 35, 9, 35], "#eaeaea")
    shape([7, 17, 69, 17, 69, 35, 7, 35], "#fafafa")
    shape([1, 23, 3, 21, 73, 21, 75, 23, 73, 55, 71, 57, 5, 57, 3, 55], front)
    return resize(im, (w, round(w * 61 / 76)))
