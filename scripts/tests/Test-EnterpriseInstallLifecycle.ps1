$ErrorActionPreference = 'Stop'

function Assert-True([bool]$Condition, [string]$Message) {
  if (-not $Condition) { throw $Message }
}

$scripts = Split-Path $PSScriptRoot -Parent
$repo = Split-Path $scripts -Parent
$installPath = Join-Path $scripts 'Install-EnterpriseServer.ps1'
$startPath = Join-Path $scripts 'Start-EnterpriseServer.ps1'
$updateLocalOwnerPath = Join-Path $repo 'Update-LocalOwnerServer.ps1'
$packagePath = Join-Path $scripts 'package-enterprise-server.ps1'
$localOwnerReadmePath = Join-Path $repo 'README-Windows-LocalOwner.txt'
$install = [IO.File]::ReadAllText($installPath)
$start = [IO.File]::ReadAllText($startPath)
$updateLocalOwner = [IO.File]::ReadAllText($updateLocalOwnerPath)
$package = [IO.File]::ReadAllText($packagePath)
$localOwnerReadme = [IO.File]::ReadAllText($localOwnerReadmePath)

foreach ($path in @($installPath, $startPath, $updateLocalOwnerPath, $packagePath)) {
  $tokens = $null
  $parseErrors = $null
  $null = [Management.Automation.Language.Parser]::ParseFile($path, [ref]$tokens, [ref]$parseErrors)
  Assert-True ($parseErrors.Count -eq 0) "PowerShell parse failed: $path"
}

Assert-True ($install -match "manage\.py', 'check'") 'Install must keep the Django configuration check.'
Assert-True ($install -notmatch "manage\.py'\) migrate") 'Install must not run migrations outside Start.'
Assert-True ($install -notmatch 'configure_enterprise_groups') 'Install must not configure groups outside Start.'

$initialConfig = $install.IndexOf('$config | Set-Content -LiteralPath $configFile', [StringComparison]::Ordinal)
$finalConfig = $install.LastIndexOf('$config | Set-Content -LiteralPath $configFile', [StringComparison]::Ordinal)
$configurationCheck = $install.IndexOf("manage.py', 'check'", [StringComparison]::Ordinal)
$startCall = $install.IndexOf("Start-EnterpriseServer.ps1') -DataRoot `$dataPath", [StringComparison]::Ordinal)
$deferGuard = $install.IndexOf('if (-not $DeferAdministratorSetup)', [StringComparison]::Ordinal)
$adminBootstrap = $install.IndexOf('bootstrap_enterprise_admin', [StringComparison]::Ordinal)
Assert-True ($initialConfig -ge 0 -and $finalConfig -gt $configurationCheck) 'The owned path marker must exist early, and the final config write must follow the Django check.'
Assert-True ($startCall -gt $finalConfig -and $deferGuard -gt $startCall -and $adminBootstrap -gt $deferGuard) 'Startup must finish before optional first-admin bootstrap.'

