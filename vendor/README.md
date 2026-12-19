# vendor/ —— 需要你自备的厂商文件

本目录用于放置**雷达厂商提供、本项目不包含**的文件。

## 需要的文件

| 文件 | 来源 | 说明 |
|---|---|---|
| `RadarObject.dll` | 雷达随机软件的安装目录 | 与雷达通信的原生库（x64） |
| `RadarParam.ini` | 同上 | 雷达参数与时窗 |
| `gpr_icon.ico`、`gpr_icon.png` | 仓库自带的图标 | 打包时需要 |

## 为什么不放进仓库

`RadarObject.dll` 与 `RadarParam.ini` 的版权归雷达厂商所有。
本项目只提供**调用它的代码**，不重新分发这些文件。请确保你的使用方式符合厂商许可。

## 放置位置

任选其一（程序按顺序查找）：

```
<程序目录>\RadarObject.dll
<程序目录>\vendor\RadarObject.dll
<当前工作目录>\RadarObject.dll
<当前工作目录>\vendor\RadarObject.dll
```

打包版优先查找程序的 `_internal` 目录。构建默认只带项目图标。若要在自用版本中包含自备的厂商文件，请给 `build.ps1` 追加 `-Dll .\vendor`。

## 参考：DLL 导出的接口

本项目使用的导出函数（已在实机验证）：

```
LoadParams, OpenRadar, IsConnect, StartRadar, StopRadar, CloseRadar,
IsWorking, GetScanLen, ReadRadarDatas
```

调用约束：

- `ReadRadarDatas(buf, 73728, channel)`：第 2 参数为缓冲区字节数，
  **第 3 参数是通道号 0/1（不是道数）；非法参数下该接口不会正常返回**
- 返回值为**实际读取的字节数**，道数 = 返回值 / 4096
- 雷达同一时间只接受**一个** TCP 连接
