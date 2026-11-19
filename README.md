# GPR 采集助手 · GPR Acquisition Assistant

> 探地雷达 + 测距轮的实时采集与快速分析工具
> Real-time acquisition and quick analysis for ground-penetrating radar with a survey wheel

**v1.2.0** · Windows 10/11 x64 · MIT

---

## 这是什么 / What is it

把一台自研探地雷达变成"开箱能采、能看、能存、能算"的采集系统。

**不止依赖厂商 DLL**：仓库内置纯 Python 采集后端，可以**不用厂商 DLL**
直接和雷达通信（见 [`tools/pure_radar_client.py`](tools/pure_radar_client.py)
与 [`docs/protocol_re_notes.md`](docs/protocol_re_notes.md)）。

A ready-to-use acquisition system for a lab-built ground-penetrating radar:
acquire, visualise, record and analyse — without the vendor's software.

**No vendor DLL required**: the repo includes a built-in pure-Python acquisition
backend that talks to the radar **without the vendor DLL**.

---

## 界面截图 / Screenshots

**主界面 · 中文界面 / Chinese UI** — 实时 B-scan、双通道、距离/时间/状态栏，标定 / 分析 / 导出入口。

![GPR 采集助手主界面](docs/images/main_window.png)

**Main window · English UI**

![GPR Acquisition Assistant main window](docs/images/main_window_en.png)

**分析结果 / Analysis result** — 介电常数、层厚、材料参数、孔隙率与密度估算。

![分析结果](docs/images/analysis_result.png)

**桌面图标 / Desktop icon**

<img src="docs/images/app_icon.png" width="108" alt="GPR 采集助手桌面图标">

---

## 功能 / Features

| 中文 | English |
|---|---|
| 实时采集双通道雷达数据，约 96 道/秒 | Real-time dual-channel acquisition at ~96 traces/s |
| 滚动 B-scan 显示，多通道上下分屏 | Live B-scan, channels stacked automatically |
| 接入测距轮编码器，实时里程与速度 | Survey-wheel encoder: live distance and speed |
| 开始 / 暂停 / 继续 / 完成，分段记录 | Start / pause / resume / finish with segment tracking |
| 铜板标定（预热 30 s + 记录 60 s） | Copper-plate calibration (30 s warm-up + 60 s record) |
| RA 法算介电常数，CRIM 估孔隙率与密度 | RA method for εr; CRIM for porosity and density |
| 表面反射窗自动判断，也可手动指定 | Automatic (or manual) surface-reflection window |
| 导出 SEG-Y，可直接进 ReflexW / RADAN / GPRPy | SEG-Y export for ReflexW / RADAN / GPRPy |
| 断流自动重连 | Automatic reconnection on data stall |
| 中英双语界面 | Chinese / English interface |
| 不联网，全程离线 | Fully offline |
| **可不用厂商 DLL，用内置纯 Python 后端采集** | **Can acquire without the vendor DLL (built-in pure-Python backend)** |
| 后端可切换：`radar_backend = dll` / `pure` | Switchable back-end: `radar_backend = dll` / `pure` |

---

## 两种雷达后端 / Two radar back-ends

| 后端 | 需要厂商 DLL | 说明 |
|---|---|---|
| `dll`（默认） | 是 | 走 `RadarObject.dll`，与厂商软件行为完全一致 |
| `pure` | **否** | 内置纯 Python 采集后端，无需 DLL，可跨平台 |

切换方式（`settings.json`）：

```json
{ "radar_backend": "pure" }
```

> `pure` 后端已能正常采集（真机实测 93.8 帧/秒/通道、零丢帧），
> 但与 DLL 的数据内容尚有差异（幅度），所以**默认仍用 `dll`**。
> 适合没有 DLL、或需要移植到 Linux / ARM 的场景。

Back-end switch:

```json
{ "radar_backend": "dll" }    // default, uses the vendor DLL
{ "radar_backend": "pure" }   // no DLL required
```

---

## 快速开始 / Quick Start

```bash
pip install -r requirements.txt
python gpr_viewer.py --selftest     # 先自检 / self-check first
python gpr_viewer.py                # 启动 / run
```

打包免安装版 / Build a standalone exe:

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```

---

## 环境要求 / Requirements

| 中文 | English |
|---|---|
| Windows 10 / 11，**64 位** | Windows 10 / 11, **64-bit** |
| Python 3.8 – 3.12（仅源码运行需要） | Python 3.8 – 3.12 (source only) |
| numpy / Pillow / pyserial | numpy / Pillow / pyserial |
| 雷达驱动 `RadarObject.dll`（需自备） | Vendor `RadarObject.dll` (bring your own) |

---

## 没有雷达也能试 / Try without hardware

```bash
cd tools
python make_demo_data.py --out D:/demo --traces 1200 --eps 6.0
```

生成带**已知真值**的演示数据，可以直接试「分析」和「导出」。
Generates synthetic data with a **known ground truth** so you can try
Analysis and Export right away.

---

## 重要声明 / Important Notice

| 中文 | English |
|---|---|
| 本项目**不包含、不分发** `RadarObject.dll` 与 `RadarParam.ini` | This project does **not** ship `RadarObject.dll` or `RadarParam.ini` |
| 请从你购买的雷达随机软件中获取，放到 `vendor/` 目录 | Obtain them from your own radar software and put them in `vendor/` |
| 与任何雷达厂商无隶属关系 | Not affiliated with any radar manufacturer |
| 测量结果需经钻芯等独立手段校核 | Results must be verified independently (e.g. coring) |

详见 / See [NOTICE.md](NOTICE.md)

---

## 文档 / Documentation

| 中文 | English |
|---|---|
| [详细手册](docs/manual_zh.md) | Detailed manual (in Chinese) |
| [接口兼容说明](docs/protocol_re_notes.md) | Driver interface notes |
| [变更记录](CHANGELOG.md) | Changelog |

---

## 许可证 / License

代码 MIT（见 [LICENSE](LICENSE)）；厂商 DLL 不在此许可范围内。
Code is MIT (see [LICENSE](LICENSE)); the vendor DLL is not covered.
