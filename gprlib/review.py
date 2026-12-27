"""原始剖面与单道联动复查。纵坐标保留文件索引，增益仅用于显示。"""

import csv
import math
import queue
import threading
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import numpy as np
from PIL import Image, ImageTk

from . import analysis, integrity, quality
from .i18n import T


def limits(matrix):
    n, s = matrix.shape
    if not n or s < 9:
        raise ValueError("Invalid scan shape")
    return (0, n, 4, 2040) if s == 2048 else (0, n, 0, s)


def zoom(axis, visible, factor, anchor=0.5, pan=0):
    lo, hi = axis
    a, b = visible
    span = min(hi - lo, max(min(8, hi - lo), round((b - a) / factor)))
    start = round(a + (b - a - span) * anchor + pan * (b - a))
    start = max(lo, min(hi - span, start))
    return start, start + span


def render(data, bounds, width, height, gain, subtract):
    a, b, l, h = bounds
    ids = np.rint(np.linspace(a, b - 1, min(width, b - a, 1800))).astype(int)
    z = data[ids, l:h].astype(np.float32)
    if subtract:
        z -= z.mean(axis=0)
    # 同一视窗固定比例。全零或孤立脉冲不能导致 NaN。
    peak = float(np.percentile(np.abs(z), 99)) or float(np.abs(z).max()) or 1.0
    pixels = (np.clip(z * (gain / peak), -1, 1) * 127 + 128).astype("u1").T
    img = Image.fromarray(pixels).resize((width, height), Image.Resampling.NEAREST)
    return img, peak, len(ids)


def open_profile(folder, channel):
    audit = integrity.require_readable(folder)
    available = [c["channel"] for c in audit["channels"] if c["traces"]]
    channel = channel if channel in available else available[0]
    meta, data = analysis.load_folder(folder, channel)
    vals = meta.get("time_window_ns")
    try:
        t = float(vals[channel] if isinstance(vals, list) else vals)
    except (ValueError, TypeError, IndexError, OverflowError):
        t = 0
    dt = t / data.shape[1] if math.isfinite(t) and t > 0 else None
    return data, dt, available, channel, audit["status"]


def save_trace(path, data, dt, channel, index):
    _a, _b, l, h = limits(data)

    def write(file):
        with file.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(
                ["channel", "trace_1based", "sample_0based", "time_ns", "raw_i16"]
            )
            for j in range(l, h):
                w.writerow(
                    [
                        channel,
                        index + 1,
                        j,
                        "" if dt is None else round(dt * j, 10),
                        int(data[index, j]),
                    ]
                )

    quality.save_new(path, write)


