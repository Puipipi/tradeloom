# Shared by the publisher and the existing installation start/stop lifecycle.
param(
  [Parameter(Mandatory=$true)][ValidateSet('check','prepare','start','recovery-start','stop','publish-lock')][string]$Action,
  [Parameter(Mandatory=$true)][string]$DataRoot,
  [string]$Target
)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath($DataRoot).TrimEnd([char]92, [char]47)
$packageBinary = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\cloudflare-runtime\cloudflared-windows-amd64.exe'))
$hash = '555B46C85582461D189CAC30D14AD05480D612613801BE9F110B8CE08C5B2113'
$private = Join-Path $root 'cloudflare-private'
$binary = Join-Path $private 'cloudflared-windows-amd64.exe'
$tokenFile = Join-Path $private 'connector.token'
$confFile = Join-Path $private 'empty.yml'
$bindingFile = Join-Path $private 'binding.json'
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User

function Assert-CloudflareBinary([string]$File) {
  $utilityModule = Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1'
  Import-Module -Name $utilityModule -Scope Local -ErrorAction Stop
  if (-not (Test-Path -LiteralPath $File -PathType Leaf) -or (Microsoft.PowerShell.Utility\Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash -cne $hash) {
    throw 'The pinned Cloudflare connector is missing or its digest does not match.'
  }
}

function Initialize-PrivateDirectory {
  if (-not (Test-Path -LiteralPath (Join-Path $root 'server-config.json') -PathType Leaf)) { throw 'The enterprise server is not installed.' }
  if (-not (Test-Path -LiteralPath $private)) {
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetOwner($sid)
    $acl.SetAccessRuleProtection($true, $false)
    $inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit,ObjectInherit'
    $rule = New-Object Security.AccessControl.FileSystemAccessRule($sid, 'FullControl', $inherit, 'None', 'Allow')
    $acl.AddAccessRule($rule)
    [IO.Directory]::CreateDirectory($private, $acl) | Out-Null
  }
  $item = Get-Item -LiteralPath $private -Force
  if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw 'The Cloudflare credential directory must be private and local.'
  }
  $acl = Microsoft.PowerShell.Security\Get-Acl -LiteralPath $private
  $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
  if (-not $acl.AreAccessRulesProtected -or $acl.GetOwner([Security.Principal.SecurityIdentifier]) -ne $sid -or
      $rules.Count -ne 1 -or $rules[0].IdentityReference -ne $sid -or
      $rules[0].AccessControlType -ne 'Allow' -or $rules[0].FileSystemRights -ne 'FullControl' -or
      $rules[0].InheritanceFlags -ne [Security.AccessControl.InheritanceFlags]'ContainerInherit,ObjectInherit') {
    throw 'The Cloudflare credential directory permissions are invalid.'
  }
  foreach ($file in @($bindingFile, $tokenFile, $confFile, $binary, (Join-Path $private 'recovery-task.json'), (Join-Path $private 'recovery-stopped'), (Join-Path $private 'recovery-status.json'))) {
    if (-not (Test-Path -LiteralPath $file)) { continue }
    $item = Get-Item -LiteralPath $file -Force
    $acl = Microsoft.PowerShell.Security\Get-Acl -LiteralPath $file
    $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $acl.GetOwner([Security.Principal.SecurityIdentifier]) -ne $sid -or
        $rules.Count -ne 1 -or $rules[0].IdentityReference -ne $sid -or $rules[0].AccessControlType -ne 'Allow' -or
        $rules[0].FileSystemRights -ne 'FullControl') {
      throw 'The Cloudflare connector file permissions are invalid.'
    }
  }
}

function Set-PrivateFile([string]$File, [string]$Content) {
  $temporary = Join-Path $private ([guid]::NewGuid().ToString('N') + '.tmp')
  try {
    [IO.File]::WriteAllText($temporary, $Content)
    if (Test-Path -LiteralPath $File) {
      [IO.File]::Replace($temporary, $File, [NullString]::Value)
    } else { [IO.File]::Move($temporary, $File) }
  } finally { Remove-Item -LiteralPath $temporary -Force -ErrorAction SilentlyContinue }
}

