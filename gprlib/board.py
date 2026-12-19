"""画布控件。逻辑尺寸用 96 DPI 像素，图标和文字按实际 DPI 绘制。"""

import tkinter as tk
from dataclasses import dataclass
from functools import lru_cache
from tkinter import font, ttk

from PIL import ImageTk

from . import artwork as art
from .i18n import T


@dataclass
class Action:
    key: str
    bounds: tuple
    command: object
    drag: object = None
    tip: str = ""
    style: str = ""
    layer: int = 0


class Board:
    def setup_board(self):
        root = self.root
        self.dark = self.settings.get("theme") == "dark"
        self.p = art.DARK if self.dark else art.LIGHT
        root.configure(bg=self.p["bg"])
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        self.scale = min(
            max(root.winfo_fpixels("1i") / 96, 1), sw / 1000, (sh - 85) / 640
        )
        w, h = min(self.px(1360), sw - 48), min(self.px(868), sh - 100)
        root.minsize(self.px(960), self.px(610))
        root.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 2 - 25)}")
        self.canvas = c = tk.Canvas(
            root, highlightthickness=0, bg=self.p["bg"], takefocus=1
        )
        c.pack(fill="both", expand=True)
        self.images = []
        self._nodes = []
        self._pos = 0
        self._tip_timer = self._tip_key = self._tip_image = None
        self._tip_open = False
        self._cursor = ""
        self._resizing = False
        self._settle_timer = None
        self._canvas_color = self.p["bg"]
        self.measure = lru_cache(maxsize=1024)(self._measure)
        self._tip_message = ""
        self.actions = []
        self._context = {}
        self._context_images = []
        self.pending = self.pressed = self.hover = self.focus_key = None
        self.dragging = False
        self.width, self.height = w / self.scale, h / self.scale
        self.face = lru_cache(maxsize=96)(self._font)
        self.assets = lru_cache(maxsize=140)(self._asset)
        self.style_dialogs()
        c.bind("<Configure>", self._resize)
        c.bind("<Button-1>", self._press)
        c.bind("<ButtonRelease-1>", self._release)
        c.bind("<Button-3>", self._right_click)
        c.bind("<Motion>", self._motion)
        c.bind("<Leave>", lambda e: self._highlight(None))
        c.bind("<FocusOut>", lambda e: self._dismiss_tip())
        c.bind("<Destroy>", lambda e: self._stop_board())
        c.bind("<Tab>", lambda e: self._tab(1))
        c.bind("<Shift-Tab>", lambda e: self._tab(-1))
        c.bind("<Return>", self._activate)
        c.bind("<space>", self._activate)
        c.bind("<MouseWheel>", self.on_wheel)
        c.bind("<Escape>", self._escape)
        c.bind("<F5>", lambda e: self.reload())
        c.bind("<F2>", lambda e: self.rename_focused())
        c.bind("<Control-f>", lambda e: self.search())
        c.focus_set()

    def px(self, n):
        return round(n * self.scale)

    def _stop_board(self):
        for handle in (self._tip_timer, self._settle_timer):
            if handle:
                self.root.after_cancel(handle)
        self._tip_timer = self._settle_timer = None
        self._nodes.clear()
        self.measure.cache_clear()
        self._tip_image = None

    def _resize(self, event):
        if event.width < 2 or event.height < 2 or self._closing:
            return
        if self._tip_key or self.hover:
            self._highlight(None)
        self.width, self.height = event.width / self.scale, event.height / self.scale
        if self._settle_timer:
            self.root.after_cancel(self._settle_timer)
        self._resizing = bool(self._nodes)
        self._settle_timer = self.root.after(130, self._settled)
        # Win32 边框拖动会嵌入一层消息循环。此处若 after_idle，Tk 会先把旧布局
        # 铺到新客户区，随后再画新布局。趁本次画布尚未重绘，先同步更新坐标。
        if not self._resizing:
            self.invalidate()
            return
        if self.pending:
            self.root.after_cancel(self.pending)
            self.pending = None
        self.render()

    def _settled(self):
        self._settle_timer = None
        if self._resizing:
            self._resizing = False
            if self.page in ("cal", "live"):
                self.invalidate()

    def begin_frame(self):
        self._pos = 0
        self.images.clear()
        self.actions.clear()
        self._context.clear()
        self.canvas.delete("context-icon")
        self._context_images.clear()
        if self._canvas_color != self.p["bg"]:
            self._canvas_color = self.p["bg"]
            self.canvas.configure(bg=self._canvas_color)

    def _trim(self):
        if self._pos < len(self._nodes):
            self.canvas.delete(*(node[0] for node in self._nodes[self._pos :]))
            del self._nodes[self._pos :]

    def paint(self, kind, *coords, **options):
        """保留 Tk 图元及绘制顺序。相同内容只移动坐标，不变的文字、图标不重建。"""
        i = self._pos
        if i < len(self._nodes):
            item, old_kind, old_coords, old = self._nodes[i]
            if old_kind != kind or old.keys() != options.keys():
                self._trim()
            else:
                if old_coords != coords:
                    self.canvas.coords(item, *coords)
                if old != options:
                    self.canvas.itemconfigure(item, **options)
                self._nodes[i] = (item, kind, coords, options)
        if i == len(self._nodes):
            item = getattr(self.canvas, "create_" + kind)(*coords, **options)
            self._nodes.append((item, kind, coords, options))
        self._pos += 1
        return item

    def end_frame(self):
        self._trim()
        if self.hover or self.focus_key:
            keys = {a.key for a in self.actions}
            if self.focus_key not in keys:
                self.focus_key = None
            self._highlight(self.hover if self.hover in keys else None)
        if self._tip_open:
            self.canvas.tag_raise("tip")
        if self.dragging:
            self.canvas.tag_raise("ghost")

    def _measure(self, size, bold, latin, text):
        return self.face(size, bold, latin).measure(text)

    def invalidate(self, *_):
        if not self.pending and not self._closing:
            self.pending = self.root.after_idle(self.render)

    def _font(self, size, bold, latin):
        return font.Font(
            self.root,
            family=("Segoe UI Semibold" if bold else "Segoe UI")
            if latin
            else "Microsoft YaHei UI",
            size=-self.px(size),
            weight="bold" if bold and not latin else "normal",
        )

    def _asset(self, fn, args):
        return ImageTk.PhotoImage(fn(*args), master=self.root)

    def col(self, key):
        return self.p.get(key, key)

    def image(self, x, y, fn, *args, anchor="nw"):
        im = self.assets(fn, args)
        self.images.append(im)
        return self.paint("image", self.px(x), self.px(y), anchor=anchor, image=im)

    def box(self, x, y, w, h, fill="card", r=12, edge=None):
        if w <= 0 or h <= 0:
            return
        col = self.col(fill)
        if not r or w * h > 32000:
            return self.paint(
                "rectangle",
                self.px(x),
                self.px(y),
                self.px(x + w),
                self.px(y + h),
                fill=col,
                outline=self.col(edge) if edge else "",
            )
        return self.image(
            x,
            y,
            art.surface,
            self.px(w),
            self.px(h),
            self.px(r),
            col,
            self.col(edge) if edge else None,
            max(1, self.px(1)) if edge else 0,
        )

    def line(self, x, y, X, Y, col="edge", dash=None):
        self.paint(
            "line",
            *map(self.px, (x, y, X, Y)),
            fill=self.col(col),
            width=1,
            dash=dash or (),
        )

    def dot(self, x, y, r, c):
        self.box(x - r, y - r, 2 * r, 2 * r, c, r)

    def text(
        self,
        x,
        y,
        t,
        size=14,
        c="text",
        bold=False,
        anchor="w",
        maxw=None,
        latin=False,
        wrap=None,
    ):
        f = self.face(size, bold, latin)
        t = str(t)
        if maxw and self.measure(size, bold, latin, t) > self.px(maxw):
            lo, hi = 0, len(t)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if self.measure(size, bold, latin, t[:mid] + "…") <= self.px(maxw):
                    lo = mid
                else:
                    hi = mid - 1
            t = t[:lo] + "…"
        self.paint(
            "text",
            self.px(x),
            self.px(y),
            text=t,
            font=f,
            anchor=anchor,
            fill=self.col(c),
            width=self.px(wrap) if wrap else 0,
        )

    def icon(self, x, y, name, c="sub", n=19):
        self.image(x, y, art.icon, name, self.px(n), self.col(c), anchor="center")

    def action(self, key, x, y, w, h, command, drag=None, tip="", style=""):
        if command or tip:
            layer = self._nodes[self._pos - 1][0] if self._pos else 0
            self.actions.append(
                Action(key, (x, y, w, h), command, drag, tip, style, layer)
            )

    def button(
        self,
        key,
        x,
        y,
        w,
        title,
        cmd,
        icon=None,
        kind="normal",
        h=36,
        tip="",
        context=None,
    ):
        # 次级操作仅在悬停时显示底色，键盘聚焦才绘制焦点线。
        main = kind == "main"
        ink = "on_primary" if main else ("red" if kind == "danger" else "text")
        if not cmd:
            ink = "disabled"
        if main or kind == "soft":
            self.box(x, y, w, h, "primary" if main and cmd else "tint", 6)
        foreground = self._pos
        n = 14
        label = str(title)
        tw = self.measure(n, False, False, label) / self.scale
        iconwidth = 24 if icon and label else 0
        left = x + (w - min(tw, w - iconwidth - 10) - iconwidth) / 2
        if icon and context is not None:
            self._context[key] = (context, icon)
        elif icon:
            self.icon(
                left + 8 if label else x + w / 2,
                y + h / 2,
                icon,
                ink,
                16 if label else 17,
            )
        if label:
            self.text(
                x + (w + iconwidth) / 2,
                y + h / 2,
                label,
                n,
                ink,
                False,
                "center",
                w - iconwidth - 8,
            )
        if not tip:
            tip = label
        if not cmd:
            tip = (tip + "\n" if tip else "") + (
                T("离线模式下不可用", "Unavailable offline")
                if self.offline and key in ("start", "calibrate", "detail")
                else T("当前不可用", "Unavailable")
            )
        self.action(key, x, y, w, h, cmd, tip=tip, style=kind if cmd else "disabled")
        if cmd and (main or kind == "soft") and foreground < self._pos:
            self.actions[-1].layer = self._nodes[foreground][0]

    def badge(self, x, y, t, fg="green", bg="mint", right=False):
        self.text(x, y, t, 14, fg, anchor="e" if right else "w")

    def _at(self, e):
        x, y = e.x / self.scale, e.y / self.scale
        for a in reversed(self.actions):
            l, t, w, h = a.bounds
            if l <= x <= l + w and t <= y <= t + h:
                return a

    def _dismiss_tip(self):
        if self._tip_timer is not None:
            self.root.after_cancel(self._tip_timer)
            self._tip_timer = None
        if self._tip_open:
            self.canvas.delete("tip")
        self._tip_key = self._tip_image = None
        self._tip_message = ""
        self._tip_open = False

    def _show_tip(self):
        self._tip_timer = None
        if self._closing or self.pressed or self.dragging or self.root.grab_current():
            return
        action = next((a for a in self.actions if a.key == self._tip_key), None)
        if not action or self.hover != action.key or not action.tip:
            return
        x, y, w, h = action.bounds
        f = self.face(13, False, False)
        length = min(
            510,
            self.width - 42,
            self.measure(13, False, False, action.tip) / self.scale + 20,
        )
        cx = min(max(x + w / 2, length / 2 + 9), self.width - length / 2 - 9)
        cy = y + h
        # 画在同一画布上，避免焦点跳动和无边框提示窗挡住鼠标。
        text = self.canvas.create_text(
            self.px(cx),
            self.px(cy),
            text=action.tip,
            font=f,
            justify="left",
            width=self.px(length - 16),
            tags="tip",
            fill=self.p["toolink"],
        )
        l, t, r, b = self.canvas.bbox(text)
        top = self.px(cy + 14)
        if top + b - t > self.px(self.height - 10):
            top = self.px(y - 14) - (b - t)
        offset = max(self.px(10), top) - t
        if offset:
            self.canvas.move(text, 0, offset)
        self._tip_image = self.assets(
            art.surface,
            (
                r - l + self.px(16),
                b - t + self.px(11),
                self.px(5),
                self.p["tool"],
                None,
                0,
            ),
        )
        shape = self.canvas.create_image(
            l - self.px(8),
            t - self.px(5) + offset,
            anchor="nw",
            image=self._tip_image,
            tags="tip",
        )
        self.canvas.tag_lower(shape, text)
        self._tip_open = True

    def _highlight(self, key):
        self.hover = key
        a = next((a for a in self.actions if a.key == (key or self.focus_key)), None)
        if (
            key != self._tip_key
            or (a and a.tip != self._tip_message)
            or self.pressed
            or self.dragging
        ):
            self._dismiss_tip()
            if key and a and a.tip and not self.pressed and not self.dragging:
                self._tip_key, self._tip_message = key, a.tip
                self._tip_timer = self.root.after(430, self._show_tip)
        self.canvas.delete("highlight")
        self.canvas.delete("context-icon")
        self._context_images.clear()
        if a and self._context and not self.dragging:
            # 网格只在当前项目上显示操作，同时保留 Tab 和 F2 的访问路径。
            owner = self._context.get(a.key, (a.key, None))[0]
            for control in self.actions:
                parent, icon = self._context.get(control.key, (None, None))
                if parent == owner:
                    x, y, w, h = control.bounds
                    image = self.assets(
                        art.icon,
                        (icon, self.px(17), self.p["text" if control == a else "sub"]),
                    )
                    self._context_images.append(image)
                    self.canvas.create_image(
                        self.px(x + w / 2),
                        self.px(y + h / 2),
                        image=image,
                        tags="context-icon",
                    )
        if a:
            x, y, w, h = a.bounds
            if (not key and self.focus_key) or self.dragging:
                self.canvas.create_rectangle(
                    *map(self.px, (x, y, x + w, y + h)),
                    outline=self.p["blue"],
                    width=1,
                    tags="highlight",
                )
            elif a.style not in ("disabled", "selected", "main", "soft", "bare"):
                # 位于主区空白背景或侧栏底色上方，图标和文字下方。
                bg = self.p["tint" if self.pressed else "hover"]
                if w * h < 42000:
                    self._hover_image = self.assets(
                        art.surface, (self.px(w), self.px(h), self.px(5), bg, None, 0)
                    )
                    node = self.canvas.create_image(
                        self.px(x),
                        self.px(y),
                        anchor="nw",
                        image=self._hover_image,
                        tags="highlight",
                    )
                else:
                    node = self.canvas.create_rectangle(
                        *map(self.px, (x, y, x + w, y + h)),
                        fill=bg,
                        outline="",
                        tags="highlight",
                    )
                if getattr(self, "_side_layer", None):
                    self.canvas.tag_raise(node, self._side_layer)
                else:
                    self.canvas.tag_lower(node)
            elif a.style in ("main", "soft") and key:
                self._hover_image = self.assets(
                    art.surface,
                    (
                        self.px(w),
                        self.px(h),
                        self.px(6),
                        self.p["pressed" if a.style == "main" else "track"],
                        None,
                        0,
                    ),
                )
                node = self.canvas.create_image(
                    self.px(x),
                    self.px(y),
                    anchor="nw",
                    image=self._hover_image,
                    tags="highlight",
                )
                self.canvas.tag_lower(node, a.layer)
        cursor = "hand2" if (key and a and a.command) or self.dragging else ""
        if self._cursor != cursor:
            self.canvas.configure(cursor=cursor)
            self._cursor = cursor

    def _motion(self, e):
        a = self._at(e)
        key = a.key if a else None
        if (
            self.pressed
            and self.pressed.drag
            and (
                self.dragging
                or abs(e.x - self.down[0]) + abs(e.y - self.down[1]) > self.px(7)
            )
        ):
            self.dragging = True
            self.canvas.delete("ghost")
            self.canvas.create_text(
                e.x + self.px(12),
                e.y - self.px(16),
                anchor="w",
                text=self.pressed.drag.name[:28],
                font=self.face(14, True, False),
                fill=self.p["blue"],
                tags="ghost",
            )
            key = key if key in ("calc", "export") else None
        if key != self.hover:
            self._highlight(key)

    def _press(self, e):
        self.canvas.focus_set()
        self._dismiss_tip()
        self.pressed = self._at(e)
        self.down = e.x, e.y
        self.focus_key = None
        self._highlight(self.pressed.key if self.pressed else None)

    def _release(self, e):
        started, drag = self.pressed, self.dragging
        self.pressed = None
        self.dragging = False
        self.canvas.delete("ghost")
        a = self._at(e)
        self._highlight(None)
        if started and a:
            if drag and a.key in ("calc", "export"):
                self.accept_source(started.drag, a.key)
            elif not drag and a.key == started.key and a.command:
                a.command()

    def _right_click(self, e):
        self._dismiss_tip()
        a = self._at(e)
        if a and a.drag:
            self.context(a.drag, e.x_root, e.y_root)

    def _escape(self, event):
        self.pressed = None
        self.focus_key = None
        if self.dragging:
            self.dragging = False
            self.canvas.delete("ghost")
            self._highlight(None)
        elif self._tip_open:
            self._highlight(None)
        elif self.page == "library":
            self.up()

    def _tab(self, step):
        keys = [a.key for a in self.actions if a.command]
        if keys:
            i = (
                keys.index(self.focus_key)
                if self.focus_key in keys
                else (-1 if step == 1 else 0)
            )
            self.focus_key = keys[(i + step) % len(keys)]
            self._highlight(None)
        return "break"

    def _activate(self, event):
        for a in self.actions:
            if a.key == self.focus_key and a.command:
                a.command()
                break
        return "break"

    def style_dialogs(self):
        p = self.p
        style = ttk.Style(self.root)
        style.theme_use("clam")
        font = ("Microsoft YaHei UI", -self.px(14))
        style.configure(
            ".",
            background=p["card"],
            foreground=p["text"],
            font=font,
            bordercolor=p["edge"],
            lightcolor=p["edge"],
            darkcolor=p["edge"],
            fieldbackground=p["soft"],
            arrowcolor=p["sub"],
            selectbackground=p["track"],
            selectforeground=p["text"],
        )
        style.configure("TEntry", padding=4)
        style.configure("TButton", padding=(9, 6), width=0)
        style.map(
            "TButton",
            background=[("active", p["tint"])],
            foreground=[("disabled", p["muted"])],
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", p["soft"])],
            foreground=[("readonly", p["text"])],
            selectbackground=[("readonly", p["soft"])],
            selectforeground=[("readonly", p["text"])],
        )
        style.configure(
            "Horizontal.TProgressbar",
            troughcolor=p["bg"],
            background=p["primary"],
            borderwidth=0,
            lightcolor=p["primary"],
            darkcolor=p["primary"],
        )
        for name, color in [
            ("background", p["soft"]),
            ("foreground", p["text"]),
            ("selectBackground", p["track"]),
            ("selectForeground", p["text"]),
        ]:
            self.root.option_add("*Listbox." + name, color)
            self.root.option_add("*Text." + name, color)
        self.root.option_add("*Listbox.font", font)
        self.root.option_add("*Toplevel.background", p["card"])
        self.root.configure(bg=p["bg"])
        if self.root.tk.call("tk", "windowingsystem") == "win32":
            try:
                import ctypes

                win = ctypes.windll.user32.GetParent(self.root.winfo_id())
                flag = ctypes.c_int(int(self.dark))
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    win, 20, ctypes.byref(flag), 4
                )
            except (AttributeError, OSError):
                pass
