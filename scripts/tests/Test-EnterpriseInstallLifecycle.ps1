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

$installAst = [Management.Automation.Language.Parser]::ParseFile($installPath, [ref]$tokens, [ref]$parseErrors)
foreach ($functionName in @('Test-PlainDirectoryTree', 'Write-InstallCopyTiming', 'Copy-BundledRuntimeDirectory', 'Copy-InstallRuntimeDirectory')) {
  $functionNode = $installAst.Find({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $functionName }, $true)
  Assert-True ($null -ne $functionNode) "Install helper is missing: $functionName"
  Invoke-Expression $functionNode.Extent.Text
}

$copyFixture = Join-Path ([IO.Path]::GetTempPath()) ('tradeloom-runtime-copy-' + [guid]::NewGuid().ToString('N'))
$bundleFixture = Join-Path $copyFixture 'bundle'
$installFixture = Join-Path $copyFixture 'install'
$runtimeFixture = Join-Path $installFixture 'runtime'
$timingFixture = Join-Path $copyFixture 'copy-timing.csv'
New-Item -ItemType Directory -Path $bundleFixture,$runtimeFixture -Force | Out-Null
$priorTimingPath = $env:TRADELOOM_INSTALL_TIMING_PATH
try {
  $env:TRADELOOM_INSTALL_TIMING_PATH = $timingFixture
  $copyCases = @(
    @{ Entry = 'python'; Required = @('python.exe') }
    @{ Entry = 'python-packages'; Required = @('django\__init__.py', 'psycopg\__init__.py', 'waitress\__init__.py', 'whitenoise\__init__.py') }
    @{ Entry = 'postgresql'; Required = @('bin\initdb.exe', 'bin\pg_ctl.exe', 'bin\psql.exe') }
  )
  foreach ($copyCase in $copyCases) {
    $sourceRoot = Join-Path $bundleFixture $copyCase.Entry
    New-Item -ItemType Directory -Path $sourceRoot -Force | Out-Null
    foreach ($relative in @($copyCase.Required) + @('nested\payload.dat')) {
      $sourceFile = Join-Path $sourceRoot $relative
      New-Item -ItemType Directory -Path (Split-Path -Parent $sourceFile) -Force | Out-Null
      [IO.File]::WriteAllText($sourceFile, "fixture:$($copyCase.Entry):$relative")
    }
    $destination = Join-Path $runtimeFixture $copyCase.Entry
    Copy-InstallRuntimeDirectory $sourceRoot $destination $runtimeFixture $bundleFixture $copyCase.Entry
    foreach ($relative in @($copyCase.Required) + @('nested\payload.dat')) {
      Assert-True (Test-Path -LiteralPath (Join-Path $destination $relative) -PathType Leaf) "Allowlisted runtime copy omitted $($copyCase.Entry): $relative"
    }
  }

  $customRoot = Join-Path $copyFixture 'custom-python'
  New-Item -ItemType Directory -Path $customRoot -Force | Out-Null
  [IO.File]::WriteAllText((Join-Path $customRoot 'python.exe'), 'custom runtime')
  $customDestination = Join-Path $runtimeFixture 'custom-python'
  Copy-InstallRuntimeDirectory $customRoot $customDestination $runtimeFixture $bundleFixture 'python'
  Assert-True (Test-Path -LiteralPath (Join-Path $customDestination 'python.exe') -PathType Leaf) 'Custom RuntimeSource must retain its Copy-Item fallback.'

  $occupiedInstall = Join-Path $copyFixture 'occupied-install'
  $occupiedRuntime = Join-Path $occupiedInstall 'runtime'
  $occupiedDestination = Join-Path $occupiedRuntime 'python'
  New-Item -ItemType Directory -Path $occupiedDestination -Force | Out-Null
  [IO.File]::WriteAllText((Join-Path $occupiedDestination 'keep.txt'), 'preserve')
  $occupiedStrategy = 'Copy-Item'
  Assert-True (-not (Copy-BundledRuntimeDirectory (Join-Path $bundleFixture 'python') $occupiedDestination $occupiedRuntime $bundleFixture 'python' ([ref]$occupiedStrategy))) `
    'The fast path must refuse its exact allowlisted pre-existing destination.'
  Assert-True ([IO.File]::ReadAllText((Join-Path $occupiedDestination 'keep.txt')) -eq 'preserve') 'A pre-existing runtime destination must remain untouched.'

  $timingRows = @(Get-Content -LiteralPath $timingFixture)
  Assert-True ($timingRows.Count -eq 4 -and $timingRows[0] -match '^python,Robocopy,\d+,success$' -and $timingRows[1] -match '^python-packages,Robocopy,\d+,success$' -and
    $timingRows[2] -match '^postgresql,Robocopy,\d+,success$' -and $timingRows[3] -match '^python,Copy-Item,\d+,success$') 'Opt-in runtime copy timing must flush stage, strategy, elapsed time, and result.'
} finally {
  if ($null -eq $priorTimingPath) { Remove-Item Env:TRADELOOM_INSTALL_TIMING_PATH -ErrorAction SilentlyContinue }
  else { $env:TRADELOOM_INSTALL_TIMING_PATH = $priorTimingPath }
  $tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
  $resolvedFixture = [IO.Path]::GetFullPath($copyFixture).TrimEnd('\')
  $expectedPrefix = $tempRoot + '\tradeloom-runtime-copy-'
  if (-not $resolvedFixture.StartsWith($expectedPrefix, [StringComparison]::OrdinalIgnoreCase) -or
      -not [IO.Directory]::Exists($tempRoot) -or
      (([IO.File]::GetAttributes($tempRoot) -band [IO.FileAttributes]::ReparsePoint) -ne 0) -or
      -not [IO.Directory]::Exists($resolvedFixture) -or
      (([IO.File]::GetAttributes($resolvedFixture) -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
    throw 'Refusing to remove an unexpected runtime-copy test path.'
  }
  Remove-Item -LiteralPath $copyFixture -Recurse -Force
}

$runtimeCopyCalls = [regex]::Matches($install, 'Copy-InstallRuntimeDirectory \$sourceRuntime\.(Python|Packages|Postgres) \$([a-zA-Z]+Root) \$runtimeRoot \$bundledRuntimeRoot ''([^'']+)''')
Assert-True ($runtimeCopyCalls.Count -eq 3 -and $runtimeCopyCalls[0].Groups[3].Value -eq 'python' -and
  $runtimeCopyCalls[1].Groups[3].Value -eq 'python-packages' -and $runtimeCopyCalls[2].Groups[3].Value -eq 'postgresql') `
  'Python, Python packages, and PostgreSQL runtime must each use the same guarded runtime copy wrapper.'

Assert-True ($install -match "manage\.py', 'check'") 'Install must keep the Django configuration check.'
Assert-True ($install -notmatch "manage\.py'\) migrate") 'Install must not run migrations outside Start.'
Assert-True ($install -notmatch 'configure_enterprise_groups') 'Install must not configure groups outside Start.'

$initialConfig = $install.IndexOf('$config | Set-Content -LiteralPath $configFile', [StringComparison]::Ordinal)
$finalConfig = $install.LastIndexOf('$config | Set-Content -LiteralPath $configFile', [StringComparison]::Ordinal)
$configurationCheck = $install.IndexOf("manage.py', 'check'", [StringComparison]::Ordinal)
$startCall = $install.IndexOf("Start-EnterpriseServer.ps1') @startArgs", [StringComparison]::Ordinal)
$deferGuard = $install.IndexOf('if (-not $DeferAdministratorSetup)', [StringComparison]::Ordinal)
$adminBootstrap = $install.IndexOf('bootstrap_enterprise_admin', [StringComparison]::Ordinal)
Assert-True ($initialConfig -ge 0 -and $finalConfig -gt $configurationCheck) 'The owned path marker must exist early, and the final config write must follow the Django check.'
Assert-True ($startCall -gt $finalConfig -and $deferGuard -gt $startCall -and $adminBootstrap -gt $deferGuard) 'Startup must finish before optional first-admin bootstrap.'

$startupStart = $start.IndexOf("Push-Location `$appRoot", [StringComparison]::Ordinal)
Assert-True ($startupStart -ge 0) 'Start must retain its application preparation block.'
$startup = $start.Substring($startupStart)
$combinedMigration = $startup.IndexOf('Invoke-EnterpriseIntakeAndMigration ([ref]$migrationExitCode)', [StringComparison]::Ordinal)
$legacyPrepare = $startup.IndexOf('manage.py prepare_enterprise_intake --skip-checks', [StringComparison]::Ordinal)
$legacyMigration = $startup.IndexOf('Invoke-EnterpriseMigration ([ref]$migrationExitCode)', [StringComparison]::Ordinal)
$phaseFailure = $startup.IndexOf("if (-not `$migrationPhaseStarted) { throw 'Enterprise private workbook storage initialization failed.' }", [StringComparison]::Ordinal)
$migrationRecovery = $startup.IndexOf('Resume-EnterpriseMigrationAfterFailure ([ref]$migrationExitCode)', [StringComparison]::Ordinal)
$collect = $startup.IndexOf("manage.py collectstatic --noinput", [StringComparison]::Ordinal)
$groups = $startup.IndexOf("manage.py configure_enterprise_groups", [StringComparison]::Ordinal)
Assert-True ($combinedMigration -ge 0 -and $legacyPrepare -gt $combinedMigration -and $legacyMigration -gt $legacyPrepare -and
  $phaseFailure -gt $combinedMigration -and $migrationRecovery -gt $phaseFailure -and $collect -gt $migrationRecovery -and $groups -gt $collect) `
  'Start must use combined intake/migration when available, retain legacy commands, require the phase marker before migration recovery, then collect assets and configure groups.'
Assert-True ($start.Contains('TL_ENTERPRISE_STARTUP_PHASE:MIGRATION') -and $start.Contains('$markers.Count -eq 1')) `
  'Combined startup must require exactly one migration phase marker before migration recovery.'
Assert-True ($start.Contains('Repair-InterruptedEnterpriseBootstrap')) 'Start must retain its owned interrupted-bootstrap recovery path.'

$startAst = [Management.Automation.Language.Parser]::ParseFile($startPath, [ref]$tokens, [ref]$parseErrors)
foreach ($functionName in @('Test-NativeAccessViolationExitCode', 'Write-MigrationResumeOutcome', 'Resume-EnterpriseMigrationAfterFailure')) {
  $functionNode = $startAst.Find({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $functionName }, $true)
  Assert-True ($null -ne $functionNode) "Migration recovery helper is missing: $functionName"
  Invoke-Expression $functionNode.Extent.Text
}
Assert-True (Test-NativeAccessViolationExitCode -1073741819) 'The signed Windows access-violation status must be recognized.'
Assert-True (Test-NativeAccessViolationExitCode 3221225477) 'The unsigned Windows access-violation status must be recognized.'
Assert-True (-not (Test-NativeAccessViolationExitCode 1)) 'A generic migration failure must not use the native-resume path.'

$migrationTestBase = 'D:\ICT\workspace\staging\rc24-native-cold-migration-resume'
New-Item -ItemType Directory -Path $migrationTestBase -Force | Out-Null
$migrationTestRoot = Join-Path $migrationTestBase ('test-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $migrationTestRoot | Out-Null
$script:logRoot = $migrationTestRoot
$script:MigrationMockExitCodes = @()
$script:MigrationMockCalls = 0
$script:RepairMockCalls = 0
$script:RepairMockResult = $false
function Invoke-EnterpriseMigration([ref]$ExitCode) {
  $script:MigrationMockCalls++
  $ExitCode.Value = $script:MigrationMockExitCodes[$script:MigrationMockCalls - 1]
}
function Repair-InterruptedEnterpriseBootstrap {
  $script:RepairMockCalls++
  return $script:RepairMockResult
}
try {
  $script:MigrationMockExitCodes = @(-1073741819, 0)
  $script:MigrationMockCalls = 0
  $script:RepairMockCalls = 0
  $script:RepairMockResult = $false
  $migrationExitCode = 0
  Invoke-EnterpriseMigration ([ref]$migrationExitCode)
  Resume-EnterpriseMigrationAfterFailure ([ref]$migrationExitCode)
  Assert-True ($script:MigrationMockCalls -eq 2 -and $migrationExitCode -eq 0 -and $script:RepairMockCalls -eq 0) `
    'An access violation must make exactly one migration retry without bootstrap repair.'
  $resumeStatus = Get-Content -LiteralPath (Join-Path $migrationTestRoot 'migration-resume.status') -Raw | ConvertFrom-Json
  Assert-True ($resumeStatus.event -eq 'native_migration_resume' -and $resumeStatus.outcome -eq 'retry_succeeded') `
    'The native-resume branch must write one bounded safe success status.'

  Remove-Item -LiteralPath (Join-Path $migrationTestRoot 'migration-resume.status') -Force
  $script:MigrationMockExitCodes = @(-1073741819, 3221225477)
  $script:MigrationMockCalls = 0
  $migrationExitCode = 0
  Invoke-EnterpriseMigration ([ref]$migrationExitCode)
  $failedResume = $false
  try { Resume-EnterpriseMigrationAfterFailure ([ref]$migrationExitCode) } catch { $failedResume = $_.Exception.Message -eq 'Enterprise database migration failed after resuming the interrupted local migration.' }
  Assert-True ($failedResume -and $script:MigrationMockCalls -eq 2) 'A failed native retry must stop without a third migration attempt.'

  Remove-Item -LiteralPath (Join-Path $migrationTestRoot 'migration-resume.status') -Force
  $script:logRoot = Join-Path $migrationTestRoot 'missing-log-directory'
  $script:MigrationMockExitCodes = @(-1073741819, 0)
  $script:MigrationMockCalls = 0
  $migrationExitCode = 0
  Invoke-EnterpriseMigration ([ref]$migrationExitCode)
  Resume-EnterpriseMigrationAfterFailure ([ref]$migrationExitCode)
  Assert-True ($script:MigrationMockCalls -eq 2 -and $migrationExitCode -eq 0) 'A diagnostic write failure must not prevent migration recovery.'

  $script:logRoot = $migrationTestRoot
  $script:MigrationMockExitCodes = @(1, 0)
  Remove-Item -LiteralPath (Join-Path $migrationTestRoot 'migration-resume.status') -Force -ErrorAction SilentlyContinue
  $script:MigrationMockCalls = 0
  $script:RepairMockCalls = 0
  $script:RepairMockResult = $true
  $migrationExitCode = 0
  Invoke-EnterpriseMigration ([ref]$migrationExitCode)
  Resume-EnterpriseMigrationAfterFailure ([ref]$migrationExitCode)
  Assert-True ($script:MigrationMockCalls -eq 2 -and $script:RepairMockCalls -eq 1 -and $migrationExitCode -eq 0) `
    'Generic migration failures must retain the original guarded bootstrap-repair path.'
  Assert-True (-not (Test-Path -LiteralPath (Join-Path $migrationTestRoot 'migration-resume.status'))) `
    'Generic migration failures must not write native-resume telemetry.'

  $script:MigrationMockExitCodes = @(1)
  $script:MigrationMockCalls = 0
  $script:RepairMockCalls = 0
  $script:RepairMockResult = $false
  $migrationExitCode = 0
  Invoke-EnterpriseMigration ([ref]$migrationExitCode)
  $genericFailure = $false
  try { Resume-EnterpriseMigrationAfterFailure ([ref]$migrationExitCode) } catch { $genericFailure = $_.Exception.Message -eq 'Enterprise database migration failed.' }
  Assert-True ($genericFailure -and $script:MigrationMockCalls -eq 1 -and $script:RepairMockCalls -eq 1) `
    'A generic migration failure without bootstrap repair must not be retried.'
} finally {
  $resolvedMigrationTestRoot = [IO.Path]::GetFullPath($migrationTestRoot).TrimEnd('\')
  $resolvedMigrationTestBase = [IO.Path]::GetFullPath($migrationTestBase).TrimEnd('\')
  if (-not $resolvedMigrationTestRoot.StartsWith($resolvedMigrationTestBase + '\test-', [StringComparison]::OrdinalIgnoreCase) -or
      (([IO.File]::GetAttributes($resolvedMigrationTestRoot) -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
    throw 'Refusing to remove an unexpected migration-resume test path.'
  }
  Remove-Item -LiteralPath (Join-Path $migrationTestRoot 'migration-resume.status') -Force -ErrorAction SilentlyContinue
  Remove-Item -LiteralPath $migrationTestRoot -Force
}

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

Assert-True ($package -match "'workbench\\tests','enterprise_portal\\tests','scripts\\tests','scripts\\dsh\\tests','docs\\verification'") 'Package test exclusions must be exact repository-root-relative paths.'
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
