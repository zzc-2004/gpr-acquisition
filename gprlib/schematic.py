"""标定示意图：正投影铜板阵列与悬置双通道天线。"""

from functools import lru_cache
from math import cos, pi, sin

from PIL import Image, ImageDraw


@lru_cache(maxsize=6)
def plate_view(w, dark):
    """以板宽为水平单位，悬空高度只作示意。"""
    w = int(w)
    h = round(w * 0.64)
    s = max(4, (w + 599) // 600 * 2)
    img = Image.new("RGB", (600 * s, 384 * s), "#141414" if dark else "#ffffff")
    draw = ImageDraw.Draw(img)
    z_offset = 0

    def point(x, y, z):
        return round(s * (300 + 124 * (x - y))), round(
            s * (235 + 59 * (x + y) - z - z_offset)
        )

    def edge(points, color, weight=1):
        draw.line([point(*v) for v in points], color, round(weight * s), joint="curve")

    def face(points, color, stroke=None, weight=1):
        draw.polygon([point(*v) for v in points], color)
        if stroke:
            edge([*points, points[0]], stroke, weight)

    def circle(x, y, z, radius, color, stroke=None):
        u, v = point(x, y, z)
        rx, ry = round(radius * s), round(radius * s * 59 / 124)
        draw.ellipse((u - rx, v - ry, u + rx, v + ry), color, stroke, width=s)

    def rect(x, y, a, b, f=0):
        # 倒角按投影前的板面尺寸确定。
        return [
            (x - a + f, y - b),
            (x + a - f, y - b),
            (x + a, y - b + f),
            (x + a, y + b - f),
            (x + a - f, y + b),
            (x - a + f, y + b),
            (x - a, y + b - f),
            (x - a, y - b + f),
        ]

    def slab(x, y, z, a, b, t, colors, stroke, f=0, weight=1):
        top, right, front = colors
        outline = rect(x, y, a, b, f)
        for i, color in ((2, right), (3, right), (4, front)):
            if i == 3 and not f:
                continue
            u, v = outline[i : i + 2]
            face([(*u, z), (*v, z), (*v, z + t), (*u, z + t)], color, stroke, weight)
        face([(*p, z + t) for p in outline], top, stroke, weight)

    # 五片独立、共面的铜板。保留厚度和分缝，板心为投影对中标记。
    copper = (
        ("#c78c65", "#945534", "#a86542") if dark else ("#d79a70", "#9b5838", "#b5714c")
    )
    rim = "#f3bd95" if dark else "#814627"
    mark = "#804627"
    for i, j in ((-1, 0), (0, -1), (0, 0), (1, 0), (0, 1)):
        x, y = i * 1.119, j * 1.119
        slab(x, y, -5, 0.5, 0.5, 5, copper, rim, weight=1.15)
    for i, j in ((0.073, 0), (0, 0.073)):
        edge([(-i, -j, 0), (i, j, 0)], mark, 1.35)

    # 四根虚线仅表示投影关系，圆环为投影落点。
    for a in (-0.389, 0.389):
        for b in (-0.286, 0.286):
            circle(a, b, 0, 4, copper[0], mark)
            for z in range(5, 121, 10):
                ink = "#ecebea" if dark else "#4d4d4d"
                edge([(a, b, z), (a, b, z + 5)], ink, 1.5)

    # 天线的内部标高相对外壳底面保持不变，整机抬高留出投影净空。
    z_offset = 13

    line = "#31363b"
    outline = "#c9ced2" if dark else line
    metal = ("#ebecee", "#a6acb1", "#c8cdd0")
    frame = ("#b5bcc1", "#81898e", "#9da4a8")
    seal = ("#727b81", "#3e454b", "#575f65")
    # 黑色底罩、橡胶防护边和铝合金仪器壳。
    slab(0, 0, 111, 0.506, 0.35, 9, seal, outline, 0.054, 1.5)
    slab(0, 0, 120, 0.536, 0.378, 5, frame, outline, 0.055, 1.35)
    slab(0, 0, 125, 0.513, 0.356, 23, metal, line, 0.041, 1.3)
    slab(0, 0, 148, 0.528, 0.371, 5, metal, line, 0.046, 1.35)
    # 侧向散热开槽及状态指示。
    for i in range(10):
        x = -0.379 + i * 0.036
        edge([(x, 0.356, 130), (x, 0.356, 143)], line, 2.3)
    face(
        [
            (0.116, 0.356, 131),
            (0.379, 0.356, 131),
            (0.379, 0.356, 142),
            (0.116, 0.356, 142),
        ],
        "#4d555b",
        line,
    )
    for x, col in ((0.16, "#97c095"), (0.21, "#d3a36b")):
        edge([(x, 0.356, 136.5), (x + 0.024, 0.356, 136.5)], col, 3)

    # 双通道圆形插座。沿 x 轴挤出法兰、锁紧环、黑色内孔。
    def flange(x, y, radius, n=24):
        return [
            (
                x,
                y + radius / 157 * cos(2 * pi * i / n),
                136 + radius * sin(2 * pi * i / n),
            )
            for i in range(n)
        ]

    for y in (-0.164, 0.115):
        for x, r, col, n in (
            (0.516, 11.5, "#7d858b", 6),
            (0.538, 11.5, "#c4c9cc", 6),
            (0.578, 9, "#899296", 24),
            (0.585, 8.8, "#dfe3e5", 24),
            (0.586, 5.5, "#353b40", 24),
            (0.587, 1.7, "#e0ad7f", 24),
        ):
            face(flange(x, y, r, n), col, line, 0.9)

    # 检修盖与铣槽，螺钉和提手底座。
    hatch = rect(0, 0, 0.394, 0.244, 0.03)
    face([(*p, 153) for p in hatch], "#d2d6d9", "#646a6f", 1.2)
    for x in (-0.442, 0.442):
        for y in (-0.289, 0.289):
            circle(x, y, 153, 4.3, "#81898f", line)
            edge([(x - 0.012, y, 153), (x + 0.012, y, 153)], "#f1f3f5", 1)
    for y in (-0.183, -0.136, 0.136, 0.183):
        edge([(-0.325, y, 153), (0.325, y, 153)], "#81898e", 1.2)
    for x in (-0.275, 0.275):
        slab(x, 0, 153, 0.066, 0.075, 3, frame, line, 0.017)
        slab(x, 0, 156, 0.038, 0.041, 13, seal, line)
    slab(
        0, 0, 169, 0.313, 0.041, 7, ("#747d84", "#40484e", "#535b61"), line, 0.019, 1.3
    )

    return img.resize((w, h), Image.Resampling.LANCZOS)


def plate_preview(w, source_w, dark):
    return plate_view(source_w, dark).resize(
        (w, round(w * 0.64)), Image.Resampling.BILINEAR
    )
