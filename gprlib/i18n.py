# -*- coding: utf-8 -*-
"""极简 i18n：全局语言 + T(zh, en)

界面和对话框都从这里取文案，避免各处硬编码。
"""
from typing import Optional

_LANG = "zh"


def set_lang(lang: str) -> None:
    global _LANG
    _LANG = "en" if str(lang).lower().startswith("en") else "zh"


def get_lang() -> str:
    return _LANG


def T(zh: str, en: Optional[str] = None) -> str:
    """返回当前语言文案；没给英文就退回中文"""
    if _LANG == "zh":
        return zh
    return en if en is not None else zh
