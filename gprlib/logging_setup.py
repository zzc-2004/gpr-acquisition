# -*- coding: utf-8 -*-
"""日志：同时写文件和控制台，带简单滚动"""
import logging
import os
import sys

from . import config

_LOGGER = None


def setup(level=logging.INFO):
    """初始化日志，返回 logger。重复调用安全。"""
    global _LOGGER
    if _LOGGER is not None:
        return _LOGGER

    log = logging.getLogger("gpr")
    log.setLevel(level)
    log.propagate = False

    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S")

    # 文件（滚动，最多 5 份 x 2MB）
    try:
        os.makedirs(config.LOG_DIR, exist_ok=True)
        from logging.handlers import RotatingFileHandler
        fh = RotatingFileHandler(os.path.join(config.LOG_DIR, "app.log"),
                                 maxBytes=2 * 1024 * 1024, backupCount=5,
                                 encoding="utf-8")
        fh.setFormatter(fmt)
        log.addHandler(fh)
    except Exception:
        pass

    # 控制台（窗口模式没有 stderr，忽略失败）
    try:
        if sys.stderr is not None:
            sh = logging.StreamHandler(sys.stderr)
            sh.setFormatter(fmt)
            log.addHandler(sh)
    except Exception:
        pass

    if not log.handlers:
        log.addHandler(logging.NullHandler())

    _LOGGER = log
    log.info("==== 启动 ====")
    log.info("程序目录: %s", config.BASE_DIR)
    return log


def get():
    if _LOGGER is None:
        return setup()
    return _LOGGER