class Review:
    def __init__(self, app, folder, profile):
        self.app, self.folder, self.p = app, Path(folder), app.p
        self.px = app.px
        self.win = t = tk.Toplevel(app.root)
        t.title(T("剖面复查", "Profile review") + "   ·   " + self.folder.name)
        t.transient(app.root)
        t.configure(bg=self.p["bg"])
        w, h = (
            min(t.winfo_screenwidth() - 48, self.px(1130)),
            min(t.winfo_screenheight() - 100, self.px(720)),
        )
        t.minsize(min(self.px(765), w), min(self.px(450), h))
        t.geometry(
            f"{w}x{h}+{max(0, (t.winfo_screenwidth() - w) // 2)}+{max(0, (t.winfo_screenheight() - h) // 2 - 20)}"
        )
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="GPR-preview")
        self.q = queue.SimpleQueue()
        self.token = 0
        self.future = None
        self.dead = False
        self.after_id = None
        self._draw_id = None
        self.gain = 1.0
        self.bg = False
        self.drag = None
        self.font = app.face(13, False, False)

        def bar():
            f = tk.Frame(t, bg=self.p["bg"])
            f.pack(side="top", fill="x", padx=self.px(12), pady=self.px(8))
            return f

        def button(f, label, cmd, side="left"):
            b = tk.Button(
                f,
                text=label,
                command=cmd,
                relief="flat",
                bd=0,
                bg=self.p["side"],
                fg=self.p["text"],
                highlightthickness=1,
                activebackground=self.p["tint"],
                activeforeground=self.p["text"],
                font=self.font,
                padx=self.px(9),
                pady=self.px(6),
            )
            b.pack(side=side, padx=self.px(3))
            return b

        f = bar()
        self.channel = button(f, "CH0", self.switch)
        button(f, "−", lambda: self.change(0.5))
        button(f, "+", lambda: self.change(2))
        button(f, T("全幅", "Fit"), self.fit)
        self.signal = button(f, T("去背景", "Subtract mean"), self.toggle)
        button(f, "−", lambda: self.boost(0.5))
        self.mult = button(
            f, T("增益", "Gain") + " ×1", lambda: self.boost(1, reset=True)
        )
        button(f, "+", lambda: self.boost(2))
        self.save = button(f, T("导出单道 CSV", "Save trace CSV"), self.export, "right")
        self.pin = button(f, T("固定光标", "Pin cursor"), self.freeze, "right")
        self.value = tk.Label(
            t,
            font=self.font,
            bg=self.p["side"],
            fg=self.p["text"],
            anchor="w",
            padx=self.px(18),
            pady=self.px(9),
        )
        self.value.pack(side="bottom", fill="x")
        self.note = tk.Label(
            t, font=self.font, bg=self.p["bg"], fg=self.p["sub"], anchor="w"
        )
        self.note.pack(side="bottom", fill="x", padx=self.px(18), pady=self.px(6))
        self.c = c = tk.Canvas(
            t, bg=self.p["bg"], highlightthickness=0, cursor="crosshair"
        )
        c.pack(fill="both", expand=True)
        self.load(profile)
        c.bind("<Configure>", lambda e: self.request())
        c.bind("<Motion>", self.hover)
        c.bind("<Button-1>", self.start_drag)
        c.bind("<ButtonRelease-1>", self.release)
        c.bind("<MouseWheel>", self.wheel)
        t.bind("<Escape>", lambda e: t.destroy())
        t.bind("<space>", lambda e: self.freeze() if e.widget is c else None)
        t.bind("<Left>", lambda e: self.move(-1))
        t.bind("<Right>", lambda e: self.move(1))
        t.bind("<Destroy>", self.closed, add="+")
        t.grab_set()
        c.focus_set()
        self.poll()

    def load(self, profile):
        self.data, self.dt, self.channels, self.ch, self.status = profile
        self.channel.configure(
            text=f"CH{self.ch}  ↔" if len(self.channels) > 1 else f"CH{self.ch}",
            state="normal" if len(self.channels) > 1 else "disabled",
        )
        self.fit()

    def closed(self, event):
        if event.widget != self.win:
            return
        self.dead = True
        for id_ in [self.after_id, self._draw_id]:
            if id_:
                self.win.after_cancel(id_)
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.data = None
        self.photo = None

    def switch(self):
        if len(self.channels) < 2 or self.app.job:
            return

        def done(value, error):
            if self.dead:
                return
            if error:
                messagebox.showerror(
                    T("无法切换通道", "Cannot change channel"), error, parent=self.win
                )
            else:
                self.load(value)

        ch = 1 - self.ch
        self.app.background(
            T("读取通道", "Loading channel"),
            lambda: open_profile(self.folder, ch),
            done,
        )

    def fit(self):
        self.full = self.bounds = limits(self.data)
        a, b, l, h = self.bounds
        self.i, self.j = (a + b) // 2, (l + h) // 2
        self.pinned = False
        self.pin.configure(text=T("固定光标", "Pin cursor"))
        self.request()

    def freeze(self):
        self.pinned = not self.pinned
        self.pin.configure(
            text=T("释放光标", "Unpin") if self.pinned else T("固定光标", "Pin cursor")
        )
        self.cursor()
        return "break"

    def move(self, inc):
        self.i = max(self.bounds[0], min(self.bounds[1] - 1, self.i + inc))
        self.cursor()

    def wheel(self, e):
        x, y = self.fractions(e)
        self.change(1.35 if e.delta > 0 else 1 / 1.35, x, y)

    def change(self, factor, x=0.5, y=0.5, dx=0, dy=0):
        f = self.full
        b = self.bounds
        self.bounds = (
            *zoom(f[:2], b[:2], factor, x, dx),
            *zoom(f[2:], b[2:], factor, y, dy),
        )
        a, b, l, h = self.bounds
        self.i, self.j = max(a, min(b - 1, self.i)), max(l, min(h - 1, self.j))
        self.request()

    def boost(self, n, reset=False):
        self.gain = 1.0 if reset else min(64.0, max(0.125, self.gain * n))
        self.mult.configure(text=T("增益", "Gain") + f" ×{self.gain:g}")
        self.request()

    def toggle(self):
        self.bg = not self.bg
        self.signal.configure(
            text=T("已去背景", "Mean removed")
            if self.bg
            else T("去背景", "Subtract mean"),
            bg=self.p["tint" if self.bg else "side"],
        )
        self.request()

    def request(self):
        self.token += 1
        self.ready = False
        self.save.configure(state="disabled")
        if self._draw_id:
            self.win.after_cancel(self._draw_id)
        self._draw_id = self.win.after(35, self.draw)

    def draw(self):
        self._draw_id = None
        W, H = self.c.winfo_width(), self.c.winfo_height()
        if W < 50 or H < 50:
            return
        self.rect = (
            self.px(75),
            self.px(36),
            max(8, W - self.px(275)),
            max(8, H - self.px(78)),
        )
        _, _, w, h = self.rect
        if self.future:
            self.future.cancel()
        token, q = self.token, self.q
        self.future = self.pool.submit(
            render, self.data, self.bounds, w, h, self.gain, self.bg
        )
        self.future.add_done_callback(lambda f: q.put((token, f)))

    def poll(self):
        while not self.q.empty():
            token, f = self.q.get()
            if token != self.token or f.cancelled():
                continue
            try:
                self.paint(*f.result())
            except (OSError, ValueError, RuntimeError, tk.TclError, IndexError) as exc:
                self.value.config(text=str(exc))
        self.after_id = self.win.after(28, self.poll)

    def paint(self, img, peak, n):
        c, p = self.c, self.p
        c.delete("all")
        self.photo = ImageTk.PhotoImage(img, master=c)
        x, y, w, h = self.rect
        a, b, l, r = self.bounds
        c.create_image(x, y, image=self.photo, anchor="nw")

        def label(X, Y, s, anchor="center"):
            c.create_text(X, Y, text=s, font=self.font, anchor=anchor, fill=p["sub"])

        label(
            x,
            y - self.px(20),
            f"B-scan   ·   CH{self.ch}   ·   {self.status}   ·   P99 × {self.gain:g}",
            "w",
        )
        label(x + w + self.px(100), y - self.px(20), "A-scan   ·   raw")
        for k in range(5):
            j = l + (r - 1 - l) * k / 4
            label(
                x - self.px(9),
                y + round((h - 1) * k / 4),
                f"{j * self.dt:.3f}" if self.dt else f"{j:.0f}",
                "e",
            )
            label(
                x + round((w - 1) * k / 4),
                y + h + self.px(17),
                f"#{round(a + (b - 1 - a) * k / 4) + 1}",
            )
        label(x - self.px(9), y - self.px(20), "ns" if self.dt else "sample", "e")
        zx = x + w + self.px(100)
        c.create_line(zx, y, zx, y + h, fill=p["edge"])
        self.note.configure(
            text=T(
                "滚轮缩放 · 拖动平移 · 单击固定 · ← → 逐道 · 显示抽样 ",
                "Wheel zoom · Drag pan · Click pin · ← → trace · Display ",
            )
            + f"{n}/{b - a}"
            + T(" 道，读数取自原值", " traces. Raw readout.")
        )
        self.ready = True
        self.save.configure(state="normal")
        self.cursor()

    def fractions(self, e):
        if not hasattr(self, "rect"):
            return 0.5, 0.5
        x, y, w, h = self.rect
        return max(0, min(1, (e.x - x) / (w - 1))), max(0, min(1, (e.y - y) / (h - 1)))

    def hover(self, e):
        if self.pinned or self.drag or not self.ready:
            return
        x, y, w, h = self.rect
        if not x <= e.x < x + w or not y <= e.y < y + h:
            return
        a, b, l, r = self.bounds
        fx, fy = self.fractions(e)
        self.i, self.j = a + round(fx * (b - a - 1)), l + round(fy * (r - l - 1))
        self.cursor()

    def start_drag(self, e):
        self.hover(e)
        self.drag = (e.x, e.y)

    def release(self, e):
        if not self.drag or not self.ready:
            self.drag = None
            return
        dx, dy = self.drag[0] - e.x, self.drag[1] - e.y
        self.drag = None
        if abs(dx) + abs(dy) < 4:
            self.freeze()
        else:
            self.change(1, dx=dx / self.rect[2], dy=dy / self.rect[3])

    def cursor(self):
        if not self.ready:
            return
        c, p = self.c, self.p
        x, y, w, h = self.rect
        a, b, l, r = self.bounds
        i, j = self.i, self.j
        xx = x + (i - a) * (w - 1) / max(1, b - a - 1)
        yy = y + (j - l) * (h - 1) / max(1, r - l - 1)
        c.delete("cursor")
        for coord in [(x, yy, x + w + self.px(182), yy), (xx, y, xx, y + h)]:
            c.create_line(*coord, fill="#f09e32", tags="cursor")
        z = self.data[i, l:r].astype(np.float64)
        peak = max(1, float(np.abs(z).max()))
        points = np.column_stack(
            (
                x + w + self.px(100) + self.px(74) * z / peak,
                np.linspace(y, y + h - 1, len(z)),
            )
        )
        c.create_line(
            *points.ravel().tolist(),
            fill=p["blue"],
            width=max(1, self.px(1.2)),
            tags="cursor",
        )
        when = f"   ·   {self.dt * j:.5f} ns" if self.dt else ""
        self.value.configure(
            text=f"CH{self.ch}    #{i + 1}    ·    "
            + T("采样点 ", "Sample ")
            + f"{j}{when}    ·    "
            + T("原始值 ", "Raw ")
            + str(int(self.data[i, j]))
            + T("    ·    当前道峰值 ±", "    ·    Trace scale ±")
            + f"{peak:g}"
        )

    def export(self):
        dest = filedialog.asksaveasfilename(
            parent=self.win,
            initialfile=f"CH{self.ch}_trace_{self.i + 1}.csv",
            defaultextension=".csv",
            filetypes=[("CSV", "*.csv")],
        )
        if dest:
            try:
                save_trace(dest, self.data, self.dt, self.ch, self.i)
                self.note.configure(text=T("已保存 ", "Saved ") + str(dest))
            except (OSError, ValueError, RuntimeError, tk.TclError, IndexError) as exc:
                messagebox.showerror(
                    T("导出失败", "Export failed"), str(exc), parent=self.win
                )


