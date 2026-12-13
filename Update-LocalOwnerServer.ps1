$ErrorActionPreference = 'Stop'

$markerPath = Join-Path $PSScriptRoot 'local-owner-edition.json'
if (-not (Test-Path -LiteralPath $markerPath -PathType Leaf)) {
  throw '此程序目录不是受支持的 Local Owner 更新包。'
}
try {
  $marker = Get-Content -LiteralPath $markerPath -Raw -Encoding UTF8 | ConvertFrom-Json
  $markerNames = @($marker.PSObject.Properties | ForEach-Object Name | Sort-Object)
  if ($markerNames.Count -ne 2) {
    throw 'marker-mismatch'
  }
  if ($markerNames[0] -cne 'edition' -or $markerNames[1] -cne 'format') {
    throw 'marker-mismatch'
  }
  if (-not ($marker.edition -is [string]) -or $marker.edition -cne 'local-owner') {
    throw 'marker-mismatch'
  }
  if (-not ($marker.format -is [int] -or $marker.format -is [long]) -or $marker.format -ne 1) {
    throw 'marker-mismatch'
  }
} catch {
  throw 'Local Owner 版本标记无效，更新已拒绝。'
}

if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA) -or -not [IO.Path]::IsPathRooted($env:LOCALAPPDATA)) {
  throw '无法确定当前 Windows 账号的 Local AppData 路径。'
}
$localAppData = [IO.Path]::GetFullPath($env:LOCALAPPDATA)
$dataRoot = Join-Path $localAppData 'TradeLoomLocalOwner\Data'
$configPath = Join-Path $dataRoot 'server-config.json'
if (-not (Test-Path -LiteralPath $configPath -PathType Leaf)) {
  throw '未找到当前账号的 Local Owner 数据目录。'
}
try {
  $config = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
  $httpsSetting = $config.PSObject.Properties['https_enabled']
  if ($null -eq $httpsSetting -or $httpsSetting.Value -isnot [bool] -or $httpsSetting.Value) {
    throw 'https-mismatch'
  }
} catch {
  throw 'Local Owner 配置无效或已启用公网 HTTPS，更新已拒绝。'
}

# Reuse the shared cold updater so Local Owner keeps the same protected app/database recovery pair.
& (Join-Path $PSScriptRoot 'scripts\Update-EnterpriseServer.ps1') -DataRoot $dataRoot
Write-Output '本机老板版程序已更新。请重新打开 Start-LocalOwner.vbs。'
