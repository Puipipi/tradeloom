param(
  [string]$DataRoot = (Join-Path $env:LOCALAPPDATA 'TradeLoomEnterpriseServer'),
  [switch]$EnableHttps,
  [switch]$DisableHttps,
  [string]$ExternalHttpsUrl = '',
  [switch]$VerifyExternalHttps,
  [switch]$RecoveryInvocation,
  [switch]$RecoverDatabaseOnly,
  [switch]$ManagedGuiRetryDiagnostic,
  [switch]$EmitStartupStages,
  [switch]$StartupProgressPrepared,
  [string]$ExpectedCompanyId,
  [ref]$ExternalVerificationDiagnostic,
  [ref]$PostCommitRecoveryDiagnostic
)
$ErrorActionPreference = 'Stop'
if ($StartupProgressPrepared -and -not $EmitStartupStages) { throw 'Prepared startup progress requires progress reporting.' }
function Write-StartStartupStage([string]$Stage) {
  if ($EmitStartupStages -and $Stage -in @('postgresql', 'application', 'business-data', 'pages-access', 'web-service')) {
    [Console]::Out.WriteLine("TL_SERVER_STAGE:$Stage")
  }
}
$script:ManagedGuiRetryDiagnosticExitCode = 79
if ($null -ne $ExternalVerificationDiagnostic) { $ExternalVerificationDiagnostic.Value = $null }
if ($null -ne $PostCommitRecoveryDiagnostic) { $PostCommitRecoveryDiagnostic.Value = $null }
. (Join-Path $PSScriptRoot 'EnterpriseServerHttps.ps1')
. (Join-Path $PSScriptRoot 'EnterpriseWebProcess.ps1')

if ($RecoverDatabaseOnly -and ($EnableHttps -or $DisableHttps -or $VerifyExternalHttps)) { throw 'Database-only recovery cannot change HTTPS mode.' }
if ($EmitStartupStages -and ($EnableHttps -or $DisableHttps -or $VerifyExternalHttps -or $RecoveryInvocation)) {
  throw 'Startup progress is only available for a local start action.'
}
if ($ManagedGuiRetryDiagnostic -and ($EnableHttps -or $DisableHttps -or $VerifyExternalHttps -or $RecoveryInvocation -or $RecoverDatabaseOnly)) {
  throw 'Managed GUI retry diagnostics are only valid for ordinary server startup.'
}
if ($EnableHttps -and $DisableHttps) { throw 'Choose either -EnableHttps or -DisableHttps.' }
if ($ExternalHttpsUrl -and -not $EnableHttps) { throw 'Pass -ExternalHttpsUrl only together with -EnableHttps.' }
if ($VerifyExternalHttps -and -not $EnableHttps) { throw 'External verification requires -EnableHttps.' }
if ($ExpectedCompanyId -and (-not $VerifyExternalHttps -or $ExpectedCompanyId -cnotmatch $script:EnterpriseCompanyIdPattern)) {
  throw 'Cloudflare publishing requires an expected company identity and external verification.'
}

$root = [IO.Path]::GetFullPath($DataRoot)
$configFile = Join-Path $root 'server-config.json'
$secretsFile = Join-Path $root 'secrets\service-secrets.json'
if (-not (Test-Path -LiteralPath $configFile) -or -not (Test-Path -LiteralPath $secretsFile)) {
  throw 'Enterprise server is not installed. Run Install-EnterpriseServer.ps1 first.'
}
$originalConfiguration = Get-Content -LiteralPath $configFile -Raw -Encoding UTF8
$config = $originalConfiguration | ConvertFrom-Json
$secrets = Get-Content -LiteralPath $secretsFile -Raw | ConvertFrom-Json
$pidFile = Join-Path $root 'django.pid'

$previousHttpsEnabled = Get-EnterpriseHttpsEnabled -Configuration $config
$previousHttpsUrl = [string]$config.external_https_url
$nextHttpsEnabled = $previousHttpsEnabled
$nextHttpsUrl = $previousHttpsUrl
if ($EnableHttps) {
  if ([string]::IsNullOrEmpty($ExternalHttpsUrl)) { $ExternalHttpsUrl = $previousHttpsUrl }
  $selectedHttps = Get-EnterpriseHttpsConfiguration -ExternalHttpsUrl $ExternalHttpsUrl
  if (-not $selectedHttps.Enabled) { throw 'HTTPS mode requires -ExternalHttpsUrl or an HTTPS URL saved during installation.' }
  $nextHttpsEnabled = $true
  $nextHttpsUrl = $selectedHttps.Url
} elseif ($DisableHttps) {
  $nextHttpsEnabled = $false
}

$httpsConfiguration = if ($nextHttpsEnabled) {
  Get-EnterpriseHttpsConfiguration -ExternalHttpsUrl $nextHttpsUrl
} else {
  Get-EnterpriseHttpsConfiguration -ExternalHttpsUrl ''
}
if ($nextHttpsEnabled -and -not $httpsConfiguration.Enabled) {
  throw 'The saved HTTPS mode requires a valid ExternalHttpsUrl. Use -DisableHttps to return to local HTTP mode.'
}

