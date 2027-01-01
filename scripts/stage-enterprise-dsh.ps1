param(
  [Parameter(Mandatory)][string]$ApplicationRoot,
  [string]$OriginalDshArchive,
  [string]$OriginalStage617Archive,
  [ValidateSet('workbench','server')][string]$Brand = 'workbench'
)

$ErrorActionPreference = 'Stop'
$launcher = Join-Path $PSScriptRoot '..\apps\tradeloom-launcher'
$adapter = Join-Path $launcher 'enterprise-dsh'
$catalog = Join-Path $PSScriptRoot '..\packages\tradeloom-shell\scenes.json'
$destination = Join-Path $ApplicationRoot 'enterprise-dsh'
$renderer = Join-Path $destination 'renderer'

New-Item -ItemType Directory -Path $destination,$renderer | Out-Null
foreach ($file in @('host.cjs', 'dot.cjs', 'draft-preload.cjs', 'desktop-tray.cjs', 'legacy-layout-import.cjs', 'legacy-layout-reader.cjs', 'local-files.cjs', 'panel-theme.cjs', 'preload.cjs', 'projection.cjs', 'provider-windows.cjs', 'sitemap-delivery.cjs', 'sitemap-delivery-preload.cjs', 'workflow-start.cjs', 'workflow-start-preload.cjs', 'workflow-start-preview.html', 'workbench-memory.cjs', 'workbench-memory-window.cjs', 'workbench-memory-preload.cjs', 'workbench-memory.html', 'workbench-memory-ui.js', 'workbench-memory.css')) {
  Copy-Item -LiteralPath (Join-Path $adapter $file) -Destination $destination
}
foreach ($file in @('native-host.cjs', 'native-host-runtime.cjs', 'original-runtime-manifest.cjs', 'personal-plugin-manager.cjs')) {
  Copy-Item -LiteralPath (Join-Path $adapter $file) -Destination $destination
}
$guest = Join-Path $adapter 'assistant-guest.cjs'
if (Test-Path -LiteralPath $guest -PathType Leaf) {
  Copy-Item -LiteralPath $guest -Destination $destination
  Copy-Item -LiteralPath (Join-Path $adapter 'assistant-shortcuts.cjs') -Destination $destination
}
if ($OriginalDshArchive -or $OriginalStage617Archive) {
  Copy-Item -LiteralPath (Join-Path $adapter 'account-memory-prompt') -Destination $destination -Recurse
  Copy-Item -LiteralPath (Join-Path $adapter 'stock-tools') -Destination $destination -Recurse
  foreach ($file in @('assistant-provider.cjs', 'account-provider.cjs', 'native-host-origin-grant.cjs')) {
    Copy-Item -LiteralPath (Join-Path $adapter $file) -Destination $destination
  }
}
if ($OriginalDshArchive) {
  Copy-Item -LiteralPath (Join-Path $adapter 'enterprise-tools') -Destination $destination -Recurse
  Copy-Item -LiteralPath (Join-Path $adapter 'scene-handoff-prompt') -Destination $destination -Recurse
  & python -B (Join-Path $PSScriptRoot 'stage-enterprise-dsh-original.py') $OriginalDshArchive (Join-Path $destination 'original-runtime')
  if ($LASTEXITCODE -ne 0) { throw 'Original DSH runtime staging failed.' }
}
if ($OriginalStage617Archive) {
  & python -B (Join-Path $PSScriptRoot 'stage-enterprise-dsh-original.py') $OriginalStage617Archive (Join-Path $destination 'original-runtime-stage617') --release stage6.17
  if ($LASTEXITCODE -ne 0) { throw 'Stage 6.17 DSH runtime staging failed.' }
}
Copy-Item -LiteralPath $catalog -Destination $destination
Copy-Item -LiteralPath (Join-Path (Split-Path -Parent $catalog) 'local-directory.cjs') -Destination $destination
& node (Join-Path $adapter 'stage-renderer.cjs') $renderer ($Brand.ToLowerInvariant())
if ($LASTEXITCODE -ne 0) { throw '企业工作台渲染器的生成失败。' }

$mark = Join-Path $launcher "branding\$Brand"
Copy-Item -LiteralPath "$mark.ico" -Destination (Join-Path $destination 'workbench.ico')
Copy-Item -LiteralPath "$mark.png" -Destination (Join-Path $destination 'notification.png')
