param(
  [string]$ElectronDist,
  [string]$RuntimeSource,
  [string]$OutputRoot,
  [string]$OriginalDshArchive,
  [string]$OriginalStage617Archive,
  [string]$CloudflaredPath,
  [ValidateSet('Server','LocalOwner')]
  [string]$Edition = 'Server'
)
$ErrorActionPreference = 'Stop'

function Copy-ServerProjectEntry($entry, [string]$destination, [string]$relativePath) {
  $relativePath = $relativePath.Replace('/', '\').TrimStart('\')
  if ($relativePath -in @('workbench\tests','enterprise_portal\tests','scripts\tests','scripts\dsh\tests','docs\verification')) { return }
  $parentPath = (Split-Path -Parent $relativePath).TrimEnd('\')
  if ($parentPath -in @('workbench','enterprise_portal') -and
      ($entry.Name -match '^(test_|tests_).*\.py$' -or $entry.Name -ceq 'tests.py')) { return }
  if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { return }
  if ($entry.PSIsContainer) {
    if ($entry.Name -ieq '__pycache__') { return }
    $target = Join-Path $destination $entry.Name
    New-Item -ItemType Directory -Path $target | Out-Null
    foreach ($child in Get-ChildItem -LiteralPath $entry.FullName -Force) {
      Copy-ServerProjectEntry $child $target (Join-Path $relativePath $child.Name)
    }
  } elseif ($entry.Extension -notin @('.pyc', '.pyo')) {
    Copy-Item -LiteralPath $entry.FullName -Destination $destination
  }
}

$repo = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$workbench = Join-Path $repo 'apps\tradeloom-enterprise-server'
if (-not $ElectronDist) { $ElectronDist = Join-Path $workbench 'node_modules\electron\dist' }
if (-not $RuntimeSource) { $RuntimeSource = Join-Path $repo 'enterprise-runtime-bundle' }
if (-not $OutputRoot) {
  $OutputRoot = Join-Path $repo $(if ($Edition -eq 'LocalOwner') { 'dist\TradeLoom-LocalOwner' } else { 'dist\TradeLoom-Enterprise-Server' })
}
$electron = [IO.Path]::GetFullPath($ElectronDist)
$runtime = [IO.Path]::GetFullPath($RuntimeSource)
$output = [IO.Path]::GetFullPath($OutputRoot)
if (Test-Path -LiteralPath $output) { throw '输出目录已存在，请使用新的目录；现有文件未改动。' }
foreach ($source in @($repo, $electron, $runtime)) {
  if ($output -ieq $source -or $output.StartsWith($source.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase) -and $source -ine $repo) {
    throw '输出目录不能位于运行库目录内。'
  }
}
if (-not (Test-Path -LiteralPath (Join-Path $electron 'electron.exe') -PathType Leaf)) { throw '未找到本地 Windows Electron。' }
if ((Get-Content -LiteralPath (Join-Path $electron 'version') -Raw).Trim() -ne '45.4.1') { throw '版本要求 Electron 45.4.1。' }
foreach ($required in @('python\python.exe','python-packages\django\__init__.py','python-packages\psycopg\__init__.py','python-packages\waitress\__init__.py','python-packages\whitenoise\__init__.py','postgresql\bin\pg_ctl.exe','postgresql\bin\pg_dump.exe','postgresql\bin\pg_restore.exe')) {
  if (-not (Test-Path -LiteralPath (Join-Path $runtime $required) -PathType Leaf)) { throw "服务器运行库不完整：$required" }
}
& (Join-Path $runtime 'python\python.exe') -B (Join-Path $PSScriptRoot 'sync-enterprise-workflow-visuals.py') --check
if ($LASTEXITCODE -ne 0) { throw '工作流画布静态资源与原始设计不一致。' }
& (Join-Path $runtime 'python\python.exe') -I -B -c "import sys; from pathlib import Path; bundle = Path(sys.argv[1]); sys.path.insert(0, str(bundle)); import markdown_it, mdurl; assert all(Path(module.__file__).resolve().is_relative_to(bundle.resolve()) for module in (markdown_it, mdurl)); assert markdown_it.__version__ == '4.3.0'" (Join-Path $runtime 'python-packages')
if ($LASTEXITCODE -ne 0) {
  throw '服务器运行库缺少指定的 Markdown 解析依赖。请用 requirements-workbench.txt 重建独立运行库的 python-packages 后重新打包。'
}

$cloudflaredName = 'cloudflared-windows-amd64.exe'
$cloudflaredDigest = '555B46C85582461D189CAC30D14AD05480D612613801BE9F110B8CE08C5B2113'
if ($Edition -eq 'Server') {
  $download = if (-not $CloudflaredPath) { Join-Path ([IO.Path]::GetTempPath()) ('tradeloom-cloudflared-' + [guid]::NewGuid().ToString('N') + '.exe') }
  try {
    if ($download) {
      $releaseUrl = "https://github.com/cloudflare/cloudflared/releases/download/2026.11.2/$cloudflaredName"
      Invoke-WebRequest -UseBasicParsing -Uri $releaseUrl -OutFile $download
      $CloudflaredPath = $download
    }
    if ((Get-FileHash -LiteralPath $CloudflaredPath -Algorithm SHA256).Hash -cne $cloudflaredDigest) {
      throw 'The Cloudflare Windows connector did not match the official pinned release.'
    }
    $connectorRoot = Join-Path $output 'cloudflare-runtime'
    New-Item -ItemType Directory -Path $connectorRoot -Force | Out-Null
    $packagedConnector = Join-Path $connectorRoot $cloudflaredName
    Copy-Item -LiteralPath $CloudflaredPath -Destination $packagedConnector
    if ((Get-FileHash -LiteralPath $packagedConnector -Algorithm SHA256).Hash -cne $cloudflaredDigest) {
      throw 'The packaged Cloudflare connector did not match the official pinned release.'
    }
  } finally {
    if ($download) { Remove-Item -LiteralPath $download -Force -ErrorAction SilentlyContinue }
  }
}
if ($Edition -eq 'LocalOwner') {
  foreach ($entry in @('config','enterprise_portal','workbench','scripts','docs','manage.py','README-Windows-LocalOwner.txt','Stop-LocalOwnerServer.ps1','Update-LocalOwnerServer.ps1')) {
    Copy-ServerProjectEntry (Get-Item -LiteralPath (Join-Path $repo $entry)) $output $entry
  }
  Copy-Item -LiteralPath (Join-Path $repo 'Start-ServerGui.vbs') -Destination (Join-Path $output 'Start-LocalOwner.vbs')
  [IO.File]::WriteAllText((Join-Path $output 'local-owner-edition.json'), '{"format":1,"edition":"local-owner"}', [Text.UTF8Encoding]::new($false))
} else {
  foreach ($entry in @('config','enterprise_portal','workbench','scripts','docs','manage.py','README-Windows-Enterprise-Server.txt',
      'Start-ServerGui.vbs','Install-EnterpriseServer.ps1','Start-EnterpriseServer.ps1','Stop-EnterpriseServer.ps1',
      'Update-EnterpriseServer.ps1','Start-Server.ps1','Manage-SshAccess.ps1')) {
    Copy-ServerProjectEntry (Get-Item -LiteralPath (Join-Path $repo $entry)) $output $entry
  }
}
Copy-Item -LiteralPath $runtime -Destination (Join-Path $output 'enterprise-runtime-bundle') -Recurse

$shell = Join-Path $output 'server-workbench'
New-Item -ItemType Directory -Path $shell | Out-Null
Get-ChildItem -LiteralPath $electron -Force | ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $shell -Recurse }
$desktopExe = (Join-Path $shell $(if ($Edition -eq 'LocalOwner') { 'TradeLoom Local Owner.exe' } else { 'TradeLoom Enterprise Server.exe' }))
Move-Item -LiteralPath (Join-Path $shell 'electron.exe') -Destination $desktopExe
$app = Join-Path $shell 'resources\app'
New-Item -ItemType Directory -Path $app | Out-Null
foreach ($file in @('package.json','entry.cjs','main.cjs','startup-presentation.cjs','startup-feedback.cjs','preload.cjs','backend.cjs','local-account.cjs','local-owner-edition.cjs','index.html','renderer.js','workbench.css', 'client-endpoint.cjs','client-endpoint.html','connection-protocol.cjs',
    'client-endpoint-preload.cjs','client-endpoint.js','cloudflare-publish.cjs','cloudflare-connector.cjs')) {
  Copy-Item -LiteralPath (Join-Path $workbench $file) -Destination $app
}
if ($Edition -eq 'LocalOwner') {
  Copy-Item -LiteralPath (Join-Path $repo 'apps\tradeloom-enterprise-client\local-provider-store.cjs') -Destination $app
  $manifestPath = Join-Path $app 'package.json'
  $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
  $manifest.name = 'tradeloom-local-owner'
  $manifest | Add-Member -NotePropertyName productName -NotePropertyValue 'TradeLoom Local Owner' -Force
  [IO.File]::WriteAllText($manifestPath, ($manifest | ConvertTo-Json -Depth 20), [Text.UTF8Encoding]::new($false))
}
& (Join-Path $PSScriptRoot 'stage-enterprise-dsh.ps1') -ApplicationRoot $app -Brand $(if ($Edition -eq 'Server') { 'server' } else { 'workbench' }) -OriginalDshArchive $OriginalDshArchive -OriginalStage617Archive $OriginalStage617Archive
& python -B (Join-Path $PSScriptRoot 'set-windows-icon.py') $desktopExe (Join-Path $app 'enterprise-dsh\workbench.ico')
if ($LASTEXITCODE) { throw 'Cannot set the workbench application icon.' }
Write-Output "Package: $output"