$httpsSettingsChanged = ($previousHttpsEnabled -ne $nextHttpsEnabled) -or ($previousHttpsUrl -cne $nextHttpsUrl)
if ($VerifyExternalHttps -and -not $httpsSettingsChanged) { throw 'The HTTPS address is already configured.' }
if ($httpsSettingsChanged) {
  if (Test-Path -LiteralPath $pidFile) {
    $savedPid = 0
    if ([int]::TryParse((Get-Content -LiteralPath $pidFile -Raw).Trim(), [ref]$savedPid)) {
      $liveProcess = Get-CimInstance Win32_Process -Filter "ProcessId=$savedPid" -ErrorAction SilentlyContinue
      if ($liveProcess) {
        throw 'A process is live for the saved server PID; HTTPS settings were left unchanged. Verify ownership and stop this install before changing its mode or public URL.'
      }
    }
  }
  $httpPort = [int]$config.http_port
  if (Get-NetTCPConnection -State Listen -LocalPort $httpPort -ErrorAction SilentlyContinue) {
    throw "HTTP port $httpPort is listening; HTTPS settings were left unchanged. Stop the service or resolve the port owner first."
  }
  if ($EnableHttps) {
    Set-EnterpriseHttpsMode -Configuration $config -Enabled $true -ExternalHttpsUrl $nextHttpsUrl
  } else {
    Set-EnterpriseHttpsMode -Configuration $config -Enabled $false
  }
}

$httpsEnabled = $nextHttpsEnabled
if ($httpsEnabled -and -not $RecoveryInvocation -and -not $RecoverDatabaseOnly) {
  & (Join-Path $PSScriptRoot 'EnterpriseServerRecovery.ps1') -Action prepare-start -DataRoot $root
}

$python = Join-Path $config.runtime_root 'python\python.exe'
$pgBin = Join-Path $config.runtime_root 'postgresql\bin'
$pgCtl = Join-Path $pgBin 'pg_ctl.exe'
$pgData = [string]$config.postgres_data
$appRoot = [string]$config.app_root
$httpPort = [int]$config.http_port
$pgPort = [int]$config.postgres_port
$logRoot = Join-Path $root 'logs'
New-Item -ItemType Directory -Force -Path $logRoot | Out-Null
foreach ($file in @($python, $pgCtl, (Join-Path $appRoot 'manage.py'), $pgData)) {
  if (-not (Test-Path -LiteralPath $file)) { throw "Enterprise installation file is missing: $file" }
}

$allowedHosts = @('127.0.0.1', 'localhost')
if ($httpsEnabled) { $allowedHosts += $httpsConfiguration.Host }
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONPATH = Join-Path $config.runtime_root 'python-packages'
$env:DJANGO_SETTINGS_MODULE = 'config.enterprise_settings'
$env:TRADELOOM_ENTERPRISE_DATA_ROOT = $root
$env:TRADELOOM_DATA_ROOT = $root
$env:TRADELOOM_INTAKE_ROOT = Join-Path $root 'private\intake'
$env:TRADELOOM_OPERATIONS_VAULT_DIR = Join-Path $root 'operations-vault'
$env:TRADELOOM_ENTERPRISE_SECRET_KEY = [string]$secrets.django_secret_key
$env:TRADELOOM_ENTERPRISE_ALLOWED_HOSTS = ($allowedHosts | Select-Object -Unique) -join ','
$env:TRADELOOM_ENTERPRISE_BIND_HOST = '127.0.0.1'
$env:TRADELOOM_ENTERPRISE_HTTPS = if ($httpsEnabled) { '1' } else { '0' }
$env:TRADELOOM_ENTERPRISE_CSRF_TRUSTED_ORIGINS = if ($httpsEnabled) { $httpsConfiguration.Origin } else { '' }
$env:TRADELOOM_ENTERPRISE_DATABASE_ALLOW_REMOTE = '0'
$env:TRADELOOM_DB_NAME = [string]$secrets.database_name
$env:TRADELOOM_DB_USER = [string]$secrets.database_user
$env:TRADELOOM_DB_PASSWORD = [string]$secrets.database_password
$env:TRADELOOM_DB_HOST = '127.0.0.1'
$env:TRADELOOM_DB_PORT = "$pgPort"

