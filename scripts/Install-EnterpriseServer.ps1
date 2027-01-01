param(
  [string]$RuntimeSource,
  [string]$DataRoot = (Join-Path $env:LOCALAPPDATA 'TradeLoomEnterpriseServer'),
  [int]$Port = 27417,
  [string]$ExternalHttpsUrl = '',
  [int]$PostgresPort = 56427,
  [switch]$DeferAdministratorSetup,
  [switch]$SelectAvailablePorts,
  [switch]$EmitStartupStages
)
$ErrorActionPreference = 'Stop'
function Write-InstallStartupStage([string]$Stage) {
  if ($EmitStartupStages -and $Stage -cin @('runtime-packages', 'runtime-database', 'postgresql', 'application')) {
    [Console]::Out.WriteLine("TL_SERVER_STAGE:$Stage")
  }
}
. (Join-Path $PSScriptRoot 'EnterpriseServerHttps.ps1')

function New-RandomHex([int]$Length) {
  $bytes = New-Object byte[] $Length
  $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
  try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
  return ([BitConverter]::ToString($bytes)).Replace('-', '').ToLowerInvariant()
}

function Resolve-Runtime([string]$Source) {
  if (-not $Source) {
    $default = Join-Path $PSScriptRoot '..\enterprise-runtime-bundle'
    if (Test-Path -LiteralPath $default) { $Source = $default }
  }
  if (-not $Source) {
    Add-Type -AssemblyName System.Windows.Forms
    $picker = New-Object System.Windows.Forms.FolderBrowserDialog
    $picker.Description = 'Select a trusted TradeLoom Windows resources folder or prepared server runtime bundle.'
    $picker.ShowNewFolderButton = $false
    if ($picker.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { throw 'Runtime selection was cancelled.' }
    $Source = $picker.SelectedPath
  }
  $Source = (Resolve-Path -LiteralPath $Source).Path

  $resourcesPython = Join-Path $Source 'runtime\primary-runtime\dependencies\python'
  $resourcesPackages = Join-Path $Source 'tradeloom\python-packages'
  $resourcesPostgres = Join-Path $Source 'tradeloom\postgresql\pgsql'
  if (Test-Path -LiteralPath (Join-Path $resourcesPython 'python.exe')) {
    return @{ Python = $resourcesPython; Packages = $resourcesPackages; Postgres = $resourcesPostgres }
  }

  $bundlePython = Join-Path $Source 'python'
  $bundlePackages = Join-Path $Source 'python-packages'
  $bundlePostgres = Join-Path $Source 'postgresql'
  if (Test-Path -LiteralPath (Join-Path $bundlePython 'python.exe')) {
    return @{ Python = $bundlePython; Packages = $bundlePackages; Postgres = $bundlePostgres }
  }
  throw 'Runtime source must contain Python, Django python-packages, and PostgreSQL 17 binaries.'
}

function Protect-UserData([string]$Path) {
  $identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
  & icacls.exe $Path /inheritance:r /grant:r "${identity}:(OI)(CI)F" | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'Could not restrict the enterprise data folder ACL.' }
}

function Invoke-Checked([string]$Executable, [string[]]$Arguments, [string]$Failure) {
  & $Executable @Arguments
  if ($LASTEXITCODE -ne 0) { throw $Failure }
}

