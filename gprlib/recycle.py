# -*- coding: utf-8 -*-
"""每个数据目录独立的可恢复回收站。用户数据只做同卷 rename。

目录结构为 .gpr-recycle/<时间-路径层数-随机号>/<原相对路径>。
移动前已建完整的原父目录层级，故中断时数据仍在原处或回收站。
无需数据库、绝对路径或单独写入还原索引，也不会跟随项目内部的链接。
"""

import os
import re
import secrets
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import archive
from .i18n import T

BIN = ".gpr-recycle"
_TICKET = re.compile(r"(\d{8}-\d{6}-\d{6})-([1-9]\d{0,4})-[a-f0-9]{16}")


@dataclass(frozen=True)
class Item:
    root: Path
    relative: Path
    is_dir: bool
    identity: tuple
    ticket: str = ""

    @property
    def deleted_at(self):
        return datetime.strptime(self.ticket[:15], "%Y%m%d-%H%M%S").strftime("%Y-%m-%d %H:%M:%S")


def _invalid():
    return ValueError(T("请选择当前数据目录下的普通项目或文件。",
                        "Choose a project or file inside the current data folder."))


def _root(folder):
    root = archive._path(folder)
    if root == root.parent or not root.is_dir() or BIN in (p.casefold() for p in root.parts):
        raise _invalid()
    return root


def _item(root, relative, source, ticket=""):
    if not relative.parts or any(p.startswith(".") for p in relative.parts):
        raise _invalid()
    st = source.lstat()
    if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
        raise _invalid()
    return Item(root, relative, stat.S_ISDIR(st.st_mode),
                (st.st_dev, st.st_ino, st.st_ctime_ns), ticket)


def prepare(folder, path, *, active=None):
    """在弹出确认框前记录目标身份，避免确认后移动同名替换件。"""
    root = _root(folder)
    source = archive._path(path)
    if not source.is_relative_to(root):
        raise _invalid()
    archive._protect(active, source)
    return _item(root, source.relative_to(root), source)


def _changed():
    return ValueError(T("项目或路径已变化，请刷新后重试。",
                        "The item or its path changed. Refresh and try again."))


def _cleanup(parent, bin_dir):
    # 仅移除本次票据的空包装目录，不递归、不删除文件。清理失败不影响操作结果。
    while parent != bin_dir and parent.is_relative_to(bin_dir):
        try:
            if archive._path(parent) != parent:
                break
            parent.rmdir()
        except (OSError, ValueError):
            break
        parent = parent.parent


def move(item, *, active=None):
    """只做同卷移动。权限、路径、文件占用等任一错误均直接返回，绝不改用删除。"""
    src = item.root / item.relative
    if prepare(item.root, src, active=active) != item:
        raise _changed()
    recycle = item.root / BIN
    recycle.mkdir(exist_ok=True)
    if archive._path(recycle) != recycle:
        raise _invalid()
    ticket = f"{datetime.now():%Y%m%d-%H%M%S-%f}-{len(item.relative.parts)}-{secrets.token_hex(8)}"
    slot = recycle / ticket
    slot.mkdir()
    dest = slot / item.relative
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if archive._path(dest.parent) != dest.parent or os.path.lexists(dest):
            raise _invalid()
        if prepare(item.root, src, active=active) != item:
            raise _changed()
        src.rename(dest)
    except Exception:
        _cleanup(dest.parent, recycle)
        raise


def _read(root, ticket):
    match = _TICKET.fullmatch(ticket)
    if not match:
        raise _invalid()
    datetime.strptime(match[1], "%Y%m%d-%H%M%S-%f")
    slot = root / BIN / ticket
    if archive._path(slot) != slot:
        raise _invalid()
    path = slot
    for _ in range(int(match[2])):
        # 每层包装仅允许一个子项，防止把外部修改误认为原始路径。
        with os.scandir(path) as children:
            child = next(children, None)
            if not child or next(children, None):
                raise _invalid()
            archive._validate_name(child.name)
            path = path / child.name
        archive._mode(path)
    return _item(root, path.relative_to(slot), path, ticket)


def records(folder):
    if not Path(folder).exists():
        return []
    root = _root(folder)
    recycle = root / BIN
    if not os.path.lexists(recycle):
        return []
    if archive._path(recycle) != recycle:
        raise _invalid()
    items = []
    for child in recycle.iterdir():
        if _TICKET.fullmatch(child.name):
            try:
                items.append(_read(root, child.name))
            except (OSError, ValueError):
                # 空包装、损坏的票据或外部放入的链接均原样保留。
                continue
    return sorted(items, key=lambda t: t.ticket, reverse=True)


def restore(folder, item, *, active=None):
    root = _root(folder)
    if root != item.root or _read(root, item.ticket) != item:
        raise _changed()
    dest = root / item.relative
    archive._protect(active, dest)
    if os.path.lexists(dest):
        raise FileExistsError(T("原位置已有同名项目或文件，请先改名。",
                                "An item with the same name exists. Rename it first."))
    try:
        parent = archive._path(dest.parent)
    except FileNotFoundError as exc:
        raise ValueError(T("原目录不存在，请先还原或重建上级文件夹。",
                           "Restore or recreate the parent folder first.")) from exc
    if parent != dest.parent or not parent.is_relative_to(root):
        raise _invalid()
    src = root / BIN / item.ticket / item.relative
    # Windows 的 rename 在目标已存在时失败，不允许覆盖。
    src.rename(dest)
    _cleanup(src.parent, root / BIN)
    return dest
