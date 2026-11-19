# GPR采集助手 一键打包（开源版，路径自适应）
#
# 用法:  powershell -ExecutionPolicy Bypass -File build.ps1
#
# 前置:
#   1. 安装 Python 3.9-3.12 并装依赖:  pip install -r requirements.txt pyinstaller
#   2. vendor\ 目录下放好 RadarObject.dll / RadarParam.ini / gpr_icon.ico
#
# 注意:
#   PyInstaller 的增量构建在"只换图标"时不会重打包 EXE，
#   会导致 exe 里仍是旧图标。所以这里每次都清 build/dist。

$ErrorActionPreference = 'Stop'
$SRC  = $PSScriptRoot
$VEN  = Join-Path $SRC 'vendor'
$NAME = 'GPR采集助手'

# ---------------- 找一个"真的能用"的 Python ----------------
# 坑: Windows 上 `python` 可能指向 %LOCALAPPDATA%\Microsoft\WindowsApps\python.exe
#     这是微软商店的占位符，执行时要么弹商店要么直接失败。
#     所以这里逐个候选验证: 能不能 import PyInstaller。
$cands = @()
if ($env:PYTHON) { $cands += ,@($env:PYTHON) }
foreach ($c in @('py', 'python', 'python3')) {
    $cmd = Get-Command $c -ErrorAction SilentlyContinue
    if ($cmd) {
        if ($c -eq 'py') { $cands += ,@($cmd.Source, '-3') }
        else             { $cands += ,@($cmd.Source) }
    }
}

$PY = $null
$PYARGS = @()
foreach ($c in $cands) {
    $exe = $c[0]
    $pre = @()
    if ($c.Count -gt 1) { $pre = $c[1..($c.Count - 1)] }
    try {
        $ver = & $exe @pre '-c' 'import sys,PyInstaller;print(sys.version.split()[0])' 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver) {
            $PY = $exe; $PYARGS = $pre
            Write-Host ("Python: " + $exe + " " + ($pre -join ' ') + "  (ver " + $ver + ")")
            break
        }
    } catch { }
}

if (-not $PY) {
    Write-Host ''
    Write-Host '找不到可用的 Python（或没装 PyInstaller）。' -ForegroundColor Red
    Write-Host '请先执行:'
    Write-Host '    pip install -r requirements.txt pyinstaller'
    Write-Host '若系统里 python 指向微软商店占位符，请安装官方 Python，或设置环境变量 PYTHON 指向 python.exe。'
    exit 1
}

# ---------------- 检查素材 ----------------
$dll = Join-Path $VEN 'RadarObject.dll'
$ini = Join-Path $VEN 'RadarParam.ini'
$ico = Join-Path $VEN 'gpr_icon.ico'
if (-not (Test-Path $dll)) { Write-Host '警告: vendor\RadarObject.dll 不存在，产出的 exe 无法连接雷达。' -ForegroundColor Yellow }
if (-not (Test-Path $ini)) { Write-Host '警告: vendor\RadarParam.ini 不存在，雷达参数将缺失。' -ForegroundColor Yellow }
if (-not (Test-Path $ico)) { Write-Host '提示: vendor\gpr_icon.ico 不存在，将使用默认图标。' -ForegroundColor Yellow }

# ---------------- 清理 ----------------
Write-Host '[1/4] 清理旧构建...'
Remove-Item (Join-Path $SRC 'build') -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item (Join-Path $SRC 'dist')  -Recurse -Force -ErrorAction SilentlyContinue

# ---------------- 组装参数 ----------------
$pargs = @('-m', 'PyInstaller', '--noconfirm', '--clean', '--windowed',
           '--name', $NAME,
           '--distpath', (Join-Path $SRC 'dist'),
           '--workpath', (Join-Path $SRC 'build'),
           '--specpath', $SRC)
if (Test-Path $ico) { $pargs += @('--icon', $ico) }
foreach ($f in @($dll, $ini, $ico)) {
    if (Test-Path $f) { $pargs += @('--add-data', ($f + ';.')) }
}
$pargs += (Join-Path $SRC 'gpr_viewer.py')

Write-Host '[2/4] PyInstaller 打包...'
& $PY @PYARGS @pargs | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host '*** PyInstaller 返回失败 ***' -ForegroundColor Red
    exit 1
}

$exe = Join-Path $SRC ('dist\' + $NAME + '\' + $NAME + '.exe')
if (-not (Test-Path $exe)) {
    Write-Host '*** 没有产出 exe ***' -ForegroundColor Red
    exit 1
}

Write-Host '[3/4] 校验图标透明通道...'
$verify = Join-Path $SRC 'verify_icon.py'
if (Test-Path $verify) { & $PY @PYARGS $verify $exe } else { Write-Host '      (跳过: 没有 verify_icon.py)' }

Write-Host '[4/4] 完成'
Write-Host ('产物: ' + $exe + '  (' + [math]::Round((Get-Item $exe).Length/1MB,2) + ' MB)') -ForegroundColor Green