function Ensure-EnterprisePostgres {
  $guiStartup = ($ManagedGuiRetryDiagnostic -or $StartupProgressPrepared) -and
    -not ($httpsEnabled -or $RecoverDatabaseOnly -or $RecoveryInvocation)
  $pgStatus = & $pgCtl -D $pgData status 2>$null
  $statusCode = $LASTEXITCODE
  if ($RecoverDatabaseOnly) {
    if ($statusCode -ne 3 -or (Test-Path -LiteralPath (Join-Path $pgData 'postmaster.pid')) -or
        (Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object LocalPort -eq $pgPort)) {
      throw 'Cannot establish an isolated stopped database; no process was launched.'
    }
  }
  if ($statusCode -ne 0) {
    $startup = if ($guiStartup) { Get-EnterpriseStartupSnapshot $pgPort }
    if ($(if ($startup) { $startup.Rows } else { Get-NetTCPConnection -State Listen -LocalPort $pgPort -ErrorAction SilentlyContinue })) {
      throw "PostgreSQL port $pgPort is already used by another process; no existing service was changed."
    }
    $pgCtlArgs = "-D `"$pgData`" -l `"$(Join-Path $logRoot 'postgresql.log')`" -o `"-h 127.0.0.1 -p $pgPort`" -w -t 10 start"
    $pgStart = Start-Process -FilePath $pgCtl -ArgumentList $pgCtlArgs -PassThru -WindowStyle Hidden `
      -RedirectStandardOutput (Join-Path $logRoot 'pgctl-start.log') `
      -RedirectStandardError (Join-Path $logRoot 'pgctl-start-error.log')
    $null = $pgStart.Handle # Retain the process handle so PS5.1 preserves ExitCode.
    if (-not $pgStart.WaitForExit(15000)) { throw 'The enterprise PostgreSQL startup timed out.' }
    if ($pgStart.ExitCode -ne 0) { throw 'The enterprise PostgreSQL instance did not become ready.' }
  }
  & $pgCtl -D $pgData status 2>$null | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'The private PostgreSQL process is not running; no migration was attempted.' }
  $ownedPgPid = 0
  $postmasterFile = Join-Path $pgData 'postmaster.pid'
  if (-not (Test-Path -LiteralPath $postmasterFile) -or -not [int]::TryParse((Get-Content -LiteralPath $postmasterFile -TotalCount 1), [ref]$ownedPgPid)) { throw 'Cannot verify the private PostgreSQL PID; no migration was attempted.' }
  $startup = if ($guiStartup) { Get-EnterpriseStartupSnapshot $pgPort }
  if ($startup) { $pgListeners = @($startup.Rows | Where-Object LocalAddress -eq '127.0.0.1') }
  else { $pgListeners = @(Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort $pgPort -State Listen -ErrorAction SilentlyContinue) }
  if ($ownedPgPid -le 0 -or $pgListeners.Count -ne 1 -or $pgListeners[0].OwningProcess -ne $ownedPgPid) { throw 'PostgreSQL listener ownership does not match this installation; no migration was attempted.' }
  if ($RecoverDatabaseOnly) {
    $pg = Get-CimInstance Win32_Process -Filter "ProcessId=$ownedPgPid" -ErrorAction Stop
    if (-not $pg -or $pg.ExecutablePath -ine (Join-Path $pgBin 'postgres.exe')) { throw 'Cannot confirm the recovered PostgreSQL executable.' }
    $owner = Invoke-CimMethod -InputObject $pg -MethodName GetOwnerSid -ErrorAction Stop
    $allPgListeners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object LocalPort -eq $pgPort)
    if ($owner.ReturnValue -ne 0 -or $owner.Sid -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value -or
        $allPgListeners.Count -ne 1 -or $allPgListeners[0].LocalAddress -ne '127.0.0.1' -or $allPgListeners[0].OwningProcess -ne $ownedPgPid) {
      throw 'Cannot confirm the recovered private PostgreSQL listener.'
    }
  }
}