$startupStart = $start.IndexOf("Push-Location `$appRoot", [StringComparison]::Ordinal)
Assert-True ($startupStart -ge 0) 'Start must retain its application preparation block.'
$startup = $start.Substring($startupStart)
$prepare = $startup.IndexOf("manage.py prepare_enterprise_intake", [StringComparison]::Ordinal)
$migrate = $startup.IndexOf('Invoke-EnterpriseMigration ([ref]$migrationExitCode)', [StringComparison]::Ordinal)
$collect = $startup.IndexOf("manage.py collectstatic --noinput", [StringComparison]::Ordinal)
$groups = $startup.IndexOf("manage.py configure_enterprise_groups", [StringComparison]::Ordinal)
Assert-True ($prepare -ge 0 -and $migrate -gt $prepare -and $collect -gt $migrate -and $groups -gt $collect) `
  'Start must preserve intake preparation, migration, static collection, then default group setup.'
Assert-True ($start.Contains('Repair-InterruptedEnterpriseBootstrap')) 'Start must retain its owned interrupted-bootstrap recovery path.'

$localOwnerStart = $package.IndexOf("if (`$Edition -eq 'LocalOwner') {", [StringComparison]::Ordinal)
$localOwnerStart = $package.IndexOf("if (`$Edition -eq 'LocalOwner') {", $localOwnerStart + 1, [StringComparison]::Ordinal)
$serverStart = $package.IndexOf('} else {', $localOwnerStart, [StringComparison]::Ordinal)
$ownerEntriesStart = $package.IndexOf('foreach ($entry in @(', $localOwnerStart, [StringComparison]::Ordinal)
$ownerEntriesEnd = $package.IndexOf(')) {', $ownerEntriesStart, [StringComparison]::Ordinal)
$serverEntriesStart = $package.IndexOf('foreach ($entry in @(', $serverStart, [StringComparison]::Ordinal)
$serverEntriesEnd = $package.IndexOf(')) {', $serverEntriesStart, [StringComparison]::Ordinal)
$localOwnerPackage = $package.Substring($ownerEntriesStart, $ownerEntriesEnd - $ownerEntriesStart)
$serverPackage = $package.Substring($serverEntriesStart, $serverEntriesEnd - $serverEntriesStart)
Assert-True ($localOwnerPackage -match "'Update-LocalOwnerServer\.ps1'") 'LocalOwner packages must include their guarded update entry.'
Assert-True ($serverPackage -notmatch "'Update-LocalOwnerServer\.ps1'") 'The LocalOwner-specific update entry must not be added to standard Server packages.'
Assert-True ($updateLocalOwner -match 'local-owner-edition\.json' -and $updateLocalOwner -match "-cne 'local-owner'") 'LocalOwner update must require its exact edition marker.'
Assert-True ($updateLocalOwner -match 'TradeLoomLocalOwner\\Data' -and $updateLocalOwner -notmatch 'param\s*\(') 'LocalOwner update must use only its fixed per-user DataRoot.'
Assert-True ($updateLocalOwner -match 'https_enabled' -and $updateLocalOwner -match '\$httpsSetting\.Value') 'LocalOwner update must reject missing, malformed, or enabled HTTPS configuration.'
Assert-True ($updateLocalOwner -match 'scripts\\Update-EnterpriseServer\.ps1' -and $updateLocalOwner -match ' -DataRoot \$dataRoot') 'LocalOwner update must delegate to the shared cold updater.'
Assert-True ($localOwnerReadme -match 'Stop-LocalOwnerServer\.ps1' -and $localOwnerReadme -match 'Update-LocalOwnerServer\.ps1' -and $localOwnerReadme -match 'Start-LocalOwner\.vbs') 'LocalOwner upgrade instructions must cover stop, update, and restart.'

Assert-True ($package -match "'workbench\\tests','enterprise_portal\\tests','scripts\\tests','docs\\verification'") 'Package test exclusions must be exact repository-root-relative paths.'
Assert-True ($package -match "\$parentPath -in @\('workbench','enterprise_portal'\)") 'Test module exclusions must be limited to direct app children.'
Assert-True ($package -match '\$entry\.Name -ceq ''tests\.py''') 'Exact tests.py exclusion must be case-sensitive.'
Assert-True ($package -notmatch "\$entry\.Name -ieq '__pycache__'.*test") 'Package filtering must not use a global basename test.'

$packageAst = [Management.Automation.Language.Parser]::ParseInput($package, [ref]$tokens, [ref]$parseErrors)
$copyFunction = $packageAst.Find({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Copy-ServerProjectEntry' }, $true)
Assert-True ($null -ne $copyFunction) 'Package copy helper must remain directly testable.'
Invoke-Expression $copyFunction.Extent.Text
$fixtureRoot = Join-Path ([IO.Path]::GetTempPath()) ('tradeloom-package-boundary-' + [guid]::NewGuid().ToString('N'))
$fixtureSource = Join-Path $fixtureRoot 'source'
$fixtureOutput = Join-Path $fixtureRoot 'output'
New-Item -ItemType Directory -Path $fixtureSource,$fixtureOutput | Out-Null
try {
  foreach ($relative in @('workbench\tests\test_hidden.py','enterprise_portal\tests\test_hidden.py','scripts\tests\test_hidden.py','docs\verification\receipt.md',
      'workbench\test_hidden.py','workbench\tests_hidden.py','enterprise_portal\tests.py','enterprise_portal\testing.py','workbench\testing.py',
      'docs\product-guide.md','workbench\fixtures\demo.json')) {
    $sourcePath = Join-Path $fixtureSource $relative
    New-Item -ItemType Directory -Path (Split-Path -Parent $sourcePath) -Force | Out-Null
    [IO.File]::WriteAllText($sourcePath, 'fixture')
  }
  foreach ($entry in Get-ChildItem -LiteralPath $fixtureSource -Force) {
    Copy-ServerProjectEntry $entry $fixtureOutput $entry.Name
  }
  foreach ($relative in @('workbench\tests\test_hidden.py','enterprise_portal\tests\test_hidden.py','scripts\tests\test_hidden.py','docs\verification\receipt.md',
      'workbench\test_hidden.py','workbench\tests_hidden.py','enterprise_portal\tests.py')) {
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $fixtureOutput $relative))) "Excluded package path was copied: $relative"
  }
  foreach ($relative in @('enterprise_portal\testing.py','workbench\testing.py','docs\product-guide.md','workbench\fixtures\demo.json')) {
    Assert-True (Test-Path -LiteralPath (Join-Path $fixtureOutput $relative) -PathType Leaf) "Required package path was omitted: $relative"
  }
} finally {
  Remove-Item -LiteralPath $fixtureRoot -Recurse -Force
}

Write-Output 'PASS: Install lifecycle ordering and LocalOwner-only guarded update entry.'