function Test-PlainDirectoryTree([string]$Root) {
  try {
    $rootPath = [IO.Path]::GetFullPath($Root).TrimEnd('\')
    if (-not [IO.Directory]::Exists($rootPath)) { return $false }
    if (([IO.File]::GetAttributes($rootPath) -band [IO.FileAttributes]::ReparsePoint) -ne 0) { return $false }

    $pending = New-Object System.Collections.Stack
    $pending.Push($rootPath)
    while ($pending.Count -gt 0) {
      $directory = $pending.Pop()
      foreach ($entry in [IO.Directory]::GetFileSystemEntries($directory)) {
        $attributes = [IO.File]::GetAttributes($entry)
        if (($attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { return $false }
        if (($attributes -band [IO.FileAttributes]::Directory) -ne 0) { $pending.Push($entry) }
      }
    }
    return $true
  } catch {
    return $false
  }
}

function Write-InstallCopyTiming([string]$Stage, [string]$Strategy, [Diagnostics.Stopwatch]$Elapsed, [string]$Outcome) {
  $timingPath = $env:TRADELOOM_INSTALL_TIMING_PATH
  if (-not $timingPath) { return }
  if ($Stage -notin @('python', 'python-packages', 'postgresql') -or $Strategy -notin @('Robocopy', 'Copy-Item') -or $Outcome -notin @('success', 'failure')) {
    Write-Warning 'Could not write optional runtime copy timing for the stage.'
    return
  }
  $line = '{0},{1},{2},{3}' -f $Stage, $Strategy, $Elapsed.ElapsedMilliseconds, $Outcome
  try {
    [IO.File]::AppendAllText($timingPath, $line + [Environment]::NewLine, [Text.Encoding]::UTF8)
  } catch {
    Write-Warning "Could not write optional runtime copy timing for stage '$Stage'."
  }
}

function Copy-BundledRuntimeDirectory([string]$Source, [string]$Destination, [string]$RuntimeRoot,
    [string]$BundleRoot, [string]$Entry, [ref]$Strategy) {
  $copyMap = @{
    'python' = @{ Destination = 'python'; Required = @('python.exe') }
    'python-packages' = @{ Destination = 'python-packages'; Required = @('django\__init__.py', 'psycopg\__init__.py', 'waitress\__init__.py', 'whitenoise\__init__.py') }
    'postgresql' = @{ Destination = 'postgresql'; Required = @('bin\initdb.exe', 'bin\pg_ctl.exe', 'bin\psql.exe') }
  }
  if (-not $copyMap.ContainsKey($Entry)) { return $false }
  $map = $copyMap[$Entry]
  try {
    if (-not (Test-Path -LiteralPath $BundleRoot -PathType Container)) { return $false }
    $bundleAttributes = [IO.File]::GetAttributes($BundleRoot)
    if (($bundleAttributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { return $false }
    $expectedSource = [IO.Path]::GetFullPath((Join-Path $BundleRoot $Entry))
    $sourcePath = [IO.Path]::GetFullPath($Source)
    if (-not $sourcePath.Equals($expectedSource, [StringComparison]::OrdinalIgnoreCase)) { return $false }

    $runtimePath = [IO.Path]::GetFullPath($RuntimeRoot).TrimEnd('\')
    $destinationPath = [IO.Path]::GetFullPath($Destination).TrimEnd('\')
    $expectedDestination = [IO.Path]::Combine($runtimePath, $map.Destination)
    if (-not $destinationPath.Equals($expectedDestination, [StringComparison]::OrdinalIgnoreCase)) { return $false }
    $installRoot = [IO.Directory]::GetParent($runtimePath).FullName
    if (-not [IO.Directory]::Exists($runtimePath)) { return $false }
    $runtimeAttributes = [IO.File]::GetAttributes($runtimePath)
    $installAttributes = [IO.File]::GetAttributes($installRoot)
    if ((($runtimeAttributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) -or (($installAttributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) -or (Test-Path -LiteralPath $destinationPath)) { return $false }

    # Use the measured parallel copy only for allowlisted official bundle trees; custom layouts keep Copy-Item behavior.
    if (-not (Test-PlainDirectoryTree $sourcePath)) { return $false }
    foreach ($requiredFile in $map.Required) {
      if (-not (Test-Path -LiteralPath (Join-Path $sourcePath $requiredFile) -PathType Leaf)) { return $false }
    }
    $robocopy = Join-Path ([Environment]::SystemDirectory) 'robocopy.exe'
    if (-not (Test-Path -LiteralPath $robocopy -PathType Leaf)) { return $false }
  } catch {
    return $false
  }

  $arguments = '"{0}" "{1}" /E /COPY:DAT /DCOPY:DA /MT:8 /XJ /R:1 /W:1 /NFL /NDL /NJH /NJS /NP /NS /NC' -f $sourcePath, $destinationPath
  $startInfo = New-Object Diagnostics.ProcessStartInfo
  $startInfo.FileName = $robocopy
  $startInfo.Arguments = $arguments
  $startInfo.UseShellExecute = $false
  $startInfo.CreateNoWindow = $true
  $process = New-Object Diagnostics.Process
  $process.StartInfo = $startInfo
  try {
    $Strategy.Value = 'Robocopy'
    if (-not $process.Start()) { throw 'Windows file copy could not start.' }
    $process.WaitForExit()
    $copyExitCode = $process.ExitCode
  } finally {
    $process.Dispose()
  }

  # Robocopy 0/1 are success; after dispatch, any other result must fail without a partial-copy fallback.
  if ($copyExitCode -notin @(0, 1)) { throw "Bundled runtime copy failed (robocopy exit $copyExitCode)." }
  if (-not [IO.Directory]::Exists($destinationPath)) {
    throw 'Bundled runtime copy did not create its expected directory.'
  }
  $destinationAttributes = [IO.File]::GetAttributes($destinationPath)
  if (($destinationAttributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'Bundled runtime copy created a reparse point.' }
  foreach ($requiredFile in $map.Required) {
    if (-not (Test-Path -LiteralPath (Join-Path $destinationPath $requiredFile) -PathType Leaf)) {
      throw "Bundled runtime copy is incomplete: $requiredFile is missing."
    }
  }
  return $true
}

function Copy-InstallRuntimeDirectory([string]$Source, [string]$Destination, [string]$RuntimeRoot,
    [string]$BundleRoot, [string]$Entry) {
  $timer = [Diagnostics.Stopwatch]::StartNew()
  $strategy = 'Copy-Item'
  $outcome = 'failure'
  try {
    if (-not (Copy-BundledRuntimeDirectory $Source $Destination $RuntimeRoot $BundleRoot $Entry ([ref]$strategy))) {
      Copy-Item -LiteralPath $Source -Destination $Destination -Recurse
    }
    $outcome = 'success'
  } finally {
    $timer.Stop()
    Write-InstallCopyTiming $Entry $strategy $timer $outcome
  }
}

function Assert-FirstInstallLoopbackPort([int]$Port, [string]$Service) {
  # A port can be bound without appearing in the Windows Listen table.
  $socket = [Net.Sockets.Socket]::new([Net.Sockets.AddressFamily]::InterNetwork,
    [Net.Sockets.SocketType]::Stream, [Net.Sockets.ProtocolType]::Tcp)
  try {
    $socket.ExclusiveAddressUse = $true
    $socket.Bind([Net.IPEndPoint]::new([Net.IPAddress]::Loopback, $Port))
  } catch [Net.Sockets.SocketException] {
    throw "$Service port $Port could not bind to 127.0.0.1 ($($_.Exception.SocketErrorCode)); no data folder or existing service was changed."
  } finally {
    $socket.Dispose()
  }
}

if ($Port -lt 1024 -or $Port -gt 65535) { throw 'HTTP port must be between 1024 and 65535.' }
if ($PostgresPort -lt 1024 -or $PostgresPort -gt 65535) { throw 'PostgreSQL port must be between 1024 and 65535.' }
if ($PostgresPort -eq $Port) { throw 'PostgreSQL port must differ from the HTTP port.' }
function Select-InstallPort([int]$Preferred, [int]$Other) {
  # Probe both the Windows listener table and exclusive loopback binding. The
  # regular installer below still verifies both ports immediately before use.
  $listeners = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners().Port
  for ($offset = 0; $offset -lt 128; $offset++) {
    $candidate = 1024 + (($Preferred - 1024 + $offset) % 64512)
    if ($candidate -eq $Other -or $listeners -contains $candidate) { continue }
    try { Assert-FirstInstallLoopbackPort $candidate 'Local Owner' }
    catch { continue }
    return $candidate
  }
  throw 'No available local port found. Existing services were left untouched.'
}
if ($SelectAvailablePorts) {
  $PostgresPort = Select-InstallPort $PostgresPort $Port
  $Port = Select-InstallPort $Port $PostgresPort
}
# Progress-enabled GUI setup only. Recheck each port immediately before
# the independent bind, then obtain a new owner snapshot after pg_ctl.
$guiSetup = $EmitStartupStages -and $DeferAdministratorSetup -and -not $ExternalHttpsUrl
if ($guiSetup) { . (Join-Path $PSScriptRoot 'EnterpriseWebProcess.ps1') }
$startup = if ($guiSetup) { Get-EnterpriseStartupSnapshot $PostgresPort }
if ($(if ($startup) { $startup.Rows } else { Get-NetTCPConnection -State Listen -LocalPort $PostgresPort -ErrorAction SilentlyContinue })) {
  throw "Private PostgreSQL port $PostgresPort is already in use; no data folder or existing service was changed."
}
Assert-FirstInstallLoopbackPort $PostgresPort 'Private PostgreSQL'
$pgPort = $PostgresPort
$httpsConfiguration = Get-EnterpriseHttpsConfiguration -ExternalHttpsUrl $ExternalHttpsUrl
$startup = if ($guiSetup) { Get-EnterpriseStartupSnapshot $Port }
if ($(if ($startup) { $startup.Rows } else { Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue })) {
  throw "HTTP port $Port is already in use; no existing service was changed."
}
Assert-FirstInstallLoopbackPort $Port 'HTTP'

$dataPath = [IO.Path]::GetFullPath($DataRoot)
$configFile = Join-Path $dataPath 'server-config.json'
if (Test-Path -LiteralPath $configFile) { throw "Enterprise server is already installed under $dataPath; use Start-EnterpriseServer.ps1." }
if (Test-Path -LiteralPath $dataPath) {
  $existing = @(Get-ChildItem -LiteralPath $dataPath -Force)
  if ($existing.Count -gt 0) { throw "DataRoot is not empty; existing files were left untouched: $dataPath" }
} else {
  New-Item -ItemType Directory -Force -Path $dataPath | Out-Null
}
Protect-UserData $dataPath

$sourceRuntime = Resolve-Runtime $RuntimeSource
foreach ($required in @(
  (Join-Path $sourceRuntime.Packages 'django\__init__.py'),
  (Join-Path $sourceRuntime.Packages 'psycopg\__init__.py'),
  (Join-Path $sourceRuntime.Packages 'waitress\__init__.py'),
  (Join-Path $sourceRuntime.Packages 'whitenoise\__init__.py'),
  (Join-Path $sourceRuntime.Postgres 'bin\initdb.exe'),
  (Join-Path $sourceRuntime.Postgres 'bin\pg_ctl.exe'),
  (Join-Path $sourceRuntime.Postgres 'bin\psql.exe')
)) {
  if (-not (Test-Path -LiteralPath $required)) { throw "Required runtime file is missing: $required" }
}

$appSource = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$appRoot = Join-Path $dataPath 'app'
$runtimeRoot = Join-Path $dataPath 'runtime'
$pythonRoot = Join-Path $runtimeRoot 'python'
$packagesRoot = Join-Path $runtimeRoot 'python-packages'
$postgresRoot = Join-Path $runtimeRoot 'postgresql'
$bundledRuntimeRoot = Join-Path $PSScriptRoot '..\enterprise-runtime-bundle'
New-Item -ItemType Directory -Force -Path $appRoot, $runtimeRoot | Out-Null
foreach ($entry in @('config', 'workbench', 'enterprise_portal')) {
  Copy-Item -LiteralPath (Join-Path $appSource $entry) -Destination $appRoot -Recurse
}
Copy-Item -LiteralPath (Join-Path $appSource 'manage.py') -Destination $appRoot
Copy-InstallRuntimeDirectory $sourceRuntime.Python $pythonRoot $runtimeRoot $bundledRuntimeRoot 'python'
Write-InstallStartupStage 'runtime-packages'
Copy-InstallRuntimeDirectory $sourceRuntime.Packages $packagesRoot $runtimeRoot $bundledRuntimeRoot 'python-packages'
Write-InstallStartupStage 'runtime-database'
Copy-InstallRuntimeDirectory $sourceRuntime.Postgres $postgresRoot $runtimeRoot $bundledRuntimeRoot 'postgresql'

$pgData = Join-Path $dataPath 'postgres-data'
$logRoot = Join-Path $dataPath 'logs'
$secretRoot = Join-Path $dataPath 'secrets'
New-Item -ItemType Directory -Force -Path $pgData, $logRoot, $secretRoot | Out-Null

$pgAdminPassword = New-RandomHex 32
$databasePassword = New-RandomHex 32
$djangoSecret = New-RandomHex 48
$pgAdminPasswordFile = Join-Path $secretRoot 'postgres-admin-password.txt'
$secretsFile = Join-Path $secretRoot 'service-secrets.json'
Set-Content -LiteralPath $pgAdminPasswordFile -Value $pgAdminPassword -NoNewline -Encoding ASCII
@{ django_secret_key = $djangoSecret; database_password = $databasePassword; database_user = 'tradeloom_enterprise'; database_name = 'tradeloom_enterprise' } |
  ConvertTo-Json | Set-Content -LiteralPath $secretsFile -Encoding UTF8
Protect-UserData $secretRoot
$config = @{
  app_root = $appRoot
  runtime_root = $runtimeRoot
  postgres_data = $pgData
  postgres_port = $pgPort
  http_port = $Port
  external_https_url = $ExternalHttpsUrl
  https_enabled = [bool]$httpsConfiguration.Enabled
  install_root = $dataPath
} | ConvertTo-Json
$config | Set-Content -LiteralPath $configFile -Encoding UTF8

$pgBin = Join-Path $postgresRoot 'bin'
Write-InstallStartupStage 'postgresql'
$initdbArguments = @(
  '-D', $pgData, '-U', 'postgres', "--pwfile=$pgAdminPasswordFile",
  '--auth-local=scram-sha-256', '--auth-host=scram-sha-256', '--encoding=UTF8', '--no-locale'
)
$initdbStage = $null
$initdbStageModule = Join-Path $PSScriptRoot 'PrivatePostgresShareStage.psm1'
Import-Module -Name $initdbStageModule -Force -ErrorAction Stop
try {
  if ($postgresRoot -match '[^\x00-\x7f]') {
    # PostgreSQL BUG #16926: bootstrap COPY reads sql_features.txt through the share path.
    $sourceShare = Join-Path $sourceRuntime.Postgres 'share'
    $shareStage = New-PrivatePostgresShareStage -AnchorPath $dataPath -SharePath $sourceShare
    $initdbStage = $shareStage.Path
    $initdbArguments += '-L', $shareStage.Share
  }
  Invoke-Checked (Join-Path $pgBin 'initdb.exe') $initdbArguments 'PostgreSQL initialization failed.'
} finally {
  if ($initdbStage) { Remove-PrivatePostgresShareStage -StagePath $initdbStage }
}
$configAppend = @"
listen_addresses = '127.0.0.1'
port = $pgPort
password_encryption = scram-sha-256
"@
Add-Content -LiteralPath (Join-Path $pgData 'postgresql.conf') -Value $configAppend -Encoding ASCII
$pgCtl = Join-Path $pgBin 'pg_ctl.exe'
$pgCtlArgs = "-D `"$pgData`" -l `"$(Join-Path $logRoot 'postgresql.log')`" -o `"-h 127.0.0.1 -p $pgPort`" -w -t 10 start"
$pgStart = Start-Process -FilePath $pgCtl -ArgumentList $pgCtlArgs -PassThru -WindowStyle Hidden `
  -RedirectStandardOutput (Join-Path $logRoot 'pgctl-start.log') `
  -RedirectStandardError (Join-Path $logRoot 'pgctl-start-error.log')
$null = $pgStart.Handle # Retain the process handle so PS5.1 preserves ExitCode.
# Wait for pg_ctl itself, not Start-Process -Wait (which can wait for its
# long-lived postgres child on Windows). pg_ctl owns the readiness timeout.
if (-not $pgStart.WaitForExit(15000)) { throw 'PostgreSQL startup timed out; inspect the private logs folder.' }
if ($pgStart.ExitCode -ne 0) { throw 'PostgreSQL startup failed; inspect the private logs folder.' }
& $pgCtl -D $pgData status 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'The private PostgreSQL process is not running; no SQL was sent.' }
$ownedPgPid = 0
$postmasterFile = Join-Path $pgData 'postmaster.pid'
if (-not (Test-Path -LiteralPath $postmasterFile) -or -not [int]::TryParse((Get-Content -LiteralPath $postmasterFile -TotalCount 1), [ref]$ownedPgPid)) { throw 'Cannot verify the private PostgreSQL PID; no SQL was sent.' }
$startup = if ($guiSetup) { Get-EnterpriseStartupSnapshot $pgPort }
if ($startup) { $pgListeners = @($startup.Rows | Where-Object LocalAddress -eq '127.0.0.1') }
else { $pgListeners = @(Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort $pgPort -State Listen -ErrorAction SilentlyContinue) }
if ($ownedPgPid -le 0 -or $pgListeners.Count -ne 1 -or $pgListeners[0].OwningProcess -ne $ownedPgPid) { throw 'PostgreSQL listener ownership does not match this installation; no SQL was sent.' }

$env:PGPASSWORD = $pgAdminPassword
try {
  Invoke-Checked (Join-Path $pgBin 'psql.exe') @(
    '-h', '127.0.0.1', '-p', "$pgPort", '-U', 'postgres', '-d', 'postgres', '-v', 'ON_ERROR_STOP=1',
    '-c', "CREATE ROLE tradeloom_enterprise LOGIN PASSWORD '$databasePassword'"
  ) 'Could not create the enterprise database role.'
  Invoke-Checked (Join-Path $pgBin 'psql.exe') @(
    '-h', '127.0.0.1', '-p', "$pgPort", '-U', 'postgres', '-d', 'postgres', '-v', 'ON_ERROR_STOP=1',
    '-c', 'CREATE DATABASE tradeloom_enterprise OWNER tradeloom_enterprise'
  ) 'Could not create the enterprise database.'
} finally { Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue }

Write-InstallStartupStage 'application'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONPATH = $packagesRoot
$env:DJANGO_SETTINGS_MODULE = 'config.enterprise_settings'
$env:TRADELOOM_ENTERPRISE_SECRET_KEY = $djangoSecret
$allowedHosts = @('127.0.0.1', 'localhost')
if ($httpsConfiguration.Enabled) { $allowedHosts += $httpsConfiguration.Host }
$env:TRADELOOM_ENTERPRISE_ALLOWED_HOSTS = ($allowedHosts | Select-Object -Unique) -join ','
$env:TRADELOOM_ENTERPRISE_BIND_HOST = '127.0.0.1'
$env:TRADELOOM_ENTERPRISE_HTTPS = if ($httpsConfiguration.Enabled) { '1' } else { '0' }
$env:TRADELOOM_ENTERPRISE_CSRF_TRUSTED_ORIGINS = if ($httpsConfiguration.Enabled) { $httpsConfiguration.Origin } else { '' }
$env:TRADELOOM_ENTERPRISE_DATABASE_ALLOW_REMOTE = '0'
$env:TRADELOOM_DB_NAME = 'tradeloom_enterprise'
$env:TRADELOOM_DB_USER = 'tradeloom_enterprise'
$env:TRADELOOM_DB_PASSWORD = $databasePassword
$env:TRADELOOM_DB_HOST = '127.0.0.1'
$env:TRADELOOM_DB_PORT = "$pgPort"
Push-Location $appRoot
try {
  $python = Join-Path $pythonRoot 'python.exe'
  Invoke-Checked $python @('-B', 'manage.py', 'check') 'Django configuration check failed.'
} finally {
  Pop-Location
  Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue
}

$config = @{
  app_root = $appRoot
  runtime_root = $runtimeRoot
  postgres_data = $pgData
  postgres_port = $pgPort
  http_port = $Port
  external_https_url = $ExternalHttpsUrl
  https_enabled = [bool]$httpsConfiguration.Enabled
  install_root = $dataPath
} | ConvertTo-Json
$config | Set-Content -LiteralPath $configFile -Encoding UTF8
Protect-UserData $dataPath

# Start owns the migration, static collection, and group setup for first and later starts.
$startArgs = @{ DataRoot = $dataPath }
if ($EmitStartupStages) { $startArgs.EmitStartupStages = $true; $startArgs.StartupProgressPrepared = $true }
& (Join-Path $PSScriptRoot 'Start-EnterpriseServer.ps1') @startArgs
if (-not $DeferAdministratorSetup) {
  $env:TRADELOOM_ENTERPRISE_DATA_ROOT = $dataPath
  $env:TRADELOOM_OPERATIONS_VAULT_DIR = Join-Path $dataPath 'operations-vault'
  Push-Location $appRoot
  try {
    & $python -B manage.py bootstrap_enterprise_admin
    if ($LASTEXITCODE -ne 0) { Write-Warning '管理员设置尚未完成。请从服务器快捷方式继续设置。' }
  } finally { Pop-Location }
}
Write-Host "Local enterprise service: http://127.0.0.1:$Port/enterprise/"
if ($httpsConfiguration.Enabled) {
  Write-Host "Configured HTTPS origin: $($httpsConfiguration.Origin)"
  Write-Host "Client server address: $($httpsConfiguration.Origin)"
  Write-Host 'HTTPS mode is enabled for a separately managed reverse proxy. The installer does not create a proxy, tunnel, or DNS record.'
} elseif ($ExternalHttpsUrl) {
  Write-Host "Saved HTTPS handoff value: $ExternalHttpsUrl (HTTPS mode is disabled)."
}
