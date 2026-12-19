# -*- coding: utf-8 -*-
"""只在临时目录生成测试表格，不需要 Excel 或雷达。"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook

from gprlib.analysis import AnalysisError
from gprlib.i18n import get_lang, set_lang
from gprlib.table_analysis import analyze_table


class TestTableAnalysis(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "路面测试.csv"

    def table(self, data, *, encoding="utf-8-sig", **kwargs):
        self.path.write_text(data, encoding=encoding)
        return analyze_table(self.path, {}, **kwargs)[1]

    def test_excel_title_header_and_first_visible_numeric_sheet(self):
        path = self.path.with_suffix(".xlsx")
        wb = Workbook()
        wb.active.append(["说明"])
        hidden = wb.create_sheet("历史")
        hidden.append([999])
        hidden.sheet_state = "hidden"
        ws = wb.create_sheet("测线 02")
        ws.append(["测线 02 的路面数据"])
        ws.append([])
        ws.append(["里程", "路面反射振幅（A）", "铜板标定值 A_cu"])
        ws.append([0, -90, 300])
        ws.append([1, 110, 300])
        wb.save(path)
        wb.close()
        original = path.read_bytes()
        text, res = analyze_table(path, {"eps_s": "8", "Gmm": "2.46", "name": "AC13"})
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(res["mode"], "ra")
        self.assertEqual(res["sheet"], "测线 02")
        self.assertEqual(res["header_row"], 3)
        self.assertEqual(res["amplitude_col"], 1)
        self.assertEqual(res["copper_col"], 2)
        self.assertEqual(res["scans"], 2)
        self.assertEqual(res["amp"], 100)
        self.assertAlmostEqual(res["rho"], 1 / 3)
        self.assertAlmostEqual(res["eps_r"], 4)
        self.assertAlmostEqual(res["v_m_per_ns"], 0.15)
        self.assertAlmostEqual(res["Gmb"], 2.46 * (1 - res["phi"]))
        self.assertIn("测线 02", text)
        self.assertIn("AC13", text)

    def test_headerless_excel_keeps_first_row(self):
        path = self.path.with_suffix(".xlsx")
        wb = Workbook()
        wb.active.append([25, 300])
        wb.active.append([175, 300])
        wb.save(path)
        wb.close()
        _, res = analyze_table(path, {})
        self.assertEqual(res["mode"], "summary")
        self.assertEqual(res["preview"], [["25", "300"], ["175", "300"]])
        self.assertIsNone(res["header_row"])
        self.assertIn("A_cu", res["warning"])
        _, res = analyze_table(path, {}, amplitude_col=0, copper_col=1)
        self.assertAlmostEqual(res["eps_r"], 4)

    def test_column_mapping_and_summary(self):
        data = "\n".join(f"{i},,{-i}" for i in range(1, 10))
        res = self.table(data)
        self.assertNotIn("eps_r", res)
        self.assertEqual(len(res["columns"]), 3)
        self.assertEqual(res["stats"][1]["mean"], -5)
        self.assertEqual(res["stats"][0]["count"], 9)
        self.assertEqual(len(res["preview"]), 6)
        self.assertEqual(res["preview"][0], ["1", "", "-1"])
        res = self.table(data, amplitude_col=2, a_cu=15)
        self.assertAlmostEqual(res["eps_r"], 4)

    def test_one_column_and_explicit_reference(self):
        self.assertEqual(self.table("10\n30\n")["mode"], "summary")
        res = self.table("10\n30\n", amplitude_col=0, a_cu=60)
        self.assertEqual(res["amp"], 20)
        self.assertEqual(res["scans"], 2)
        self.assertAlmostEqual(res["eps_r"], 4)
        res = self.table("振幅\n10\n30\n", a_cu=60)
        self.assertEqual(res["amp"], 20)

    def test_csv_bom_gbk_tsv_and_semicolon(self):
        for delim, encoding, ext in [
            ("\t", "utf-16", ".tsv"),
            (",", "gbk", ".csv"),
            (";", "utf-8-sig", ".csv"),
        ]:
            with self.subTest(delimiter=delim):
                self.path = self.path.with_suffix(ext)
                res = self.table(
                    "试验段\n反射幅值|A_Cu\n10|30\n".replace("|", delim), encoding=encoding, a_cu=999
                )
                self.assertEqual(res["a_cu"], 30)
                self.assertEqual(res["mode"], "ra")

    def test_duplicate_amplitude_needs_disambiguation(self):
        data = "A,A,A_cu\n10,20,60\n"
        res = self.table(data)
        self.assertEqual(res["mode"], "summary")
        self.assertEqual(len(set(res["columns"])), 3)
        self.assertIsNone(res["amplitude_col"])
        self.assertAlmostEqual(self.table(data, amplitude_col=1)["eps_r"], 4)

    def test_title_and_unrelated_labels(self):
        res = self.table("铜板标定\n路面振幅,铜板振幅\n50,150\n")
        self.assertEqual(res["mode"], "ra")
        self.assertEqual(res["header_row"], 2)
        for name in ("A1", "AA", "AmpA", "振幅（V）", "CH1振幅", "里程"):
            with self.subTest(name=name):
                self.assertEqual(self.table(f"{name},A_cu\n10,30\n")["mode"], "summary")

    def test_missing_formula_cache(self):
        path = self.path.with_suffix(".xlsm")
        wb = Workbook()
        wb.active.append(["A", "A_cu"])
        wb.active.append(["=1+2", 30])
        wb.active.append([20, 30])
        wb.save(path)
        wb.close()
        _, res = analyze_table(path, {})
        self.assertEqual(res["mode"], "summary")
        self.assertEqual(res["rows"], 2)
        self.assertTrue(res["warning"])

    def test_invalid_material_values(self):
        self.path.write_text("A,A_cu\n20,30\n", encoding="utf-8")
        for material in ({"eps_s": 0}, {"Gmm": "inf"}, {"eps_override": -1}):
            with self.subTest(material=material), self.assertRaises(AnalysisError):
                analyze_table(self.path, material, amplitude_col=0)

    def test_invalid_reference_and_mixed_measurements(self):
        for row in ("NaN,10", "-inf,10", "30,40", "abc,def", "5,", ",10", "5,0", "1,-10"):
            with self.subTest(row=row):
                data = f"A,A_cu\n{row}\n5,10\n"
                res = self.table(data)
                self.assertEqual(res["mode"], "summary")
                self.assertNotIn("eps_r", res)
                self.assertTrue(res["warning"])
                with self.assertRaises(AnalysisError):
                    self.table(data, amplitude_col=0, copper_col=1)

    def test_invalid_mapping_or_rho(self):
        for args in (
            {"amplitude_col": 1, "copper_col": 1},
            {"amplitude_col": -1},
            {"amplitude_col": 2},
            {"amplitude_col": 0, "a_cu": float("nan")},
            {"amplitude_col": 0, "a_cu": 5},
        ):
            with self.subTest(args=args), self.assertRaises(AnalysisError):
                self.table("5,10\n", **args)

    def test_no_data_and_unsupported_format(self):
        for data in ("", "只有标题\n", "A,A_cu\nnan,inf\n"):
            with self.assertRaises(AnalysisError):
                self.table(data)
        for ext in (".xls", ".xlsx"):
            self.path = self.path.with_suffix(ext)
            with self.assertRaises(AnalysisError):
                self.table("not a workbook")

    def test_english_and_override(self):
        self.addCleanup(set_lang, get_lang())
        set_lang("en")
        self.path.write_text("Surface Amplitude,Copper Reference\n10,30\n", encoding="utf-8")
        text, res = analyze_table(self.path, {"eps_override": 5})
        self.assertIn("override", text)
        self.assertEqual(res["eps_r"], 5)
        self.assertEqual(res["mode"], "ra")


if __name__ == "__main__":
    unittest.main()
