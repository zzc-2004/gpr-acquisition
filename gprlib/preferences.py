"""设备设置入口。只改用户设置，保留厂商配置和历史标定。"""

import ipaddress
import re
import tkinter as tk
from tkinter import messagebox, ttk

from . import config, devices
from .i18n import T


def parse(values):
    try:
        address = ipaddress.IPv4Address(values["radar_ip"].strip())
        port = int(values["radar_port"])
        if (
            address.is_multicast
            or address.is_unspecified
            or str(address) == "255.255.255.255"
            or not 1 <= port <= 65535
        ):
            raise ValueError()
    except (ValueError, TypeError):
        raise ValueError(
            T(
                "请填写设备 IPv4 与端口 1–65535",
                "Provide a device IPv4 and port 1–65535",
            )
        )
    com = values["com_port"].strip().upper()
    if not re.fullmatch(r"COM[1-9][0-9]{0,3}", com):
        raise ValueError(
            T("请输入串口名，例如 COM4", "Use a serial port name such as COM4")
        )
    backend = values["radar_backend"].strip().lower()
    if backend not in ("pure", "dll"):
        raise ValueError(T("请选择采集后端", "Select a backend"))
    return {
        "radar_ip": str(address),
        "radar_port": port,
        "com_port": com,
        "radar_backend": backend,
    }


def apply(app, values):
    if app.state != "idle" or app.job or app.workers_busy:
        raise ValueError(T("请先结束当前任务", "Finish the current task first"))
    settings = {**app.settings, **parse(values)}
    changed = any(
        settings[k] != v
        for k, v in [
            ("radar_ip", config.RADAR_IP),
            ("radar_port", config.RADAR_PORT),
            ("radar_backend", config.RADAR_BACKEND),
        ]
    )
    if changed:
        settings["recalibrate_required"] = True
    if not config.save_settings(settings):
        raise OSError(
            T("未能写入设置，原设置仍有效。", "Could not save. Settings are unchanged.")
        )
    app.settings = settings
    app.apply_connection(settings)
    if changed:
        app.a_cu = app.a_cu_ch1 = app.win_ch1 = None
        app.calib_stale = True
        app.eps = None
    # 丢弃旧地址的探测结果。不会打开串口，不加载 DLL。
    app.monitor = devices.DeviceMonitor(enabled=app.monitor.enabled and not app.offline)
    app.codes = ("unknown", "unknown") if app.offline else ("checking", "checking")
    app.invalidate()
    return changed


def show(app):
    if app.job or app.state != "idle" or app.workers_busy:
        return
    title = T("设备设置", "Device settings")
    dlg, body = app.popup(title, 490)
    body.columnconfigure(1, weight=1)
    values = {}
    for i, (key, label, initial) in enumerate(
        [
            ("radar_ip", T("设备 IPv4", "Radar IPv4"), config.RADAR_IP),
            ("radar_port", T("端口", "Radar port"), config.RADAR_PORT),
            ("com_port", T("编码器串口", "Encoder port"), config.PORT),
            ("radar_backend", T("采集后端", "Backend"), config.RADAR_BACKEND),
        ]
    ):
        v = tk.StringVar(dlg, value=str(initial))
        values[key] = v
        ttk.Label(body, text=label).grid(
            row=i, column=0, sticky="w", padx=(0, app.px(12)), pady=app.px(7)
        )
        w = (
            ttk.Combobox(body, textvariable=v, values=("dll", "pure"), state="readonly")
            if key == "radar_backend"
            else ttk.Entry(body, textvariable=v)
        )
        w.grid(row=i, column=1, sticky="ew")
    ttk.Label(
        body,
        wraplength=app.px(416),
        justify="left",
        text=T(
            "地址与端口用于设备检查和 pure 后端。dll 后端的实际连接参数以厂商配置为准。更换地址、端口或后端后需重新标定。不会修改历史项目。",
            "Address and port apply to checks and the pure backend. The DLL uses vendor configuration. Changing radar settings requires new calibration. Existing surveys are preserved.",
        ),
    ).grid(row=4, column=0, columnspan=2, sticky="w", pady=app.px(16))

    def save():
        try:
            changed = apply(app, {k: v.get() for k, v in values.items()})
        except (OSError, ValueError) as exc:
            return messagebox.showerror(title, str(exc), parent=dlg)
        dlg.destroy()
        app.flash(
            T("已保存，请重新标定", "Saved. Recalibrate before measurement.")
            if changed
            else T("已保存", "Saved")
        )

    actions = ttk.Frame(body)
    actions.grid(row=5, column=0, columnspan=2, sticky="e")
    ttk.Button(actions, text=T("取消", "Cancel"), command=dlg.destroy).pack(
        side="left", padx=app.px(10)
    )
    ttk.Button(actions, text=T("保存", "Save"), command=save).pack(side="left")
