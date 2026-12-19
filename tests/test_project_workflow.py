# -*- coding: utf-8 -*-
"""隐藏窗口实测存储、拖放、计算与导出。所有项目、标定路径和配置均隔离。"""

import json
import os
import tempfile
import time
import tkinter as tk
import unittest
from contextlib import ExitStack
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from openpyxl import Workbook

import gpr_viewer as g
from gprlib import config, devices, segy
from gprlib.i18n import get_lang, set_lang


class TestProjectWorkflow(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(tempfile.TemporaryDirectory(prefix="gpr_ui_"))
        self.tmp = Path(tmp).resolve()
        self.library = self.tmp / "项目库"
        stack.enter_context(patch.object(config, "SETTINGS_FILE", str(self.tmp / "settings.json")))
        self.assertTrue(config.save_settings({"last_dir": str(self.library)}))
        stack.enter_context(patch.object(g, "INI_PATH", str(self.tmp / "RadarParam.ini")))
        stack.enter_context(patch.object(g.App, "load_calibration"))
        stack.enter_context(patch.object(g.logsetup, "get"))
        stack.enter_context(
            patch.object(devices.DeviceMonitor, "poll", return_value=("unknown", "unknown", []))
        )
        stack.enter_context(
            patch.object(os, "startfile", create=True, side_effect=AssertionError("不应调用资源管理器"))
        )
        self.addCleanup(set_lang, get_lang())
        for method in ("showerror", "showwarning", "showinfo"):
            stack.enter_context(patch.object(g.messagebox, method, side_effect=self.fail_dialog))
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk 不可用：{exc}")
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.errors = []
        self.root.report_callback_exception = lambda cls, exc, tb: self.errors.append(exc)
        self.app = g.App(self.root)
        self.app.width, self.app.height = 1280, 800
        self.settle()

    def fail_dialog(self, title, message, **kwargs):
        self.fail(f"{title}  {message}")

    def settle(self):
        """等待真正的文件线程完成，刷新画布，并使 Tk 捕获的异常令测试失败。"""
        deadline = time.monotonic() + 10
        while self.app.job:
            self.assertLess(time.monotonic(), deadline, self.app.job)
            self.app.poll_task()
            time.sleep(0.005)
        self.root.update_idletasks()
        if self.errors:
            raise self.errors[0]

    def point(self, key):
        targets = {a.key: a for a in self.app.actions}
        self.assertIn(str(key), targets)
        x, y, w, h = targets[str(key)].bounds
        return SimpleNamespace(x=self.app.px(x + w / 2), y=self.app.px(y + h / 2))

    def press(self, key, drag_to=None):
        """按画布控件实际区域点击，或按下项目后移动并释放到侧栏。"""
        event = self.point(key)
        self.app._press(event)
        if drag_to:
            event = self.point(drag_to)
            self.app._motion(event)
            self.assertTrue(self.app.dragging)
        self.app._release(event)
        self.assertFalse(self.app.dragging)
        self.settle()

    def import_xlsx(self, rows):
        path = self.tmp / "表格 01.xlsx"
        wb = Workbook()
        for row in rows:
            wb.active.append(row)
        wb.save(path)
        wb.close()
        self.press("library")
        self.app.on_drop([str(path)])
        self.settle()
        project = self.library / path.stem
        self.assertEqual((project / path.name).read_bytes(), path.read_bytes())
        return project

    def test_import_open_rename_and_drag_xlsx(self):
        project = self.import_xlsx([["路面试验"], ["里程", "振幅", "A_cu"], [0, 10, 60], [1, 30, 60]])
        self.press(project)
        self.assertEqual(self.app.folder, project)
        self.assertIn(project / "表格 01.xlsx", [item[0] for item in self.app.files])
        self.press("back")
        with patch.object(self.app, "prompt", lambda title, initial, apply: apply("第一测线")):
            self.press("rename" + str(project))
        self.assertFalse(project.exists())
        renamed = self.library / "第一测线"
        self.press(renamed, "calc")
        self.assertEqual(self.app.page, "calc")
        self.assertEqual(self.app.resolved, renamed / "表格 01.xlsx")
        self.assertEqual(self.app.result["mode"], "ra")
        self.assertAlmostEqual(self.app.result["eps_r"], 4.0)
        self.assertIn("4.000", self.app.report)

    def test_numeric_first_row_and_manual_column_selection(self):
        project = self.import_xlsx([[300, 25], [300, 175]])
        self.press(project, "calc")
        self.assertEqual(self.app.result["mode"], "summary")
        self.assertEqual(self.app.result["preview"][0], ["300", "25"])
        # 只替换弹窗外壳，不弹出窗口。列选择及确定按钮使用真实 Tk 控件。
        dialog = tk.Toplevel(self.root)
        dialog.withdraw()
        body = ttk.Frame(dialog)
        with patch.object(self.app, "popup", return_value=(dialog, body)):
            self.press("mapping")
        combos = [
            cb
            for frame in body.winfo_children()
            for cb in frame.winfo_children()
            if isinstance(cb, ttk.Combobox)
        ]
        self.assertEqual(len(combos), 2)
        combos[0].current(2)
        combos[1].current(1)
        next(b for b in body.winfo_children() if isinstance(b, ttk.Button)).invoke()
        self.settle()
        self.assertEqual(self.app.mapping, {"amplitude_col": 1, "copper_col": 0})
        self.assertEqual(self.app.result["scans"], 2)
        self.assertAlmostEqual(self.app.result["amp"], 100)
        self.assertAlmostEqual(self.app.result["eps_r"], 4.0)
        self.assertIn("4.000", self.app.report)

    def test_missing_inputs_clear_previous_report_and_allow_repair(self):
        self.press(self.import_xlsx([["A", "A_cu"], [1, 3]]), "calc")
        self.assertTrue(self.app.report)
        self.press("library")
        source = self.tmp / "测距记录.txt"
        source.write_text("备注", encoding="utf-8")
        self.app.on_drop([str(source)])
        self.settle()
        project = self.library / source.stem
        self.press(project, "calc")
        for name in ("meta.json", "radar_ch0.bin"):
            self.assertIn(name, self.app.issue)
        self.assertFalse(self.app.report)
        self.assertFalse(self.app.result)
        self.assertIsNone(self.app.resolved)
        self.press("library")
        self.press(project)
        meta = self.tmp / "meta.json"
        meta.write_text("{}", encoding="utf-8")
        self.app.on_drop([str(meta)])
        self.settle()
        self.assertTrue((project / "meta.json").is_file())
        self.press("run")
        self.assertNotIn("meta.json", self.app.issue)
        self.assertIn("radar_ch0.bin", self.app.issue)

    def test_native_ch0_save_and_export_preserves_files(self):
        source = self.tmp / "测线 A"
        source.mkdir()
        data = np.zeros((8, g.SCAN_LEN), dtype="<i2")
        data[:, 0] = 32767
        data[:, 620] = -100
        data.tofile(source / "radar_ch0.bin")
        meta = {
            "scan_len": g.SCAN_LEN,
            "time_window_ns": [12, 40],
            "calibration": {"window": [604, 684], "a_cu": 300},
        }
        (source / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        self.press("library")
        self.app.on_drop([str(source)])
        self.settle()
        project = self.library / source.name
        self.press(project, "calc")
        self.assertFalse(self.app.issue)
        self.assertEqual(self.app.result["channel"], 0)
        self.assertEqual(self.app.result["scans"], 8)
        self.assertAlmostEqual(self.app.result["eps_r"], 4.0)
        report = project / "报告.txt"
        with patch.object(g.filedialog, "asksaveasfilename", return_value=str(report)):
            self.press("save")
        self.assertEqual(report.read_text(encoding="utf-8-sig"), self.app.report)
        self.assertIn("CH0", self.app.report)
        old = project / "gpr_ch0.segy"
        old.write_bytes(b"old")
        self.press("library")
        self.press(project, "export")
        self.assertEqual(self.app.to_export, project)
        self.press("exportgo")
        self.assertFalse(self.app.export_error)
        self.assertEqual(len(self.app.exported), 1)
        channel, path, count = self.app.exported[0]
        self.assertEqual((channel, count), (0, len(data)))
        self.assertEqual(Path(path).parent, project)
        self.assertEqual(old.read_bytes(), b"old")
        self.assertEqual((project / "radar_ch0.bin").read_bytes(), data.tobytes())
        info, traces = segy.read_segy(path)
        self.assertEqual(info["n_traces"], len(data))
        self.assertTrue(np.all(traces.min(axis=1) == -100))


if __name__ == "__main__":
    unittest.main()
