# -*- coding: utf-8 -*-
"""表格只读分析。无法确定振幅和铜板参考时，仅统计数值，保留列选择所需的信息。"""

import csv
import math
import re
import unicodedata
from array import array
from collections import Counter
from pathlib import Path

import numpy as np

from .analysis import AnalysisError, crim_porosity, rho_to_eps
from .i18n import T

TABLE_EXTENSIONS = (".xls", ".xlsx", ".xlsm", ".csv", ".tsv")
# 只匹配完整列名，避免把 A1、里程或其他通道的振幅当作表面反射。
_AMPLITUDE = {
    "a",
    "amp",
    "amplitude",
    "surfaceamplitude",
    "reflectionamplitude",
    "振幅",
    "幅值",
    "反射振幅",
    "反射幅值",
    "路面反射",
    "表面反射",
    "路面振幅",
    "路面幅值",
    "地表反射振幅",
    "地表反射幅值",
    "反射波振幅",
    "表面振幅",
    "表面幅值",
    "路面反射振幅",
    "路面反射幅值",
    "表面反射振幅",
    "表面反射幅值",
}
_COPPER = {
    "acu",
    "copperamplitude",
    "copperreference",
    "copperplateamplitude",
    "铜板参考",
    "铜板标定",
    "铜板标定值",
    "铜板振幅",
    "铜板幅值",
    "铜板反射",
    "铜板反射振幅",
    "铜板反射幅值",
    "铜板参考值",
    "铜板标定幅值",
}


def _role(label):
    name = re.sub(r"[\s_()]+", "", unicodedata.normalize("NFKC", label).casefold())
    if name in _COPPER or (not name.isascii() and name.removesuffix("acu") in _COPPER):
        return "cu"
    if name in _AMPLITUDE or (not name.isascii() and name.removesuffix("a") in _AMPLITUDE):
        return "amp"


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _scan(rows, sheet):
    """保留列位置，跳过空行和标题；数字开头的表格从第一条数据开始统计。"""
    header, header_row, started = [], None, False
    values, preview, n = [], [], 0
    for line, raw in enumerate(rows, 1):
        row = ["" if v is None else str(v).strip() for v in raw]
        while row and not row[-1]:
            row.pop()
        if not row:
            continue
        numbers = [_number(v) for v in raw[: len(row)]]
        if not n and len(header) == 1 and len(row) > 1 and any(_role(s) for s in row):
            # 例如一行“铜板标定”，下一行才是“A, A_cu”。
            started = False
        if not started:
            if all(x is None for x in numbers):
                header, header_row = row, line
                # 标题后允许还有列名，但遇到明确的振幅表头就停止跳行，
                # 避免漏掉首条数据中的错误值。
                started = any(_role(label) for label in header)
                continue
            if len(header) == 1 and len(row) > 1:
                header, header_row = [], None
            started = True

        n += 1
        if n <= 6:
            preview.append(row)
        while len(values) < max(len(row), len(header)):
            values.append(array("d"))
        for col, number in enumerate(numbers):
            if number is not None and math.isfinite(number):
                values[col].append(number)

    if not any(values):
        return None
    names = [
        header[i] if i < len(header) and header[i] else T("第 %d 列", "Column %d") % (i + 1)
        for i in range(len(values))
    ]
    counts = Counter(names)
    names = [s if counts[s] == 1 else f"{s} [{i + 1}]" for i, s in enumerate(names)]
    for row in preview:
        row.extend([""] * (len(names) - len(row)))

    def find(role):
        matches = [i for i, label in enumerate(header) if _role(label) == role]
        return matches[0] if len(matches) == 1 else None

    stats = []
    for i, col in enumerate(values):
        if col:
            count = len(col)
            stats.append(
                dict(
                    index=i,
                    name=names[i],
                    count=count,
                    min=min(col),
                    max=max(col),
                    mean=math.fsum(x / count for x in col),
                )
            )
    result = dict(
        mode="summary",
        rows=n,
        sheet=sheet,
        header_row=header_row,
        columns=names,
        preview=preview,
        stats=stats,
        amplitude_col=find("amp"),
        copper_col=find("cu"),
    )
    return result, values