def review(app, folder=None):
    if app.job or app.state != "idle" or app.workers_busy:
        return
    if folder is None:
        folder = app.resolved if app.resolved and app.resolved.is_dir() else None
        if not folder:
            folder = filedialog.askdirectory(
                parent=app.root, title=T("选择采集目录", "Select a survey")
            )
        if not folder:
            return

    def done(profile, error):
        if error:
            messagebox.showerror(
                T("无法复查", "Cannot open profile"), error, parent=app.root
            )
        else:
            Review(app, folder, profile)

    channel = int(app.material.get("_channel", 0))
    app.background(
        T("正在校验剖面", "Checking profile"),
        lambda: open_profile(folder, channel),
        done,
    )


def run_batch(app):
    src = filedialog.askdirectory(
        parent=app.root, title=T("选择项目或上一级目录", "Choose survey or parent")
    )
    if not src:
        return
    dest = filedialog.asksaveasfilename(
        parent=app.root,
        initialfile="GPR_QC.csv",
        defaultextension=".csv",
        filetypes=[("CSV", "*.csv")],
    )
    if not dest:
        return
    stop = threading.Event()
    inbox = queue.SimpleQueue()
    dlg, body = app.popup(T("批量质检", "Batch QC"))
    label = ttk.Label(body, text=T("正在读取", "Loading"), width=46)
    label.pack(anchor="w")
    bar = ttk.Progressbar(body, length=app.px(395))
    bar.pack(fill="x", pady=app.px(12))

    def cancel(*_):
        stop.set()
        label.configure(text=T("正在取消…", "Cancelling…"))

    dlg.protocol("WM_DELETE_WINDOW", cancel)
    dlg.bind("<Escape>", cancel)
    ttk.Button(body, text=T("取消", "Cancel"), command=cancel).pack(anchor="e")

    def tick():
        while not inbox.empty():
            i, n, name = inbox.get()
            if not stop.is_set():
                label.configure(text=f"{i}/{n}   {name[:36]}")
            bar.configure(value=i - 1, maximum=n)
        dlg.after(100, tick)

    def done(info, error):
        dlg.destroy()
        if error:
            if stop.is_set():
                app.flash(T("已取消", "Cancelled"))
            else:
                messagebox.showerror(T("质检失败", "QC failed"), error, parent=app.root)
            return
        messagebox.showinfo(
            T("质检完成", "QC complete"),
            T(
                "{projects} 个项目，{rows} 条记录\n待复核 {review}，异常 {errors}",
                "{projects} surveys, {rows} rows\nReview {review}, errors {errors}",
            ).format(**info)
            + "\n\n"
            + dest,
            parent=app.root,
        )

    if app.background(
        T("批量质检", "Batch QC"),
        lambda: quality.batch(src, dest, stop=stop, progress=lambda *x: inbox.put(x)),
        done,
    ):
        tick()
    else:
        dlg.destroy()
