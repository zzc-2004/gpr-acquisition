#requires -Version 7.0
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Portable,
    [Parameter(Mandatory)][string]$Out,
    [string]$Compiler = 'makensis.exe',
    [ValidatePattern('^\d{1,4}\.\d{1,4}\.\d{1,4}$')][string]$Version = '2.2.0'
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$src = (Resolve-Path -LiteralPath $Portable).ProviderPath.TrimEnd('\')
$dest = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Out)
if ($dest.StartsWith($src+'\',[StringComparison]::OrdinalIgnoreCase) -or
    [IO.Path]::GetExtension($dest) -ne '.exe' -or (Test-Path -LiteralPath $dest)) {
    throw '请在便携版目录外指定一个尚未使用的 .exe 文件名。'
}
$compilerPath = (Get-Command -Name $Compiler -CommandType Application | Select-Object -First 1).Source
$icon = Join-Path $src '_internal\gpr_icon.ico'
$exe = Join-Path $src 'GPR采集助手.exe'
$runtime = Join-Path $src '_internal'
if (!(Test-Path -LiteralPath $exe -PathType Leaf) -or !(Test-Path -LiteralPath $icon -PathType Leaf) -or
    !(Test-Path -LiteralPath $runtime -PathType Container)) { throw '请指定 build.ps1 的全新便携版输出目录。' }
if (Get-ChildItem -LiteralPath $src -Force | Where-Object Name -NotIn @('_internal','GPR采集助手.exe')) {
    throw '便携版根目录含额外文件。请使用尚未启动过的干净构建。'
}
$all = @(Get-ChildItem -LiteralPath $src -Recurse -Force)
foreach ($entry in $all) {
    if ($entry.Name -in @('RadarObject.dll','RadarParam.ini','settings.json','calibration.json','meta.json') -or
        ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $entry.FullName -match '[$"]') {
        throw "安装包拒绝厂商驱动、用户数据、重解析点与不安全文件名 $($entry.FullName)"
    }
}
$pe = [IO.BinaryReader]::new([IO.File]::OpenRead($exe))
try {
    if ($pe.ReadUInt16() -ne 0x5a4d) { throw '主程序缺少 MZ 头。' }
    $pe.BaseStream.Position = 60
    $pe.BaseStream.Position = $pe.ReadUInt32()
    if ($pe.ReadUInt32() -ne 0x4550 -or $pe.ReadUInt16() -ne 0x8664) { throw '主程序不是 Windows x64 文件。' }
} finally { $pe.Dispose() }
$files = @($all | Where-Object { !$_.PSIsContainer -and $_.FullName -ne $exe } |
    ForEach-Object { [IO.Path]::GetRelativePath($src,$_.FullName) } | Sort-Object)
$dirs = @($all | Where-Object PSIsContainer | ForEach-Object { [IO.Path]::GetRelativePath($src,$_.FullName) } | Sort-Object Length -Descending)
$files += @('GPR-Uninstall.exe','.gpr-product.ini','GPR采集助手.exe')
$destDir = Split-Path -LiteralPath $dest
[IO.Directory]::CreateDirectory($destDir) | Out-Null
$work = Join-Path $destDir ('.gpr-setup-'+[guid]::NewGuid().ToString('N'))
[IO.Directory]::CreateDirectory($work) | Out-Null
$index = Join-Path $work 'index.nsh'
$binary = Join-Path $work 'GPRAcquisition-Win64.exe'
$size = [Math]::Ceiling(($all | Where-Object { !$_.PSIsContainer } | Measure-Object Length -Sum).Sum/1024)
if (($src+$work+$PSScriptRoot) -match '[$"]') { throw '请使用不含美元符号和引号的构建路径。' }
# Only compiler-generated relative paths are embedded. Uninstall never trusts editable file lists.
$lines = @(
    '!define PAYLOAD "'+$src+'"'
    '!define PACKAGE "'+$binary+'"'
    '!define KIB '+$size
    '!define APPVER "'+$Version+'"'
    '!macro ForFiles Action'
    foreach ($p in $files) { '  Push "'+$p+'"'; '  Call ${Action}' }
    '!macroend'
    '!macro ForDirs Action'
    foreach ($p in $dirs) { '  Push "'+$p+'"'; '  Call ${Action}' }
    '!macroend'
)
$lines | Set-Content -LiteralPath $index -Encoding utf8BOM
& $compilerPath /V2 /WX /INPUTCHARSET UTF8 "/DINDEX=$index" (Join-Path $PSScriptRoot 'setup.nsi')
if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $binary -PathType Leaf)) { throw "NSIS 编译失败，退出码 $LASTEXITCODE" }
[IO.File]::Move($binary,$dest)
Remove-Item -LiteralPath $index
[IO.Directory]::Delete($work)
Get-FileHash -LiteralPath $dest -Algorithm SHA256 | Format-List Path,Hash
