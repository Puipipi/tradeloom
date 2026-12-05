param(
  [Parameter(Mandatory)][ValidateSet('Create','Remove')][string]$Operation,
  [string]$AnchorPath,
  [string]$SharePath,
  [string]$StagePath
)
$ErrorActionPreference = 'Stop'
Import-Module -Name (Join-Path $PSScriptRoot 'PrivatePostgresShareStage.psm1') -Force -ErrorAction Stop
if ($Operation -eq 'Create') {
  $stage = New-PrivatePostgresShareStage -AnchorPath $AnchorPath -SharePath $SharePath
  @{ ok = $true; path = $stage.Path; share = $stage.Share } | ConvertTo-Json -Compress
  exit 0
}
if (-not $StagePath) { throw 'A stage path is required.' }
Remove-PrivatePostgresShareStage -StagePath $StagePath
@{ ok = $true } | ConvertTo-Json -Compress
