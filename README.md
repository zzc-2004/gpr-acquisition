# <img src="docs/images/app_icon.png" alt="" width="36" align="absmiddle"> GPR 采集助手 / GPR Acquisition Assistant

[安装程序 / Setup](https://github.com/zzc-2004/gpr-acquisition/releases/download/v2.2.0/GPR-Setup-2.2.0-x64.exe)　[免安装版 / Portable](https://github.com/zzc-2004/gpr-acquisition/releases/download/v2.2.0/GPR-Acquisition-Assistant-v2.2.0-win64.zip)　[下载与校验 / Release](https://github.com/zzc-2004/gpr-acquisition/releases/tag/v2.2.0)　[中文手册](docs/manual_zh.md)　[English UI](docs/images/live_en.png)　[更新记录 / Changelog](CHANGELOG.md)

**v2.2.0**　Windows 10 / 11 x64　[MIT](LICENSE)

沿测线推车时，在同一个窗口查看双通道雷达剖面、测距轮里程和行进速度。采集结束后，可以直接分析项目、读取 Excel 表格，或将各通道导出为 SEG-Y。

Record two ground-penetrating radar channels and track distance with a survey wheel. Review live B-scans, estimate relative permittivity from a calibrated reflection, analyse spreadsheets and export each channel as SEG-Y.

![深色模式下的模拟双通道雷达剖面 / Two simulated channels in the live B-scan view](docs/images/live_dark.png)

截图使用模拟数据。上图 CH0 的双曲线来自模拟的管状目标。两个通道显示不同的时间范围。

All screenshots use synthetic data. The hyperbola on CH0 comes from a simulated pipe. Each channel has its own time window.

## 2.2.0 · 剖面复查与交付 / Review and export

![模拟的双通道剖面与单道波形 / Linked profile and trace on synthetic data](docs/images/review_220.png)

在剖面上选一道，查看原始波形或导出单道 CSV。批量质检会列出需复核的测线。采集异常中断后，可把仍然完整的道恢复到新目录，原始项目保留。[设置与批处理命令](docs/upgrade_220.md) · [安装与升级](docs/installer.md)

Select a trace in the profile to inspect its waveform or export a CSV. Check surveys in batches, recover complete traces into a new folder and validate SEG-Y exports against their manifest. [CLI examples](docs/upgrade_220.md)

## 无设备体验 / Try it offline

**安装版 / Setup**　仅为当前用户安装，无需管理员权限。安装程序未签名。升级前退出程序，并用 `Get-FileHash .\GPR-Setup-2.2.0-x64.exe` 核对 [SHA-256](https://github.com/zzc-2004/gpr-acquisition/releases/download/v2.2.0/SHA256SUMS.txt)。The unsigned installer runs per user. Check the hash and close the application before updating. Both editions exclude vendor files.

**免安装版**　解压完整的 Windows 压缩包，保留同目录下的 `_internal`。双击 `GPR采集助手.exe` 启动。在解压目录的 PowerShell 中运行 `.\GPR采集助手.exe --offline` 可关闭设备检测和采集。

**Windows download**　Extract the entire archive and keep `_internal` beside the executable. Run `.\GPR采集助手.exe --offline` in PowerShell to skip hardware checks and disable acquisition. No separate Python installation is required.

[下载双通道模拟数据 / Download the synthetic survey](https://github.com/zzc-2004/gpr-acquisition/releases/download/v2.2.0/GPR-v2.2.0-demo.zip)　解压后，在「分析计算」中选择 `sample` 文件夹即可复现下图。Extract the ZIP and open the sample folder in Analysis.

模拟测线每通道 600 道，未生成现场采集的批次索引。质检会给两个通道标记 REVIEW，提示人工复核批次道号。The synthetic survey has 600 traces per channel. QC flags both channels for review because the simulator omits the acquisition batch index.

**源码版 / From source**　使用带 Tk 的 64 位 Python 3.10+，在项目根目录运行以下命令。测试环境使用 Python 3.12。

Run these commands from the source directory with 64-bit Python 3.10+ and Tk. The example generates 600 traces per channel in a new `sample` folder.

```powershell
python -m pip install -r requirements.txt
python tools/make_demo_data.py --out ./sample --traces 600 --eps 5.0
python gpr_viewer.py --analyze ./sample --channel 0
python gpr_viewer.py --offline
```

打开「分析计算 → 选择项目」，选中 `sample`。这次示例的输入为 εr = 5.0，CH0 估计值为 5.077。分析时先读取该通道的铜板标定，再从峰值窗口中提取路面振幅。可在右上方更改材料或通道。

Open **Analysis → Select project** and choose `sample`. In the run below, CH0 returned εr = 5.077 for a simulated value of 5.0. The toolbar lets you select a material and channel.

![CH0 的振幅、介电常数与波速 / Channel 0 amplitude, permittivity and velocity](docs/images/analysis_result.png)

## 采集一条测线 / Record a survey

| 步骤 | 操作 | English |
|---|---|---|
| [设备检查](docs/images/devices.png) | 空闲时检查雷达网络和编码器串口。采集时看实际数据流。 | Check network and serial port availability. During recording, monitor the live data stream. |
| [铜板标定](docs/images/main_window.png) | 一块铜板放在天线下方，四周各放一块。保持静止，预热 30 秒后记录 65 秒。 | Centre one plate under the antenna and place four around it. Keep still for the 30 s warm-up and 65 s recording. |
| [实时采集](docs/images/live_dark.png) | 移走铜板，点「开始采集」。收到首批数据后建项目，显示采集中再推车。暂停时剖面继续刷新，点击「完成」后后台关闭设备。 | Remove the plates, click Start and wait for Recording before moving. Pause keeps the display live. Finish releases the devices in the background. |
| [数据导出](docs/images/export.png) | 选择含 `meta.json` 和通道文件的项目，点「导出 SEG-Y」。重名文件会保留。 | Choose a project with metadata and channel data. Export produces one file per channel and preserves earlier exports. |

点击「开始采集」会先检查雷达网络。未检测到信号时，检查供电、网线、地址和网络是否允许 ping。检测和连接过程中均可取消。编码器缺失时仍可按时间采集。

Start checks radar reachability. If it reports no signal, check power, cabling, the configured address and whether the network allows ping. You can cancel while checking or connecting. Time-based recording works without an encoder.

[查看英文标定界面 / Calibration in English](docs/images/main_window_en.png)

## 管理项目 / Manage projects

把文件或文件夹拖入「数据存储」根目录可复制为新项目。单击项目后可以继续补充文件。按 F2 重命名会同步改变磁盘目录。将项目拖到侧栏的「分析计算」或「数据导出」即可继续处理。

Drop files or folders into **Library** to copy them into new projects. Open a project to add files. F2 renames its folder on disk. Drag a project to **Analysis** or **Export** in the sidebar.

![数据存储中的项目与更多操作 / Project folders and More actions](docs/images/library_dark.png)

在「更多操作」中删除项目或文件，确认后可从页面顶部的「回收站」还原。每个数据目录有自己的 `.gpr-recycle` 文件夹，仍会占用磁盘空间。还原遇到同名文件时，先改名再试。

Choose **More actions → Delete** and confirm. Restore an item from **Recycle bin** at the top of the page. Each library keeps deleted items in `.gpr-recycle` on disk. Restore stops if the original name is taken.

## 表格分析 / Spreadsheets

支持 XLS、XLSX、XLSM、CSV 和 TSV。首行可以是标题、表头或数据。推荐列名为「振幅」和「铜板参考」，也可用 `A` 和 `A_cu`。自动识别不清时，在预览中指定列或输入与该批数据对应的固定参考值。程序使用已保存的公式结果。

For XLS, XLSX, XLSM, CSV and TSV, label the amplitude and copper reference columns `A` and `A_cu`. Headerless tables retain the first data row. Map ambiguous columns manually or provide a matching fixed reference. Recalculate formulas and save the workbook before importing.

## 两种采集后端 / Radar back-ends

| `settings.json` | 中文 | English |
|---|---|---|
| `"radar_backend": "dll"` | 默认。自备 `RadarObject.dll` 和 `RadarParam.ini`，详见[驱动说明](vendor/README.md)。 | Default. The owner supplies the vendor library and settings file. |
| `"radar_backend": "pure"` | 适用于本项目[协议](docs/protocol_re_notes.md)兼容的雷达，无需厂商 DLL。 | Built-in [Python client](https://github.com/zzc-2004/gpr-acquisition/blob/v2.2.0/gprlib/radar_client.py) for compatible devices. No vendor DLL required. |

关闭程序后，在现有 `settings.json` 中修改该字段并重启。不同后端的振幅可能有差异，切换后应重新标定。同一台雷达只用一个程序连接。

Close the app before editing the field. Restart and recalibrate after switching back-ends because measured amplitudes can differ. Connect one client at a time.

## 运行环境细节 / Checks and build

`python gpr_viewer.py --selftest` 或 `.\GPR采集助手.exe --selftest` 会生成 `selftest.txt`。公开包不含厂商文件，仅缺这两项时显示 11/13、退出码为 1，仍可离线分析。自检不连接实机。

The self-test checks dependencies, simulated acquisition and file presence. A clean public package passes 11 of the 13 checks and returns exit code 1 because it omits the two vendor files. It does not test a physical radar.

用 PowerShell 7 从源码构建。选择尚不存在的工作和输出目录。仅在本机需要驱动时追加 `-Dll .\vendor`。运行测试请使用独立副本，避免覆盖自己的标定和材料文件。

Use PowerShell 7 and PyInstaller 6. Choose new work and output directories. Add `-Dll .\vendor` only for a private build with your own driver. Run the test suite in a separate copy of the project.

```powershell
python -m pip install -r requirements.txt "pyinstaller>=6,<7"
.\build.ps1 -Python (Get-Command python).Source -Out .\app -Work .\build
python -m unittest discover -s tests
```

构建会把依赖版本和许可写入 `_internal/licenses/`。两种 Windows 发行包均附带这些文件。See `_internal/licenses/versions.txt` for the bundled package versions and the same directory for license texts.

## 重要声明 / Important notice

- **SEG-Y 时间轴**　整数头默认以皮秒取整。请按照文本头 C04 和批次清单 `gpr_export*.json` 中的精确间隔及原点导入。旧文件可能误标为 ns。[单位说明](docs/manual_zh.md#导出-seg-y)
- **SEG-Y timing**　The default interval field holds rounded picoseconds by private convention. Import the exact interval and time origin from the text header and manifest. The samples retain their original spacing after trimming.
- 本项目独立开发。介电常数、孔隙率与密度估计需通过钻芯等独立方法复核。厂商文件不在本项目许可范围内。
- This is an independent project. Validate estimates against independent measurements such as core samples. The project license excludes vendor files.

[接口说明 / Protocol](docs/protocol_re_notes.md)　[声明 / Notice](NOTICE.md)　[第三方组件 / Third-party notices](docs/third_party.md)　[许可 / License](LICENSE)
