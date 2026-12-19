# -*- coding: utf-8 -*-
"""所有回收测试只处理临时目录下人工创建的数据。"""
import tempfile
import time
import tkinter as tk
import unittest
from dataclasses import replace
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gprlib import projects, recycle
from gprlib.i18n import get_lang, set_lang


class RecycleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="gpr_bin_test_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "数据"
        self.project = self.root / "测线 A"
        self.project.mkdir(parents=True)
        self.file = self.project / "原始数据.xlsx"
        self.file.write_bytes(b"test data")

    def move(self, path):
        recycle.move(recycle.prepare(self.root, path))
        return next(item for item in recycle.records(self.root)
                    if item.relative == path.relative_to(self.root))

    def test_move_folder_and_restore_with_all_files(self):
        (self.project / "空目录").mkdir()
        exported = self.project / "gpr_ch0.segy"
        exported.write_bytes(b"existing export")
        item = self.move(self.project)
        self.assertFalse(self.project.exists())
        self.assertTrue(item.is_dir)
        self.assertTrue(item.deleted_at)
        self.assertEqual(recycle.restore(self.root, item), self.project)
        self.assertEqual(self.file.read_bytes(), b"test data")
        self.assertEqual(exported.read_bytes(), b"existing export")
        self.assertTrue((self.project / "空目录").is_dir())
        self.assertEqual(recycle.records(self.root), [])

    def test_restore_file_after_parent_with_conflict(self):
        child = self.move(self.file)
        parent = self.move(self.project)
        with self.assertRaises(ValueError):
            recycle.restore(self.root, child)
        recycle.restore(self.root, parent)
        self.file.write_bytes(b"newer")
        with self.assertRaises(FileExistsError):
            recycle.restore(self.root, child)
        self.assertEqual(self.file.read_bytes(), b"newer")
        latest = self.move(self.file)
        self.assertEqual(len(recycle.records(self.root)), 2)
        recycle.restore(self.root, child)
        self.assertEqual(self.file.read_bytes(), b"test data")
        self.assertEqual([latest], recycle.records(self.root))

    def test_reject_root_outside_active_and_internal(self):
        outside = self.root.parent / "unrelated"
        outside.write_bytes(b"keep")
        for path in (self.root, outside, self.root / ".." / outside.name):
            with self.subTest(path=path), self.assertRaises(ValueError):
                recycle.prepare(self.root, path)
        for path in (self.file, self.project):
            with self.assertRaises(ValueError):
                recycle.prepare(self.root, path, active=self.project)
        prepared = recycle.prepare(self.root, self.project)
        with self.assertRaises(ValueError):
            recycle.move(prepared, active=self.file)
        item = self.move(self.file)
        with self.assertRaises(ValueError):
            recycle.prepare(self.root, self.root / recycle.BIN / item.ticket / item.relative)
        with self.assertRaises(ValueError):
            recycle.restore(self.root, item, active=self.project)
        with self.assertRaises(ValueError):
            recycle.restore(self.root, replace(item, relative=Path("..") / outside.name))
        self.assertEqual(outside.read_bytes(), b"keep")
        self.assertEqual([item], recycle.records(self.root))

    def test_move_failure_and_same_name_replacement(self):
        target = recycle.prepare(self.root, self.file)
        with patch.object(Path, "rename", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                recycle.move(target)
        self.assertEqual(self.file.read_bytes(), b"test data")
        self.assertEqual(recycle.records(self.root), [])
        self.file.rename(self.project / "original.xlsx")
        self.file.write_bytes(b"other data")
        with self.assertRaises(ValueError):
            recycle.move(target)
        self.assertEqual(self.file.read_bytes(), b"other data")

    def test_redirected_parent_rejected(self):
        try:
            link = self.root / "link"
            link.symlink_to(self.project, target_is_directory=True)
        except OSError:
            # 只模拟 _mode 对重解析点的拒绝，不请求系统创建链接的额外权限。
            original = recycle.archive._mode

            def guard(path):
                if path == self.project:
                    raise ValueError("reparse point")
                return original(path)

            with patch.object(recycle.archive, "_mode", guard), self.assertRaises(ValueError):
                recycle.prepare(self.root, self.file)
        else:
            with self.assertRaises(ValueError):
                recycle.prepare(self.root, link / self.file.name)
        self.assertTrue(self.file.exists())

    def app(self):
        app = projects.Projects()
        app.init_projects()
        app.var_dir = SimpleNamespace(get=lambda: str(self.root))
        app.root = object()
        app.session = SimpleNamespace(out_dir=str(self.project))
        app.workers_busy = False
        app.state = "idle"
        app.flash = Mock()
        app.status = Mock()
        app.invalidate = Mock()
        return app

    def settle(self, app):
        end = time.monotonic() + 5
        while app.job:
            self.assertLess(time.monotonic(), end)
            app.poll_task()
            time.sleep(.005)

    def test_menu_default_cancel_and_block_when_busy(self):
        app = self.app()
        app.menu = Mock()
        app.p = {"red": "red"}
        self.addCleanup(set_lang, get_lang())
        with patch.object(projects.messagebox, "askokcancel", return_value=False) as ask:
            for lang, path, label in (("zh", self.project, "删除项目"), ("en", self.file, "Delete file")):
                set_lang(lang)
                app.context(path, 10, 10)
                action = app.menu().add_command.call_args.kwargs
                self.assertIn(label, action["label"])
                action["command"]()
                self.settle(app)
                self.assertEqual(ask.call_args.kwargs["default"], "cancel")
                self.assertIn(str(path), ask.call_args.args[1])
            app.workers_busy = True
            app.delete_item(self.project)
            self.assertFalse(app.job)
            self.assertEqual(ask.call_count, 2)
        self.assertTrue(self.file.exists())
        self.assertFalse((self.root / recycle.BIN).exists())

    def test_idle_session_reset_and_restore_from_ui(self):
        try:
            window = tk.Tk()
        except tk.TclError as e:
            self.skipTest(str(e))
        window.withdraw()
        self.addCleanup(window.destroy)
        self.addCleanup(set_lang, get_lang())
        set_lang("zh")
        app = self.app()
        app.root = window
        app.source = app.to_export = app.folder = self.project
        app.report = "old report"
        app.resolved = self.file
        app.result = {"eps_r": 4}
        app.exported = [(0, str(self.project / "gpr_ch0.segy"), 4)]
        with patch.object(projects.messagebox, "askokcancel", return_value=True):
            app.delete_item(self.project)
            self.settle(app)
        self.assertFalse(self.project.exists())
        self.assertIsNone(app.session)
        self.assertIsNone(app.source)
        self.assertIsNone(app.to_export)
        self.assertIsNone(app.resolved)
        self.assertIsNone(app.folder)
        self.assertFalse(app.result or app.report or app.exported or app.files)
        dlg = tk.Toplevel(window)
        dlg.withdraw()
        body = ttk.Frame(dlg)
        with patch.object(app, "popup", return_value=(dlg, body)):
            app.show_recycle()
            self.settle(app)
        next(b for b in body.winfo_children() if isinstance(b, ttk.Button)
             and b.cget("text") == "还原").invoke()
        self.settle(app)
        self.assertEqual(self.file.read_bytes(), b"test data")
        self.assertEqual(app.files[0][0], self.project)
