"""采集工作台。界面直接从采集状态机读取状态，切页不控制采集线程。"""

import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import numpy as np
from PIL import Image, ImageDraw

from . import artwork as art
from . import config as cfg
from . import devices, logging_setup, preferences
from .board import Board
from .i18n import T
from .projects import Projects
from .schematic import plate_preview, plate_view

PAGES = {
    "cal": ("layers", "铜板标定", "Calibration"),
    "live": ("pulse", "实时采集", "Acquisition"),
    "devices": ("devices", "设备检查", "Devices"),
    "library": ("folder", "数据存储", "Library"),
    "calc": ("calc", "分析计算", "Analysis"),
    "export": ("export", "数据导出", "Export"),
}
PAGE_HINTS = {
    "cal": ("查看和更新铜板标定", "View or update copper calibration"),
    "live": ("开始采集或查看实时波形", "Record or view live scans"),
    "devices": ("查看雷达和编码器状态", "Check the radar and encoder"),
    "library": ("浏览和导入采集数据", "Browse and import survey data"),
    "calc": ("将项目或表格拖到这里计算", "Drop a project or table here to analyze"),
    "export": ("将采集项目拖到这里导出", "Drop a survey here to export"),
}
STATES = {
    "idle": ("待机", "Idle"),
    "running": ("采集中", "Recording"),
    "checking": ("检测中", "Checking"),
    "connecting": ("连接中", "Connecting"),
    "paused": ("已暂停", "Paused"),
    "stopping": ("停止中", "Stopping"),
    "error": ("采集异常", "Error"),
    "calibrating": ("标定中", "Calibrating"),
}


