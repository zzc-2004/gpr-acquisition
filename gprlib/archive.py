# -*- coding: utf-8 -*-
"""项目库的文件操作。磁盘目录就是项目，不另建索引或移动原文件。"""

import os
import re
import shutil
import stat
from pathlib import Path
from tempfile import TemporaryDirectory

from .i18n import T
from .table_analysis import TABLE_EXTENSIONS

TABLE_EXTS = frozenset(TABLE_EXTENSIONS)
_REQUIRED = ("meta.json", "radar_ch0.bin")
_SESSION = {*_REQUIRED, "radar_ch1.bin", "track.csv", "encoder_raw.csv", "radar_index.csv"}
_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:LPT|COM)[0-9¹²³])", re.I)


def _validate_name(name):
    """只允许一个普通文件名，排除 Windows 设备名、备用数据流以及尾部别名。"""
    if (
        not name
        or name.endswith((" ", "."))
        or re.search(r'[\\/:*?"<>|\x00-\x1f]', name)
        or _DEVICE.fullmatch(name.split(".", 1)[0].rstrip())
        or len(name.encode("utf-16-le")) > 510
    ):
        raise ValueError(
            T(
                "名称无效，请去掉特殊字符、保留名和末尾的空格或点",
                "Invalid name. Remove special characters, reserved names and trailing spaces or dots.",
            )
        )


def _mode(path):
    st = path.lstat()
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(
            T("不支持链接或重解析点：", "Links and reparse points are not supported: ") + str(path)
        )
    return st.st_mode


def _path(value, *, create=False):
    raw = os.fspath(value)
    if not raw or raw.replace("/", "\\").startswith(("\\\\?\\", "\\\\.\\")):
        raise ValueError(T("请指定普通文件或目录", "Choose a regular file or folder."))
    path = Path(value).absolute()
    # 先检查每一级路径，再规范化短文件名，避免 resolve 直接穿过链接。
    for entry in (*reversed(path.parents), path):
        if entry.name:
            _validate_name(entry.name)
        try:
            _mode(entry)
        except FileNotFoundError:
            if not create:
                raise
    return path.resolve(strict=not create)


def _protect(active, *paths):
    if active is None:
        return
    current = _path(active, create=True)
    if any(p.is_relative_to(current) or current.is_relative_to(p) for p in paths):
        raise ValueError(T("项目正在采集，请先完成采集", "Finish the active acquisition first."))


def _copy(source, target):
    """复制到私有临时目录；每层都检查，拒绝目录联接、符号链接和非普通文件。"""
    _validate_name(source.name)
    mode = _mode(source)
    if stat.S_ISDIR(mode):
        target.mkdir()
        for child in source.iterdir():
            _copy(child, target / child.name)
    elif stat.S_ISREG(mode):
        with source.open("rb") as r, target.open("xb") as w:
            shutil.copyfileobj(r, w, length=1024 * 1024)
        st = source.stat()
        os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
    else:
        raise ValueError(T("不支持特殊文件：", "Unsupported special file: ") + str(source))


def _publish(folder, staged, name, active):
    """在同一卷内改名发布，Windows 的 rename 不会替换已存在的目标。"""
    stem, ext = (name, "") if staged.is_dir() else os.path.splitext(name)
    n = 1
    while True:
        candidate = folder / (name if n == 1 else f"{stem} ({n}){ext}")
        n += 1
        _validate_name(candidate.name)
        if os.path.lexists(candidate):
            continue
        _protect(active, candidate)
        try:
            return staged.rename(candidate)
        except FileExistsError:
            continue


def import_item(root, source, *, active=None):
    """导入文件或目录，返回新建项目的绝对路径。重名时自动追加序号。"""
    root = _path(root, create=True)
    source = _path(source)
    _protect(active, source)
    if root.is_relative_to(source):
        raise ValueError(
            T("不能把目录导入自身或其子目录", "Cannot import a folder into itself or its subfolders.")
        )
    is_file = source.is_file()
    name = source.stem if is_file else source.name
    _validate_name(name)
    _protect(active, root / name)
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".gpr-import-", dir=root) as temp:
        staged = Path(temp) / "project"
        if is_file:
            staged.mkdir()
            _copy(source, staged / source.name)
        else:
            _copy(source, staged)
        return _publish(root, staged, name, active)


