# 变更记录

## v2.2.0  2026-12-26

- 增加设备设置、双通道剖面与单道联动、单道 CSV、批量质检和命令行验收。
- 采集故障保留未完成标记，恢复时新建副本。修复拆包、短写、旧标定误用及同名覆盖问题。
- SEG-Y 新增裁剪、逐通道精确时间间隔、清单与校验，修正手册中的采样间隔单位。
- 提供当前用户安装包，支持升级、冲突保护和保留用户文件的卸载。
- Adds profile inspection, QC, copy recovery, verifiable export and per-user installation.

## v2.1.1  2026-12-19

- 拖动 Windows 窗口边框时同步更新布局，复用铜板示意图，松开后再生成清晰图像。
- 点击「开始采集」先检查雷达网络。未检测到信号会弹窗，收到首批雷达数据后才创建项目。
- 检测或连接时可以取消。点击「完成」后在后台释放设备。厂商驱动在独立进程中运行，超时后回收该进程。
- 在「更多操作」中删除项目、文件夹和文件。经确认后移入软件回收站，可还原到原位置。

Window resizing now updates the layout during Windows border drags. Acquisition checks radar reachability, waits for data before creating the project and releases devices asynchronously. A separate process handles vendor calls. Library items can be moved to the in-app recycle bin and restored.

## v2.1.0  2026-12-19

- 调整明暗两套界面，深色采用中性灰。主题、语言和帮助移到左下角。
- 图标悬停时显示功能和可用的快捷键。存储网格只显示当前项目的重命名和更多操作。
- 标定页用示意图说明铜板位置，记录按通道对齐。采集页将数值与单位放在一起。
- 在分析页工具栏查看和设置材料参数。最小窗口也能看到振幅曲线。
- 调整窗口大小时复用画布对象和通道灰度图，停止拖动后再细化绘图。采集线程、原始数据格式和分析公式保持不变。

The workspace now has neutral themes, hover help, a calibration diagram and per-channel records. Resizing reuses canvas items and radar images. Measurement and file formats are unchanged.

## v2.0.0 · 2026-12-19

- 将标定、采集、设备检查、存储、计算、导出分为六个页面。支持浅色和深色主题，保留中英切换。
- 增加铜板摆放图、分阶段进度、双通道剖面和设备状态。空闲时自动检测雷达网络和编码器串口，采集期间监视数据中断。
- 支持从资源管理器拖入文件或文件夹、查看和搜索项目、补充文件、重命名，以及将项目拖至分析或导出入口。
- 表格支持 XLS、XLSX、XLSM、CSV、TSV。新增 openpyxl 和 xlrd 读取 Excel，支持无表头数据、手动选列及固定铜板参考。分析优先使用采集项目自己的标定。
- 实时显示排除帧头和尾部填充。沿用原包格式、分析公式、雷达协议和 SEG-Y 导出约定。
- 增加 --offline 模式。调整编码器重连、任务互斥、标定保存失败和关闭流程。构建写入新目录，公开发布包不含厂商驱动和个人配置。

Six workflow pages, two themes, disk-backed projects, drag-and-drop, spreadsheet analysis, passive device checks and offline mode. Existing raw data and SEG-Y formats are preserved.

## v1.2.0

### 内置纯 Python 采集后端

本版本首次加入**内置纯 Python 采集后端**，可以不依赖厂商 `RadarObject.dll`
直接采集；默认仍用 DLL 后端，纯后端适合没有 DLL 或需要跨平台的场景。

### 新增

- **纯 Python 雷达客户端** `gprlib/radar_client.py`
  - 接口与厂商 DLL 完全一致，可直接替换
  - 输出格式与 DLL 逐字节相同（4096 字节/道）
- **采集后端参考实现** `tools/pure_radar_client.py`（独立脚本，可单独运行）
- **协议文档** `docs/protocol_re_notes.md`
  - 连接方式、初始化包、帧结构、字段含义
  - 三个必填参数：每帧采样数、两个时序参数
  - 设备卡死规律与恢复方法
- **后端开关** `settings.json` 里的 `"radar_backend": "dll" | "pure"`
- **调试工具**：`tools/fake_probe.py`（假雷达服务器）等

### 实测数据（真机）

| 指标 | 厂商 DLL | 纯 Python |
|---|---|---|
| 每通道帧率 | 95.6 道/秒 | 93.8 帧/秒 |
| 每通道速率 | 391 KB/s | 375 KB/s |
| 序号丢失 | — | 0 |

### 说明

纯后端目前与 DLL 的数据内容**还不完全一致**（幅度有差异），
所以默认仍使用 DLL；纯后端作为可选方案提供，适合没有 DLL 或需要跨平台的场景。

## v1.1.0

### 新增
- **SEG-Y 导出**：把采集目录转成业界通用格式，可直接进 ReflexW / RADAN / GPRPy
- **双通道分屏显示**：按实际通道数自动上下分屏
- **表面反射窗自动判断**：用噪声基底判断第一个显著上升，不再写死 120-1200
- **双通道独立标定**：一次放铜板，CH0 / CH1 各自定窗、各自算 A_cu
- **断流自动重连**：5 秒无数据自动重连雷达，次数记入 meta.json
- **`--selftest` 自检**：不接硬件即可验证安装完整性（12 项）
- **演示数据生成器**：无雷达也能试用分析与导出
- **CN/EN 双语**：主界面与全部对话框
- **文件日志**：`logs/app.log`，2 MB 滚动保留 5 份

### 修复
- 缓冲显示用 `axis=0` 做背景去除，把水平连续的地层反射一起减掉（改用 `axis=1` 每道去直流）
- 暂停后 `meta.json` 被误判为 `partial`（改以磁盘字节数为准）
- 双通道时窗不同（12 ns / 40 ns），CH1 的时间轴曾差 3.3 倍
- 自动定窗后未写回 `settings.json`，导致每次重启标定被判定失效
- 直达波混入峰值窗，使 εr 偏大（实测可差 34%）
- 打包后找不到 `_internal` 里的 `RadarParam.ini`
- PyInstaller 增量构建不更新图标（改为每次全清）
- 测试用的假雷达不限速，单次测试写盘 2.8 GB

### 改进
- 核心逻辑拆到 `gprlib/`（不依赖 tkinter，可单元测试）
- 静默异常改为写日志（仅保留 UI 清理与网络探测路径）
- 导出不再静默覆盖同名文件（自动加序号）
- 内存：分析与导出改用 memmap，大文件不会占满内存

---

## v1.0.0

- 实时采集、B-scan 显示、铜板标定、RA 法介电常数
- 编码器接入（Arduino + x4 正交解码）
- 检查连接、中英切换、暂停/继续/完成、项目重命名