function Repair-InterruptedEnterpriseBootstrap {
  # This is deliberately a migration-failure recovery only. Never repair a
  # database that already exists: its schema and credentials belong to it.
  $expectedPaths = @(
    @('install_root', $root),
    @('app_root', (Join-Path $root 'app')),
    @('runtime_root', (Join-Path $root 'runtime')),
    @('postgres_data', (Join-Path $root 'postgres-data'))
  )
  foreach ($pair in $expectedPaths) {
    if ([IO.Path]::GetFullPath([string]$config.($pair[0])).TrimEnd('\') -ine [IO.Path]::GetFullPath([string]$pair[1]).TrimEnd('\')) {
      throw 'Interrupted database bootstrap recovery requires the standard installation paths.'
    }
  }
  if ([string]$secrets.database_user -cne 'tradeloom_enterprise' -or [string]$secrets.database_name -cne 'tradeloom_enterprise') {
    throw 'Interrupted database bootstrap recovery requires the expected application database identity.'
  }

  $adminPasswordFile = Join-Path $root 'secrets\postgres-admin-password.txt'
  $secretDirectory = Join-Path $root 'secrets'
  if (-not (Test-Path -LiteralPath $adminPasswordFile -PathType Leaf) -or
      ((Get-Item -LiteralPath $secretDirectory -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0 -or
      ((Get-Item -LiteralPath $adminPasswordFile -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0 -or
      ((Get-Item -LiteralPath $secretsFile -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
    throw 'Interrupted database bootstrap recovery requires the protected local PostgreSQL administrator credential.'
  }
  $identitySid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
  $secretAcl = Get-Acl -LiteralPath $secretDirectory -ErrorAction Stop
  if (-not $secretAcl.AreAccessRulesProtected -or $secretAcl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $identitySid) {
    throw 'The local secret directory owner or ACL is not protected; recovery was not attempted.'
  }
  $secretRules = @($secretAcl.GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier]))
  if ($secretRules.Count -ne 1 -or $secretRules[0].IdentityReference.Value -ne $identitySid -or
      $secretRules[0].AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow -or
      ($secretRules[0].FileSystemRights -band [Security.AccessControl.FileSystemRights]::FullControl) -ne [Security.AccessControl.FileSystemRights]::FullControl) {
    throw 'The local secret directory ACL is not limited to the current installation account; recovery was not attempted.'
  }
  foreach ($secretFile in @($adminPasswordFile, $secretsFile)) {
    $fileAcl = Get-Acl -LiteralPath $secretFile -ErrorAction Stop
    $inheritedFileRules = @($fileAcl.GetAccessRules($false, $true, [Security.Principal.SecurityIdentifier]))
    $explicitFileRules = @($fileAcl.GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier]))
    if ($fileAcl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $identitySid -or
        $fileAcl.AreAccessRulesProtected -or $explicitFileRules.Count -ne 0 -or $inheritedFileRules.Count -ne 1 -or
        $inheritedFileRules[0].IdentityReference.Value -ne $identitySid -or
        $inheritedFileRules[0].AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow -or
        ($inheritedFileRules[0].FileSystemRights -band [Security.AccessControl.FileSystemRights]::FullControl) -ne [Security.AccessControl.FileSystemRights]::FullControl) {
      throw 'A local bootstrap credential file has an unexpected owner or ACL; recovery was not attempted.'
    }
  }

  $postmasterFile = Join-Path $pgData 'postmaster.pid'
  $serverPid = 0
  if (-not [int]::TryParse((Get-Content -LiteralPath $postmasterFile -TotalCount 1), [ref]$serverPid) -or $serverPid -le 0) {
    throw 'Cannot verify the local PostgreSQL owner; interrupted bootstrap recovery was not attempted.'
  }
  $postmasterLines = @(Get-Content -LiteralPath $postmasterFile -TotalCount 2)
  if ($postmasterLines.Count -lt 2 -or [IO.Path]::GetFullPath([string]$postmasterLines[1]).TrimEnd('\') -ine [IO.Path]::GetFullPath($pgData).TrimEnd('\')) {
    throw 'The PostgreSQL process data directory does not match this installation; recovery was not attempted.'
  }
  $serverProcess = Get-CimInstance Win32_Process -Filter "ProcessId=$serverPid" -ErrorAction Stop
  $owner = if ($serverProcess) { Invoke-CimMethod -InputObject $serverProcess -MethodName GetOwnerSid -ErrorAction Stop }
  $listeners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object LocalPort -eq $pgPort)
  if (-not $serverProcess -or $serverProcess.ExecutablePath -ine (Join-Path $pgBin 'postgres.exe') -or
      $owner.ReturnValue -ne 0 -or $owner.Sid -ne $identitySid -or $listeners.Count -ne 1 -or
      $listeners[0].LocalAddress -ne '127.0.0.1' -or $listeners[0].OwningProcess -ne $serverPid) {
    throw 'The PostgreSQL listener is not the owned local installation; interrupted bootstrap recovery was not attempted.'
  }

  $lockPath = Join-Path $root 'logs\bootstrap-recovery.lock'
  $lock = $null
  try { $lock = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None) }
  catch { throw 'Another database bootstrap recovery is active; no database change was made.' }
  try {
    $psql = Join-Path $pgBin 'psql.exe'
    $savedEnvironment = @{}
    foreach ($name in @('PGPASSWORD', 'PGCONNECT_TIMEOUT', 'PGOPTIONS', 'TRADELOOM_BOOTSTRAP_DB_PASSWORD')) { $savedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }
    $env:PGPASSWORD = [string](Get-Content -LiteralPath $adminPasswordFile -Raw -Encoding ASCII).Trim()
    $env:PGCONNECT_TIMEOUT = '5'
    $env:PGOPTIONS = '-c statement_timeout=5000'
    $env:TRADELOOM_BOOTSTRAP_DB_PASSWORD = [string]$secrets.database_password
    try {
      $state = @(& $psql -X -w -q -A -t -h 127.0.0.1 -p "$pgPort" -U postgres -d postgres -c "SELECT CASE WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname='tradeloom_enterprise') THEN 't' ELSE 'f' END || '|' || CASE WHEN EXISTS (SELECT 1 FROM pg_database WHERE datname='tradeloom_enterprise') THEN 't' ELSE 'f' END" 2>$null)
      if ($LASTEXITCODE -ne 0 -or $state.Count -ne 1) { throw 'Protected local PostgreSQL credentials could not verify the interrupted bootstrap state.' }
      $stateText = ([string]$state[0]).Trim()
      if ($stateText -eq 't|t' -or $stateText -eq 'f|t') { return $false }
      if ($stateText -eq 'f|f') {
        $roleSql = @("\getenv bootstrap_password TRADELOOM_BOOTSTRAP_DB_PASSWORD", "CREATE ROLE tradeloom_enterprise LOGIN PASSWORD :'bootstrap_password';") -join "`n"
        $roleSql | & $psql -X -w -q -v ON_ERROR_STOP=1 -h 127.0.0.1 -p "$pgPort" -U postgres -d postgres 2>$null | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'The private PostgreSQL role could not be created; no existing role was changed.' }
        $stateText = 't|f'
      }
      if ($stateText -eq 't|f') {
        $env:PGPASSWORD = [string]$secrets.database_password
        $roleCheck = @(& $psql -X -w -q -A -t -h 127.0.0.1 -p "$pgPort" -U tradeloom_enterprise -d postgres -c 'SELECT current_user' 2>$null)
        if ($LASTEXITCODE -ne 0 -or $roleCheck.Count -ne 1 -or ([string]$roleCheck[0]).Trim() -cne 'tradeloom_enterprise') {
          throw 'The existing application role did not authenticate with the saved application credential; no database change was made.'
        }
        $env:PGPASSWORD = [string](Get-Content -LiteralPath $adminPasswordFile -Raw -Encoding ASCII).Trim()
        & $psql -X -w -q -v ON_ERROR_STOP=1 -h 127.0.0.1 -p "$pgPort" -U postgres -d postgres -c 'CREATE DATABASE tradeloom_enterprise OWNER tradeloom_enterprise' 2>$null | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'The missing private application database could not be created; no existing database was changed.' }
        return $true
      }
      throw 'The private PostgreSQL state did not match a supported interrupted-bootstrap state; no database change was made.'
    } finally {
      foreach ($name in $savedEnvironment.Keys) {
        if ($null -eq $savedEnvironment[$name]) { Remove-Item "Env:$name" -ErrorAction SilentlyContinue }
        else { [Environment]::SetEnvironmentVariable($name, [string]$savedEnvironment[$name], 'Process') }
      }
    }
  } finally { if ($lock) { $lock.Dispose() } }
}

function Invoke-EnterpriseMigration([ref]$ExitCode) {
  $previousErrorActionPreference = $ErrorActionPreference
  try {
    # Windows PowerShell 5.1 promotes native stderr to terminating errors
    # under Stop. Capture it locally so the process exit code remains reliable
    # and traceback text cannot escape through the GUI backend's redirection.
    $ErrorActionPreference = 'Continue'
    $nativeOutput = @(& $python -B manage.py migrate --noinput 2>&1)
    $ExitCode.Value = $LASTEXITCODE
    foreach ($item in $nativeOutput) {
      if ($item -isnot [Management.Automation.ErrorRecord]) { Write-Output $item }
    }
  } finally {
    $ErrorActionPreference = $previousErrorActionPreference
  }
}