def _read_text(path):
    with path.open("rb") as f:
        bom = f.read(2)
    encodings = ["utf-16"] if bom in (b"\xff\xfe", b"\xfe\xff") else ["utf-8-sig", "gb18030"]
    for encoding in encodings:
        try:
            with path.open(encoding=encoding, newline="") as f:
                sample = f.read(8192)
                f.seek(0)
                if path.suffix.lower() == ".tsv":
                    delimiter = "\t"
                else:
                    try:
                        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
                    except csv.Error:
                        delimiter = max(",;\t", key=sample.count)
                return _scan(csv.reader(f, delimiter=delimiter, strict=True), "")
        except UnicodeDecodeError:
            continue
    raise AnalysisError(
        T("无法识别表格编码，请另存为 UTF-8 CSV。", "Unknown encoding. Save the CSV as UTF-8.")
    )


def _read(path):
    if path.suffix.lower() not in TABLE_EXTENSIONS:
        raise AnalysisError(
            T("请另存为 .xls、.xlsx、.xlsm、.csv 或 .tsv。", "Save as .xls, .xlsx, .xlsm, .csv or .tsv.")
        )
    try:
        if path.suffix.lower() in (".csv", ".tsv"):
            return _read_text(path)
        if path.suffix.lower() == ".xls":
            import xlrd

            with xlrd.open_workbook(str(path), on_demand=True) as workbook:
                for sheet in workbook.sheets():
                    if not sheet.visibility:
                        rows = (
                            [
                                c.value if c.ctype in (xlrd.XL_CELL_NUMBER, xlrd.XL_CELL_TEXT) else None
                                for c in sheet.row(i)
                            ]
                            for i in range(sheet.nrows)
                        )
                        parsed = _scan(rows, sheet.name)
                        if parsed:
                            return parsed
                return None
        from openpyxl import load_workbook

        # 只读工作簿中的缓存值，不保留宏或外部链接，不执行公式。
        with path.open("rb") as f:
            workbook = load_workbook(f, read_only=True, data_only=True, keep_links=False)
            try:
                for sheet in workbook.worksheets:
                    if sheet.sheet_state == "visible":
                        sheet.reset_dimensions()
                        parsed = _scan(sheet.values, sheet.title)
                        if parsed:
                            return parsed
            finally:
                workbook.close()
    except AnalysisError:
        raise
    except Exception as exc:
        raise AnalysisError(
            T("无法读取表格，请检查文件格式或权限。", "Cannot read table. Check format and permissions.")
            + f"  {exc}"
        ) from exc


def _positive(value, label):
    x = _number(value)
    if x is None or not math.isfinite(x) or x <= 0:
        raise AnalysisError(T("%s 必须为有限正数。", "%s must be finite and positive.") % label)
    return x