def add_file(folder, source, *, active=None):
    """复制单个补充文件，已有文件一律保留。"""
    folder = _path(folder)
    source = _path(source)
    _protect(active, folder, source)
    if not folder.is_dir() or not source.is_file():
        raise ValueError(T("请为已有项目选择单个文件", "Select a single file for an existing project."))
    with TemporaryDirectory(prefix=".gpr-import-", dir=folder) as temp:
        staged = Path(temp) / "file"
        _copy(source, staged)
        return _publish(folder, staged, source.name, active)


def rename_item(root, path, name, *, active=None):
    """只改名库根目录的直接子项目，不允许移动到其他目录或覆盖。"""
    _validate_name(name)
    root = _path(root)
    path = _path(path)
    if path.parent != root or not path.is_dir() or path == root:
        raise ValueError(
            T("只能重命名当前库中的项目文件夹", "Only projects in this library can be renamed.")
        )
    target = root / name
    _protect(active, path, target)
    if path.name == name:
        return path
    if os.path.lexists(target) and target != path:
        raise ValueError(T("已存在同名项目或文件：", "A project or file already exists: ") + name)
    return path.rename(target)


def _is_table(path):
    return (
        path.suffix.lower() in TABLE_EXTS
        and path.name.lower() not in _SESSION
        and not path.name.startswith("~$")
    )


def _session(folder):
    missing = []
    for name in _REQUIRED:
        try:
            if not stat.S_ISREG(_mode(folder / name)):
                missing.append(name)
        except FileNotFoundError:
            missing.append(name)
    if "radar_ch0.bin" in missing:
        try:
            if stat.S_ISREG(_mode(folder / "radar_ch1.bin")):
                missing.remove("radar_ch0.bin")
        except FileNotFoundError:
            pass
    if missing:
        raise ValueError(folder.name + T(" 缺少 ", " is missing ") + ", ".join(missing))
    return folder


def _unsupported():
    return ValueError(
        T(
            "请选择采集项目或 XLS、XLSX、XLSM、CSV、TSV 表格。",
            "Select a GPR project or an XLS, XLSX, XLSM, CSV or TSV table.",
        )
    )


def resolve_input(path):
    """识别至少含一个通道的采集项目或单张表；最多向下找一层，遇到多个候选请用户明确选择。"""
    path = _path(path)
    if path.is_file():
        if path.name.lower() in _SESSION:
            return _session(path.parent)
        if _is_table(path):
            return path
        raise _unsupported()
    if not path.is_dir():
        raise _unsupported()

    entries = list(path.iterdir())
    if any(p.name.lower() in _SESSION for p in entries):
        return _session(path)
    choices = []
    for item in entries:
        if item.name.startswith(".gpr-import-"):
            continue
        mode = _mode(item)
        if stat.S_ISREG(mode) and _is_table(item):
            choices.append(item)
        elif stat.S_ISDIR(mode):
            children = list(item.iterdir())
            if any(c.name.lower() in _SESSION for c in children):
                choices.append(item)
            else:
                choices.extend(c for c in children if _is_table(c) and stat.S_ISREG(_mode(c)))
    if not choices:
        raise ValueError(
            T(
                "未找到可分析的表格，采集项目缺少 meta.json 和雷达文件 radar_ch0.bin 或 radar_ch1.bin。",
                "No supported table found. A GPR project needs meta.json and radar_ch0.bin or radar_ch1.bin.",
            )
        )
    if len(choices) > 1:
        names = "\n".join(sorted(str(p.relative_to(path)) for p in choices))
        raise ValueError(T("找到多个数据源，请指定其中一个：\n", "Select one of these inputs:\n") + names)
    selected = choices[0]
    return _session(selected) if selected.is_dir() else selected