function Get-OwnedConnector {
  $quotedToken = [regex]::Escape('"' + $tokenFile + '"')
  $quotedConfig = [regex]::Escape('"' + $confFile + '"')
  $match = '--config ' + $quotedConfig + ' --no-autoupdate --metrics 127\.0\.0\.1:([1-9][0-9]{3,4}) run --token-file ' + $quotedToken + '$'
  $owned = @(Get-CimInstance Win32_Process -Filter "Name='cloudflared-windows-amd64.exe'" | ForEach-Object {
    # Windows Start-Process can leave whitespace at the end of the command line.
    if ($_.ExecutablePath -ieq $binary -and ([string]$_.CommandLine).TrimEnd() -cmatch $match) {
      $metricsPort = [int]$Matches[1]
      $owner = Invoke-CimMethod -InputObject $_ -MethodName GetOwnerSid -ErrorAction Stop
      if ($owner.ReturnValue -ne 0 -or $owner.Sid -ne $sid.Value) { throw 'Cannot confirm connector ownership.' }
      [pscustomobject]@{ Process = $_; MetricsPort = $metricsPort }
    }
  })
  if ($owned.Count -gt 1) { throw 'Multiple private connectors matched this installation.' }
  if ($owned.Count) { return $owned[0] }
}

function Stop-OwnedConnector {
  $owned = Get-OwnedConnector
  if ($null -eq $owned) { return }
  $process = [Diagnostics.Process]::GetProcessById([int]$owned.Process.ProcessId)
  try {
    $null = $process.Handle
    $delta = $process.StartTime.ToUniversalTime() - $owned.Process.CreationDate.ToUniversalTime()
    if ([Math]::Abs($delta.TotalMilliseconds) -ge 1) { throw 'Connector PID no longer matches the observed process.' }
    $process.Kill()
    if (-not $process.WaitForExit(5000)) { throw 'The private connector did not stop.' }
  } finally { $process.Dispose() }
}

function Test-OwnedConnectorReady($Owned) {
  if (-not $Owned) { return $false }
  $listeners = @(Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort $Owned.MetricsPort -State Listen -ErrorAction SilentlyContinue)
  if ($listeners.Count -ne 1 -or $listeners[0].OwningProcess -ne $Owned.Process.ProcessId) { return $false }
  $request = [Net.HttpWebRequest]::Create("http://127.0.0.1:$($Owned.MetricsPort)/ready")
  $request.Proxy = $null
  $request.Timeout = 1000
  $request.AllowAutoRedirect = $false
  try {
    $response = $request.GetResponse()
    try { return [int]$response.StatusCode -eq 200 } finally { $response.Dispose() }
  } catch [Net.WebException] { return $false }
}