class Workbench(Board, Projects):
    def _build_ui(self):
        self.var_dir = tk.StringVar(
            self.root, value=self.settings.get("last_dir") or cfg.DEFAULT_DIR
        )
        self._dir_timer = None
        self.var_dir.trace_add("write", self._on_dir_change)
        self.var_status = tk.StringVar(self.root)
        self.offline = False
        self._eps_count = 0
        self.page = "cal"
        self.monitor = devices.DeviceMonitor()
        self.codes = ("checking", "checking")
        self.notice = ""
        self.notice_until = 0
        self.recent = []
        self._last_draw = None
        self._last_scan = 0
        self._scan_cache = None
        self.init_projects()
        self.setup_board()
        self.var_status.trace_add("write", self.invalidate)
        self.canvas.bind("<Destroy>", self._unmount, add="+")
        self.root.bind("<Destroy>", self._shutdown_ui, add="+")
        self.invalidate()

    def _unmount(self, event):
        self._closing = True
        if self.pending:
            self.root.after_cancel(self.pending)
            self.pending = None

    def _shutdown_ui(self, event):
        if event.widget is not self.root:
            return
        self._closing = True
        for id_ in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            try:
                self.root.after_cancel(id_)
            except tk.TclError:
                pass
        self.assets.cache_clear()
        self.face.cache_clear()
        self.images.clear()

    def navigate(self, page):
        if page == "library":
            if self.page == "library":
                self.browse(None)
            else:
                self.refresh_files()
        self.page = page
        self._dismiss_tip()
        self.focus_key = self.hover = None
        self.canvas.delete("highlight")
        self._cursor = ""
        self.canvas.configure(cursor="")
        self.invalidate()

    def reload(self):
        self.monitor.refresh()
        if self.page == "library":
            self.refresh_files()
        self.invalidate()

    def theme(self, dark):
        if self.dark == dark:
            return
        self.dark = dark
        self.settings["theme"] = "dark" if dark else "light"
        if not cfg.save_settings(self.settings):
            self.flash(
                T("主题偏好未保存，请检查写入权限", "Could not save theme preference")
            )
        self.p = art.DARK if dark else art.LIGHT
        self._dismiss_tip()
        self.style_dialogs()
        self.invalidate()

    def flash(self, t):
        self.notice = t
        self.notice_until = time.monotonic() + 6
        self.invalidate()

    @property
    def workers_busy(self):
        return any(
            worker is not None and getattr(worker, "is_alive", lambda: False)()
            for worker in (self.radar, self.enc)
        )

    def update_measurement(self):
        if not self.radar or not self.a_cu:
            return
        count = self.radar.snapshot()["received"][0]
        delta = count - self._eps_count
        if delta > 0:
            frames = self.radar.grab_frames().get(0, [])
            if frames:
                self._update_eps(np.stack(frames[-min(400, delta) :]))
                self._eps_count = count

    def tick(self):
        if self._closing:
            return
        try:
            self.update_track()
            if self.state in ("running", "paused"):
                self.update_measurement()
            self.poll_task()
            r, e, notes = self.monitor.poll(self.state, self.radar, self.enc)
            self.codes = (r, e)
            if self.state == "checking":
                self._checked_start()
            if notes:
                self.flash(T("，", ", ").join(T(*note) for note in notes))
                for note in notes:
                    self.recent.insert(0, (time.strftime("%H:%M:%S"), note))
                del self.recent[20:]
            now = time.monotonic()
            if now >= self.notice_until:
                self.notice = ""
            if (
                self.state in ("running", "paused")
                and getattr(self.radar, "state", None) == "error"
            ):
                self.on_finish()
            key = (
                self.state,
                self.codes,
                self.notice,
                self.a_cu,
                self.var_dir.get(),
                self.workers_busy,
            )
            if (
                key != self._last_draw
                or (self.page == "live" and self.state != "idle")
                or self.job
            ):
                self._last_draw = key
                self.invalidate()
            if (
                self.page == "library"
                and now - self._last_scan > 3
                and not self.dragging
                and not self.job
                and self.state == "idle"
            ):
                self._last_scan = now
                self.refresh_files()
        except Exception:
            logging_setup.get().exception("工作台刷新异常")
        if not self._closing:
            self.root.after(160, self.tick)

    def redraw(self):
        # 独立渲染 B-scan，保留原有的离线波形验证入口。
        self.draw_scan(0, 0, max(400, self.width), max(260, self.height))

    def render(self):
        self.pending = None
        if self._closing or self.width < 900 or self.height < 580:
            return
        if not self.radar:
            self._scan_cache = None
        self.begin_frame()
        self.side = 202
        self.pad = min(54, max(26, round((self.width - self.side) * 0.038)))
        self.x = self.side + self.pad
        self.w = self.width - self.x - self.pad
        self.y = 84
        self.end = self.height - 25
        self.sidebar()
        {
            "cal": self.calibration,
            "live": self.live,
            "devices": self.diagnostics,
            "library": self.library,
            "calc": self.analysis_page,
            "export": self.export_page,
        }[self.page]()
        note = self.job or self.notice
        if note:
            width = min(self.w, self.measure(14, False, False, note) / self.scale + 32)
            self.box(self.x, self.height - 59, width, 38, "tool", 6)
            self.text(
                self.x + 16, self.height - 40, note, 14, "toolink", maxw=width - 32
            )
        self.end_frame()

    def sidebar(self):
        s, h = self.side, self.height
        self._side_layer = self.box(0, 0, s, h, "side", 0)
        self.line(s, 0, s, h)
        self.icon(29, 33, "logo", "text", 23)
        self.text(51, 33, T("GPR 采集助手", "GPR Studio"), 16, "text", True)
        path = self.var_dir.get()
        self.icon(29, 77, "folder", "sub", 17)
        self.text(50, 77, Path(path).name or path, 14, "sub", maxw=s - 87)
        self.icon(s - 25, 77, "down", "sub", 14)
        self.action(
            "path",
            10,
            59,
            s - 20,
            36,
            self.path_menu,
            tip=T("打开或更换数据目录", "Open or change the data folder") + "\n" + path,
        )
        step = 40
        y = 108
        for index, (key, (ic, zh, en)) in enumerate(PAGES.items()):
            if index == 3:
                self.line(21, y + 9, s - 21, y + 9)
                y += 21
            active = self.page == key
            if active:
                self.box(10, y, s - 20, 36, "tint", 6)
            self.icon(29, y + 18, ic, "text" if active else "sub", 17)
            self.text(50, y + 18, T(zh, en), 14, "text")
            if key == "live" and self.state not in ("idle", "calibrating"):
                self.dot(s - 26, y + 18, 3, "red" if self.state == "error" else "green")
            self.action(
                key,
                10,
                y,
                s - 20,
                36,
                lambda k=key: self.navigate(k),
                style="selected" if active else "",
                tip=T(*PAGE_HINTS[key]),
            )
            y += step

        y = h - 145
        if self.offline:
            self.text(21, y - 22, T("离线模式", "Offline mode"), 13, "muted")
        for i, (ic, title) in enumerate(
            (("radar", T("探地雷达", "Radar")), ("wheel", T("编码器", "Encoder")))
        ):
            t = y + 16 + i * 34
            code = self.codes[i]
            label = devices.label(code, self.lang)
            fg = self.health(code)[0]
            self.icon(29, t, ic, "sub", 16)
            self.text(47, t, title, 13, "text")
            self.text(
                s - 19,
                t,
                label,
                13,
                fg if code not in ("offline", "unknown") else "sub",
                anchor="e",
            )
            if code in (
                "offline",
                "error",
                "connected",
                "stalled",
                "present",
                "reachable",
            ):
                self.dot(
                    s - 28 - self.measure(13, False, False, label) / self.scale,
                    t,
                    3,
                    fg,
                )
            self.action(
                "health" if not i else "enc_health",
                10,
                t - 16,
                s - 20,
                32,
                lambda: self.navigate("devices"),
                tip=T("查看设备和连接记录", "View devices and connection history"),
            )
        self.line(18, h - 63, s - 18, h - 63)
        self.button(
            "sun" if self.dark else "moon",
            13,
            h - 51,
            40,
            "",
            lambda: self.theme(not self.dark),
            "sun" if self.dark else "moon",
            "flat",
            38,
            tip=T("切换到浅色模式", "Use light theme")
            if self.dark
            else T("切换到深色模式", "Use dark theme"),
        )
        self.button(
            "lang",
            s / 2 - 24,
            h - 51,
            48,
            T("EN", "中文"),
            self.toggle_lang,
            kind="flat",
            h=38,
            tip=T("切换到英文", "Switch to Chinese"),
        )
        self.button(
            "help",
            s - 53,
            h - 51,
            40,
            "",
            self.guide,
            "help",
            "flat",
            38,
            tip=T("使用帮助与快捷键", "Help and shortcuts"),
        )

    @staticmethod
    def health(code):
        if code in ("reachable", "present", "connected"):
            return "green", "mint"
        if code in ("offline", "stalled", "error"):
            return "red", "pale"
        return "muted", "bg"

    def path_menu(self):
        menu = self.menu()
        menu.add_command(
            label=T("打开数据目录", "Open data location"),
            command=lambda: self.open_folder(self.base),
        )
        menu.add_command(
            label=T("更换数据目录…", "Change location…"), command=self.change_folder
        )
        menu.tk_popup(
            self.root.winfo_rootx() + self.px(17), self.root.winfo_rooty() + self.px(96)
        )

    def change_folder(self):
        if self.state != "idle" or self.job:
            return self.flash(T("请先结束当前任务", "Finish the current task first"))
        folder = filedialog.askdirectory(initialdir=str(self.base), parent=self.root)
        if folder:
            self.var_dir.set(folder)
            self._commit_dir()
            self.browse(None)
            self.invalidate()

    def guide(self):
        messagebox.showinfo(
            T("使用帮助", "Quick guide") + "  v" + cfg.APP_VERSION,
            T(
                "1. 每次改变天线安装或增益后，重新做铜板标定。\n\n"
                "2. 撤走铜板，进入实时采集。看到“采集中”后再推车。编码器缺席时仍可按时间采集。\n\n"
                "3. 在数据存储中单击文件夹查看文件，右键或 F2 可改名。外部文件拖入后会复制一份。\n\n"
                "4. 把项目拖到左侧分析计算或数据导出。表格请使用 XLS、XLSX、XLSM、CSV 或 TSV。\n\n"
                "5. 左上角的文件夹可切换数据目录。F5 刷新，Ctrl+F 搜索，Esc 返回上层。\n\n"
                "6. 分析计算页可复查剖面或批量质检。异常项目请在数据存储右键检查与恢复。",
                "1. Calibrate after changing antenna position or gain.\n\n"
                "2. Remove the plates. Start acquisition and wait for Recording before moving.\n\n"
                "3. Open folders in Library. Right-click or F2 to rename. Drops copy files.\n\n"
                "4. Drag a project to Analysis or Export. Tables support XLS, XLSX, XLSM, CSV and TSV.\n\n"
                "5. Click the sidebar folder to change location. F5 refreshes, Ctrl+F searches, Esc goes up.\n\n"
                "6. Use Analysis for profiles and batch QC. Right-click a survey in Library for recovery.",
            ),
            parent=self.root,
        )

    def heading(self, desc="", buttons=(), title=None):
        x = self.x + self.w
        for key, label, cmd, icon, kind, *tip in reversed(buttons):
            w = max(
                36,
                self.measure(14, False, False, label) / self.scale
                + (50 if icon and label else 30),
            )
            x -= w
            self.button(
                key, x, 17, w, label, cmd, icon, kind, 35, tip=tip[0] if tip else label
            )
            x -= 9
        name = title or T(*PAGES[self.page][1:])
        self.text(self.x, 34, name, 18, "text", True, maxw=x - self.x)
        if self.state != "idle" and self.page != "live":
            l = self.x + self.measure(18, True, False, name) / self.scale + 21
            if x - l > 102:
                self.text(
                    l,
                    34,
                    T(*STATES[self.state]),
                    14,
                    "green" if self.state == "running" else "sub",
                )
                self.action(
                    "status",
                    l - 7,
                    16,
                    min(98, x - l),
                    36,
                    lambda: self.navigate(
                        "cal" if self.state == "calibrating" else "live"
                    ),
                    tip=T("返回当前任务", "Return to active task"),
                )
        self.line(self.side, 68, self.width, 68)

    def calibration(self):
        self.heading(
            buttons=[
                (
                    "to_live",
                    T("进入采集", "Acquisition"),
                    lambda: self.navigate("live"),
                    "arrow",
                    "flat",
                    T("打开实时采集页", "Open acquisition"),
                )
            ]
        )
        x, y, w = self.x, self.y, self.w
        # 上半区为天线位置与操作，下半区按通道对齐标定记录。
        rows = min(211, max(153, (self.end - y) * 0.30))
        floor = self.end - rows
        h = floor - y
        left = w * 0.55
        available = min(575, left - 12, (h - 20) / 0.64)
        # 拖动时从上次成图取样，不在 Windows 调整大小的内层循环里重绘矢量图。
        size = max(260, round(available))
        source = getattr(self, "_plate_source", None)
        at = x + left / 2 - 8, y + h / 2 - 4
        if self._resizing and source and source[1] == self.dark:
            preview = round(size / 18) * 18
            if abs(self.px(size) - source[0]) < self.px(16):
                self.image(*at, plate_view, *source, anchor="center")
            else:
                self.image(
                    *at, plate_preview, self.px(preview), *source, anchor="center"
                )
        else:
            self._plate_source = self.px(size), self.dark
            self.image(*at, plate_view, *self._plate_source, anchor="center")

        u = x + left + max(9, w * 0.022)
        width = x + w - u
        mid = y + h / 2
        self.text(u, mid - 105, T("摆放铜板", "Plate placement"), 18, "text", True)
        self.text(
            u,
            mid - 70,
            T(
                "天线正下方放一块，四周各放一块。",
                "Center one plate under the antenna.",
            ),
            15,
            "sub",
            maxw=width,
        )
        self.text(
            u,
            mid - 42,
            T(
                "标定期间，让天线和小车保持静止。",
                "Place the other four around it. Hold still.",
            ),
            15,
            "sub",
            maxw=width,
        )
        for i, (label, seconds) in enumerate(
            ((T("预热", "Warm up"), 30), (T("记录反射信号", "Record reflections"), 65))
        ):
            ty = mid + 3 + 31 * i
            self.text(u, ty, label, 14, "text")
            self.text(
                u + min(width, 290),
                ty,
                T("%d 秒", "%d s") % seconds,
                14,
                "text",
                anchor="e",
            )
        can_run = (
            self.state == "idle"
            and not self.job
            and not self.offline
            and not self.workers_busy
        )
        self.button(
            "calibrate",
            u,
            mid + 73,
            T(130, 172),
            T("开始标定", "Start calibration"),
            self.on_calibrate if can_run else None,
            "target",
            "main",
            38,
            tip=T(
                "预热并采集铜板反射，约需 95 秒",
                "Warm up and record for about 95 seconds",
            ),
        )
        y = floor
        self.line(x, y, x + w, y)
        meta = self.calib_meta or {}
        label = T("标定记录", "Calibration record")
        self.text(x, y + 29, label, 16, "text", True)
        if not self.a_cu:
            reason = (
                T(
                    "峰值窗口已变更，请重新标定。",
                    "Peak window changed. Please recalibrate.",
                )
                if self.calib_stale
                else T("还没有标定记录", "No calibration recorded")
            )
            self.text(x, y + 74, reason, 14, "sub")
            return
        n = meta.get("n_traces")
        if n:
            self.text(
                x + self.measure(16, True, False, label) / self.scale + 19,
                y + 30,
                T("%s 道", "%s traces") % n,
                14,
                "sub",
            )
        self.text(x + w, y + 30, str(meta.get("created") or ""), 14, "sub", anchor="e")
        row = (rows - 50) / 3
        headers = [
            T("通道", "Channel"),
            T("参考振幅", "Reference amplitude"),
            T("峰值窗口（采样点）", "Peak window (samples)"),
            T("信号", "Signal"),
        ]
        for i, (amp, win) in enumerate(
            ((self.a_cu, [cfg.PEAK_LO, cfg.PEAK_HI]), (self.a_cu_ch1, self.win_ch1))
        ):
            weak = i and amp and amp < self.a_cu * 0.15
            cols = [
                f"CH{i}",
                f"{amp:g}" if amp else "—",
                f"{win[0]} – {win[1]}" if win and len(win) == 2 else "—",
                (T("偏弱", "Weak") if weak else T("已记录", "Recorded"))
                if amp
                else T("未记录", "No signal"),
            ]
            for j, frac in enumerate((0, 0.2, 0.47, 0.83)):
                tx = x + frac * w
                if not i:
                    self.text(tx, y + 50 + row * 0.5, headers[j], 14, "sub")
                self.text(
                    tx,
                    y + 50 + row * (i + 1.5),
                    cols[j],
                    15,
                    "orange" if weak and j == 3 else "text",
                    latin=j < 3,
                )
            self.line(x, y + 50 + row * (i + 1), x + w, y + 50 + row * (i + 1))

    def diagnostics(self):
        self.heading(
            buttons=[
                (
                    "settings", T("设备设置","Settings"),
                    (lambda: preferences.show(self)) if self.state == "idle" and not self.job else None,
                    "sliders", "flat", T("设置设备地址、串口和采集后端","Set address, serial port and backend"),
                ),
                (
                    "detail",
                    T("详细检查", "Detailed check"),
                    self.on_check
                    if self.state == "idle"
                    and not self.job
                    and not self.offline
                    and not self.workers_busy
                    else None,
                    "devices",
                    "normal",
                    T("检查网卡、雷达和编码器", "Check network, radar and encoder"),
                ),
                (
                    "check",
                    T("刷新", "Refresh"),
                    self.recheck if not self.offline else None,
                    "refresh",
                    "normal",
                    T("立即重新检测设备", "Check devices now"),
                ),
            ]
        )
        x, y, w = self.x, self.y + 10, self.w
        a = (w - 58) / 2
        for i, (ic, title, props) in enumerate(
            (
                (
                    "radar",
                    T("探地雷达", "Radar"),
                    [
                        (T("网络地址", "Endpoint"), f"{cfg.RADAR_IP}:{cfg.RADAR_PORT}"),
                        (T("采集后端", "Backend"), cfg.RADAR_BACKEND.upper()),
                        (
                            "CH0 / CH1",
                            " / ".join(f"{v:g} ns" for v in self.time_windows),
                        ),
                    ],
                ),
                (
                    "wheel",
                    T("测距轮编码器", "Encoder"),
                    [
                        (T("串口", "Port"), cfg.PORT),
                        (T("波特率", "Baud rate"), str(cfg.BAUD)),
                        (
                            T("计数方向", "Direction"),
                            T("反向", "Inverted")
                            if cfg.ENCODER_INVERT
                            else T("正向", "Normal"),
                        ),
                    ],
                ),
            )
        ):
            u = x + i * (a + 58)
            self.icon(u + 10, y + 22, ic, "text", 19)
            self.text(u + 31, y + 22, title, 16, "text", True)
            code = self.codes[i]
            self.badge(
                u + a, y + 22, devices.label(code, self.lang), *self.health(code), True
            )
            self.line(u, y + 47, u + a, y + 47)
            for j, (key, val) in enumerate(props):
                t = y + 76 + j * 41
                self.text(u, t, key, 14, "sub")
                self.text(u + a, t, val, 15, "text", anchor="e")
        self.button(
            "invert",
            x + w - 134,
            y + 188,
            134,
            T("反转计数方向", "Invert direction"),
            self.invert if self.state == "idle" else None,
            "swap",
            "normal",
            34,
            tip=T("切换测距轮的计数方向", "Reverse encoder direction"),
        )
        y += 248
        self.line(x, y, x + w, y)
        self.text(x, y + 32, T("连接记录", "Connection history"), 16, "text", True)
        if self.recent:
            for i, (t, n) in enumerate(
                self.recent[: max(1, int((self.end - y - 52) // 36))]
            ):
                self.text(x, y + 71 + 36 * i, t, 14, "sub", latin=True)
                self.text(x + 118, y + 71 + 36 * i, T(*n))
        else:
            self.text(
                x, y + 76, T("暂时没有连接变化", "No changes this session"), 14, "sub"
            )
        if self.offline:
            self.text(
                x,
                y + 116,
                T(
                    "离线模式已关闭自动检测。",
                    "Device checks are disabled in offline mode.",
                ),
                14,
                "sub",
            )

    def recheck(self):
        self.monitor.refresh()
        self.flash(T("已请求刷新设备状态", "Checking device status"))

    def invert(self):
        self.toggle_encoder_dir()
        self.flash(self.var_status.get())

    def live(self):
        can_run = (
            self.state == "idle"
            and not self.job
            and not self.offline
            and not self.workers_busy
        )
        pause = self.state in ("running", "paused")
        self.heading(
            "",
            [
                (
                    "start",
                    T("开始采集", "Start"),
                    self.on_start if can_run else None,
                    "play",
                    "main",
                ),
                (
                    "pause",
                    T("继续", "Resume")
                    if self.state == "paused"
                    else T("暂停", "Pause"),
                    self.on_pause if pause else None,
                    "play" if self.state == "paused" else "pause",
                    "normal",
                ),
                (
                    "finish",
                    T("取消", "Cancel")
                    if self.state in ("checking", "connecting")
                    else T("正在结束", "Stopping")
                    if self.state == "stopping"
                    else T("完成", "Finish"),
                    self.on_finish
                    if pause or self.state in ("error", "checking", "connecting")
                    else None,
                    "stop",
                    "normal",
                ),
            ],
        )
        x, y, w = self.x, self.y, self.w
        sn = (
            self.radar.snapshot()
            if self.radar
            else {"written": [0, 0], "received": [0, 0]}
        )
        enc = self.enc.snapshot() if self.enc else {}
        mm = enc.get("mm", 0)
        now = time.time()
        if now - self._spd_t > 1:
            self._spd = (mm - self._spd_mm) / 1000 / (now - self._spd_t)
            self._spd_t, self._spd_mm = now, mm
        duration = self.session.t_rec() if self.session else 0
        has_enc = enc.get("fresh") or (self.state == "idle" and enc.get("valid"))
        items = [
            (
                T("写入 / 接收道数", "Written / received"),
                f"{sn['written'][0]} / {sn['received'][0]}",
            ),
            (T("采集距离", "Distance"), f"{mm / 1000:.3f} m" if has_enc else "—"),
            (T("有效时长", "Duration"), f"{duration:.1f} s"),
            (
                T("行进速度", "Speed"),
                f"{self._spd:.2f} m/s" if enc.get("fresh") else "—",
            ),
            (T("介电常数", "Permittivity"), f"{self.eps:.2f}" if self.eps else "—"),
        ]
        for (label, value), pos in zip(items, (0, 0.245, 0.445, 0.635, 0.835)):
            tx = x + w * pos
            self.text(tx, y + 16, label, 14, "sub")
            self.text(
                tx,
                y + 48,
                value,
                19 if len(value) < 13 else 15,
                "text",
                latin=True,
                maxw=w * (0.228 if pos == 0 else 0.17),
            )
        y += 85
        self.line(x, y, x + w, y)
        self.text(x, y + 29, T("实时剖面", "Radargram"), 16, "text", True)
        self.text(
            x + T(86, 112),
            y + 29,
            T(*STATES[self.state]),
            14,
            "green"
            if self.state == "running"
            else ("red" if self.state == "error" else "sub"),
        )
        if self.session:
            sub = (
                Path(self.session.out_dir).name
                + T("    第 %s 段", "    Segment %s") % self.session.segment
            )
        else:
            sub = T("未接编码器时按时间采集", "Time mode without encoder")
        self.text(x + w, y + 29, sub, 14, "sub", anchor="e", maxw=w - 254)
        self.draw_scan(x, y + 56, w, self.end - y - 99)
        note = self.var_status.get() or T(
            "等雷达开始采集后再推车。", "Wait for recording before moving the cart."
        )
        if self.offline:
            note = T(
                "离线模式下无法开始采集。", "Recording is unavailable in offline mode."
            )
        reason = (
            self.S(self.eps_reason_zh, self.eps_reason_en)
            if self.a_cu
            else T("未标定", "Not calibrated")
        )
        self.text(
            x,
            self.end - 10,
            note,
            14,
            "red" if self.state == "error" else "sub",
            maxw=w - 255,
        )
        self.text(
            x + w,
            self.end - 10,
            reason
            if not self.eps
            else f"A = {self.amp_now:.0f}     A_cu = {self.a_cu:g}",
            14,
            "sub",
            anchor="e",
            maxw=240,
        )

    def _waiting_plot(self, x, y, w, h):
        self.box(x, y, w, h, "scan", 0)
        l = x + 64
        right = x + w - 30
        top = y + 22
        b = y + h - 24
        for j in range(5):
            t = top + (b - top) * j / 4
            self.line(l, t, right, t, "grid")
            self.text(
                l - 10,
                t,
                f"{self.time_windows[0] * j / 4:g}" + (" ns" if j == 4 else ""),
                13,
                "muted",
                anchor="e",
                latin=True,
            )
        for j in range(9):
            u = l + (right - l) * j / 8
            self.line(u, top, u, b, "grid")
        cx, cy = (l + right) / 2, (top + b) / 2
        self.box(cx - 112, cy - 24, 224, 48, "scan", 0)
        self.text(
            cx,
            cy,
            T("等待雷达数据", "Waiting for radar data"),
            15,
            "sub",
            anchor="center",
        )

    def _scan_rasters(self):
        # 缩放和暂停都可复用每个通道的灰度图。轴和文字始终按实际尺寸绘制。
        sn = self.radar.snapshot()
        now = time.monotonic()
        cache = self._scan_cache
        if cache and cache[0] is self.radar:
            _, stamp, previous, rasters = cache
            if sn["received"] == previous["received"] or (
                self._resizing and now - stamp < 0.15
            ):
                return previous, rasters
        rasters = {}
        for ch, frames in self.radar.grab_frames().items():
            if not len(frames):
                continue
            raw = np.stack(frames[-900:])
            # 帧头与尾部填充不参与对比度归一化。
            sub = raw[:, cfg.SKIP_SAMPLES : -8 : 4].astype(np.float32)
            sub -= sub.mean(axis=1, keepdims=True)
            scale = np.percentile(np.abs(sub), 98) or 1
            pixels = ((np.clip(sub / scale, -1, 1) + 1) * 127.5).astype(np.uint8).T
            rasters[ch] = Image.fromarray(pixels)
        self._scan_cache = (self.radar, now, sn, rasters) if rasters else None
        return sn, rasters

    def draw_scan(self, x, y, w, h):
        if not self.radar:
            self._scan_cache = None
            return self._waiting_plot(x, y, w, h)
        sn, rasters = self._scan_rasters()
        if not rasters:
            return self._waiting_plot(x, y, w, h)
        W, H = self.px(w), self.px(h)
        img = Image.new("RGB", (W, H), "#1b1b1b")
        d = ImageDraw.Draw(img)

        channels = sorted(rasters)
        f = self.font_scan(self.px(12))
        l, r = self.px(58), W - self.px(33)
        top, bot = self.px(18), H - self.px(34)
        gap = self.px(18)
        count = len(channels)
        ph = max(10, (bot - top - gap * (count - 1)) // count)
        for idx, ch in enumerate(channels):
            t = top + idx * (ph + gap)
            mode = (
                Image.Resampling.NEAREST
                if self._resizing
                else Image.Resampling.BILINEAR
            )
            img.paste(rasters[ch].resize((r - l, ph), mode), (l, t))
            d.rectangle((l, t, l + self.px(50), t + self.px(22)), fill="#232323")
            d.text(
                (l + self.px(8), t + self.px(11)),
                f"CH{ch}",
                anchor="lm",
                font=f,
                fill="#f0f0f0",
            )
            for j in range(5):
                pos = t + round(j * ph / 4)
                if ph > self.px(115) or j % 2 == 0:
                    d.text(
                        (l - self.px(10), pos),
                        f"{self.time_windows[ch] * j / 4:g}"
                        + (" ns" if j == 4 else ""),
                        fill="#cccccc",
                        font=f,
                        anchor="rm",
                    )
        en = self.enc.snapshot() if self.enc else {}
        n = rasters[channels[0]].width
        last = sn["received"][channels[0]]
        written = sn["written"][0]
        meters = (
            en.get("fresh")
            and written
            and en.get("mm", 0) > 0
            and self.state == "running"
        )
        for j in range(0, 9, 2):
            u = l + round((r - l) * j / 8)
            tr = max(1, last - n + 1 + (n - 1) * j / 8)
            value = (
                f"≈{max(0, written - n + n * j / 8) * en['mm'] / written / 1000:.2f} m"
                if meters
                else f"#{round(tr)}"
            )
            d.text((u, bot + self.px(16)), value, font=f, anchor="mm", fill="#cccccc")
        self._scan_position = (x, y)
        self._show(img)

    def _show(self, img):
        from PIL import ImageTk

        self._tk_img = ImageTk.PhotoImage(img, master=self.root)
        x, y = self._scan_position
        self.paint("image", self.px(x), self.px(y), anchor="nw", image=self._tk_img)
