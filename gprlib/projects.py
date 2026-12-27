"""数据存储、表格映射、分析和导出。磁盘为唯一的项目数据源。"""

import os
import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import numpy as np

from . import analysis, archive, integrity, logging_setup, recycle, segy, review
from . import artwork as art
from . import config as cfg
from .i18n import T
from .table_analysis import analyze_table


class Projects:
    def init_projects(self):
        self.folder = None
        self.files = []
        self.file_error = ""
        self.query = ""
        self.offset = 0
        self.last_page = 0
        self.grid = True
        self.job = ""
        self.done = queue.SimpleQueue()
        self.material = {
            "name": T("默认材料", "Default"),
            "kind": T("沥青", "Asphalt"),
            "eps_s": "6.5",
            "Gmm": "2.45",
            "_channel": 0,
        }
        self.source = None
        self.resolved = None
        self.report = ""
        self.result = {}
        self.mapping = {}
        self.issue = ""
        self.trim = False
        self.to_export = None
        self.exported = []
        self.export_error = ""

    @property
    def base(self):
        return Path(self.var_dir.get()).absolute()

    @property
    def active(self):
        if self.session and (self.state != "idle" or self.workers_busy):
            return Path(self.session.out_dir)
        return None

    def background(self, title, fn, then):
        if self.job or self.state != "idle" or self.active:
            self.flash(T("请先完成当前任务", "Finish the current task first"))
            return False
        self.job = title
        results = self.done

        def run():
            try:
                results.put((then, fn(), None))
            except Exception as exc:
                logging_setup.get().warning("任务失败 %s: %s", title, exc)
                results.put((then, None, str(exc) or type(exc).__name__))

        threading.Thread(target=run, daemon=True, name="GPR-files").start()
        self.invalidate()
        return True

    def poll_task(self):
        if not self.job:
            return
        try:
            then, payload, err = self.done.get_nowait()
        except queue.Empty:
            return
        self.job = ""
        then(payload, err)
        self.invalidate()

    def menu(self):
        return tk.Menu(
            self.root,
            tearoff=False,
            bg=self.p["card"],
            fg=self.p["text"],
            activebackground=self.p["tint"],
            activeforeground=self.p["blue"],
            font=self.face(14, False, False),
            borderwidth=0,
        )

    def context(self, path, X=None, Y=None):
        m = self.menu()
        is_dir = path.is_dir()
        m.add_command(label=T("打开", "Open"), command=lambda: self.open_item(path))
        m.add_command(
            label=T("分析计算", "Analyze"), command=lambda: self.accept_source(path)
        )
        if is_dir:
            m.add_command(
                label=T("导出 SEG-Y", "Export SEG-Y"),
                command=lambda: self.accept_source(path, "export"),
            )
            m.add_command(
                label=T("剖面复查…", "Profile review…"),
                command=lambda: review.review(self, path),
                state="disabled" if self.job or self.state != "idle" else "normal",
            )
            m.add_command(
                label=T("检查与恢复…", "Check and recover…"),
                command=lambda: self.check_project(path),
                state="disabled" if self.job or self.state != "idle" or self.workers_busy else "normal",
            )
            if path.parent == self.base:
                m.add_command(
                    label=T("重命名", "Rename"), command=lambda: self.rename(path)
                )
            m.add_command(
                label=T("补充文件…", "Add files…"),
                command=lambda: self.pick_import(path),
            )
        m.add_separator()
        m.add_command(
            label=T("在资源管理器中打开", "Show in Explorer"),
            command=lambda: self.open_folder(path if is_dir else path.parent),
        )
        m.add_separator()
        label = T("删除文件…", "Delete file…")
        if is_dir:
            label = T("删除项目…", "Delete project…") if path.parent == self.base else T("删除文件夹…", "Delete folder…")
        m.add_command(
            label=label, foreground=self.p["red"], command=lambda: self.delete_item(path),
            state="disabled" if self.job or self.state != "idle" or self.workers_busy else "normal",
        )
        m.tk_popup(X or self.root.winfo_pointerx(), Y or self.root.winfo_pointery())

    def check_project(self, path):
        """Inspect in the file worker. Require confirmation before making a copy."""
        if self.job or self.workers_busy or self.state != "idle":
            return self.flash(T("请先完成当前任务", "Finish the current task first"))
        root, active = self.base, self.active
        title = T("检查与恢复", "Check and recover")

        def saved(destination, error):
            if error:
                return messagebox.showerror(title, error, parent=self.root)
            self.refresh_files()
            messagebox.showinfo(
                title, T("恢复副本已通过逐通道校验。原文件保留在原处。\n\n",
                         "Channel checksums verified. Original files were left in place.\n\n")
                + str(destination), parent=self.root,
            )

        def checked(report, error):
            if error:
                return messagebox.showerror(title, error, parent=self.root)
            if self.base != root or self.workers_busy or self.state != "idle":
                return self.flash(T("请刷新后重试", "Refresh and try again"))
            summary = [path.name, T("每道采样点 ", "Samples per trace ") + str(report["scan_len"])]
            for channel in report["channels"]:
                if not channel["bytes"]:
                    continue
                ch, n, tail = (channel[k] for k in ("channel", "traces", "tail_bytes"))
                summary.append(f"CH{ch}   {n:,} " + T("整道", "complete traces")
                               + (T("，尾部残留 ", ", trailing bytes ") + str(tail) if tail else ""))
            if report["ok"]:
                summary.append(T("文件结构检查通过。", "File structure checks passed."))
            else:
                summary.extend(report["issues"][:5])
            summary.extend(report["warnings"][:3])
            if not report["recoverable"]:
                notify = messagebox.showinfo if report["ok"] else messagebox.showwarning
                return notify(title, "\n".join(summary), parent=self.root)
            prompt = T(
                "确认采集已停止后，是否在原目录旁创建恢复副本？按各通道保留完整道，不补时序或里程。"
                "残片、轨迹及无效索引只保留在原项目中。请复核时窗与标定后再使用。",
                "Once acquisition has stopped, create a recovered copy beside the original? "
                "Only whole traces and valid indices are retained. Fragments and trajectory "
                "files remain in the original. Verify timing and calibration before use.",
            )
            if not messagebox.askokcancel(title, "\n".join(summary) + "\n\n" + prompt,
                                          parent=self.root, icon="warning", default="cancel"):
                return
            if self.base != root or self.workers_busy:
                return self.flash(T("请刷新后重试", "Refresh and try again"))
            self.background(
                T("正在创建并校验恢复副本", "Creating and verifying recovery copy"),
                lambda: integrity.recover_capture(path, active=active, expected=report),
                saved,
            )

        self.background(
            T("正在核对通道文件和批次索引", "Checking survey channels and index"),
            lambda: integrity.inspect_capture(path, active=active), checked,
        )

    def delete_item(self, path):
        """先在工作线程核实目标，再由主线程明确询问，不对活动项目做移动。"""
        if self.job or self.state != "idle" or self.workers_busy:
            return self.flash(T("请先完成当前任务", "Finish the current task first"))
        root, active = self.base, self.active

        def confirm(item, error):
            if error:
                return messagebox.showerror(T("无法删除", "Cannot delete"), error, parent=self.root)
            if self.base != root or self.job or self.state != "idle" or self.workers_busy:
                return self.flash(T("请刷新后重试", "Refresh and try again"))
            if item.is_dir:
                title = T("删除文件夹", "Delete folder")
                question = T("将此文件夹及其中的全部内容移入回收站？",
                             "Move this folder and all its contents to the recycle bin?")
            else:
                title = T("删除文件", "Delete file")
                question = T("将此文件移入回收站？", "Move this file to the recycle bin?")
            note = T("可在本软件的「数据存储 → 回收站」还原。",
                     "Restore it in this app under Library → Recycle bin.")
            if not messagebox.askokcancel(
                title, f"{question}\n\n{item.root / item.relative}\n\n{note}",
                icon="warning", default="cancel", parent=self.root,
            ):
                return
            if self.base != root or self.workers_busy:
                return self.flash(T("请刷新后重试", "Refresh and try again"))
            current = self.active
            self.background(
                T("正在移入回收站", "Moving to recycle bin"),
                lambda: recycle.move(item, active=current),
                moved,
            )

        def moved(_, error):
            if error:
                return messagebox.showerror(T("删除失败", "Could not move item"), error, parent=self.root)
            self._forget_item(path)
            self.refresh_files()
            self.flash(T("已移入回收站，可随时还原", "Moved to recycle bin. You can restore it later."))

        self.background(
            T("正在检查项目", "Checking item"),
            lambda: recycle.prepare(root, path, active=active),
            confirm,
        )

    def _forget_item(self, path):
        def related(other):
            return other and (Path(other).is_relative_to(path) or path.is_relative_to(other))

        if self.folder and self.folder.is_relative_to(path):
            self.folder = path.parent if path.parent != self.base else None
        self.offset = 0
        self.query = ""
        self.focus_key = self.hover = None
        if related(self.source) or related(self.resolved):
            self.source = self.resolved = None
            self.mapping, self.result = {}, {}
            self.issue = self.report = ""
        if related(self.to_export) or any(related(name) for _, name, _ in self.exported):
            self.to_export = None
            self.exported = []
            self.export_error = ""
        # 已完成的采集可能还在实时页保留预览。仅释放停止后的会话引用。
        if self.session and related(self.session.out_dir) and not self.workers_busy:
            self.session = self.radar = self.enc = self._scan_cache = None
            self.eps = None
            self.amp_now = self._spd = self._spd_mm = 0.0
            self.peak_q = []
            self.eps_reason_zh = self.eps_reason_en = ""
            self.status("", "")

    def show_recycle(self):
        if self.workers_busy:
            return self.flash(T("请先完成当前任务", "Finish the current task first"))
        root = self.base

        def show(items, error):
            title = T("回收站", "Recycle bin")
            if error:
                return messagebox.showerror(title, error, parent=self.root)
            if not items:
                return messagebox.showinfo(
                    title, T("当前数据目录的回收站为空。", "The recycle bin for this library is empty."),
                    parent=self.root,
                )
            dlg, body = self.popup(title, 690)
            ttk.Label(body, text=T("选择要还原到原位置的项目或文件",
                                   "Choose an item to restore to its original location")).pack(anchor="w")
            frame = ttk.Frame(body)
            frame.pack(fill="both", expand=True, pady=14)
            bar = ttk.Scrollbar(frame)
            bar.pack(side="right", fill="y")
            box = tk.Listbox(
                frame, height=min(len(items), 11), width=70, activestyle="none",
                selectmode="browse", exportselection=False, yscrollcommand=bar.set,
                borderwidth=0, highlightthickness=0,
            )
            bar.configure(command=box.yview)
            box.pack(side="top", fill="both", expand=True)
            horizontal = ttk.Scrollbar(frame, orient="horizontal", command=box.xview)
            horizontal.pack(fill="x")
            box.configure(xscrollcommand=horizontal.set)
            for item in items:
                box.insert(tk.END, f"{item.deleted_at}      {item.relative}")
            box.selection_set(0)

            def restore_selected():
                selection = box.curselection()
                if not selection:
                    return
                if self.base != root or self.workers_busy or self.job or self.state != "idle":
                    return self.flash(T("请稍后重试", "Try again later"))
                item = items[selection[0]]
                dlg.destroy()
                active = self.active
                self.background(
                    T("正在还原", "Restoring"),
                    lambda: recycle.restore(root, item, active=active),
                    restored,
                )

            ttk.Button(body, text=T("还原", "Restore"), command=restore_selected).pack(side="right")
            ttk.Button(body, text=T("关闭", "Close"), command=dlg.destroy).pack(side="right", padx=10)

        def restored(path, error):
            if error:
                return messagebox.showerror(T("还原失败", "Restore failed"), error, parent=self.root)
            self.browse(path.parent if path.parent != root else None)
            self.flash(T("已还原 ", "Restored ") + path.name)

        self.background(T("正在读取回收站", "Opening recycle bin"), lambda: recycle.records(root), show)

    def popup(self, title, width=460):
        dlg = tk.Toplevel(self.root)
        dlg.title(title)
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.bind("<Escape>", lambda e: dlg.destroy())
        body = ttk.Frame(dlg, padding=self.px(21))
        body.pack(fill="both", expand=True)

        def center():
            if dlg.winfo_exists():
                w = max(dlg.winfo_reqwidth(), self.px(width))
                h = min(self.root.winfo_screenheight() - 110, dlg.winfo_reqheight())
                x = max(0, self.root.winfo_rootx() + (self.root.winfo_width() - w) // 2)
                y = max(
                    0, self.root.winfo_rooty() + (self.root.winfo_height() - h) // 2
                )
                dlg.geometry(f"{w}x{h}+{x}+{y}")

        dlg.after_idle(center)
        return dlg, body

    def prompt(self, title, initial, apply):
        dlg, body = self.popup(title)
        var = tk.StringVar(dlg, value=initial)
        entry = ttk.Entry(body, textvariable=var)
        entry.pack(fill="x", pady=(0, 18))
        entry.selection_range(0, tk.END)
        entry.focus_set()

        def ok(*_):
            name = var.get().strip()
            dlg.destroy()
            apply(name)

        ttk.Button(body, text=T("确定", "OK"), command=ok).pack(side="right")
        ttk.Button(body, text=T("取消", "Cancel"), command=dlg.destroy).pack(
            side="right", padx=8
        )
        dlg.bind("<Return>", ok)

    def search(self):
        if self.page != "library":
            return

        def apply(q):
            self.query = q
            self.offset = 0
            self.invalidate()

        self.prompt(T("按名称搜索", "Search by name"), self.query, apply)

    def rename_focused(self):
        if self.page == "library":
            for a in self.actions:
                if (
                    a.key == (self.focus_key or self.hover)
                    and a.drag
                    and a.drag.is_dir()
                ):
                    self.rename(a.drag)
                    break

    def rename(self, path):
        if self.job or self.state != "idle" or self.active:
            return self.flash(T("请先完成当前任务", "Finish the current task first"))

        def apply(name):
            if not name or self.job or self.state != "idle":
                return
            try:
                new = archive.rename_item(path.parent, path, name, active=self.active)
            except (ValueError, OSError) as exc:
                return messagebox.showerror(T("重命名失败", "Rename failed"), str(exc))
            if self.session and Path(self.session.out_dir) == path:
                self.session.out_dir = str(new)
            for attr in ("folder", "source", "resolved", "to_export"):
                old = getattr(self, attr)
                if old and old.is_relative_to(path):
                    setattr(self, attr, new / old.relative_to(path))
            self.query = ""
            self.refresh_files()
            self.flash(T("已重命名为 ", "Renamed to ") + name)

        self.prompt(T("项目重命名", "Rename project"), path.name, apply)

    def open_folder(self, path):
        try:
            if path == self.base:
                path.mkdir(exist_ok=True, parents=True)
            if not path.is_dir():
                raise FileNotFoundError(str(path))
            os.startfile(str(path))
        except OSError as exc:
            messagebox.showerror(T("无法打开目录", "Cannot open folder"), str(exc))

    def open_item(self, path):
        if path.is_dir():
            self.browse(path)
        elif path.suffix.lower() in archive.TABLE_EXTS and path.name.lower() not in (
            "track.csv",
            "encoder_raw.csv",
            "radar_index.csv",
        ):
            self.accept_source(path)
        elif path.suffix.lower() in (".txt", ".json", ".csv", ".md", ".ini"):
            try:
                with path.open("rb") as f:
                    contents = f.read(65536).decode("utf-8-sig", "replace")
                self.read_text(path.name, contents)
            except OSError as exc:
                messagebox.showerror(T("打开失败", "Cannot open"), str(exc))
        elif path.name.lower() in ("radar_ch0.bin", "radar_ch1.bin"):
            self.accept_source(path.parent)
        else:
            self.open_folder(path.parent)

    def browse(self, path):
        self.folder = path
        self.query = ""
        self.offset = 0
        self.refresh_files()

    def up(self):
        if self.query:
            self.query = ""
            self.offset = 0
            self.invalidate()
        elif self.folder:
            self.browse(self.folder.parent if self.folder.parent != self.base else None)

    def refresh_files(self):
        path = self.folder or self.base
        self.file_error = ""
        items = []
        try:
            if not self.folder and not path.exists():
                self.files = []
                self.invalidate()
                return
            for f in path.iterdir():
                if f.name.startswith((".gpr-import-", "~$", ".")) or f.name.lower() in (
                    "desktop.ini",
                    "thumbs.db",
                ):
                    continue
                try:
                    stat = f.lstat()
                    if getattr(stat, "st_file_attributes", 0) & 1024 or f.is_symlink():
                        continue
                    kind = f.is_dir()
                    items.append((f, kind, stat.st_mtime, stat.st_size))
                except OSError:
                    continue
            items.sort(key=lambda it: (not it[1], -it[2], it[0].name.lower()))
        except OSError as exc:
            self.file_error = str(exc)
        self.files = items
        self.invalidate()

    def pick_import(self, folder=None):
        paths = filedialog.askopenfilenames(
            parent=self.root, title=T("选择文件", "Choose files")
        )
        if paths:
            self.import_paths(paths, folder)

    def pick_folder(self):
        path = filedialog.askdirectory(
            parent=self.root, title=T("选择要复制的文件夹", "Copy folder into library")
        )
        if path:
            self.import_paths([path])

    def on_drop(self, paths):
        if self.root.grab_current() or self.job or self.state != "idle":
            return self.flash(
                T("请先完成当前操作再拖入", "Finish this task before dropping files")
            )
        if self.page in ("calc", "export"):
            if len(paths) != 1:
                return self.flash(
                    T("每次请选择一个数据源", "Drop one data source at a time")
                )
            self.accept_source(Path(paths[0]), self.page)
        else:
            self.import_paths(paths, self.folder if self.page == "library" else None)

    def import_paths(self, paths, folder=None):
        root = self.base

        def copy():
            copied = []
            problems = []
            for source in paths:
                try:
                    copied.append(
                        archive.add_file(folder, source)
                        if folder
                        else archive.import_item(root, source)
                    )
                except (OSError, ValueError) as exc:
                    problems.append(f"{Path(source).name}   {exc}")
            return copied, problems

        def finish(value, err):
            self.page = "library"
            self.browse(folder)
            if err or value[1]:
                messagebox.showwarning(
                    T("部分文件未导入", "Import issue"),
                    err or "\n".join(value[1])[:1400],
                )
            if value and value[0]:
                self.flash(
                    T(
                        "已复制 %d 项，原文件保留",
                        "Copied %d items. Originals retained.",
                    )
                    % len(value[0])
                )

        self.background(T("正在复制文件", "Copying files"), copy, finish)

    def on_wheel(self, e):
        if self.page == "library" and e.delta:
            self.step(1 if e.delta < 0 else -1)

    def step(self, d):
        self.offset = max(0, min(self.last_page, self.offset + d))
        self.invalidate()

    def toggle_layout(self):
        self.grid = not self.grid
        self.offset = 0
        self.invalidate()

    def library(self):
        x, y, w = self.x, self.y, self.w
        query = self.query.casefold()
        rows = (
            [item for item in self.files if query in item[0].name.casefold()]
            if query
            else self.files
        )
        grid = self.grid and not self.folder
        if self.folder and not self.folder.is_relative_to(self.base):
            self.browse(None)
            return
        if self.folder:
            buttons = [
                (
                    "add",
                    T("补充文件", "Add files"),
                    lambda: self.pick_import(self.folder),
                    "plus",
                    "normal",
                    T("复制文件到当前项目", "Copy files into this project"),
                ),
                (
                    "run",
                    T("分析此项目", "Analyze"),
                    lambda: self.accept_source(self.folder),
                    "calc",
                    "main",
                    T("分析当前项目", "Analyze this project"),
                ),
            ]
        else:
            buttons = [
                (
                    "importdir",
                    T("导入文件夹", "Import folder"),
                    self.pick_folder,
                    "folder",
                    "normal",
                    T("复制整个文件夹到数据存储", "Copy a folder to the library"),
                ),
                (
                    "importfiles",
                    T("导入文件", "Import files"),
                    self.pick_import,
                    "import",
                    "main",
                    T("每个文件建立一个同名项目", "Create one project for each file"),
                ),
            ]
        buttons.insert(0, (
            "recycle", T("回收站", "Recycle bin"),
            self.show_recycle if not self.job and self.state == "idle" and not self.workers_busy else None,
            None, "normal", T("还原当前数据目录中删除的项目和文件", "Restore deleted items in this library"),
        ))
        self.heading("", buttons)

        left = x
        if self.folder or query:
            tip = (
                T("清除搜索", "Clear search")
                if query
                else T("返回上一级", "Go up one level")
            )
            self.button("back", x, y, 38, "", self.up, "left", "flat", 38, tip=tip)
            left += 48
        title = self.query or (
            self.folder.name if self.folder else T("全部项目", "All projects")
        )
        self.text(
            left,
            y + 19,
            f"{title}  ({len(rows)})",
            17,
            "text",
            True,
            maxw=x + w - left - 277,
        )
        self.button(
            "open",
            x + w - 266,
            y,
            134,
            T("打开目录", "Explorer"),
            lambda: self.open_folder(self.folder or self.base),
            "open",
            "flat",
            38,
            tip=T("在资源管理器中打开目录", "Open folder in Explorer"),
        )
        self.button(
            "search",
            x + w - 124,
            y,
            38,
            "",
            self.search,
            "search",
            "flat",
            38,
            tip=T("按名称搜索  Ctrl+F", "Search by name  Ctrl+F"),
        )
        self.button(
            "refresh",
            x + w - 81,
            y,
            38,
            "",
            self.reload,
            "refresh",
            "flat",
            38,
            tip=T("刷新  F5", "Refresh  F5"),
        )
        if self.folder:
            self.button(
                "options",
                x + w - 38,
                y,
                38,
                "",
                lambda: self.context(self.folder),
                "more",
                "flat",
                38,
                tip=T("项目操作", "Project options"),
            )
        else:
            self.button(
                "layout",
                x + w - 38,
                y,
                38,
                "",
                self.toggle_layout,
                "list" if grid else "grid",
                "flat",
                38,
                tip=T("列表视图", "List view") if grid else T("网格视图", "Grid view"),
            )
        y += 50
        self.line(x, y, x + w, y)
        if not rows:
            self.last_page = self.offset = 0
            cx, cy = x + w / 2, (self.end + y) / 2 - 10
            title = (
                T("未找到匹配项", "No matches")
                if query
                else T("拖入文件或文件夹", "Drop files or folders")
            )
            if self.folder and not query:
                title = T("拖入文件以补充项目", "Drop files to add to this project")
            self.icon(cx, cy - 50, "search" if query else "folder", "sub", 36)
            self.text(
                cx,
                cy,
                self.file_error or title,
                19,
                "text",
                True,
                "center",
                maxw=w - 20,
            )
            label = (
                T("清除搜索", "Clear search")
                if query
                else T("选择文件", "Choose files")
            )
            self.button(
                "empty",
                cx - 88,
                cy + 24,
                176,
                label,
                self.up if query else lambda: self.pick_import(self.folder),
                "left" if query else "plus",
                "normal",
                42,
                tip=label,
            )
            return
        y += 14
        if not grid:
            for pos, name, anchor in (
                (10, T("名称", "Name"), "w"),
                (w * 0.47, T("类型", "Type"), "w"),
                (w * 0.68, T("大小", "Size"), "e"),
                (w - 52, T("修改时间", "Modified"), "e"),
            ):
                self.text(x + pos, y + 13, name, 15, "sub", anchor=anchor)
            y += 34
        gap = 20
        cols = max(3, int((w + gap) // 206)) if grid else 1
        rowh = 141 if grid else 52
        nrows = max(1, int((self.end - y) // rowh))
        if len(rows) > cols * nrows:
            nrows = max(1, int((self.end - y - 46) // rowh))
        page_size = cols * nrows
        self.last_page = max(0, (len(rows) - 1) // page_size)
        self.offset = min(self.last_page, self.offset)
        start = self.offset * page_size
        cellw = (w - (cols - 1) * gap) / cols

        def cell(i):
            return x + i % cols * (cellw + gap), y + i // cols * rowh

        for i, item in enumerate(rows[start : start + page_size]):
            self.draw_item(*cell(i), cellw, *item, grid)
        if grid and not query and len(rows) - start < page_size:
            u, v = cell(len(rows) - start)
            self.icon(u + 34, v + 40, "plus", "muted", 28)
            self.text(u + 12, v + 86, T("导入文件", "Import files"), 16, "sub")
            self.action(
                "drop",
                u,
                v,
                cellw,
                128,
                self.pick_import,
                tip=T(
                    "拖入或选择文件，新建同名项目",
                    "Drop or choose files to create projects",
                ),
            )
        if self.last_page:
            count = T("第 %d 页，共 %d 页", "Page %d of %d") % (
                self.offset + 1,
                self.last_page + 1,
            )
            self.text(x, self.end - 19, count, 15, "sub")
            for i, delta in enumerate((-1, 1)):
                cmd = (
                    (lambda d=delta: self.step(d))
                    if 0 <= self.offset + delta <= self.last_page
                    else None
                )
                self.button(
                    "pager" + str(i),
                    x + w - 84 + i * 46,
                    self.end - 38,
                    38,
                    "",
                    cmd,
                    "left" if not i else "right",
                    "flat",
                    38,
                    tip=T("上一页", "Previous page")
                    if not i
                    else T("下一页", "Next page"),
                )

    def draw_item(self, x, y, w, path, directory, mtime, size, grid):
        # 只使用 refresh_files 已取得的目录快照；拖动窗口时不读取磁盘。
        key = str(path)
        date = time.strftime("%Y-%m-%d  %H:%M", time.localtime(mtime))
        table = not directory and path.suffix.lower() in archive.TABLE_EXTS
        tip = T("打开，或拖至分析计算或数据导出", "Open or drag to Analysis or Export")
        self.action(
            key,
            x,
            y,
            w,
            128 if grid else 51,
            lambda: self.open_item(path),
            path,
            tip=path.name + "    " + tip,
        )
        if directory:
            self.image(
                x + 10,
                y + (15 if grid else 14),
                art.folder_image,
                self.px(60 if grid else 30),
                3,
            )
        else:
            self.icon(
                x + (38 if grid else 25),
                y + (39 if grid else 26),
                "sheet" if table else "file",
                "green" if table else "sub",
                43 if grid else 25,
            )
        if grid:
            self.text(x + 12, y + 85, path.name, 15, "text", False, maxw=w - 20)
            self.text(x + 12, y + 110, date, 14, "sub", maxw=w - 20, latin=True)
            if directory:
                self.button(
                    "rename" + key,
                    x + w - 74,
                    y + 20,
                    34,
                    "",
                    lambda: self.rename(path),
                    "edit",
                    "flat",
                    34,
                    tip=T("重命名  F2", "Rename  F2"),
                    context=key,
                )
        else:
            kind = (
                T("文件夹", "Folder")
                if directory
                else (path.suffix[1:].upper() or T("文件", "File"))
            )
            self.text(x + 52, y + 26, path.name, 16, "text", maxw=w * 0.47 - 65)
            self.text(x + w * 0.47, y + 26, kind, 15, "sub", maxw=w * 0.1)
            if not directory:
                val = (
                    f"{size / 1048576:.1f} MB"
                    if size > 1048576
                    else f"{size / 1024:.1f} KB"
                )
                self.text(
                    x + w * 0.68,
                    y + 26,
                    val,
                    15,
                    "sub",
                    anchor="e",
                    latin=True,
                    maxw=w * 0.11,
                )
            self.text(
                x + w - 52,
                y + 26,
                date,
                15,
                "sub",
                anchor="e",
                latin=True,
                maxw=w * 0.32 - 62,
            )
            self.line(x, y + 51, x + w, y + 51)
        self.button(
            "menu" + key,
            x + w - 36,
            y + (20 if grid else 9),
            34,
            "",
            lambda: self.context(path),
            "more",
            "flat",
            34,
            tip=T("更多操作", "More actions"),
            context=key if grid else None,
        )

    def accept_source(self, path, page="calc"):
        if self.job or self.state != "idle" or self.active:
            return self.flash(T("请先完成当前任务", "Finish the current task first"))
        self.navigate(page)
        path = Path(path).absolute()
        if page == "export":
            self.to_export = path
            self.exported = []
            self.export_error = ""
            self.invalidate()
        else:
            self.source = path
            self.mapping = {}
            self.analyze()

    def use_material(self, material):
        if self.job or self.state != "idle":
            return
        self.material = material
        if self.source:
            self.analyze()
        self.invalidate()

    def analyze(self, use_local=False):
        if self.job or not self.source or self.state != "idle":
            return
        material = self.material.copy()
        mapping = self.mapping.copy()
        source = self.source
        cal = None
        if use_local:
            cal = dict(
                a_cu=self.a_cu,
                window=[cfg.PEAK_LO, cfg.PEAK_HI],
                a_cu_ch1=self.a_cu_ch1,
                window_ch1=self.win_ch1,
            )

        def compute():
            path = archive.resolve_input(source)
            if path.is_file():
                report, result = analyze_table(path, material, **mapping)
            else:
                survey = integrity.require_readable(path)
                ch = material.get("_channel", 0)
                if not (path / f"radar_ch{ch}.bin").exists():
                    raise ValueError(T("缺少文件 ", "Missing ") + f"radar_ch{ch}.bin")
                report, result = self.analyze_native(
                    str(path), material, cal_override=cal
                )
                if survey["status"] == "recovered":
                    report = (T("恢复副本，仅含完整道，请核实时窗与标定。",
                                "Recovered copy. Verify timing and calibration before interpretation.")
                              + "\n" + report)
                # 仅抽取至多 360 道作预览，沿用分析所得的峰值窗。
                _, traces = analysis.load_folder(path, channel=ch)
                ids = np.linspace(0, len(traces) - 1, min(360, len(traces)), dtype=int)
                lo, hi = result["window"]
                result["profile"] = (
                    np.abs(traces[ids, lo:hi].astype(np.int32)).max(axis=1).tolist()
                )
                if cal:
                    report = (
                        T("本次重算使用当前设备标定。", "Used current calibration.")
                        + "\n"
                        + report
                    )
                    result["local"] = True
            return path, report, result

        def done(value, err):
            self.issue = err or ""
            if value:
                self.resolved, self.report, self.result = value
            elif not mapping:
                self.report, self.result = "", {}
            if self.page != "calc":
                self.flash(
                    T("分析未完成，请检查输入", "Check analysis inputs")
                    if err
                    else T("分析已完成", "Analysis ready")
                )

        if self.background(T("正在分析", "Analyzing"), compute, done):
            self.issue = ""
            self.report = ""
            self.resolved = None
            if not mapping:
                self.result = {}

    def choose_source(self, page, table=False):
        if table:
            item = filedialog.askopenfilename(
                parent=self.root,
                initialdir=str(self.base),
                filetypes=[
                    (T("数据表", "Tables"), "*.xls *.xlsx *.xlsm *.csv *.tsv"),
                    (T("所有文件", "All files"), "*.*"),
                ],
            )
        else:
            item = filedialog.askdirectory(parent=self.root, initialdir=str(self.base))
        if item:
            self.accept_source(Path(item), page)

    def read_text(self, title, contents):
        dlg, body = self.popup(title, 740)
        bar = ttk.Scrollbar(body)
        bar.pack(side="right", fill="y")
        txt = tk.Text(
            body,
            font=self.face(14, False, False),
            width=86,
            height=24,
            wrap="word",
            padx=14,
            pady=14,
            relief="flat",
            spacing3=5,
            yscrollcommand=bar.set,
        )
        bar.config(command=txt.yview)
        txt.pack(fill="both", expand=True)
        txt.insert("1.0", contents)
        txt.configure(state="disabled")

    def save_report(self):
        if not self.report or not self.resolved or self.job:
            return
        target = self.resolved if self.resolved.is_dir() else self.resolved.parent
        path = filedialog.asksaveasfilename(
            parent=self.root,
            initialdir=str(target),
            initialfile="output.txt",
            defaultextension=".txt",
            filetypes=[(T("文本文件", "Text"), "*.txt")],
        )
        if path:
            try:
                if Path(path).suffix.lower() != ".txt":
                    raise ValueError(T("报告请使用 .txt 后缀", "Save reports as .txt"))
                if self.active and Path(path).is_relative_to(self.active):
                    raise ValueError(
                        T("当前采集目录正在使用", "Recording folder in use")
                    )
                Path(path).write_text(self.report, encoding="utf-8-sig")
                self.flash(T("报告已保存   ", "Report saved   ") + path)
            except (ValueError, OSError) as exc:
                messagebox.showerror(T("保存失败", "Save failed"), str(exc))

    def map_columns(self):
        if self.job or self.state != "idle":
            return
        r = self.result
        names = r["columns"]
        dlg, body = self.popup(T("设置表格列", "Map columns"), 620)
        ttk.Label(
            body, text=T("数据预览", "Preview"), font=self.face(16, True, False)
        ).pack(anchor="w")
        txt = tk.Text(
            body,
            font=self.face(13, False, False),
            wrap="none",
            width=69,
            height=8,
            padx=10,
            pady=8,
            relief="flat",
            tabs=(self.px(145),),
            spacing3=3,
        )
        txt.pack(fill="x", pady=(10, 0))
        sb = ttk.Scrollbar(body, orient="horizontal", command=txt.xview)
        sb.pack(fill="x", pady=(0, 16))
        txt.configure(xscrollcommand=sb.set)
        txt.insert("end", "\t".join(names) + "\n")
        for row in r["preview"]:
            txt.insert("end", "\t".join(map(str, row)) + "\n")
        txt.configure(state="disabled")
        combos = []
        for key, label in (
            ("amplitude_col", T("路面反射振幅  A", "Amplitude  A")),
            ("copper_col", T("铜板参考  A_cu", "Reference  A_cu")),
        ):
            line = ttk.Frame(body)
            line.pack(fill="x", pady=5)
            ttk.Label(line, text=label, width=23).pack(side="left")
            opts = [
                T("请选择振幅列", "Select amplitude")
                if not combos
                else T("手动输入固定值", "Enter constant")
            ]
            cb = ttk.Combobox(line, state="readonly", values=opts + list(names))
            cb.pack(fill="x", expand=True, side="left")
            idx = self.mapping.get(key, r.get(key))
            cb.current(0 if idx is None else idx + 1)
            combos.append(cb)
        line = ttk.Frame(body)
        line.pack(fill="x", pady=8)
        ttk.Label(line, text=T("固定值  A_cu", "Constant  A_cu"), width=23).pack(
            side="left"
        )
        ref = tk.StringVar(dlg, value=self.mapping.get("a_cu", ""))
        entry = ttk.Entry(line, textvariable=ref, width=14)
        entry.pack(side="left")

        def insert_ref():
            combos[1].current(0)
            update()
            ref.set(f"{self.a_cu:g}")

        if self.a_cu:
            ttk.Button(
                line,
                text=T("填入当前 CH0 标定", "Use CH0 calibration"),
                command=insert_ref,
            ).pack(side="right")

        def update(*_):
            entry.configure(state="normal" if combos[1].current() == 0 else "disabled")

        combos[1].bind("<<ComboboxSelected>>", update)
        update()

        def confirm():
            a, c = (v.current() - 1 for v in combos)
            if a < 0 or a == c or (c < 0 and not ref.get().strip()):
                return messagebox.showwarning(
                    T("请检查输入", "Check input"),
                    T(
                        "请选择不同的振幅列和铜板列，或指定固定值。",
                        "Select distinct columns or specify a reference.",
                    ),
                    parent=dlg,
                )
            self.mapping = {"amplitude_col": a}
            if c >= 0:
                self.mapping["copper_col"] = c
            else:
                self.mapping["a_cu"] = ref.get().strip()
                self.mapping["fixed"] = True
            dlg.destroy()
            self.analyze()

        ttk.Button(body, text=T("按所选列计算", "Calculate"), command=confirm).pack(
            anchor="e", pady=10
        )

    def analysis_page(self):
        x, y, w = self.x, self.y, self.w
        ready = not self.job and self.state == "idle"
        m = self.material
        name = (
            T("默认材料", "Default")
            if m["name"] in ("默认材料", "Default")
            else m["name"]
        )
        ch = "CH" + str(m.get("_channel", 0))
        short = name if len(name) <= 9 else name[:8] + "…"
        material_tip = (
            T("设置材料与通道", "Set material and channel")
            + f"\n{ch}   {name}\nεs = {m.get('eps_s') or '6.5'}    Gmm = {m.get('Gmm') or '2.45'}"
        )
        self.heading(
            "",
            [
                (
                    "profile", T("剖面复查", "Profile"), (lambda: review.review(self)) if ready else None,
                    "", "flat", T("联动查看 B 扫和原始单道", "Review B-scans and raw traces"),
                ),
                (
                    "batchqc", T("批量质检", "Batch QC"), (lambda: review.run_batch(self)) if ready else None,
                    "", "flat", T("对项目或上一级目录逐通道检查并另存 CSV", "Check a survey or parent and save a CSV"),
                ),
                (
                    "material",
                    f"{ch}   {short}" if self.source else T("材料与通道", "Parameters"),
                    self.choose_material if ready else None,
                    "sliders",
                    "flat",
                    material_tip,
                ),
                (
                    "select",
                    T("选择项目", "Select project"),
                    lambda: self.choose_source("calc"),
                    "folder",
                    "normal",
                    T("选择采集项目文件夹", "Choose a GPR project folder"),
                ),
                (
                    "table",
                    T("选择表格", "Select table"),
                    lambda: self.choose_source("calc", True),
                    "sheet",
                    "main",
                    T("打开 Excel、CSV 或 TSV 表格", "Open an Excel, CSV or TSV file"),
                ),
            ],
        )
        if not self.source:
            return self.drop_target(
                "calc",
                y,
                T("将项目文件夹或表格拖到这里", "Drop a project folder or table"),
                T(
                    "选择采集目录，或拖入 Excel、CSV、TSV 文件",
                    "Choose a project or drop an Excel, CSV or TSV file",
                ),
            )
        r = self.result
        location = self.resolved or self.source
        table = bool(r.get("columns")) or location.suffix.lower() in archive.TABLE_EXTS
        path_width = w - (360 if r.get("columns") else 202)
        self.icon(x + 15, y + 21, "sheet" if table else "folder", "sub", 23)
        self.text(x + 39, y + 21, location.name, 16, "text", True, maxw=path_width)
        self.action(
            "analysis_path",
            x,
            y,
            path_width + 39,
            42,
            None,
            tip=str(location),
            style="bare",
        )
        if r.get("columns"):
            self.button(
                "mapping",
                x + w - 308,
                y,
                156,
                T("设置表格列", "Map columns"),
                self.map_columns if ready else None,
                "sliders",
                "normal",
                42,
                tip=T(
                    "预览数据并指定振幅与铜板列",
                    "Preview and select amplitude and reference columns",
                ),
            )
        self.button(
            "recalc",
            x + w - 144,
            y,
            144,
            T("重新计算", "Recalculate"),
            self.analyze if ready else None,
            "refresh",
            "normal",
            42,
            tip=T("重新读取文件并计算", "Read the file again and recalculate"),
        )
        y += 64
        if self.issue or not self.report:
            self.text(
                x,
                y + 20,
                T("请检查输入", "Check input")
                if self.issue
                else T("正在分析", "Analyzing"),
                19,
                "text",
                True,
            )
            if self.issue:
                max_rows = max(1, min(5, int((self.end - y - 125) / 26)))
                lines = self.issue.splitlines()[:max_rows]
                for i, line in enumerate(lines):
                    self.text(x, y + 59 + i * 26, line, 16, "sub", maxw=w)
                y += 80 + 26 * len(lines)
                self.button(
                    "issue_details",
                    x,
                    y,
                    128,
                    T("查看详情", "Details"),
                    lambda: self.read_text(T("提示", "Details"), self.issue),
                    "file",
                    tip=T("查看完整错误信息", "Show error details"),
                )
                if self.source.is_dir():
                    if (
                        not r.get("columns")
                        and self.a_cu
                        and (self.source / "meta.json").is_file()
                    ):
                        self.button(
                            "local",
                            x + 144,
                            y,
                            241,
                            T("用当前设备标定重算", "Use local calibration"),
                            lambda: self.analyze(True),
                            "refresh",
                            "normal",
                            tip=T(
                                "使用当前铜板标定值重新计算",
                                "Use current copper calibration",
                            ),
                        )
                    if (
                        self.source.is_relative_to(self.base)
                        and self.source != self.base
                    ):
                        self.button(
                            "repair",
                            x + w - 140,
                            y,
                            140,
                            T("补充文件", "Add files"),
                            lambda: self.pick_import(self.source),
                            "plus",
                            "normal",
                            tip=T(
                                "复制缺少的文件到项目目录",
                                "Copy missing files to the project",
                            ),
                        )
            return

        summary = r.get("mode") == "summary"
        if summary:
            values = [
                (T("数据行数", "Rows"), r["rows"]),
                (T("总列数", "Columns"), len(r["columns"])),
                (T("数值列", "Numeric columns"), len(r["stats"])),
                (T("工作表", "Sheet"), r.get("sheet") or "—"),
            ]
        else:
            values = [
                (T("介电常数", "Permittivity") + "  εr", f"{r['eps_r']:.3f}"),
                (T("反射系数", "Reflection") + "  ρ", f"{r['rho']:.4f}"),
                (T("波速", "Speed") + "  m/ns", f"{r['v_m_per_ns']:.4f}"),
                (
                    T("孔隙率", "Porosity") + "  φ",
                    f"{r['phi']:.2%}" if r.get("phi") is not None else "—",
                ),
            ]
        for i, (label, value) in enumerate(values):
            u = x + i * w / 4
            self.text(u, y + 14, label, 14, "sub", maxw=w / 4 - 14)
            self.text(u, y + 45, value, 23, "text", False, maxw=w / 4 - 14, latin=True)
        y += 78
        self.line(x, y, x + w, y)
        self.text(
            x,
            y + 34,
            T("数值概览", "Summary") if summary else T("计算结果", "Results"),
            16,
            "text",
            True,
        )
        self.button(
            "report",
            x + w - 300,
            y + 13,
            143,
            T("完整报告", "Full report"),
            lambda: self.read_text(T("完整报告", "Full report"), self.report),
            "file",
            "normal",
            42,
            tip=T("查看完整报告", "Read the full report"),
        )
        self.button(
            "save",
            x + w - 144,
            y + 13,
            144,
            T("保存报告", "Save report"),
            self.save_report,
            "export",
            "main",
            42,
            tip=T("保存为文本文件", "Save a text report"),
        )
        y += 66
        if summary:
            self.text(x, y + 12, r["warning"], 16, "sub", maxw=w)
            fields = [
                ("name", T("列名", "Column")),
                ("min", T("最小值", "Minimum")),
                ("max", T("最大值", "Maximum")),
                ("mean", T("平均值", "Mean")),
            ]
            y += 38
            for i, (field, label) in enumerate(fields):
                u = x if not i else x + w * (0.34 + i * 0.22)
                anchor = "e" if i else "w"
                self.text(u, y + 18, label, 15, "sub", anchor=anchor)
                for j, row in enumerate(
                    r["stats"][: max(0, int((self.end - y - 40) // 36))]
                ):
                    value = row["name"] if not i else f"{row[field]:.5g}"
                    self.text(
                        u,
                        y + 58 + j * 36,
                        value,
                        16,
                        "text",
                        anchor=anchor,
                        maxw=w * (0.20 if i else 0.33),
                        latin=bool(i),
                    )
            self.line(x, y + 38, x + w, y + 38)
            return

        hint = r.get("warning") or (
            T("使用当前设备标定重算", "Using current calibration")
            if r.get("local")
            else T(
                "CRIM 估算结果需用钻芯数据校核。",
                "Validate CRIM estimates against cores.",
            )
        )
        if m.get("eps_override"):
            hint = (
                T("已使用材料指定的介电常数。", "Material permittivity override. ")
                + hint
            )
        fields = [
            T("振幅中位数  %.2f", "Median amplitude  %.2f") % r["amp"],
            T("铜板参考  %.2f", "Reference  %.2f") % r["a_cu"],
            T("总道数  %d", "Traces  %d") % r["scans"],
        ]
        for i, value in enumerate(fields):
            self.text(x + i * w / 3, y + 14, value, 15, "text", maxw=w / 3 - 10)
        y += 34
        if "window" in r and self.end - y >= 70:
            self.text(
                x,
                y + 14,
                T("峰值窗口  %d – %d", "Peak window  %d – %d") % tuple(r["window"]),
                15,
                "text",
                maxw=w / 3 - 10,
            )
            self.text(
                x + w / 3,
                y + 14,
                T("时窗等效深度  %.3f m", "Window depth  %.3f m") % r["depth_max_m"],
                15,
                "text",
            )
            y += 34
        self.text(x, y + 14, hint, 15, "orange" if r.get("warning") else "sub", maxw=w)
        y += 48
        if self.end - y >= 138 and len(r.get("profile", [])) > 1:
            self.amplitude_plot(x, y, w, self.end - y, r)

    def amplitude_plot(self, x, y, w, h, r):
        # 预览曲线仅使用已抽样的道；窗口缩放只重新投影，不重复读盘。
        samples = r["profile"]
        median = r["amp"]
        sampled = len(samples) < r["scans"]
        label = (
            T("振幅曲线（等距抽样）", "Amplitude (sampled)")
            if sampled
            else T("振幅曲线", "Amplitude")
        )
        self.text(x, y + 16, label, 16, "text", True)
        self.line(x + w - 173, y + 16, x + w - 139, y + 16, "muted", (5, 4))
        self.text(
            x + w - 130, y + 16, T("中位数  ", "Median  ") + f"{median:.1f}", 15, "sub"
        )
        left, top, right, bottom = x + 72, y + 51, x + w - 40, y + h - 33
        low, high = min(min(samples), median), max(max(samples), median)
        margin = max((high - low) * 0.12, 1)
        low, high = max(0, low - margin), high + margin

        def pos(value):
            return bottom - (value - low) / (high - low) * (bottom - top)

        ticks = min(5, max(2, int((bottom - top) // 55)))
        for i in range(ticks + 1):
            value = low + (high - low) * i / ticks
            self.text(
                left - 12, pos(value), f"{value:.5g}", 15, "sub", anchor="e", latin=True
            )
            self.line(left, pos(value), right, pos(value))
        self.line(left, pos(median), right, pos(median), "muted", (5, 4))
        dx = (right - left) / (len(samples) - 1)
        points = []
        for i, value in enumerate(samples):
            points.extend((self.px(left + i * dx), self.px(pos(value))))
        self.paint(
            "line",
            *points,
            fill=self.p["blue"],
            width=max(1, self.px(1.8)),
            joinstyle="round",
        )
        steps = min(5, len(samples) - 1)
        for i in range(steps + 1):
            trace = 1 + round((r["scans"] - 1) * i / steps)
            self.text(
                left + i * (right - left) / steps,
                bottom + 21,
                f"#{trace}",
                15,
                "sub",
                anchor="center",
                latin=True,
            )

    def drop_target(self, page, y, title, tip):
        cx, cy = self.x + self.w / 2, (self.end + y) / 2 - 15
        self.icon(cx, cy - 52, page, "sub", 36)
        self.text(cx, cy, title, 17, "text", False, "center")
        self.action(
            "target",
            cx - 180,
            cy - 78,
            360,
            96,
            lambda: self.choose_source(page),
            tip=tip,
            style="bare",
        )
        self.button(
            "library_link",
            cx - 103,
            cy + 29,
            206,
            T("从数据存储选择", "Go to library"),
            lambda: self.navigate("library"),
            "folder",
            "normal",
            44,
            tip=T(
                "打开数据存储，拖动项目到左侧功能区",
                "Open the library and drag a project to the sidebar",
            ),
        )

    def export_page(self):
        self.heading(
            "",
            [
                (
                    "verify", T("校验清单", "Verify"), self.verify_export if not self.job else None,
                    "", "flat", T("核对所选清单中的 SEG-Y 文件", "Verify files against a saved manifest"),
                ),
                (
                    "trim", T("有效点 2036", "Trim 2036") if self.trim else T("原始全道", "Full trace"),
                    self.toggle_trim if not self.job else None, "", "normal",
                    T("切换完整原始道或仅保留 2048 点硬件道的 [4, 2040)", "Toggle raw or samples [4,2040) on hardware traces"),
                ),
                (
                    "exportdir",
                    T("选择项目", "Select project"),
                    lambda: self.choose_source("export"),
                    "folder",
                    "normal" if self.to_export else "main",
                    T("选择采集项目文件夹", "Select a GPR project"),
                ),
            ],
        )
        if not self.to_export:
            return self.drop_target(
                "export",
                self.y,
                T("拖入要导出的采集项目", "Drop a project to export as SEG-Y"),
                T(
                    "需要 meta.json 和至少一个通道的雷达文件",
                    "Requires meta.json and at least one radar channel",
                ),
            )
        x, y, w = self.x, self.y, self.w
        self.icon(x + 16, y + 24, "folder", "sub", 25)
        self.text(x + 42, y + 24, self.to_export.name, 18, "text", True, maxw=w - 260)
        self.text(x + 42, y + 59, str(self.to_export.parent), 16, "sub", maxw=w - 260)
        self.action(
            "export_path",
            x,
            y,
            w - 215,
            78,
            None,
            tip=str(self.to_export),
            style="bare",
        )
        self.button(
            "exportgo",
            x + w - 180,
            y + 16,
            180,
            T("导出 SEG-Y", "Export SEG-Y"),
            self.export_files if not self.job else None,
            "export",
            "main",
            44,
            tip=T(
                "每个通道单独导出，保留已有同名文件",
                "Export each channel without overwriting files",
            ),
        )
        y += 91
        self.line(x, y, x + w, y)
        if self.export_error:
            self.text(x, y + 29, self.export_error, 16, "red", anchor="nw", wrap=w)
        elif self.exported:
            self.text(x, y + 35, T("导出完成", "Export complete"), 18, "text", True)
            self.button(
                "showexport",
                x + w - 162,
                y + 14,
                162,
                T("打开目录", "Open folder"),
                lambda: self.open_folder(Path(self.exported[0][1]).parent),
                "open",
                "normal",
                42,
                tip=T("在资源管理器中查看导出文件", "Show exported files in Explorer"),
            )
            for i, (ch, path, n) in enumerate(self.exported):
                line = y + 94 + 54 * i
                self.icon(x + 14, line, "file", "sub", 22)
                self.text(x + 40, line, Path(path).name, 16, "text", maxw=w - 308)
                self.text(x + w - 240, line, f"CH{ch}", 16, "sub")
                self.text(
                    x + w, line, f"{n:,} " + T("道", "traces"), 16, "sub", anchor="e"
                )
                self.line(x, line + 26, x + w, line + 26)
            if getattr(self.exported, "manifest_path", None):
                pos = y + 108 + 54 * len(self.exported)
                self.text(x, pos, T("清单  ", "Manifest  ") + Path(self.exported.manifest_path).name,
                          15, "text", maxw=w)
                note = T("整数间隔为 ps 或指定值，精确时轴见清单。", "Integer field in ps or overridden. See manifest for timing.")
                self.text(x, pos+24, note + "  " + "  ".join(self.exported.warnings),
                          14, "orange" if self.exported.warnings else "sub", anchor="nw", wrap=w)
        else:
            self.text(
                x,
                y + 36,
                T(
                    "每个通道单独保存到项目目录，已有文件将保留。",
                    "Each channel is saved separately without overwriting files.",
                ),
                16,
                "sub",
                maxw=w,
            )

    def toggle_trim(self):
        self.trim = not self.trim
        self.exported = []
        self.export_error = ""
        self.invalidate()

    def verify_export(self):
        choice = filedialog.askopenfilename(parent=self.root, filetypes=[("JSON", "*.json")])
        if not choice:
            return
        def done(result, error):
            if error:
                messagebox.showerror(T("校验失败", "Verification failed"), error, parent=self.root)
            else:
                messagebox.showinfo(T("校验通过", "Verified"),
                    T("导出文件与清单一致。", "Exported files match the manifest."), parent=self.root)
        self.background(T("校验导出文件", "Checking files"), lambda: segy.verify_manifest(choice), done)

    def export_files(self):
        trim = self.trim
        path = self.to_export
        field = self.settings.get("segy_dt_field")

        def run():
            if not (path / "meta.json").is_file():
                raise ValueError(
                    T(
                        "请选择含 meta.json 的项目目录",
                        "Select a project containing meta.json",
                    )
                )
            integrity.require_readable(path)
            return segy.export_folder(
                str(path), dt_field=int(field) if field is not None else None, trim=trim
            )

        def finish(results, err):
            self.export_error = err
            self.exported = results or []
            self.flash(
                T("导出失败", "Export failed")
                if err
                else T("已导出 SEG-Y", "SEG-Y exported")
            )

        self.background(T("正在导出 SEG-Y", "Exporting SEG-Y"), run, finish)
