param(
  [string]$DataRoot = (Join-Path $env:LOCALAPPDATA 'TradeLoomEnterpriseServer'),
  [string]$RuntimeSource = '',
  [int]$Port = 27417,
  [int]$PostgresPort = 56427
)
$ErrorActionPreference = 'Stop'
try {
  $config = Join-Path ([IO.Path]::GetFullPath($DataRoot)) 'server-config.json'
  if (Test-Path -LiteralPath $config -PathType Leaf) {
    if ($PSBoundParameters.ContainsKey('PostgresPort')) {
      $saved = Get-Content -LiteralPath $config -Raw -Encoding UTF8 | ConvertFrom-Json
      if ($PostgresPort -ne [int]$saved.postgres_port) { throw 'PostgresPort differs from the installed port; existing data was left unchanged. Start without an override to reuse the installation.' }
    }
    & (Join-Path $PSScriptRoot 'Start-EnterpriseServer.ps1') -DataRoot $DataRoot
    Write-Host '若尚未完成 SMTP 或首位管理员设置，请运行同目录 Start-ServerGui.vbs；自定义安装请传入相同的 -DataRoot。'
  } else {
    Write-Host '首次启动：将准备本机服务和数据库，再引导配置 SMTP、验证首位管理员邮箱。'
    & (Join-Path $PSScriptRoot 'Install-EnterpriseServer.ps1') -DataRoot $DataRoot -RuntimeSource $RuntimeSource -Port $Port -PostgresPort $PostgresPort
  }
  Write-Host '台账服务已启动。停止服务请运行同目录 Stop-EnterpriseServer.ps1。'
} catch {
  Write-Host ('台账服务未能启动：' + $_.Exception.Message)
  throw
}