function Invoke-EnterpriseIntakeAndMigration([ref]$ExitCode, [ref]$MigrationPhaseStarted) {
  $marker = 'TL_ENTERPRISE_STARTUP_PHASE:MIGRATION'
  $previousErrorActionPreference = $ErrorActionPreference
  try {
    # Capture native stderr locally so PS5.1 preserves the process exit code and
    # startup errors remain fixed, sanitized messages at the caller boundary.
    $ErrorActionPreference = 'Continue'
    $nativeOutput = @(& $python -B manage.py prepare_enterprise_intake_and_migrate 2>&1)
    $ExitCode.Value = $LASTEXITCODE
    $markers = @($nativeOutput | Where-Object { $_ -isnot [Management.Automation.ErrorRecord] -and [string]$_ -ceq $marker })
    $MigrationPhaseStarted.Value = $markers.Count -eq 1
    foreach ($item in $nativeOutput) {
      if ($item -isnot [Management.Automation.ErrorRecord] -and [string]$item -cne $marker) { Write-Output $item }
    }
  } finally {
    $ErrorActionPreference = $previousErrorActionPreference
  }
}

function Invoke-EnterprisePreparation([ref]$ExitCode, [ref]$PagesReady) {
  $previousErrorActionPreference = $ErrorActionPreference
  $migrationCount = 0
  $pagesCount = 0
  $outOfOrder = $false
  try {
    # Stream the progress boundary while collectstatic is running, not after it exits.
    # PS5.1 wraps native stderr in ErrorRecord. Never send it to the GUI.
    $ErrorActionPreference = 'Continue'
    & $python -B manage.py prepare_enterprise_startup 2>&1 | ForEach-Object {
      if ($_ -isnot [Management.Automation.ErrorRecord]) {
        if ([string]$_ -ceq 'TL_ENTERPRISE_STARTUP_PHASE:MIGRATION') {
          $migrationCount++
        } elseif ([string]$_ -ceq 'TL_ENTERPRISE_STARTUP_PHASE:PAGES') {
          $pagesCount++
          if ($migrationCount -ne 1) { $outOfOrder = $true }
          if (-not $outOfOrder -and $pagesCount -eq 1) { Write-StartStartupStage 'pages-access' }
        } else { Write-Output $_ }
      }
    }
    $ExitCode.Value = $LASTEXITCODE
  } finally { $ErrorActionPreference = $previousErrorActionPreference }
  if ($migrationCount -ne 1 -or $outOfOrder -or $pagesCount -gt 1) {
    throw 'Enterprise private workbook storage initialization or startup sequence failed.'
  }
  if ($pagesCount -eq 0) {
    if ($ExitCode.Value -eq 0) { throw 'Enterprise page setup did not start.' }
    # A migration failure uses the existing recovery, then prepares pages separately.
    return
  }
  Assert-EnterprisePagesPrepared $ExitCode.Value
  $PagesReady.Value = $true
}

function Assert-EnterprisePagesPrepared([int]$Code) {
  if ($Code -eq 31) { throw 'Enterprise static asset collection failed.' }
  if ($Code -eq 32) { throw 'Enterprise group setup failed.' }
  if ($Code -ne 0) { throw 'Enterprise static asset collection or group setup failed.' }
}

function Test-NativeAccessViolationExitCode([object]$ExitCode) {
  $numericExitCode = 0L
  if (-not [long]::TryParse([string]$ExitCode, [ref]$numericExitCode)) { return $false }
  return $numericExitCode -eq -1073741819L -or $numericExitCode -eq 3221225477L
}

