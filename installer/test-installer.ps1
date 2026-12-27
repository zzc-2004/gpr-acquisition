#requires -Version 7.0
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Portable,
    [Parameter(Mandatory)][string]$Package,
    [string]$PriorPackage
)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
$portableDir = (Resolve-Path -LiteralPath $Portable).ProviderPath
$setup = (Resolve-Path -LiteralPath $Package).ProviderPath
$id = [guid]::NewGuid().ToString('N')
$root = Join-Path ([IO.Path]::GetTempPath()) "GPR-Test-$id"
$un = Join-Path $root 'GPR-Uninstall.exe'
$binary = Join-Path $root 'GPR采集助手.exe'
$sentinels = @('settings.json','logs\app.log','materials\中文材料.json','_internal\RadarParam.ini','_internal\RadarObject.dll','测区 1\原始信号.bin')
$registry = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\GPRAcquisition'
$regBefore = Test-Path -LiteralPath $registry
if (Test-Path -LiteralPath $root) { throw "已有同名路径 $root" }
Write-Output "本次隔离测试目录 $root"
function Invoke-IsolatedSetup([string]$File, [int]$Expected=0) {
    $proc = Start-Process -FilePath $File -WindowStyle Hidden -ArgumentList '/S',"/TESTID=$id" -Wait -PassThru
    if ($proc.ExitCode -ne $Expected) { throw "$File 返回 $($proc.ExitCode)，预期 $Expected" }
    if ((Test-Path -LiteralPath $registry) -ne $regBefore) { throw '测试前后用户卸载注册表状态不同。' }
}
function Assert-Sentinels {
    foreach ($f in $sentinels) {
        if ([IO.File]::ReadAllText((Join-Path $root $f)) -ne "keep-$id-$f") { throw "用户文件发生变化 $f" }
    }
}
function Assert-Installation {
    $items = @(Get-ChildItem -LiteralPath $portableDir -Recurse -File -Force)
    foreach ($source in $items) {
        $relative = [IO.Path]::GetRelativePath($portableDir,$source.FullName)
        $destination = Join-Path $root $relative
        if ((Get-FileHash -LiteralPath $source.FullName).Hash -ne (Get-FileHash -LiteralPath $destination).Hash) {
            throw "安装文件校验失败 $relative"
        }
    }
    $wsh = New-Object -ComObject WScript.Shell
    foreach ($file in @('StartMenu.lnk','Desktop.lnk')) {
        $link = $wsh.CreateShortcut((Join-Path $root $file))
        if ($link.TargetPath -ne $binary -or $link.WorkingDirectory -ne $root) { throw "快捷方式错误 $file" }
    }
    Write-Output "SHA-256 完全一致 $($items.Count) 个文件，两种快捷方式路径正确"
}
$previous = $env:GPR_SETUP_TEST_ID
try {
    $env:GPR_SETUP_TEST_ID = $id
    [IO.Directory]::CreateDirectory($root) | Out-Null
    [IO.Directory]::CreateDirectory($binary) | Out-Null
    Invoke-IsolatedSetup $setup 13
    [IO.Directory]::Delete($binary)
    [IO.File]::WriteAllText($binary, 'conflict')
    Invoke-IsolatedSetup $setup 16
    if ([IO.File]::ReadAllText($binary) -ne 'conflict') { throw '误覆盖了同名文件。' }
    Remove-Item -LiteralPath $binary
    Write-Output '同名文件冲突拦截通过'
    if ($PriorPackage) { Invoke-IsolatedSetup (Resolve-Path -LiteralPath $PriorPackage).ProviderPath }
    else { Invoke-IsolatedSetup $setup }
    foreach ($f in $sentinels) {
        $path = Join-Path $root $f
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path)) | Out-Null
        [IO.File]::WriteAllText($path,"keep-$id-$f")
    }
    $before = (Get-FileHash -LiteralPath $binary).Hash
    $fileLock = [IO.File]::Open((Join-Path $root '_internal\base_library.zip'),'Open','Read','None')
    try { Invoke-IsolatedSetup $setup 17 } finally { $fileLock.Dispose() }
    if ((Get-FileHash -LiteralPath $binary).Hash -ne $before) { throw '失败后主程序未恢复。' }
    Assert-Sentinels
    Write-Output '占用文件失败保护、主程序回滚、用户数据保留通过'
    Invoke-IsolatedSetup $setup
    Assert-Installation
    Assert-Sentinels
    if ($PriorPackage) {
        Invoke-IsolatedSetup (Resolve-Path -LiteralPath $PriorPackage).ProviderPath 15
        Write-Output '升级及低版本回退保护通过'
    }
    $fileLock = [IO.File]::Open($binary,'Open','Read','None')
    # The default uninstaller normally starts a second process and returns its own
    # stub status. Use a copy with _?= for this negative check to get the worker code.
    $probe = Join-Path $root 'negative-check.exe'
    try {
        Copy-Item -LiteralPath $un -Destination $probe
        $proc = Start-Process -FilePath $probe -WindowStyle Hidden -ArgumentList '/S',"/TESTID=$id","_?=$root" -Wait -PassThru
        if ($proc.ExitCode -ne 21) { throw "占用卸载测试返回 $($proc.ExitCode)" }
        Remove-Item -LiteralPath $probe
    } finally { $fileLock.Dispose() }
    Assert-Sentinels
    Write-Output '程序占用时拒绝卸载通过'
    Invoke-IsolatedSetup $un
    Assert-Sentinels
    $unexpected = @(Get-ChildItem -LiteralPath $root -File -Force -Recurse | Where-Object { [IO.Path]::GetRelativePath($root,$_.FullName) -notin $sentinels })
    if ($unexpected.Count) { throw "卸载残留 $($unexpected.FullName)" }
    Write-Output "卸载后仅保留 $($sentinels.Count) 个模拟用户文件，未改动正式安装注册状态。"
    foreach ($f in $sentinels) { Remove-Item -LiteralPath (Join-Path $root $f) }
    foreach ($d in @('logs','materials','_internal','测区 1')) { [IO.Directory]::Delete((Join-Path $root $d)) }
    [IO.Directory]::Delete($root)
} finally {
    $env:GPR_SETUP_TEST_ID = $previous
}
