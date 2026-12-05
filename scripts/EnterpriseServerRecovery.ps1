param(
  [Parameter(Mandatory=$true)][ValidateSet('prepare-start','enable','disable','run')][string]$Action,
  [Parameter(Mandatory=$true)][string]$DataRoot
)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath($DataRoot).TrimEnd('\','/')
$private = Join-Path $root 'cloudflare-private'
$receiptFile = Join-Path $private 'recovery-task.json'
$stoppedFile = Join-Path $private 'recovery-stopped'
$statusFile = Join-Path $private 'recovery-status.json'
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
$sha = [Security.Cryptography.SHA256]::Create()
try { $identity = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes(($sid.Value + $root.ToLowerInvariant())))).Replace('-','') }
finally { $sha.Dispose() }
$taskName = 'TradeLoom-Server-Recovery-' + $identity.Substring(0,20)
$scriptPath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot 'EnterpriseServerRecovery.ps1'))
$startPath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot 'Start-EnterpriseServer.ps1'))
$connectorPath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot 'CloudflareConnector.ps1'))
$taskMutex = $null
$locked = $false

function Get-FileDigest([string]$Path) {
  (Microsoft.PowerShell.Utility\Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
}
function ConvertTo-SidValue([string]$Identity) {
  if ($Identity -match '^S-1-[0-9-]+$') { return ([Security.Principal.SecurityIdentifier]::new($Identity)).Value }
  return ([Security.Principal.NTAccount]::new($Identity)).Translate([Security.Principal.SecurityIdentifier]).Value
}
function Set-Status([string]$State, [string]$Stage, [string]$Database='unknown') {
  Assert-OwnedFile $statusFile
  $status = [ordered]@{ schema=1; state=$State; stage=$Stage; database=$Database; observedAtUtc=[DateTime]::UtcNow.ToString('o'); publicProtection='not_probed' }
  $temp = Join-Path $private ([guid]::NewGuid().ToString('N') + '.tmp')
  try {
    [IO.File]::WriteAllText($temp, ($status | ConvertTo-Json -Compress), [Text.UTF8Encoding]::new($false))
    if (Test-Path -LiteralPath $statusFile) { [IO.File]::Replace($temp, $statusFile, [NullString]::Value) }
    else { [IO.File]::Move($temp, $statusFile) }
  } finally { Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue }
}
function Assert-PrivateDirectory {
  if (-not (Test-Path -LiteralPath $private -PathType Container)) { throw 'The per-install recovery state directory is missing.' }
  $entry = Get-Item -LiteralPath $private -Force
  $acl = Microsoft.PowerShell.Security\Get-Acl -LiteralPath $private
  $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
  if (($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -or -not $acl.AreAccessRulesProtected -or
      $acl.GetOwner([Security.Principal.SecurityIdentifier]) -ne $sid -or $rules.Count -ne 1 -or
      $rules[0].IdentityReference -ne $sid -or $rules[0].AccessControlType -ne 'Allow' -or
      $rules[0].FileSystemRights -ne 'FullControl' -or
      $rules[0].InheritanceFlags -ne [Security.AccessControl.InheritanceFlags]'ContainerInherit,ObjectInherit') {
    throw 'Per-install recovery state directory ownership or permissions are invalid.'
  }
}
function Assert-OwnedFile([string]$Path) {
  if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return }
  $entry = Get-Item -LiteralPath $Path -Force
  $acl = Microsoft.PowerShell.Security\Get-Acl -LiteralPath $Path
  $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
  if (($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $acl.GetOwner([Security.Principal.SecurityIdentifier]) -ne $sid -or
      $rules.Count -ne 1 -or $rules[0].IdentityReference -ne $sid -or $rules[0].AccessControlType -ne 'Allow' -or
      $rules[0].FileSystemRights -ne 'FullControl') { throw 'Per-install recovery state file ownership or permissions are invalid.' }
}
function Get-TaskObject {
  Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
}
function Assert-Receipt {
  Assert-PrivateDirectory
  if (-not (Test-Path -LiteralPath $receiptFile -PathType Leaf)) { throw 'The recovery task has no ownership receipt.' }
  Assert-OwnedFile $receiptFile
  $receipt = Get-Content -LiteralPath $receiptFile -Raw -Encoding UTF8 | ConvertFrom-Json
  if ($receipt.taskName -cne $taskName -or $receipt.sid -cne $sid.Value -or $receipt.root -cne $root -or
      $receipt.script -cne $scriptPath -or $receipt.scriptSha256 -cne (Get-FileDigest $scriptPath) -or
      $receipt.startSha256 -cne (Get-FileDigest $startPath) -or $receipt.connectorSha256 -cne (Get-FileDigest $connectorPath) -or
      $receipt.webProcessSha256 -cne (Get-FileDigest (Join-Path $PSScriptRoot 'EnterpriseWebProcess.ps1')) -or
      $receipt.httpsSha256 -cne (Get-FileDigest (Join-Path $PSScriptRoot 'EnterpriseServerHttps.ps1'))) {
    throw 'The recovery action no longer matches its pinned per-install ownership receipt.'
  }
  return $receipt
}
function Assert-TaskStructure($Task) {
  if (-not $Task) { return $false }
  Assert-PrivateDirectory
  if (-not (Test-Path -LiteralPath $receiptFile -PathType Leaf)) { throw 'The recovery task has no ownership receipt.' }
  Assert-OwnedFile $receiptFile
  $receipt = Get-Content -LiteralPath $receiptFile -Raw -Encoding UTF8 | ConvertFrom-Json
  if ($receipt.taskName -cne $taskName -or $receipt.sid -cne $sid.Value -or $receipt.root -cne $root) {
    throw 'The recovery task receipt does not belong to this installation.'
  }
  $expectedExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
  $expectedArgs = '-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "' + $scriptPath + '" -Action run -DataRoot "' + $root + '"'
  if ($Task.Actions.Count -ne 1 -or [IO.Path]::GetFullPath($Task.Actions[0].Execute) -ine $expectedExe -or
      $Task.Actions[0].Arguments -cne $expectedArgs -or (ConvertTo-SidValue ([string]$Task.Principal.UserId)) -cne $sid.Value -or
      [string]$Task.Principal.LogonType -cne 'Interactive' -or [string]$Task.Principal.RunLevel -cne 'Limited' -or
      $Task.Triggers.Count -ne 1 -or $Task.Triggers[0].CimClass.CimClassName -ne 'MSFT_TaskLogonTrigger' -or
      (ConvertTo-SidValue ([string]$Task.Triggers[0].UserId)) -cne $sid.Value -or -not $Task.Settings.StartWhenAvailable -or
      $Task.Settings.DisallowStartIfOnBatteries -or $Task.Settings.StopIfGoingOnBatteries -or
      [string]$Task.Settings.MultipleInstances -cne 'IgnoreNew' -or $Task.Settings.ExecutionTimeLimit -ne 'PT0S' -or
      [int]$Task.Settings.RestartCount -ne 3 -or $Task.Settings.RestartInterval -ne 'PT1M') {
    throw 'A scheduled task with this installation name exists but does not match the verified limited current-user action.'
  }
  return $receipt
}
function Assert-Task($Task) {
  $receipt = Assert-TaskStructure $Task
  if (-not $receipt) { return $false }
  if ($receipt.script -cne $scriptPath -or $receipt.scriptSha256 -cne (Get-FileDigest $scriptPath) -or
      $receipt.startSha256 -cne (Get-FileDigest $startPath) -or $receipt.connectorSha256 -cne (Get-FileDigest $connectorPath) -or
      $receipt.webProcessSha256 -cne (Get-FileDigest (Join-Path $PSScriptRoot 'EnterpriseWebProcess.ps1')) -or
      $receipt.httpsSha256 -cne (Get-FileDigest (Join-Path $PSScriptRoot 'EnterpriseServerHttps.ps1'))) {
    throw 'The recovery action changed since its ownership receipt; explicit start must verify and repin it.'
  }
  return $true
}
function Write-Receipt {
  Assert-OwnedFile $receiptFile
  $receipt = [ordered]@{ taskName=$taskName; sid=$sid.Value; root=$root; script=$scriptPath;
    scriptSha256=(Get-FileDigest $scriptPath); startSha256=(Get-FileDigest $startPath); connectorSha256=(Get-FileDigest $connectorPath);
    webProcessSha256=(Get-FileDigest (Join-Path $PSScriptRoot 'EnterpriseWebProcess.ps1'));
    httpsSha256=(Get-FileDigest (Join-Path $PSScriptRoot 'EnterpriseServerHttps.ps1')) }
  $temp = Join-Path $private ([guid]::NewGuid().ToString('N') + '.tmp')
  try {
    [IO.File]::WriteAllText($temp, ($receipt | ConvertTo-Json -Compress), [Text.UTF8Encoding]::new($false))
    if (Test-Path -LiteralPath $receiptFile) { [IO.File]::Replace($temp, $receiptFile, [NullString]::Value) }
    else { [IO.File]::Move($temp, $receiptFile) }
  } finally { Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue }
}
function Ensure-Task {
  $task = Get-TaskObject
  if ($task) {
    $null = Assert-TaskStructure $task
    Write-Receipt
    $null = Assert-Task $task
    Enable-ScheduledTask -TaskName $taskName | Out-Null
  } else {
    Write-Receipt
    $exe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $args = '-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "' + $scriptPath + '" -Action run -DataRoot "' + $root + '"'
    $action = New-ScheduledTaskAction -Execute $exe -Argument $args -WorkingDirectory $PSScriptRoot
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $sid.Value
    $principal = New-ScheduledTaskPrincipal -UserId $sid.Value -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval ([TimeSpan]::FromMinutes(1))
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description ('TradeLoom server recovery for DataRoot ' + $root) | Out-Null
    $task = Get-TaskObject
    if (-not (Assert-Task $task)) { throw 'The per-install recovery task could not be verified after registration.' }
  }
  if ((Get-TaskObject).State -ne 'Running') { Start-ScheduledTask -TaskName $taskName }
}

if ($Action -in @('prepare-start','enable') -and
    (-not (Test-Path -LiteralPath $private -PathType Container) -or -not (Test-Path -LiteralPath (Join-Path $private 'binding.json') -PathType Leaf))) { return }
if ($Action -eq 'disable' -and -not (Test-Path -LiteralPath $receiptFile -PathType Leaf)) { return }
Import-Module ScheduledTasks -ErrorAction Stop
Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1') -ErrorAction Stop
Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1') -ErrorAction Stop
$taskMutex = New-Object Threading.Mutex($false, "Global\TradeLoom-Recovery-$identity")
if ($Action -eq 'run') {
  if (-not (Test-Path -LiteralPath $receiptFile)) { exit 0 }
  Assert-PrivateDirectory
  $null = Assert-Task (Get-TaskObject)
  if (Test-Path -LiteralPath $stoppedFile) { Set-Status 'stopped' 'explicit_stop'; exit 0 }
  Set-Status 'recovering' 'checking_local_origin'
  . (Join-Path $PSScriptRoot 'EnterpriseWebProcess.ps1')
  . (Join-Path $PSScriptRoot 'EnterpriseServerHttps.ps1')
  $configFile = Join-Path $root 'server-config.json'
  if (-not (Test-Path -LiteralPath $configFile -PathType Leaf)) { exit 0 }
  $config = Get-Content -LiteralPath $configFile -Raw -Encoding UTF8 | ConvertFrom-Json
  if (-not $config.https_enabled -or -not (Test-Path -LiteralPath (Join-Path $root 'cloudflare-private\binding.json'))) { exit 0 }
  $python = Join-Path $config.runtime_root 'python\python.exe'
  $appRoot = [string]$config.app_root
  $port = [int]$config.http_port
  $pidFile = Join-Path $root 'django.pid'
  $backoff = 3
  $connectorBackoff = 5
  while ($true) {
    if (Test-Path -LiteralPath $stoppedFile) { exit 0 }
    $task = Get-TaskObject
    if (-not $task -or $task.State -eq 'Disabled') { exit 0 }
    $server = $null
    if (Test-Path -LiteralPath $pidFile) {
      $saved = 0
      if ([int]::TryParse((Get-Content -LiteralPath $pidFile -Raw).Trim(), [ref]$saved)) {
        $server = Get-CimInstance Win32_Process -Filter "ProcessId=$saved" -ErrorAction SilentlyContinue
        if ($server -and -not (Get-EnterpriseWebProcessKind $server $python $appRoot $port)) { $server = $null }
      }
    }
    $databaseOnly = $false
    if ($server -and [string]$config.http_port -match '^[0-9]{4,5}$' -and [string]$config.postgres_port -match '^[0-9]{4,5}$' -and
        $port -ge 1024 -and $port -le 65535 -and [int]$config.postgres_port -ge 1024 -and [int]$config.postgres_port -le 65535 -and
        $port -ne [int]$config.postgres_port -and (Get-EnterpriseWebProcessKind $server $python $appRoot $port) -eq 'waitress') {
      try {
        $databaseOnly = -not (Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object LocalPort -eq ([int]$config.postgres_port))
      } catch { $databaseOnly = $false }
    }
    if (-not $server -or $databaseOnly) {
      $launchStage = if ($databaseOnly) { 'private_database_start' } else { 'normal_server_start' }
      $launchLock = $false
      $launchFailed = $false
      try {
        $launchLock = $taskMutex.WaitOne(15000)
        if (-not $launchLock) { throw 'The server recovery lifecycle lock is busy.' }
        if (Test-Path -LiteralPath $stoppedFile) { exit 0 }
        $task = Get-TaskObject
        if (-not $task -or $task.State -eq 'Disabled') { exit 0 }
        & $startPath -DataRoot $root -RecoveryInvocation -RecoverDatabaseOnly:$databaseOnly
        if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { throw 'Start-EnterpriseServer returned a nonzero exit code.' }
        $backoff = 3
        Set-Status 'origin_running' $launchStage
      } catch { $launchFailed = $true; Set-Status 'startup_failed' $launchStage }
      finally { if ($launchLock) { $taskMutex.ReleaseMutex() } }
      if ($launchFailed) { Start-Sleep -Seconds $backoff; $backoff = [Math]::Min(300, $backoff * 2) }
    } else {
      $https = Get-EnterpriseHttpsConfiguration -ExternalHttpsUrl ([string]$config.external_https_url)
      $databaseState = 'unknown'
      try {
        $localHealth = Invoke-EnterpriseHealthRequest -Port $port -HostHeader $https.Authority -TrustedHttpsProxyHeader
        if ($localHealth.StatusCode -eq 200) {
          $healthJson = $localHealth.Body | ConvertFrom-Json
          $databaseState = if ($healthJson.database_ok -eq $true) { 'healthy' } elseif ($healthJson.database_ok -eq $false) { 'unhealthy' } else { 'unknown' }
        } elseif ($localHealth.StatusCode -ge 500) { $databaseState = 'unhealthy_or_unavailable' }
      } catch { $databaseState = 'unreachable' }
      $originReady = Test-EnterpriseServerHealthMode -Port $port -HttpsEnabled $true -PublicAuthority $https.Authority
      Set-Status $(if ($originReady) { 'origin_ready' } else { 'origin_unready' }) 'local_origin_health' $databaseState
      # Edge readiness is local-only; an unready process is allowed to reconnect without restart.
      try {
        $result = & $connectorPath -Action recovery-start -DataRoot $root -Target $https.Origin
        if ($result.ProcessRunning -and $result.Ready) { Set-Status 'connector_ready' 'local_connector_metrics' $databaseState }
        elseif ($result.ProcessRunning) { Set-Status 'connector_reconnecting' 'local_connector_metrics_unready' $databaseState }
        else { Set-Status 'connector_starting' 'connector_process_launch' $databaseState }
        if ($result.Started) { Start-Sleep -Seconds $connectorBackoff; $connectorBackoff = [Math]::Min(300, $connectorBackoff * 2) }
        else { $connectorBackoff = 5; Start-Sleep -Seconds 5 }
      } catch { Set-Status 'connector_start_failed' 'connector_process_launch' $databaseState; Start-Sleep -Seconds $connectorBackoff; $connectorBackoff = [Math]::Min(300, $connectorBackoff * 2) }
    }
  }
}

try {
  $locked = $taskMutex.WaitOne(15000)
  if (-not $locked) { throw 'A server recovery lifecycle operation is already in progress.' }
  if ($Action -eq 'disable') {
    if (-not (Test-Path -LiteralPath $private)) { exit 0 }
    Assert-PrivateDirectory
    Assert-OwnedFile $stoppedFile
    [IO.File]::WriteAllText($stoppedFile, 'stopped')
    $task = Get-TaskObject
    if ($task) { $null = Assert-TaskStructure $task; Disable-ScheduledTask -TaskName $taskName | Out-Null; Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue }
    Set-Status 'stopped' 'explicit_stop'
    exit 0
  }
  if ($Action -eq 'prepare-start') {
    if (Test-Path -LiteralPath $private) { Assert-PrivateDirectory }
    if (Test-Path -LiteralPath $stoppedFile) { Assert-OwnedFile $stoppedFile; Remove-Item -LiteralPath $stoppedFile -Force }
    exit 0
  }
  if (-not (Test-Path -LiteralPath $private -PathType Container) -or -not (Test-Path -LiteralPath (Join-Path $private 'binding.json'))) { exit 0 }
  Assert-PrivateDirectory
  if (Test-Path -LiteralPath $stoppedFile) { exit 0 }
  $config = Get-Content -LiteralPath (Join-Path $root 'server-config.json') -Raw -Encoding UTF8 | ConvertFrom-Json
  if (-not $config.https_enabled) { exit 0 }
  . (Join-Path $PSScriptRoot 'EnterpriseServerHttps.ps1')
  $https = Get-EnterpriseHttpsConfiguration -ExternalHttpsUrl ([string]$config.external_https_url)
  $binding = Get-Content -LiteralPath (Join-Path $private 'binding.json') -Raw | ConvertFrom-Json
  if ($binding.target -cne $https.Origin) { exit 0 }
  Ensure-Task
} finally {
  if ($locked) { $taskMutex.ReleaseMutex() }
  $taskMutex.Dispose()
}
