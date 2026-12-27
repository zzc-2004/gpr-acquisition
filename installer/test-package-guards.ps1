#requires -Version 7.0
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Portable,
    [string]$Compiler='makensis.exe'
)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
$dir = (Resolve-Path -LiteralPath $Portable).ProviderPath
$probe = Join-Path ([IO.Path]::GetTempPath()) ('GPR-Guard-'+[guid]::NewGuid().ToString('N'))
$inputs = Join-Path $probe 'portable'
[IO.Directory]::CreateDirectory("$inputs\_internal") | Out-Null
Copy-Item -LiteralPath "$dir\GPR采集助手.exe" -Destination $inputs
Copy-Item -LiteralPath "$dir\_internal\gpr_icon.ico" -Destination "$inputs\_internal"
$never = Join-Path $probe 'should-not-exist.exe'
$build = Join-Path $PSScriptRoot 'build-installer.ps1'
foreach ($case in @('settings.json','_internal\RadarObject.dll','_internal\RadarParam.ini','_internal\meta.json','_internal\calibration.json')) {
    $path=Join-Path $inputs $case
    [IO.File]::WriteAllText($path,'fixture')
    $blocked=$false
    try { & $build -Portable $inputs -Out $never -Compiler $Compiler }
    catch {
        if ($_.Exception.Message -notmatch '便携版根目录含额外文件|安装包拒绝厂商驱动') { throw }
        $blocked=$true
    }
    if (!$blocked -or (Test-Path -LiteralPath $never)) { throw "误打包 $case" }
    Write-Output "PASS $case"
    Remove-Item -LiteralPath $path
}
Remove-Item -LiteralPath "$inputs\GPR采集助手.exe","$inputs\_internal\gpr_icon.ico"
[IO.Directory]::Delete("$inputs\_internal")
[IO.Directory]::Delete($inputs)
[IO.Directory]::Delete($probe)
