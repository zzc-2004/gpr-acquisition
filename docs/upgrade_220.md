# GPR 采集助手 2.2.0 使用与验收
Windows 10 / 11 x64 · 2026-12-26

## 首次使用

- 安装版按当前用户安装至 `%LOCALAPPDATA%\Programs\GPRAcquisition`，不需要管理员权限。安装程序没有数字签名。先核对 SHA256SUMS.txt，退出正在运行的安装版再升级。请勿在采集过程中更新。
- 免安装版完整解压后运行。两种分发包都能用历史数据做离线复查。两者均不携带厂商驱动、现场标定、用户设置或项目原始数据。使用默认 DLL 后端时须按许可把匹配的 RadarObject.dll 和 RadarParam.ini 放入本机程序的 `_internal` 目录。请勿从不明来源复制动态库。
- 打开设备设置核对 IP、端口及测距轮串口。变更设备后重新标定，检查两通道时窗、直达波和铜板回波。先录一段已知距离，核对轮距、双通道道数、存储空间和时间轴，确认无误后上场。旧标定不能证明当前天线、线缆与高度仍匹配。
- 卸载入口位于 Windows 已安装的应用。安装器按清单移除程序，另存的用户文件保留。请将原始数据独立备份。卸载前先退出程序。免安装目录独立保存。

## 从采集到交付

1. 在标定页面确认两路信号，开始采集后等收到数据。发生存储故障时停止采集，保留原始文件与未完成标记。先解除磁盘问题，再在数据存储页面检查项目。勿手工去掉未完成标记。
2. 在数据存储页面做完整性检查。确认采集已经结束再恢复，恢复操作只向新副本写入完整记录。尾部残帧被忽略，缺失的定位记录、丢包与损坏的波形无法推算复原。恢复后逐路核对道数、时窗和距离，保留原件。
3. 在剖面复查中切换 CH0 / CH1，滚轮缩放，拖动平移，点击固定光标，左右键逐道，查看相同位置的原始单道。道号从 1 起，采样点从 0 起。显示可能抽样，增益和去背景只影响画面。单道 CSV 使用原始值。
4. 对项目根目录批量质检，CSV 每行对应一个项目通道或异常。查看全零、平道、削顶、RMS、文件哈希与校准信息。REVIEW 需人工检查，ERROR 表示错误，正常结果也不能保证地质解释正确。历史缺失项请查现场日志。
5. 默认导出整道 2048 点。裁剪模式保留原采样点 4 到 2039，共 2036 点。SEG-Y 整数头沿用私有皮秒取整约定。12 ns 时窗实际间隔为 0.005859375 ns，头字段为 6。40 ns 时窗为 0.01953125 ns，头字段为 20。务必按文本头 C04 与清单的精确值和原点导入。考虑裁剪偏移。自动读取标准微秒字段会产生错误时间轴。
6. 每批导出后核验 gpr_export.json。导出时中断可能留下部分数据文件。缺失清单或校验失败时，请保留原文件，在新空目录重导。哈希只用于检查一致性，无法验证数据来源。

## 自动处理

以下命令在免安装目录的 PowerShell 中运行。按实际路径替换项目。报告使用未占用的新文件名，批量输出建议放在数据目录之外。窗口程序自动化可用 Start-Process -Wait -PassThru 检查 ExitCode。

```powershell
.\GPR采集助手.exe --inspect D:\GPR\line01 --out D:\QC\check.json
.\GPR采集助手.exe --recover D:\GPR\line01 --out D:\QC\copy.json
.\GPR采集助手.exe --qc D:\GPR --out D:\QC\survey.csv
.\GPR采集助手.exe --segy D:\GPR\line01 --trim --out D:\QC\sgy
.\GPR采集助手.exe --verify-export D:\QC\sgy\gpr_export.json --out D:\QC\verified.json
```

先建好输出目录。仅在检查发现中断、原采集已关闭且有备份时运行第二条。恢复后以返回的新项目路径为准。以上新增命令成功返回 0，调用或校验失败通常为 1，检查发现项目异常或质检含错误返回 2。REVIEW 可能返回 0，请读报告。

## Release notes for field operators

Keep a backup before upgrading. Public packages exclude the vendor driver and field settings. Verify both channels and wheel distance on a short trial. Review reports flag missing information. Recovery creates a separate copy and cannot restore missing traces or positions. The profile viewer reads raw values even when the display is subsampled. SEG-Y integer sample intervals use rounded picoseconds by private convention. Use the exact interval and origin in the text header and export manifest. Validate each batch before delivery. Hardware qualification and signing remain site responsibilities.