if ($Action -in @('start','recovery-start','stop') -and -not (Test-Path -LiteralPath $bindingFile)) { return }
if ($Action -ne 'publish-lock') {
  $securityModule = Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1'
  Import-Module -Name $securityModule -Scope Local -ErrorAction Stop
}
if ($Action -eq 'check') {
  Assert-CloudflareBinary $packageBinary
  return
}
$identityHash = [Security.Cryptography.SHA256]::Create()
try { $lockHash = [BitConverter]::ToString($identityHash.ComputeHash([Text.Encoding]::UTF8.GetBytes(($sid.Value + $root.ToLowerInvariant())))).Replace('-', '') }
finally { $identityHash.Dispose() }
$lockPurpose = if ($Action -eq 'publish-lock') { 'publish' } else { 'connector' }
$mutex = New-Object Threading.Mutex($false, "Global\TradeLoom-Cloudflare-$lockPurpose-$lockHash")
$locked = $false
try {
  try { $locked = $mutex.WaitOne(5000) } catch [Threading.AbandonedMutexException] { $locked = $true }
  if (-not $locked) { throw 'A connector operation is already in progress for this installation.' }
  if ($Action -eq 'publish-lock') {
    # The Electron main process holds this pipe for its remote transaction.
    # Closure (including a crashed client) always releases the Windows mutex.
    [Console]::WriteLine('locked')
    [Console]::Out.Flush()
    $null = [Console]::ReadLine()
    return
  }
  Initialize-PrivateDirectory
  if ($Action -eq 'stop') {
    Stop-OwnedConnector
    return
  }
  $binding = if (Test-Path -LiteralPath $bindingFile) { Get-Content -LiteralPath $bindingFile -Raw -Encoding UTF8 | ConvertFrom-Json }
  if ($Action -eq 'prepare') {
    $payload = [Console]::ReadLine()
    if (-not $payload -or $payload.Length -gt 4500) { throw 'Invalid connector request.' }
    $next = $payload | ConvertFrom-Json
    if ($next.target -cnotmatch '^https://[a-z0-9.-]{3,253}$' -or $next.tunnelId -cnotmatch '^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$' -or
        $next.token -cnotmatch '^[A-Za-z0-9+/=_-]{80,4096}$' -or
        ($binding -and ($binding.target -cne $next.target -or $binding.tunnelId -cne $next.tunnelId))) {
      throw 'Invalid connector request or the local binding has changed.'
    }
    Assert-CloudflareBinary $packageBinary
    if (-not (Test-Path -LiteralPath $binary)) {
      $temporary = Join-Path $private ([guid]::NewGuid().ToString('N') + '.exe')
      try {
        [IO.File]::Copy($packageBinary, $temporary, $false)
        Assert-CloudflareBinary $temporary
        [IO.File]::Move($temporary, $binary)
      } finally { Remove-Item -LiteralPath $temporary -Force -ErrorAction SilentlyContinue }
    }
    Assert-CloudflareBinary $binary
    Set-PrivateFile $confFile '{}'
    Set-PrivateFile $tokenFile $next.token
    Set-PrivateFile $bindingFile (@{ target=$next.target; tunnelId=$next.tunnelId } | ConvertTo-Json -Compress)
    return
  }
  if ($binding.target -cne $Target) { return }
  Assert-CloudflareBinary $binary
  if (-not (Test-Path -LiteralPath $tokenFile -PathType Leaf) -or (Get-Content -LiteralPath $confFile -Raw -Encoding UTF8) -cne '{}') {
    throw 'The private connector settings are incomplete.'
  }
  $owned = Get-OwnedConnector
  if ($Action -eq 'recovery-start' -and $owned) {
    return [pscustomobject]@{ Started=$false; ProcessRunning=$true; Ready=(Test-OwnedConnectorReady $owned) }
  }
  if (-not $owned) {
    $listener = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
    try {
      $listener.Start()
      $metrics = $listener.LocalEndpoint.Port
    } finally { $listener.Stop() }
    $arguments = "tunnel --config `"$confFile`" --no-autoupdate --metrics 127.0.0.1:$metrics run --token-file `"$tokenFile`""
    # cloudflared needs Windows and network settings, not the service's runtime secrets.
    $connectorEnvironment = @('SystemRoot','windir','SystemDrive','ComSpec','PATH','PathExt','TEMP','TMP',
      'USERPROFILE','LOCALAPPDATA','APPDATA','ProgramData','HOMEDRIVE','HOMEPATH','USERNAME','USERDOMAIN',
      'HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY','SSL_CERT_FILE','SSL_CERT_DIR')
    $savedEnv = @(Get-ChildItem Env: | Where-Object { $_.Name -notin $connectorEnvironment })
    try {
      foreach ($saved in $savedEnv) { Remove-Item -LiteralPath ('Env:' + $saved.Name) }
      $started = Start-Process -FilePath $binary -ArgumentList $arguments -WorkingDirectory $private -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $private 'connector.stdout.log') -RedirectStandardError (Join-Path $private 'connector.stderr.log')
    } finally {
      foreach ($saved in $savedEnv) { Set-Item -LiteralPath ('Env:' + $saved.Name) -Value $saved.Value }
    }
  }
  if ($Action -eq 'recovery-start') {
    $recovered = Get-OwnedConnector
    return [pscustomobject]@{ Started=[bool]$started; ProcessRunning=[bool]$recovered; Ready=(Test-OwnedConnectorReady $recovered) }
  }
  try {
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while ([DateTime]::UtcNow -lt $deadline) {
      if ($started -and $started.HasExited) { break }
      if (Test-OwnedConnectorReady (Get-OwnedConnector)) { return $true }
      Start-Sleep -Milliseconds 500
    }
    throw 'The private connector has not connected to Cloudflare.'
  } catch {
    if ($started -and -not $started.HasExited) { $started.Kill(); $null = $started.WaitForExit(5000) }
    throw
  } finally {
    if ($started) { $started.Dispose() }
  }
} finally {
  if ($locked) { $mutex.ReleaseMutex() }
  $mutex.Dispose()
}