def _calculate(result, values, mat, a_cu):
    amp_i, cu_i = result["amplitude_col"], result["copper_col"]
    if amp_i is None:
        raise AnalysisError(
            T(
                "请选择路面振幅 A 列，并确认铜板参考 A_cu。",
                "Select the surface amplitude (A) and confirm the copper reference (A_cu).",
            )
        )
    if cu_i is None and a_cu is None:
        raise AnalysisError(
            T(
                "缺少铜板参考 A_cu，请选列或提供对应标定值。",
                "Missing A_cu. Select a column or supply the matching calibration.",
            )
        )
    if amp_i == cu_i:
        raise AnalysisError(T("A 和 A_cu 不能使用同一列。", "A and A_cu must be different columns."))
    for i in (amp_i, cu_i):
        if i is not None and len(values[i]) != result["rows"]:
            raise AnalysisError(
                T(
                    "“%s”列含空白或无效数值，请核对数据及公式缓存。",
                    "Check blanks, invalid values and cached formulas in %s.",
                )
                % result["columns"][i]
            )

    if cu_i is not None:
        refs = values[cu_i]
        if min(refs) != max(refs):
            raise AnalysisError(
                T(
                    "A_cu 不一致，请按铜板标定值分组后分别计算。",
                    "Different A_cu values. Split the data by calibration.",
                )
            )
        a_cu = refs[0]
    ref = _positive(a_cu, "A_cu")
    abs_amp = np.abs(values[amp_i])
    amp = float(np.median(abs_amp))
    rho = amp / ref
    if not 0 < rho < 1:
        raise AnalysisError(
            T(
                "反射系数应满足 0 < A / A_cu < 1，请核对振幅与标定值。",
                "Expected 0 < A / A_cu < 1. Check amplitude and calibration.",
            )
        )

    eps = rho_to_eps(rho)
    override = mat.get("eps_override")
    if override not in (None, ""):
        eps = _positive(override, "εr")
    eps_s = _positive(mat["eps_s"] if mat.get("eps_s") not in (None, "") else 6.5, "εs")
    gmm = _positive(mat["Gmm"] if mat.get("Gmm") not in (None, "") else 2.45, "Gmm")
    phi, note = crim_porosity(eps, eps_s)
    warning = (
        T("反射系数接近 1，请核对标定。", "High reflection coefficient. Verify calibration.")
        if rho > 0.9
        else ""
    )
    result.update(
        mode="ra",
        scans=result["rows"],
        amp=amp,
        a_cu=ref,
        rho=rho,
        eps_r=eps,
        v_m_per_ns=0.3 / math.sqrt(eps),
        phi=phi,
        Gmb=gmm * (1 - phi) if phi is not None else None,
        warning=warning,
        material=mat.get("name", ""),
    )

    indices = np.linspace(0, len(abs_amp) - 1, min(360, len(abs_amp)), dtype=int)
    result["profile"] = abs_amp[indices].tolist()
    names = result["columns"]
    ref_name = names[cu_i] if cu_i is not None else T("指定标定值", "Supplied reference")
    lines = [
        f"A ← {names[amp_i]}    A_cu ← {ref_name}",
        "",
        T("路面振幅 A（绝对值中位数）", "Surface A (median absolute)") + f"   {amp:.6g}",
        T("铜板参考", "Copper reference") + f" A_cu   {ref:.6g}",
        T("反射系数", "Reflection coefficient") + f" ρ   {rho:.5f}",
        T("介电常数", "Permittivity")
        + f" εr   {eps:.4f}"
        + (T("（材料指定）", " (override)") if override not in (None, "") else ""),
        T("波速", "Wave speed") + f"   {result['v_m_per_ns']:.4f} m/ns",
        "",
        f"{result['material']}   εs = {eps_s:g}    Gmm = {gmm:g} g/cm³",
    ]
    if phi is None:
        lines.append(T("孔隙率未计算，" + note, "Porosity unavailable. Check material parameters."))
    else:
        lines.extend(
            [
                T("孔隙率", "Porosity") + f" φ   {phi:.2%}",
                T("毛体积密度", "Bulk density") + f" Gmb   {result['Gmb']:.3f} g/cm³",
                T("压实度", "Compaction") + f"   {1 - phi:.2%}",
            ]
        )
    lines.append(T("CRIM 估算值需用钻芯数据校核。", "Validate CRIM estimates against cores."))
    return lines


def analyze_table(path, material, *, amplitude_col=None, copper_col=None, a_cu=None, fixed=False):
    """返回 (报告, 结果)。列号从 0 起，a_cu 默认仅用于补缺，界面明确指定固定值时传 fixed=True。

    自动识别失败时仍返回统计和预览。显式选列或传入标定值后，计算错误抛 AnalysisError。
    """
    path = Path(path)
    parsed = _read(path)
    if not parsed:
        raise AnalysisError(
            T(
                "未找到可用数值。请检查可见工作表，公式请先计算并保存。",
                "No numeric values. Check visible sheets and save recalculated formulas.",
            )
        )
    result, values = parsed
    for key, index in (("amplitude_col", amplitude_col), ("copper_col", copper_col)):
        if index is not None:
            if type(index) is not int or not 0 <= index < len(values):
                raise AnalysisError(T("请选择有效列。", "Select a valid column."))
            result[key] = index
    if fixed:
        if copper_col is not None or a_cu is None:
            raise AnalysisError(T("请仅指定一个固定标定值", "Specify one fixed reference."))
        result["copper_col"] = None
    report = [
        path.name + ("  /  " + result["sheet"] if result["sheet"] else ""),
        T("数据行数", "Data rows") + f"   {result['rows']}",
        "",
    ]
    try:
        report.extend(_calculate(result, values, material or {}, a_cu))
    except AnalysisError as exc:
        if amplitude_col is not None or copper_col is not None or a_cu is not None:
            raise
        result["warning"] = str(exc)
        report.append(
            T("数值概览    有效数 / 最小值 / 最大值 / 平均值", "Summary    Count / Min / Max / Mean")
        )
        for stat in result["stats"]:
            report.append("{name}    {count}  /  {min:.6g}  /  {max:.6g}  /  {mean:.6g}".format(**stat))
    if result["warning"]:
        report.insert(2, result["warning"])
    return "\n".join(report), result
