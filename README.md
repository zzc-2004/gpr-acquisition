# GPR 采集助手 · GPR Acquisition Assistant

> 探地雷达 + 测距轮的实时采集与快速分析工具
> Real-time acquisition and quick analysis for ground-penetrating radar with a survey wheel

**v1.1.0** · Windows 10/11 x64 · MIT

---

## 这是什么 / What is it

把一台自研探地雷达变成"开箱能采、能看、能存、能算"的采集系统。

A ready-to-use acquisition system for a lab-built ground-penetrating radar:
acquire, visualise, record and analyse — without the vendor's software.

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
