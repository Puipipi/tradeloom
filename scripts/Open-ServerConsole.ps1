param(
  [string]$DataRoot = (Join-Path $env:LOCALAPPDATA 'TradeLoomEnterpriseServer'),
  [switch]$PrintUrlOnly,
  [switch]$SignIn
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'EnterpriseServerHttps.ps1')

$configurationPath = Join-Path ([IO.Path]::GetFullPath($DataRoot)) 'server-config.json'
if (-not (Test-Path -LiteralPath $configurationPath -PathType Leaf)) {
  throw '未找到企业服务器安装配置。请使用安装服务器的 Windows 账号运行。'
}
$configuration = Get-Content -LiteralPath $configurationPath -Raw -Encoding UTF8 | ConvertFrom-Json
$consoleUrl = Get-EnterpriseConsoleTarget -Configuration $configuration
if ($PrintUrlOnly) { $consoleUrl; return }
if ($SignIn) {
  $workbench = Join-Path (Split-Path -Parent $PSScriptRoot) 'server-workbench\TradeLoom Enterprise Server.exe'
  if (-not (Test-Path -LiteralPath $workbench -PathType Leaf)) { throw '未找到服务器 Electron 工作台，请使用完整服务器包重试。' }
  $root = [IO.Path]::GetFullPath($DataRoot)
  Start-Process -FilePath $workbench -ArgumentList ('-DataRoot "' + $root.TrimEnd('\') + '"')
  return
}
if (-not (Get-EnterpriseHttpsEnabled -Configuration $configuration) -and
    (Test-Path -LiteralPath (Join-Path $DataRoot 'secrets\local-console.dpapi') -PathType Leaf)) {
  . (Join-Path $PSScriptRoot 'LocalServerConsoleRuntime.ps1')
  Invoke-LocalServerConsoleCommand -DataRoot $DataRoot -Action open
  return
}
Start-Process -FilePath $consoleUrl
