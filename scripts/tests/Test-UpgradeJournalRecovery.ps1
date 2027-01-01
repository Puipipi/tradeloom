# Exercise only the real directory-swap statements, never an installer, database or service.
$ErrorActionPreference = 'Stop'
$updater = Join-Path $PSScriptRoot '..\Update-EnterpriseServer.ps1'
$parseErrors = $null
$tree = [Management.Automation.Language.Parser]::ParseFile($updater, [ref]$null, [ref]$parseErrors)
if ($parseErrors) { throw 'Cannot parse the shared updater.' }
$steps = $tree.EndBlock.Statements[-1].Body.Statements
$prepared = @($steps | Where-Object { $_.Extent.Text.StartsWith("'prepared:") })
$start = @($steps | Where-Object { $_.Extent.Text.Contains("'Start-EnterpriseServer.ps1'") })
if ($prepared.Count -ne 1 -or $start.Count -ne 1) { throw 'Unknown upgrade boundaries.' }
$swap = @($steps | Where-Object {
  $_.Extent.StartOffset -ge $prepared[0].Extent.EndOffset -and $_.Extent.EndOffset -le $start[0].Extent.StartOffset
})
$active = [scriptblock]::Create(($swap | ForEach-Object { $_.Extent.Text }) -join [Environment]::NewLine)
foreach ($cmd in $active.Ast.FindAll({ param($n) $n -is [Management.Automation.Language.CommandAst] }, $true)) {
  if ($cmd.GetCommandName() -notin @('Move-Item', 'Join-Path', 'Set-Content')) { throw "Unexpected swap command: $cmd" }
}
$base = Join-Path ([IO.Path]::GetTempPath()) ('tradeloom-upgrade-journal-' + [guid]::NewGuid().ToString('N'))
$app = Join-Path $base 'app'
$recovery = Join-Path $base 'recovery'
$staged = Join-Path $recovery 'staged-app'
$state = Join-Path $recovery 'state.txt'
New-Item -ItemType Directory -Path $app,$staged | Out-Null
try {
  Set-Content -LiteralPath (Join-Path $app 'identity') -Value 'old'
  Set-Content -LiteralPath (Join-Path $staged 'identity') -Value 'new'
  Set-Content -LiteralPath $state -Value 'prepared'
  $lock = [IO.File]::Open($state, 'Open', 'Read', 'Read')
  $failed = $false
  try { & $active } catch [IO.IOException] { $failed = $true } finally { $lock.Dispose() }
  if (-not $failed) { throw 'A blocked migration journal must stop activation.' }
  if ((Get-Content -LiteralPath (Join-Path $app 'identity')) -ne 'old') {
    throw 'The new backend was left active after the journal write failed before migration.'
  }
  if ((Get-Content -LiteralPath (Join-Path $staged 'identity')) -ne 'new') { throw 'Lost staged files.' }
  & $active
  if ((Get-Content -LiteralPath (Join-Path $app 'identity')) -ne 'new' -or
      (Get-Content -LiteralPath (Join-Path $recovery 'app\identity')) -ne 'old' -or
      (Get-Content -LiteralPath $state) -notlike 'migration-starting:*') { throw 'Retry did not switch cleanly.' }
  Write-Output 'PASS R39 blocked pre-migration journal kept the old app active and allowed retry.'
} finally {
  $resolved = (Resolve-Path -LiteralPath $base).Path
  if ($resolved -ne [IO.Path]::GetFullPath($base) -or
      ([IO.Path]::GetDirectoryName($resolved)).TrimEnd('\') -ne [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\') -or
      ((Get-Item -LiteralPath $base).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Unexpected temporary folder.' }
  Remove-Item -LiteralPath $base -Recurse -Force
}