function Write-MigrationResumeOutcome([string]$Outcome) {
  try {
    $outcomePath = Join-Path $logRoot 'migration-resume.status'
    if ((Test-Path -LiteralPath $outcomePath) -and
        ((Get-Item -LiteralPath $outcomePath -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) { return }
    $status = [ordered]@{
      schema = 1
      event = 'native_migration_resume'
      outcome = $Outcome
      observedAtUtc = [DateTime]::UtcNow.ToString('o')
    }
    [IO.File]::WriteAllText($outcomePath, ($status | ConvertTo-Json -Compress), [Text.UTF8Encoding]::new($false))
  } catch {
    # This diagnostic is best effort and must never prevent local recovery.
  }
}

function Resume-EnterpriseMigrationAfterFailure([ref]$ExitCode) {
  if (Test-NativeAccessViolationExitCode $ExitCode.Value) {
    # Reuse this private DB: Django skips committed migrations and PostgreSQL rolls back the interrupted transaction.
    $retryExitCode = 0
    Invoke-EnterpriseMigration ([ref]$retryExitCode)
    $ExitCode.Value = $retryExitCode
    $outcome = if ($retryExitCode -eq 0) { 'retry_succeeded' } else { 'retry_failed' }
    Write-MigrationResumeOutcome $outcome
    if ($retryExitCode -ne 0) { throw 'Enterprise database migration failed after resuming the interrupted local migration.' }
    return
  }

  if (Repair-InterruptedEnterpriseBootstrap) {
    Invoke-EnterpriseMigration $ExitCode
    if ($ExitCode.Value -ne 0) { throw 'Enterprise database migration failed after resuming the interrupted local bootstrap.' }
  } else {
    throw 'Enterprise database migration failed.'
  }
}

function Assert-RecoveryWeb($ExpectedProcess) {
  $currentPid = (Get-Content -LiteralPath $pidFile -Raw).Trim()
  if ($currentPid -cne [string]$ExpectedProcess.ProcessId) { throw 'The saved web PID changed.' }
  $current = Get-CimInstance Win32_Process -Filter "ProcessId=$currentPid" -ErrorAction Stop
  if (-not $current -or $current.CreationDate -ne $ExpectedProcess.CreationDate -or
      (Get-EnterpriseWebProcessKind $current $python $appRoot $httpPort) -ne 'waitress') { throw 'Cannot confirm the existing Waitress identity.' }
  $owner = Invoke-CimMethod -InputObject $current -MethodName GetOwnerSid -ErrorAction Stop
  $listeners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object LocalPort -eq $httpPort)
  if ($owner.ReturnValue -ne 0 -or $owner.Sid -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value -or
      $listeners.Count -ne 1 -or $listeners[0].LocalAddress -ne '127.0.0.1' -or $listeners[0].OwningProcess -ne $current.ProcessId) {
    throw 'Cannot confirm the existing loopback web listener and owner.'
  }
}

function Enable-EnterpriseServerRecovery {
  try {
    & (Join-Path $PSScriptRoot 'EnterpriseServerRecovery.ps1') -Action enable -DataRoot $root
  } catch {
    if ($ExpectedCompanyId -and $VerifyExternalHttps -and $null -ne $PostCommitRecoveryDiagnostic) {
      $PostCommitRecoveryDiagnostic.Value = 'windows-login-recovery-enable-failed'
    }
    if ($ManagedGuiRetryDiagnostic) {
      # Exit 79 is reserved for a supervised ordinary GUI start; child output is intentionally discarded.
      exit $script:ManagedGuiRetryDiagnosticExitCode
    }
    throw
  }
}

if ($RecoverDatabaseOnly) {
  if ([string]$config.http_port -notmatch '^[0-9]{4,5}$' -or [string]$config.postgres_port -notmatch '^[0-9]{4,5}$' -or
      $httpPort -lt 1024 -or $httpPort -gt 65535 -or $pgPort -lt 1024 -or $pgPort -gt 65535 -or $pgPort -eq $httpPort) {
    throw 'Database-only recovery requires distinct installation ports between 1024 and 65535.'
  }
  foreach ($pair in @(@('install_root',$root), @('app_root',(Join-Path $root 'app')), @('runtime_root',(Join-Path $root 'runtime')), @('postgres_data',(Join-Path $root 'postgres-data')))) {
    if ([IO.Path]::GetFullPath([string]$config.($pair[0])).TrimEnd('\') -ine $pair[1].TrimEnd('\')) { throw 'Unexpected recovery configuration path.' }
  }
  $savedPid = 0
  if (-not [int]::TryParse((Get-Content -LiteralPath $pidFile -Raw).Trim(), [ref]$savedPid) -or $savedPid -le 0) { throw 'Missing recovery web PID.' }
  $existing = Get-CimInstance Win32_Process -Filter "ProcessId=$savedPid" -ErrorAction Stop
  if (-not $existing) { throw 'The web service is no longer running.' }
  Assert-RecoveryWeb $existing
  if (-not $StartupProgressPrepared) { Write-StartStartupStage 'postgresql' }
  Ensure-EnterprisePostgres
  Assert-RecoveryWeb $existing
  if (-not (Test-EnterpriseServerHealthMode -Port $httpPort -HttpsEnabled $httpsEnabled -PublicAuthority $httpsConfiguration.Authority)) {
    throw 'The existing web service did not recover in its configured HTTP/HTTPS mode.'
  }
  if ($httpsEnabled -and -not $RecoveryInvocation) {
    & (Join-Path $PSScriptRoot 'EnterpriseServerRecovery.ps1') -Action prepare-start -DataRoot $root
    & (Join-Path $PSScriptRoot 'CloudflareConnector.ps1') -Action start -DataRoot $root -Target $httpsConfiguration.Origin | Out-Null
    & (Join-Path $PSScriptRoot 'EnterpriseServerRecovery.ps1') -Action enable -DataRoot $root
  }
  return
}

if (Test-Path -LiteralPath $pidFile) {
  $marker = Get-Item -LiteralPath $pidFile -Force
  $savedPid = 0
  if ([int]::TryParse((Get-Content -LiteralPath $pidFile -Raw).Trim(), [ref]$savedPid)) {
    $existing = Get-CimInstance Win32_Process -Filter "ProcessId=$savedPid" -ErrorAction SilentlyContinue
    if ($existing) {
      $kind = Get-EnterpriseWebProcessKind $existing $python $appRoot $httpPort
      if (-not $kind -and -not (Test-EnterpriseStaleWebPid $existing $marker $savedPid $root $config)) {
        throw 'Saved server PID belongs to another process; it was left untouched.'
      }
      if ($kind -eq 'legacy') { throw 'Stop the previous enterprise web service before starting the updated Waitress service.' }
      if ($kind -and (Test-EnterpriseServerHealthMode -Port $httpPort -HttpsEnabled $httpsEnabled -PublicAuthority $httpsConfiguration.Authority)) {
        if ($httpsEnabled) {
          $connectorAction = if ($RecoveryInvocation) { 'recovery-start' } else { 'start' }
          & (Join-Path $PSScriptRoot 'CloudflareConnector.ps1') -Action $connectorAction -DataRoot $root -Target $httpsConfiguration.Origin | Out-Null
        }
        if ($httpsEnabled -and -not $RecoveryInvocation) {
          Enable-EnterpriseServerRecovery
        }
        if ($httpsEnabled) { Write-Host "Enterprise server is already running for HTTPS origin $($httpsConfiguration.Origin)" }
        else { Write-Host "Enterprise server is already running at http://127.0.0.1:$httpPort/enterprise/" }
        return
      }
      if ($kind) { throw 'The owned server process is unhealthy or running with a different HTTP/HTTPS mode; stop it before changing modes.' }
    }
  }
  Remove-Item -LiteralPath $pidFile -Force
}

if (-not $StartupProgressPrepared) { Write-StartStartupStage 'postgresql' }
Ensure-EnterprisePostgres

if (-not $StartupProgressPrepared) { Write-StartStartupStage 'application' }
Push-Location $appRoot
try {
  & $python -B -c 'import waitress, whitenoise'
  if ($LASTEXITCODE -ne 0) { throw 'Enterprise Waitress or WhiteNoise runtime dependency is missing.' }
  $migrationExitCode = 0
  $migrationPhaseStarted = $false
  Write-StartStartupStage 'business-data'
  $combinedIntakeMigration = Join-Path $appRoot 'enterprise_portal\management\commands\prepare_enterprise_intake_and_migrate.py'
  $pagesReady = $false
  $desktopPreparation = Join-Path $appRoot 'enterprise_portal\management\commands\prepare_enterprise_startup.py'
  if ($EmitStartupStages -and -not $httpsEnabled -and (Test-Path -LiteralPath $desktopPreparation -PathType Leaf)) {
    Invoke-EnterprisePreparation ([ref]$migrationExitCode) ([ref]$pagesReady)
  } elseif (Test-Path -LiteralPath $combinedIntakeMigration -PathType Leaf) {
    Invoke-EnterpriseIntakeAndMigration ([ref]$migrationExitCode) ([ref]$migrationPhaseStarted)
    if (-not $migrationPhaseStarted) { throw 'Enterprise private workbook storage initialization failed.' }
  } else {
    # Older app roots keep their original separate commands and failure behavior.
    # Storage validation still runs here; defer full Django checks to group preparation.
    & $python -B manage.py prepare_enterprise_intake --skip-checks
    if ($LASTEXITCODE -ne 0) { throw 'Enterprise private workbook storage initialization failed.' }
    Invoke-EnterpriseMigration ([ref]$migrationExitCode)
  }
  if ($migrationExitCode -ne 0) {
    Resume-EnterpriseMigrationAfterFailure ([ref]$migrationExitCode)
  }
  if (-not $pagesReady) {
    Write-StartStartupStage 'pages-access'
    $combinedStartupCommand = Join-Path $appRoot 'enterprise_portal\management\commands\prepare_enterprise_assets_and_groups.py'
    if (Test-Path -LiteralPath $combinedStartupCommand -PathType Leaf) {
      $previousErrorActionPreference = $ErrorActionPreference
      try {
        # Capture PS5.1 native stderr locally so `$LASTEXITCODE` remains reliable
        # and raw command errors do not escape into GUI status output.
        $ErrorActionPreference = 'Continue'
        $startupOutput = @(& $python -B manage.py prepare_enterprise_assets_and_groups 2>&1)
        $startupExitCode = $LASTEXITCODE
        foreach ($item in $startupOutput) {
          if ($item -isnot [Management.Automation.ErrorRecord]) { Write-Output $item }
        }
      } finally { $ErrorActionPreference = $previousErrorActionPreference }
      Assert-EnterprisePagesPrepared $startupExitCode
    } else {
      # A launcher-only package update may reuse an older app_root. Keep its
      # original commands until the application files are upgraded together.
      & $python -B manage.py collectstatic --noinput
      if ($LASTEXITCODE -ne 0) { throw 'Enterprise static asset collection failed.' }
      & $python -B manage.py configure_enterprise_groups
      if ($LASTEXITCODE -ne 0) { throw 'Enterprise group setup failed.' }
    }
  }
} finally { Pop-Location }

# Recheck after migrations; earlier checks can precede another installation.
if (@(Get-EnterpriseHttpListeners $httpPort).Count -ne 0) {
  throw 'HTTP port became occupied during startup. The other service was left untouched.'
}
$manageScript = '"' + (Join-Path $appRoot 'manage.py') + '"'
$arguments = @('-B', $manageScript, 'serve_enterprise', "127.0.0.1:$httpPort")
$server = $null
$activationKey = ''
$managedCloudflare = $false
try {
  if ($VerifyExternalHttps) {
    $keyBytes = [byte[]]::new(32)
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($keyBytes) } finally { $rng.Dispose() }
    $activationKey = [BitConverter]::ToString($keyBytes).Replace('-', '').ToLowerInvariant()
    [Array]::Clear($keyBytes, 0, $keyBytes.Length)
  }
  $savedActivationKey = $env:TRADELOOM_HTTPS_ACTIVATION_KEY
  $savedActivationDeadline = $env:TRADELOOM_HTTPS_ACTIVATION_DEADLINE
  try {
    $env:TRADELOOM_HTTPS_ACTIVATION_KEY = $activationKey
    $env:TRADELOOM_HTTPS_ACTIVATION_DEADLINE = if ($activationKey) { [string][DateTimeOffset]::UtcNow.AddMinutes(2).ToUnixTimeSeconds() }
    Write-StartStartupStage 'web-service'
    $server = Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory $appRoot -WindowStyle Hidden -PassThru `
      -RedirectStandardOutput (Join-Path $logRoot 'django-server.log') `
      -RedirectStandardError (Join-Path $logRoot 'django-server-error.log')
  } finally {
    $env:TRADELOOM_HTTPS_ACTIVATION_KEY = $savedActivationKey
    $env:TRADELOOM_HTTPS_ACTIVATION_DEADLINE = $savedActivationDeadline
  }
  $server.Id | Set-Content -LiteralPath $pidFile -Encoding ASCII

  $healthy = $false
  for ($attempt = 0; $attempt -lt 40; $attempt++) {
    if ($server.HasExited) { break }
    $bound = @(Get-EnterpriseHttpListeners $httpPort)
    if ($bound.Count -eq 0) { Start-Sleep -Milliseconds 250; continue }
    if ($bound.Count -ne 1 -or $bound[0].LocalAddress -ne '127.0.0.1' -or $bound[0].OwningProcess -ne $server.Id) {
      throw 'HTTP listener ownership changed during startup.'
    }
    if (Test-EnterpriseServerHealthMode -Port $httpPort -HttpsEnabled $httpsEnabled -PublicAuthority $httpsConfiguration.Authority) {
      $healthy = $true
      break
    }
    Start-Sleep -Milliseconds 250
  }
  if (-not $healthy) { throw 'The enterprise web service did not become healthy in the configured HTTP/HTTPS mode; inspect the private logs folder.' }
  if ($httpsEnabled) {
    $connectorAction = if ($RecoveryInvocation) { 'recovery-start' } else { 'start' }
    $managedCloudflare = & (Join-Path $PSScriptRoot 'CloudflareConnector.ps1') -Action $connectorAction -DataRoot $root -Target $httpsConfiguration.Origin
  }
  if ($ExpectedCompanyId -and -not $managedCloudflare) { throw 'The expected Cloudflare connector is not ready for this origin.' }
  if ($VerifyExternalHttps -and $managedCloudflare -and -not $ExpectedCompanyId) {
    throw 'Use the Cloudflare publishing workflow to verify this staged Cloudflare address.'
  }
  # Keep the existing console target until the new mode is healthy and owned by this process.
  if ($httpsSettingsChanged) {
    if ($VerifyExternalHttps) {
      $attempts = if ($managedCloudflare) { 4 } else { 1 }
      $confirmed = $false
      $attemptDiagnostic = $null
      $diagnosticOptions = @{}
      if ($null -ne $ExternalVerificationDiagnostic) {
        $ExternalVerificationDiagnostic.Value = $null
        $diagnosticOptions.Diagnostic = [ref]$attemptDiagnostic
      }
      for ($attempt = 0; $attempt -lt $attempts; $attempt++) {
        if ($attempt) { Start-Sleep -Seconds 2 }
        if (Confirm-EnterpriseHttpsActivation -Origin $httpsConfiguration.Origin -Key $activationKey -ExpectedCompanyId $ExpectedCompanyId @diagnosticOptions) {
          $confirmed = $true
          break
        }
      }
      if (-not $confirmed) {
        if ($null -ne $ExternalVerificationDiagnostic) { $ExternalVerificationDiagnostic.Value = $attemptDiagnostic }
        throw 'The external HTTPS address did not prove it reaches this installation over trusted TLS.'
      }
    }
    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $httpPort -ErrorAction SilentlyContinue)
    if ($server.HasExited -or $listeners.Count -ne 1 -or $listeners[0].LocalAddress -ne '127.0.0.1' -or
        $listeners[0].OwningProcess -ne $server.Id) {
      throw 'The tested HTTP listener does not belong to this startup; the saved connection settings were left unchanged.'
    }
    if ((Get-Content -LiteralPath $configFile -Raw -Encoding UTF8) -cne $originalConfiguration) {
      throw 'Server configuration changed during startup; the saved connection settings were left unchanged.'
    }
    $pendingConfiguration = "$configFile." + [guid]::NewGuid().ToString('N') + '.tmp'
    try {
      $config | ConvertTo-Json -Depth 100 | Set-Content -LiteralPath $pendingConfiguration -Encoding UTF8
      [IO.File]::Replace($pendingConfiguration, $configFile, [NullString]::Value)
    } finally {
      Remove-Item -LiteralPath $pendingConfiguration -Force -ErrorAction SilentlyContinue
    }
  }
} catch {
  if (($httpsSettingsChanged -or -not $healthy) -and $null -ne $server) {
    if ($managedCloudflare) {
      try {
        & (Join-Path $PSScriptRoot 'CloudflareConnector.ps1') -Action stop -DataRoot $root
      } catch { Write-Warning 'Could not stop the attempted private connector.' }
    }
    try {
      if (-not $server.HasExited) {
        $server.Kill()
        if (-not $server.WaitForExit(5000)) { throw 'The attempted web startup did not exit.' }
      }
      if ((Test-Path -LiteralPath $pidFile) -and (Get-Content -LiteralPath $pidFile -Raw).Trim() -eq [string]$server.Id) {
        Remove-Item -LiteralPath $pidFile -Force
      }
    } catch {
      Write-Warning 'Could not clean up the attempted web startup. Verify the saved PID and stop the installation before retrying.'
    }
  }
  throw
}
if ($httpsEnabled -and -not $RecoveryInvocation) {
  Enable-EnterpriseServerRecovery
}
if ($httpsEnabled) {
  Write-Host "Enterprise server is ready for HTTPS reverse proxy at http://127.0.0.1:$httpPort/ (PID $($server.Id))."
  Write-Host "HTTPS origin: $($httpsConfiguration.Origin)"
  Write-Host "Client server address: $($httpsConfiguration.Origin)"
  Write-Host 'Configure the trusted loopback reverse proxy to preserve Host and set X-Forwarded-Proto: https.'
} else {
  Write-Host "Enterprise server is ready at http://127.0.0.1:$httpPort/enterprise/ (PID $($server.Id))."
  if ($config.external_https_url) { Write-Host "Saved HTTPS handoff value: $($config.external_https_url) (HTTPS mode is disabled)." }
}
