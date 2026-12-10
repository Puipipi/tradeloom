$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA) -or -not [IO.Path]::IsPathRooted($env:LOCALAPPDATA)) {
  throw '无法确定当前 Windows 账号的 Local AppData 路径。'
}
$dataRoot = Join-Path $env:LOCALAPPDATA 'TradeLoomLocalOwner\Data'
& (Join-Path $PSScriptRoot 'scripts\Stop-EnterpriseServer.ps1') -DataRoot $dataRoot
