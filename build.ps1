# GPR 采集助手 Win64。默认不含雷达驱动；只有本机使用才传 -Dll。
# .\build.ps1 -Python C:\Python312\python.exe -Out .\app -Work .\build
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Python,
    [Parameter(Mandatory=$true)][string]$Out,
    [Parameter(Mandatory=$true)][string]$Work,
    [string]$Dll
)
$ErrorActionPreference = 'Stop'
$AppName = 'GPR采集助手'
$Entry = Join-Path $PSScriptRoot 'gpr_viewer.py'
$Out = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Out).TrimEnd('\')
$Work = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Work).TrimEnd('\')
if ($Out -eq $Work -or $Work.StartsWith(($Out + '\'), [StringComparison]::OrdinalIgnoreCase)) {
    throw '构建工作区不能与输出目录重合或位于输出目录内。'
}
foreach ($path in @($Out, $Work)) {
    if (Test-Path -LiteralPath $path) { throw "目录已存在，请另选新路径：$path" }
}

# 开发目录把图标放在根目录，开源源码包放在 vendor 下。
$Icons = $PSScriptRoot
if (-not (Test-Path -LiteralPath (Join-Path $Icons 'gpr_icon.ico'))) {
    $Icons = Join-Path $PSScriptRoot 'vendor'
}
$Ico = Join-Path $Icons 'gpr_icon.ico'
$Png = Join-Path $Icons 'gpr_icon.png'
$Drivers = @()
if ($Dll) {
    $DriverDir = (Resolve-Path -LiteralPath $Dll).ProviderPath
    $Drivers = @((Join-Path $DriverDir 'RadarObject.dll'), (Join-Path $DriverDir 'RadarParam.ini'))
}
foreach ($path in (@($Entry, $Ico, $Png) + $Drivers)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "缺少文件：$path" }
}

& $Python -B -c 'import sys, tkinter, numpy, PIL, serial, openpyxl, xlrd, PyInstaller; sys.exit(0 if sys.maxsize > 2**32 else 1)'
if ($LASTEXITCODE -ne 0) { throw '请使用 64 位 Python 并安装 requirements.txt 中的依赖和 PyInstaller。' }

# 全新工作区，保留旧版本、现场配置和正在采集的进程。
New-Item -ItemType Directory -Path $Work | Out-Null
$Dist = Join-Path $Work 'dist'
$VersionFile = Join-Path $Work 'version.txt'
$ConfigText = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'gprlib\config.py') -Raw -Encoding utf8
if ($ConfigText -notmatch '(?m)^APP_VERSION\s*=\s*"(\d+\.\d+\.\d+)"') {throw 'APP_VERSION not found'}
$Version = $Matches[1]
$Quad = $Version.Replace('.',',') + ',0'
@"
VSVersionInfo(ffi=FixedFileInfo(filevers=($Quad),prodvers=($Quad),mask=0x3f,flags=0x0,OS=0x40004,fileType=0x1,subtype=0x0,date=(0,0)),
kids=[StringFileInfo([StringTable('080404B0',[
StringStruct('FileDescription','GPR Acquisition Assistant'),StringStruct('ProductName','$AppName'),
StringStruct('FileVersion','$Version.0'),StringStruct('ProductVersion','$Version'),
StringStruct('OriginalFilename','$AppName.exe')])]),VarFileInfo([VarStruct('Translation',[2052,1200])])])
"@ | Set-Content -LiteralPath $VersionFile -Encoding utf8
$BuildArgs = @(
    '-B', '-m', 'PyInstaller', '--windowed', '--onedir', '--noupx',
    '--name', $AppName, '--icon', $Ico, '--version-file', $VersionFile,
    '--distpath', $Dist, '--workpath', (Join-Path $Work 'cache'), '--specpath', $Work,
    '--add-data', ($Ico + ';.'), '--add-data', ($Png + ';.'),
    '--hidden-import', 'openpyxl', '--hidden-import', 'xlrd', '--hidden-import', 'serial.tools.list_ports'
)
foreach ($name in @('PyQt5', 'PyQt6', 'PySide2', 'PySide6', 'matplotlib', 'scipy', 'pandas')) {
    $BuildArgs += @('--exclude-module', $name)
}
& $Python @BuildArgs $Entry
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 构建失败，退出码 $LASTEXITCODE" }

$Built = Join-Path $Dist $AppName
$Exe = Join-Path $Built ($AppName + '.exe')
$Internal = Join-Path $Built '_internal'
if (-not (Test-Path -LiteralPath $Exe -PathType Leaf) -or
    -not (Test-Path -LiteralPath $Internal -PathType Container)) {
    throw '构建结果不完整，请使用 PyInstaller 6。'
}
$Unexpected = Get-ChildItem -LiteralPath $Built -Recurse -Force -File |
    Where-Object { $_.Name -in @('RadarObject.dll', 'RadarParam.ini') }
if ($Unexpected) { throw '发现意外收集的厂商文件，已停止输出。' }

& $Python -B (Join-Path $PSScriptRoot 'tools\collect_licenses.py') --source $PSScriptRoot --internal $Internal
if ($LASTEXITCODE -ne 0) { throw '收集许可文件失败，请检查 Python 环境和依赖。' }

# 显式指定的本机驱动最后再加入，避免 PyInstaller 自动追踪厂商依赖。
foreach ($path in $Drivers) { Copy-Item -LiteralPath $path -Destination $Internal }
New-Item -ItemType Directory -Path $Out | Out-Null
Copy-Item -LiteralPath $Exe, $Internal -Destination $Out -Recurse
Write-Host ('已生成 ' + (Join-Path $Out ($AppName + '.exe')))
