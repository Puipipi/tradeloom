param(
  [ValidateSet('status','status-console-target','start','create','open','mail','manage-status','manage-start','manage-stop','manage-restart','manage-activate-https','company-read','company-save','native-account-scope','backup-status','backup-start','backup-verify')][string]$Action = 'status',
  [string]$DataRoot = (Join-Path $env:LOCALAPPDATA 'TradeLoomEnterpriseServer'),
  [string]$RuntimeSource = '',
  [int]$Port = 27417,
  [int]$PostgresPort = 56427,
  [switch]$LocalOwnerSession,
  [switch]$UpgradeLocalOwner,
  [switch]$UpgradeServer,
  [switch]$EmitStartupStages
)
$operation = $Action
$ErrorActionPreference = 'Stop'
if ($EmitStartupStages -and $Action -cne 'start') { throw 'Startup progress is only available for the start action.' }
$management = $operation.StartsWith('manage-')
$backup = $operation -in @('backup-status','backup-start','backup-verify')
if ($management) { $operation = $operation.Substring(7) }
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
[Console]::InputEncoding = New-Object Text.UTF8Encoding($false)
function Test-TradeLoomAppAssets {
  param([string]$PackageRoot, [string]$InstalledRoot, [string]$AssetMarker)
  # Only the shipped manifest supplies names. Never follow paths specified by an installed copy.
  try {
    $marker = [IO.FileInfo]::new([IO.Path]::Combine($PackageRoot, $AssetMarker))
    if (-not $marker.Exists -or $marker.Length -lt 1 -or $marker.Length -gt 16384) { return $false }
    $manifest = [IO.File]::ReadAllText($marker.FullName) | ConvertFrom-Json -ErrorAction Stop
    $paths = $manifest.required
    if ($manifest -isnot [PSCustomObject] -or $manifest.desktop -isnot [string] -or
        $manifest.desktop -cne '6.18.0-rc.61' -or $paths -isnot [array] -or $paths.Count -gt 192) { return $false }
    foreach ($key in @('enterprise_portal/templates/enterprise_portal/service_home.html',
                       'enterprise_portal/portable_canvas.py',
                       'enterprise_portal/templates/enterprise_portal/workbench_workflow_canvas.html',
                       'enterprise_portal/static/enterprise_portal/workbench-workflow-canvas.css',
                       'enterprise_portal/static/enterprise_portal/dsh-workflow.css',
                       'enterprise_portal/static/enterprise_portal/workbench-workflow-canvas.js',
                       'enterprise_portal/static/enterprise_portal/workbench-workflow-node-editor.js',
                       'enterprise_portal/static/enterprise_portal/dsh-workflow-geometry.js',
                       'enterprise_portal/management/commands/prepare_enterprise_startup.py',
                       'enterprise_portal/workbooks.py',
                       'workbench/intake/api.py',
                       'workbench/intake/parser.py',
                       'enterprise_portal/policy.py',
                       'enterprise_portal/middleware.py',
                       'enterprise_portal/customer_breaks.py',
                       'enterprise_portal/templates/enterprise_portal/overview_display.html',
                       'enterprise_portal/templates/enterprise_portal/trade_recall.html',
                       'enterprise_portal/templates/enterprise_portal/trade.html',
                       'enterprise_portal/templates/enterprise_portal/portal_access_denied.html',
                       'enterprise_portal/static/enterprise_portal/overview_display.css',
                       'workbench/templates/workbench/customer_snapshot.html',
                       'enterprise_portal/migrations/0065_entry_submission.py',
                       'enterprise_portal/models.py',
                       'enterprise_portal/static/enterprise_portal/reply-duration.js',
                       'enterprise_portal/static/enterprise_portal/registration-tabs.js',
                       'enterprise_portal/static/enterprise_portal/trade-section-links.js',
                       'enterprise_portal/static/enterprise_portal/catalog-images.js',
                       'workbench/static/workbench/products-tabs.js',
                       'enterprise_portal/templates/enterprise_portal/catalog_images.html',
                       'workbench/templates/workbench/products.html',
                       'workbench/templates/workbench/home.html',
                       'enterprise_portal/trade_cash.py',
                       'workbench/static/workbench/styles.css',
                       'workbench/templates/workbench/intake_sources.html',
                       'workbench/templates/workbench/enterprise_source_field_preview.html',
                       'workbench/intake/mapping.py',
                       'workbench/static/workbench/enterprise-source-fields.js',
                       'enterprise_portal/trade_attributes.py',
                       'enterprise_portal/trade_units.py',
                       'enterprise_portal/trade_scorecard.py',
                       'workbench/static/workbench/sku-ledger.js',
                       'enterprise_portal/templates/enterprise_portal/directory.html',
                       'enterprise_portal/market_trials.py',
                       'workbench/templates/workbench/owner_market_trials.html',
                       'enterprise_portal/delivery_versions.py',
                       'workbench/templates/workbench/deliverable_versions.html',
                       'enterprise_portal/business_workflows.py',
                       'enterprise_portal/retail_pages.py',
                       'enterprise_portal/trade_logic.py',
                       'enterprise_portal/assistant_records.py',
                       'enterprise_portal/templates/enterprise_portal/trade_parcel_report.html',
                       'enterprise_portal/trade_buyer.py',
                       'enterprise_portal/trade_visit.py',
                       'enterprise_portal/trade_samples.py',
                       'enterprise_portal/static/enterprise_portal/trade-row.js',
                       'enterprise_portal/trade_style_report.py',
                       'enterprise_portal/workbook_review.py',
                       'enterprise_portal/trade_payment_check.py',
                       'enterprise_portal/owner_sku_catalog.py',
                       'enterprise_portal/owner_sku_transfer.py',
                       'enterprise_portal/workbook_pictures.py',
                       'enterprise_portal/templates/enterprise_portal/workbook_print.html',
                       'enterprise_portal/trade_artwork.py',
                       'enterprise_portal/trade_payables.py',
                       'enterprise_portal/trade_recall.py',
                       'enterprise_portal/trade_evidence.py',
                       'enterprise_portal/trade_price_trial.py',
                       'enterprise_portal/trade_wages.py',
                       'enterprise_portal/trade_forms.py',
                       'enterprise_portal/trade_bom.py',
                       'enterprise_portal/company_profile.py',
                       'enterprise_portal/purchase_draft.py',
                       'enterprise_portal/trade_market_sample.py',
                       'workbench/prospecting/routes.py',
                       'enterprise_portal/static/enterprise_portal/console.js',
                       'enterprise_portal/trade_contacts.py',
                       'enterprise_portal/save_confirmation.py',
                       'workbench/static/workbench/inquiry-transcript.js')) {
      if ($paths -cnotcontains $key) { return $false }
    }
    # Match packagedServiceState. Both groups come from the package, never from the installed copy.
    $updates = $manifest.updateFiles
    if ($updates -isnot [array] -or $updates.Count -ne 84 -or
        $updates -cnotcontains 'enterprise_portal/static/enterprise_portal/stock-entry-readonly.js') { return $false }
    $paths = $paths + $updates
    $seen = [Collections.Generic.HashSet[string]]::new()
    $extraAssets = @(
      'enterprise_portal/static/enterprise_portal/deadlines.js',
      'enterprise_portal/static/enterprise_portal/journey-return.js',
      'enterprise_portal/static/enterprise_portal/material-preview.js',
      'enterprise_portal/static/enterprise_portal/material-surface.js',
      'enterprise_portal/static/enterprise_portal/panel-snapshot.js',
      'enterprise_portal/static/enterprise_portal/stock-entry-readonly.js',
      'enterprise_portal/static/enterprise_portal/swatch-search.js',
      'enterprise_portal/static/enterprise_portal/trade-demand.js',
      'enterprise_portal/static/enterprise_portal/workflow-record-target.js',
      'workbench/static/workbench/artifact-browser.js',
      'workbench/static/workbench/delivery-return.js',
      'workbench/static/workbench/enterprise-customer.js',
      'workbench/static/workbench/intake.js',
      'workbench/static/workbench/owner-customer-followup.js',
      'workbench/static/workbench/inquiry-transcript.js',
      'enterprise_portal/static/enterprise_portal/workbench-workflow-canvas.js',
      'enterprise_portal/static/enterprise_portal/workbench-workflow-node-editor.js',
      'enterprise_portal/static/enterprise_portal/dsh-workflow-geometry.js',
      'workbench/static/workbench/sku-ledger.js',
      'workbench/static/workbench/enterprise-source-fields.js',
      'enterprise_portal/static/enterprise_portal/console.js',
      'enterprise_portal/static/enterprise_portal/reply-duration.js',
      'enterprise_portal/static/enterprise_portal/registration-tabs.js',
      'enterprise_portal/static/enterprise_portal/live-permissions.js',
      'enterprise_portal/static/enterprise_portal/trade-section-links.js',
      'enterprise_portal/static/enterprise_portal/catalog-images.js',
      'workbench/static/workbench/products-tabs.js',
      'enterprise_portal/static/enterprise_portal/trade-row.js',
      'config/enterprise_settings.py',
      'enterprise_portal/static/enterprise_portal/receipt-ocr/v1/tesseract-core-lstm.wasm.js',
      'enterprise_portal/static/enterprise_portal/receipt-ocr/v1/chi_sim.traineddata',
      'enterprise_portal/static/enterprise_portal/receipt-ocr/v1/LICENSE-core.txt',
      'enterprise_portal/static/enterprise_portal/receipt-ocr/v1/LICENSE-data.txt',
      'enterprise_portal/static/enterprise_portal/receipt-ocr/v1/reader.js',
      'enterprise_portal/static/enterprise_portal/receipt-ocr/v1/worker.js',
      'enterprise_portal/static/enterprise_portal/receipt-ocr/v1/NOTICE.txt'
    )
    foreach ($relative in $paths) {
      if ($relative -isnot [string] -or
          ($extraAssets -cnotcontains $relative -and
           $relative -cnotmatch '^(?:enterprise_portal|workbench)/(?:[a-z0-9_-]+/)*[a-z0-9_-]+\.(?:html|css|py)\z') -or
          -not $seen.Add($relative)) { return $false }
    }
    # Read only the package's fixed inventory. Keep the historical groups and
    # their limits independent. Preserve empty supplemental Python initializers.
    $inventory = 'enterprise_portal/desktop-business-v1.txt'
    $index = [IO.FileInfo]::new([IO.Path]::Combine($PackageRoot, $inventory))
    if (-not $index.Exists -or $index.Length -lt 1 -or $index.Length -gt 65536) { return $false }
    $body = [Text.Encoding]::UTF8.GetString([IO.File]::ReadAllBytes($index.FullName)).Replace("`r`n", "`n")
    if (-not $body.EndsWith("`n")) { return $false }
    $names = $body.Substring(0, $body.Length - 1).Split([char]10)
    if ($names.Count -gt 1024) { return $false }
    $allowed = '^(?:manage\.py|config/(?:[a-z0-9_-]+/)*[a-z0-9_-]+\.py|(?:enterprise_portal|workbench)/(?:[a-z0-9_-]+/)*[a-z0-9_-]+\.(?:html|css|py)|(?:enterprise_portal|workbench)/static/(?:[a-z0-9_-]+/)*[a-z0-9_-]+\.(?:js|svg)|workbench/(?:native_artifact_validator\.mjs|workflow_definition_validator\.mjs|intent/(?:prompt\.md|rules\.json)))\z'
    $previous = ''
    $emptyAllowed = [Collections.Generic.HashSet[string]]::new()
    foreach ($name in $names) {
      if ($name.Length -gt 240 -or $name -cnotmatch $allowed -or
          [string]::CompareOrdinal($previous, $name) -ge 0 -or -not $seen.Add($name)) { return $false }
      if ($name.EndsWith('/__init__.py')) { $null = $emptyAllowed.Add($name) }
      $previous = $name
    }
    $payload = ($manifest.required -join "`n") + "`n`n" + ($updates -join "`n") + "`n`n" + $body
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
      $digest = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($payload))).Replace('-', '').ToLowerInvariant()
    } finally { $sha.Dispose() }
    if ($manifest.businessIndex -isnot [string] -or $manifest.businessIndex -cne $digest) { return $false }
    foreach ($relative in (@($AssetMarker, $inventory) + $paths + $names)) {
      $source = [IO.FileInfo]::new([IO.Path]::Combine($PackageRoot, $relative))
      if (-not $source.Exists -or ($source.Length -lt 1 -and -not $emptyAllowed.Contains($relative)) -or
          $source.Length -gt 4MB) { return $false }
      if ($InstalledRoot) {
        $installed = [IO.FileInfo]::new([IO.Path]::Combine($InstalledRoot, $relative))
        if (-not $installed.Exists -or $installed.Length -ne $source.Length -or
            -not [Linq.Enumerable]::SequenceEqual([IO.File]::ReadAllBytes($source.FullName),
                                                  [IO.File]::ReadAllBytes($installed.FullName))) { return $false }
      }
    }
    return $true
  } catch { return $false }
}

function Write-ServerStartupStage([string]$Stage) {
  if ($EmitStartupStages -and $Stage -ceq 'runtime-files') { [Console]::Out.WriteLine("TL_SERVER_STAGE:$Stage") }
}
. (Join-Path $PSScriptRoot 'EnterpriseServerHttps.ps1')
. (Join-Path $PSScriptRoot 'EnterpriseWebProcess.ps1')
$root = [IO.Path]::GetFullPath($DataRoot)
if ($backup -and $root.Length -gt 3) { $root = $root.TrimEnd('\') }
$configFile = Join-Path $root 'server-config.json'
$startupMutex = $null
$startupLock = $false
$ownerStartFailure = 'local-owner-start-failed'
$freshInstallCompleted = $false

function Assert-ProcessOwner($Process) {
  $owner = Invoke-CimMethod -InputObject $Process -MethodName GetOwnerSid -ErrorAction Stop
  if ($owner.ReturnValue -ne 0 -or $owner.Sid -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value) { throw '服务进程 Windows 账号归属不符；未操作该进程。' }
}
function Get-NativeAccountConnections {
  $netstat = Join-Path $env:SystemRoot 'System32\netstat.exe'
  $connections = & $netstat -ano -p TCP
  if ($LASTEXITCODE -ne 0) { throw '未取得本机监听列表。' }
  foreach ($connection in $connections) {
    if ($connection -match '^\s*TCP\s+([\d.]+):(\d+)\s+([\d.]+):(\d+)\s+\S+\s+(\d+)\s*$') {
      [pscustomobject]@{ LocalAddress=$Matches[1]; LocalPort=[int]$Matches[2]; RemoteAddress=$Matches[3]; RemotePort=[int]$Matches[4]; OwningProcess=[int]$Matches[5] }
    }
  }
}
function Assert-DatabaseOwner($Config, [object[]]$PgListeners = $null, [switch]$UseListenerSnapshot) {
  $pgListeners = if ($UseListenerSnapshot) { @($PgListeners) } else {
    @(Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort ([int]$Config.postgres_port) -State Listen -ErrorAction SilentlyContinue)
  }
  $pgPidFile = Join-Path $Config.postgres_data 'postmaster.pid'
  $pgPid = 0
  if (Test-Path -LiteralPath $pgPidFile) { $null = [int]::TryParse((Get-Content -LiteralPath $pgPidFile -TotalCount 1), [ref]$pgPid) }
  $pgProcess = if ($pgPid -gt 0) { Get-CimInstance Win32_Process -Filter "ProcessId=$pgPid" -ErrorAction SilentlyContinue } else { $null }
  if ($pgProcess) {
    if ($pgProcess.ExecutablePath -ine (Join-Path $Config.runtime_root 'postgresql\bin\postgres.exe') -or -not $pgProcess.CommandLine.Replace('/','\').Contains(([string]$Config.postgres_data).Replace('/','\'))) { throw '数据库进程路径或数据目录归属不符。' }
    Assert-ProcessOwner $pgProcess
    if ($pgListeners.Count -ne 1 -or $pgListeners[0].OwningProcess -ne $pgPid) { throw '数据库端口归属不符；未执行管理员操作。' }
    return $true
  }
  if ($pgListeners.Count -gt 0) { throw '数据库端口由其他进程占用；未操作该进程。' }
  return $false
}
function Assert-PrivateBackupPath([switch]$RootOnly, [switch]$Offline) {
  $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
  $allowed = @($sid, 'S-1-5-18', 'S-1-5-32-544', 'S-1-3-4')
  $inherit = [Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [Security.AccessControl.InheritanceFlags]::ObjectInherit
  $current = [IO.DirectoryInfo]::new($root)
  while ($null -ne $current) {
    if (-not $current.Exists -or ($current.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
      throw 'The backup data root requires ordinary directories.'
    }
    $current = $current.Parent
  }
  $directories = if ($RootOnly) { @($root, (Join-Path $root 'secrets')) } else { @($root, (Join-Path $root 'backups'), (Join-Path $root 'backups\database')) }
  if ($Offline) { $directories += (Join-Path $root 'backups\database\offline') }
  foreach ($directory in $directories) {
    if (-not (Test-Path -LiteralPath $directory)) { continue }
    $item = Get-Item -LiteralPath $directory -Force
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
      throw 'The backup location requires ordinary directories.'
    }
    $acl = [IO.Directory]::GetAccessControl($directory)
    $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid) {
      throw 'The backup location is not owned by this installation user.'
    }
    $privateInheritance = $false
    foreach ($rule in $rules) {
      if ($rule.AccessControlType -ne 'Allow') { continue }
      if ($rule.IdentityReference.Value -notin $allowed) {
        throw 'The backup location allows access by other users.'
      }
      if ($rule.IdentityReference.Value -eq $sid -and $rule.InheritanceFlags -eq $inherit -and
          $rule.PropagationFlags -eq 'None' -and $rule.FileSystemRights -eq 'FullControl') {
        $privateInheritance = $true
      }
    }
    if (-not $privateInheritance) { throw 'The backup location ACL does not protect newly created files.' }
  }
}
function Read-OwnedConfiguration {
  $config = Get-Content -LiteralPath $configFile -Raw -Encoding UTF8 | ConvertFrom-Json
  if ([IO.Path]::GetFullPath([string]$config.install_root).TrimEnd('\') -ine $root.TrimEnd('\')) { throw '配置归属与数据目录不符；未修改现有安装。' }
  foreach ($pair in @(@('app_root','app'), @('runtime_root','runtime'), @('postgres_data','postgres-data'))) {
    if ([IO.Path]::GetFullPath([string]$config.($pair[0])).TrimEnd('\') -ine (Join-Path $root $pair[1]).TrimEnd('\')) { throw '配置中的应用、运行库或数据库目录归属不符；未操作现有安装。' }
  }
  return $config
}
function Get-OwnedState([switch]$AllowUnhealthy, [switch]$AllowStaleWebPid, [switch]$AllowStoppedDatabase, [switch]$BatchListeners, [switch]$IncludeConsoleTarget, [switch]$BeforeConfirmedStop) {
  $config = Read-OwnedConfiguration
  $consoleTarget = if ($IncludeConsoleTarget) { Get-EnterpriseConsoleTarget -Configuration $config } else { $null }
  $localConsoleTarget = if ($IncludeConsoleTarget -and -not (Get-EnterpriseHttpsEnabled -Configuration $config)) {
    "http://127.0.0.1:$([int]$config.http_port)/enterprise/console/"
  } else { $null }
  if ($BatchListeners) {
    $ports = @([int]$config.postgres_port, [int]$config.http_port) | Select-Object -Unique
    $startup = if ($Action -ceq 'start' -and -not ($UpgradeLocalOwner -or $UpgradeServer)) {
      Get-EnterpriseStartupSnapshot $ports
    }
    if ($startup) { $listenerSnapshot = $startup.Rows }
    else { $listenerSnapshot = @(Get-NetTCPConnection -State Listen -LocalPort $ports -ErrorAction SilentlyContinue) }
    $pgListeners = @($listenerSnapshot | Where-Object {
      $_.LocalAddress -eq '127.0.0.1' -and [int]$_.LocalPort -eq [int]$config.postgres_port
    })
    $databaseRunning = Assert-DatabaseOwner $config -PgListeners $pgListeners -UseListenerSnapshot
    $listeners = @($listenerSnapshot | Where-Object { [int]$_.LocalPort -eq [int]$config.http_port })
  } else {
    $databaseRunning = Assert-DatabaseOwner $config
    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort ([int]$config.http_port) -ErrorAction SilentlyContinue)
  }
  $python = Join-Path $config.runtime_root 'python\python.exe'
  $pidFile = Join-Path $root 'django.pid'
  $owned = $false
  if (Test-Path -LiteralPath $pidFile) {
    $marker = if ($AllowStaleWebPid) { Get-Item -LiteralPath $pidFile -Force }
    $serverPid = 0
    if (-not [int]::TryParse((Get-Content -LiteralPath $pidFile -Raw).Trim(), [ref]$serverPid)) { throw '服务 PID 文件无效；未修改现有安装。' }
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$serverPid" -ErrorAction SilentlyContinue
    if ($process) {
      $owned = Get-EnterpriseWebProcessKind $process $python $config.app_root ([int]$config.http_port)
      if ($owned) {
        Assert-ProcessOwner $process
      } elseif (-not $AllowStaleWebPid -or -not (Test-EnterpriseStaleWebPid $process $marker $serverPid $root $config)) {
        throw '保存的服务 PID 属于其他进程；未操作该进程。'
      }
    }
  }
  # Windows CIM may collapse two Waitress listeners with the same local tuple.
  $nativeWeb = @(Get-EnterpriseHttpListeners ([int]$config.http_port))
  if ($nativeWeb.Count -gt 0 -and (-not $owned -or $nativeWeb.Count -ne 1 -or
      $nativeWeb[0].LocalAddress -ne '127.0.0.1' -or $nativeWeb[0].OwningProcess -ne $serverPid)) {
    throw '本机 HTTP 端口存在其他监听，请先退出占用同一端口的实例。未操作其他进程。'
  }
  if ($owned -and $nativeWeb.Count -ne 1 -and -not $AllowUnhealthy) { throw '本机网页服务尚未开始监听，请稍后刷新。' }
  if ($listeners.Count -gt 0 -and (-not $owned -or @($listeners | Where-Object OwningProcess -ne $serverPid).Count -gt 0)) { throw 'HTTP 端口由其他进程占用；未操作该进程。' }
  if (-not $owned) {
    $stopped = @{ installed=$true; running=$false; database_running=$databaseRunning; healthy=$false; message='服务尚未启动。点击“启动服务”后检查管理员。' }
    if ($IncludeConsoleTarget) {
      $stopped.console_target = $consoleTarget
      if ($localConsoleTarget) { $stopped.local_console_target = $localConsoleTarget }
    }
    return $stopped
  }
  if ($operation -eq 'native-account-scope' -and ($listeners.Count -ne 1 -or $listeners[0].LocalAddress -ne '127.0.0.1')) { throw '未确认本安装的 HTTP 回环监听。' }
  $httpsEnabled = Get-EnterpriseHttpsEnabled -Configuration $config
  $authority = ''
  if ($httpsEnabled) { $authority = (Get-EnterpriseHttpsConfiguration -ExternalHttpsUrl ([string]$config.external_https_url)).Authority }
  # Only the confirmed stop discards this initial snapshot. Always probe a surviving web process on readback.
  $healthy = $false
  if (-not ($BeforeConfirmedStop -and $AllowUnhealthy -and $Action -ceq 'manage-stop')) {
    $healthy = Test-EnterpriseServerHealthMode -Port ([int]$config.http_port) -HttpsEnabled $httpsEnabled -PublicAuthority $authority
  }
  $databaseOnly = $AllowStoppedDatabase -and $owned -eq 'waitress' -and -not $databaseRunning
  if (-not $healthy -and -not $AllowUnhealthy -and -not $databaseOnly) { throw '本安装的服务进程存在，但健康检查失败；未停止或重启服务。' }
  if (-not $databaseRunning -and -not $AllowUnhealthy -and -not $databaseOnly) { throw '本安装数据库未运行；未执行管理员操作。' }
  $state = @{ installed=$true; running=$true; database_running=$databaseRunning; healthy=($healthy -and $databaseRunning); config=$config; python=$python; server_process=$process; web_process_kind=$owned }
  if ($IncludeConsoleTarget) {
    $state.console_target = $consoleTarget
    if ($localConsoleTarget) { $state.local_console_target = $localConsoleTarget }
  }
  return $state
}
function Invoke-AdminHelper($State, [string]$Operation, [string]$Payload = '') {
  $info = New-Object Diagnostics.ProcessStartInfo
  $info.FileName = $State.python
  $info.Arguments = '-B "' + (Join-Path $PSScriptRoot 'server-gui-admin.py') + '" "' + $root + '" ' + $Operation
  $info.WorkingDirectory = $State.config.app_root
  $info.UseShellExecute = $false
  $info.CreateNoWindow = $true
  $info.RedirectStandardInput = $true
  $info.RedirectStandardOutput = $true
  $info.RedirectStandardError = $true
  $info.EnvironmentVariables['PYTHONDONTWRITEBYTECODE'] = '1'
  $info.EnvironmentVariables['PYTHONIOENCODING'] = 'utf-8'
  $process = New-Object Diagnostics.Process
  $process.StartInfo = $info
  $null = $process.Start()
  if ($Payload) {
    $inputBytes = [Text.Encoding]::UTF8.GetBytes($Payload + [char]10)
    $process.StandardInput.BaseStream.Write($inputBytes, 0, $inputBytes.Length)
    $process.StandardInput.BaseStream.Flush()
    [Array]::Clear($inputBytes, 0, $inputBytes.Length)
  }
  $process.StandardInput.Close()
  $outputTask = $process.StandardOutput.ReadToEndAsync()
  $errorTask = $process.StandardError.ReadToEndAsync()
  $timeout = switch ($Operation) { 'backup-start' { 185000 } 'backup-verify' { 270000 } default { 30000 } }
  if (-not $process.WaitForExit($timeout)) { $process.Kill(); $process.Dispose(); throw '管理员检查超时；请刷新状态核实实际结果。' }
  $output = $outputTask.GetAwaiter().GetResult()
  $null = $errorTask.GetAwaiter().GetResult()
  $process.Dispose()
  try { return ($output | ConvertFrom-Json) } catch { throw '管理员助手未返回有效结果；未输出账号信息。' }
}
function ConvertTo-WindowsProcessArgument([string]$Value) {
  $slash = [string][char]92
  $builder = New-Object Text.StringBuilder
  [void]$builder.Append([char]34)
  $slashes = 0
  foreach ($character in $Value.ToCharArray()) {
    if ($character -eq [char]92) { $slashes++; continue }
    if ($character -eq [char]34) {
      if ($slashes -gt 0) { [void]$builder.Append($slash, (2 * $slashes)) }
      [void]$builder.Append($slash)
      [void]$builder.Append([char]34)
    } else {
      if ($slashes -gt 0) { [void]$builder.Append($slash, $slashes) }
      [void]$builder.Append($character)
    }
    $slashes = 0
  }
  if ($slashes -gt 0) { [void]$builder.Append($slash, (2 * $slashes)) }
  [void]$builder.Append([char]34)
  return $builder.ToString()
}
function Invoke-StandardServerStart($Config, [string]$DataRoot, [switch]$RecoverDatabaseOnly) {
  $powershell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
  $startScript = Join-Path $PSScriptRoot 'Start-EnterpriseServer.ps1'
  if (-not (Test-Path -LiteralPath $powershell -PathType Leaf) -or -not (Test-Path -LiteralPath $startScript -PathType Leaf)) {
    throw '无法找到本机服务启动组件。请检查安装文件后重试。'
  }
  if ($null -eq $Config -or [string]::IsNullOrWhiteSpace([string]$Config.install_root)) {
    throw '无法确认本机服务配置。请刷新服务状态后重试。'
  }
  if ([IO.Path]::GetFullPath([string]$Config.install_root).TrimEnd('\') -ine [IO.Path]::GetFullPath($DataRoot).TrimEnd('\')) {
    throw '服务启动目录与已验证安装不一致。未启动其他数据目录。'
  }
  $arguments = @('-NoLogo','-NoProfile','-NonInteractive','-ExecutionPolicy','RemoteSigned','-File',$startScript,'-DataRoot',$DataRoot)
  if ($RecoverDatabaseOnly) { $arguments += '-RecoverDatabaseOnly' }
  else { $arguments += '-ManagedGuiRetryDiagnostic' }
  if ($EmitStartupStages) { $arguments += '-EmitStartupStages' }
  $quotedArguments = @($arguments | ForEach-Object { ConvertTo-WindowsProcessArgument ([string]$_) })
  $info = New-Object Diagnostics.ProcessStartInfo
  $info.FileName = $powershell
  $info.Arguments = $quotedArguments -join ' '
  $info.WorkingDirectory = [string]$Config.app_root
  $info.UseShellExecute = $false
  $info.CreateNoWindow = $true
  $info.RedirectStandardOutput = $true
  $info.RedirectStandardError = $true
  $process = New-Object Diagnostics.Process
  $process.StartInfo = $info
  $startTimedOut = $false
  try {
    if (-not $process.Start()) { throw 'process start returned false' }
    # Drain asynchronously without collecting logs or waiting on descendant-held
    # pipe handles after the PowerShell child itself exits.
    $stderrDrain = $process.StandardError.BaseStream.CopyToAsync([IO.Stream]::Null)
    if ($EmitStartupStages) {
      $startupTimer = [Diagnostics.Stopwatch]::StartNew()
      $lineTask = $process.StandardOutput.ReadLineAsync()
      while (-not $process.HasExited) {
        $remaining = 540000 - [int][Math]::Floor($startupTimer.Elapsed.TotalMilliseconds)
        if ($remaining -le 0) { break }
        if ($lineTask.Wait([Math]::Min(100, $remaining))) {
          $line = $lineTask.GetAwaiter().GetResult()
          if ($null -eq $line) { break }
          if ($line -match '^TL_SERVER_STAGE:(runtime-files|postgresql|application|business-data|pages-access|web-service)$') {
            [Console]::Out.WriteLine($line)
          }
          $lineTask = $process.StandardOutput.ReadLineAsync()
        }
      }
      if (-not $process.HasExited) {
        $remaining = 540000 - [int][Math]::Floor($startupTimer.Elapsed.TotalMilliseconds)
        if ($remaining -le 0 -or -not $process.WaitForExit($remaining)) {
          $startTimedOut = $true
          try { $process.Kill() } catch { }
          throw '等待本机服务启动超时。请刷新服务状态并检查本机日志后重试。'
        }
      }
      $childExitCode = $process.ExitCode
    } else {
      $stdoutDrain = $process.StandardOutput.BaseStream.CopyToAsync([IO.Stream]::Null)
      if (-not $process.WaitForExit(540000)) {
        $startTimedOut = $true
        try { $process.Kill() } catch { }
        throw '等待本机服务启动超时。请刷新服务状态并检查本机日志后重试。'
      }
      $childExitCode = $process.ExitCode
    }
  } catch {
    if ($startTimedOut) { throw }
    throw '本机服务启动进程无法完成。请检查安装文件和本机日志后重试。'
  } finally {
    $process.Dispose()
  }
  if ($childExitCode -eq 79 -and -not $RecoverDatabaseOnly) { return 'windows-login-recovery-enable-failed' }
  if ($childExitCode -ne 0) { throw "本机服务启动失败（启动进程退出代码 $childExitCode）。请检查本机日志后重试。" }
}
function Test-WarmLocalHttpReuse($State, [string]$DataRoot) {
  # The normal start child also validates the install and performs HTTPS recovery
  # side effects. Reuse only when its local-HTTP fast path is provably applicable.
  if ($Action -cne 'start' -or $operation -cne 'start' -or $management -or
      -not ($State.running -and $State.healthy -and $State.database_running) -or
      $State.web_process_kind -cne 'waitress' -or
      (Get-EnterpriseHttpsEnabled -Configuration $State.config)) { return $false }
  try {
    $httpPort = [int]$State.config.http_port
    $startup = if (-not ($UpgradeLocalOwner -or $UpgradeServer)) { Get-EnterpriseStartupSnapshot $httpPort }
    if ($startup) { $webListeners = $startup.Rows }
    else { $webListeners = @(Get-NetTCPConnection -LocalPort $httpPort -State Listen -ErrorAction Stop) }
    if ($webListeners.Count -ne 1 -or $webListeners[0].LocalAddress -ne '127.0.0.1' -or
        $webListeners[0].OwningProcess -ne [int]$State.server_process.ProcessId) { return $false }
    $secretsFile = Join-Path $DataRoot 'secrets\service-secrets.json'
    if (-not (Test-Path -LiteralPath $secretsFile -PathType Leaf)) { return $false }
    # Match the child start's JSON parse precondition without exposing secret values.
    $null = Get-Content -LiteralPath $secretsFile -Raw | ConvertFrom-Json
    $python = Join-Path $State.config.runtime_root 'python\python.exe'
    $pgCtl = Join-Path $State.config.runtime_root 'postgresql\bin\pg_ctl.exe'
    $required = @($python, $pgCtl, (Join-Path $State.config.app_root 'manage.py'), [string]$State.config.postgres_data)
    foreach ($path in $required) { if (-not (Test-Path -LiteralPath $path)) { return $false } }
    if (-not (Test-Path -LiteralPath (Join-Path $DataRoot 'logs') -PathType Container)) { return $false }
    $powershell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $startScript = Join-Path $PSScriptRoot 'Start-EnterpriseServer.ps1'
    return (Test-Path -LiteralPath $powershell -PathType Leaf) -and (Test-Path -LiteralPath $startScript -PathType Leaf)
  } catch { return $false }
}
function Read-NativeAccountScope($InputPayload) {
  if ($InputPayload.origin -isnot [string] -or $InputPayload.sessionKey -isnot [string] -or
      $InputPayload.sessionKey -cnotmatch '^[a-z0-9]{32}$' -or $InputPayload.identity -isnot [string]) { return @{} }
  if ($InputPayload.identity) {
    if ($InputPayload.identity -cnotmatch '^([0-9]{4,5}):([1-9][0-9]{0,9}):([1-9][0-9]{0,18})$') { return @{} }
    $anchorPort = [int]$Matches[1]
    $serverId = [int]$Matches[2]
    $creation = [long]$Matches[3]
    $config = Read-OwnedConfiguration
    $savedPid = (Get-Content -LiteralPath (Join-Path $root 'django.pid') -Raw).Trim()
    if ($anchorPort -ne [int]$config.http_port -or $savedPid -cne [string]$serverId) { return @{} }
    $precision = 1
  } else {
    $state = Get-OwnedState
    if (-not ($state.running -and $state.healthy)) { return @{} }
    $config = $state.config
    $serverId = [int]$state.server_process.ProcessId
    $creation = $state.server_process.CreationDate.ToUniversalTime().Ticks
    # WMI reports creation time to microsecond precision. The cached value uses the process handle's ticks.
    $precision = 10
  }
  if (-not (Get-EnterpriseHttpsEnabled -Configuration $config)) { return @{} }
  $https = Get-EnterpriseHttpsConfiguration -ExternalHttpsUrl ([string]$config.external_https_url)
  if (-not $https.Enabled -or $InputPayload.origin -cne $https.Origin) { return @{} }
  $port = [int]$config.http_port
  if ($port -lt 1024 -or $port -gt 65535) { return @{} }

  $server = [Diagnostics.Process]::GetProcessById($serverId)
  $client = [Net.Sockets.TcpClient]::new([Net.Sockets.AddressFamily]::InterNetwork)
  try {
    # Keep the validated process handle alive and check the connected socket before sending the cookie.
    $null = $server.Handle
    $started = $server.StartTime.ToUniversalTime().Ticks
    if ([Math]::Abs($started - $creation) -ge $precision -or
        $server.MainModule.FileName -ine (Join-Path $config.runtime_root 'python\python.exe')) { return @{} }
    $client.Connect([Net.IPAddress]::Loopback, $port)
    $clientPort = $client.Client.LocalEndPoint.Port
    $peer = @(Get-NativeAccountConnections | Where-Object {
      $_.LocalAddress -eq '127.0.0.1' -and $_.LocalPort -eq $port -and
      $_.RemoteAddress -eq '127.0.0.1' -and $_.RemotePort -eq $clientPort
    })
    if ($server.HasExited -or $peer.Count -ne 1 -or $peer[0].OwningProcess -ne $server.Id) { return @{} }

    $stream = $client.GetStream()
    $stream.ReadTimeout = 2000
    $stream.WriteTimeout = 2000
    $request = "GET /enterprise/workbench/assistant-scope/ HTTP/1.0`r`nHost: $($https.Authority)`r`nX-Forwarded-Proto: https`r`nCookie: sessionid=$($InputPayload.sessionKey)`r`nConnection: close`r`n`r`n"
    $bytes = [Text.Encoding]::ASCII.GetBytes($request)
    try { $stream.Write($bytes, 0, $bytes.Length) } finally { [Array]::Clear($bytes, 0, $bytes.Length) }

    $bytes = [byte[]]::new(4096)
    $offset = 0
    while ($offset -lt $bytes.Length) {
      $read = $stream.Read($bytes, $offset, $bytes.Length - $offset)
      if ($read -eq 0) { break }
      $offset += $read
    }
    if ($offset -eq $bytes.Length -or $server.HasExited) { return @{} }
    $response = [Text.Encoding]::UTF8.GetString($bytes, 0, $offset)
    if ($response -cnotmatch '\AHTTP/1\.[01] 200 [^\r\n]+\r\n') { return @{} }
    $boundary = $response.IndexOf("`r`n`r`n", [StringComparison]::Ordinal)
    if ($boundary -lt 0) { return @{} }
    $scope = $response.Substring($boundary + 4) | ConvertFrom-Json
    if ($scope.scope -isnot [string] -or $scope.revision -isnot [string] -or
        $scope.scope -cnotmatch '^[a-f0-9]{64}$' -or $scope.revision -cnotmatch '^[a-f0-9]{64}$') { return @{} }
    $identity = "${port}:$($server.Id):$started"
    return @{ scope=$scope.scope; revision=$scope.revision; identity=$identity }
  } finally {
    $client.Dispose()
    $server.Dispose()
  }
}
try {
  if ($management -and $operation -in @('stop','restart')) {
    $confirmationRequired = '停止或重启需要在管理助手中明确确认；服务未变更。'
    $confirmationLine = [Console]::ReadLine()
    if ([string]::IsNullOrWhiteSpace($confirmationLine)) { throw $confirmationRequired }
    try { $confirmation = ConvertFrom-Json -InputObject $confirmationLine -ErrorAction Stop }
    catch { throw $confirmationRequired }
    if ($confirmation -isnot [pscustomobject] -or @($confirmation.PSObject.Properties).Count -ne 1 -or
        $confirmation.confirmed -isnot [bool] -or -not $confirmation.confirmed) { throw $confirmationRequired }
  }
  if ($operation -in @('start','stop','restart','activate-https')) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $mutexKey = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes(([Security.Principal.WindowsIdentity]::GetCurrent().User.Value + $root.ToLowerInvariant())))).Replace('-','') } finally { $sha.Dispose() }
    $startupMutex = New-Object Threading.Mutex($false, ('Global\TradeLoomServerStartup-' + $mutexKey))
    try { $startupLock = $startupMutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $startupLock = $true }
    if (-not $startupLock) {
      $ownerStartFailure = 'local-owner-start-busy'
      throw '此数据目录正在由另一个启动器准备服务，请稍后刷新状态。'
    }
  }
  # RC.60 and earlier RC.61 candidates can carry an older private app.
  $assetMarker = 'enterprise_portal\desktop-assets-v14.json'
  $assetPackage = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
  if ($UpgradeServer) {
    if ($Action -cne 'start' -or $LocalOwnerSession -or $UpgradeLocalOwner -or $EmitStartupStages -or
        -not [Console]::IsOutputRedirected -or -not [Console]::IsInputRedirected -or
        [Console]::ReadLine() -cne '{"confirmed":true}') { throw 'Explicit Server upgrade confirmation required.' }
    $package = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
    $updater = Join-Path $package 'Update-EnterpriseServer.ps1'
    $module = 'enterprise_portal\templates\enterprise_portal\service_home.html'
    Assert-PrivateBackupPath -RootOnly
    $existing = Read-OwnedConfiguration
    if ($root.TrimEnd('\') -ieq (Join-Path $env:LOCALAPPDATA 'TradeLoomLocalOwner\Data') -or
        (Test-Path -LiteralPath (Join-Path $root 'secrets\local-owner.dpapi')) -or
        (Test-Path -LiteralPath (Join-Path $package 'local-owner-edition.json')) -or
        (Test-TradeLoomAppAssets -PackageRoot $package -InstalledRoot $existing.app_root -AssetMarker $assetMarker) -or
        -not (Test-TradeLoomAppAssets -PackageRoot $package -AssetMarker $assetMarker) -or
        -not (Test-Path -LiteralPath (Join-Path $existing.app_root 'enterprise_portal\console_views.py') -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $package $module) -PathType Leaf) -or
        -not (Test-Path -LiteralPath $updater -PathType Leaf)) { throw 'Not an eligible Server installation.' }
    foreach ($item in @(Get-ChildItem -LiteralPath $root -Recurse -Force)) {
      if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked installation contents are not supported.' }
    }
    # Hold the startup lock through verification, cold backup, update and restart.
    $previous = Get-OwnedState -BatchListeners
    $connectorStopped = $true
    & (Join-Path $PSScriptRoot 'Stop-EnterpriseServer.ps1') -DataRoot $root -ConnectorStopped ([ref]$connectorStopped) *> $null
    if (-not $connectorStopped) { throw 'Unable to confirm connector shutdown.' }
    & $updater -DataRoot $root *> $null
    $updated = Get-OwnedState -BatchListeners
    if (-not $updated.healthy -or
        -not (Test-TradeLoomAppAssets -PackageRoot $package -InstalledRoot $existing.app_root -AssetMarker $assetMarker) -or
        -not (Test-Path -LiteralPath (Join-Path $existing.app_root $module) -PathType Leaf)) {
      throw 'Server update could not be verified.'
    }
    @{ok=$true} | ConvertTo-Json -Compress
    exit 0
  }
  if ($UpgradeLocalOwner -and (-not $LocalOwnerSession -or $Action -cne 'start' -or -not [Console]::IsInputRedirected -or
      [Console]::ReadLine() -cne '{"confirmed":true}')) { throw 'Explicit Local Owner upgrade confirmation required.' }
  if ($LocalOwnerSession) {
    $marker = Join-Path $PSScriptRoot '..\local-owner-edition.json'
    $expected = Join-Path $env:LOCALAPPDATA 'TradeLoomLocalOwner\Data'
    if ($Action -cne 'start' -or -not [Console]::IsOutputRedirected -or $root -ine $expected -or
        [IO.File]::ReadAllText($marker) -cne '{"format":1,"edition":"local-owner"}') {
      throw 'Invalid Local Owner package or installation.'
    }
    for ($directory = [IO.DirectoryInfo]::new($root); $directory; $directory = $directory.Parent) {
      if ($directory.Exists -and ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Local Owner requires ordinary directories.'
      }
    }
    if (Test-Path -LiteralPath $configFile) {
      Assert-PrivateBackupPath -RootOnly
      $existing = Read-OwnedConfiguration
      if (Get-EnterpriseHttpsEnabled -Configuration $existing) { throw 'Local Owner requires private HTTP.' }
      $installedOwner = Join-Path $existing.app_root 'enterprise_portal\local_owner.py'
      $installedHome = Join-Path $existing.app_root 'enterprise_portal\templates\enterprise_portal\service_home.html'
      $hasOwnerApp = Test-Path -LiteralPath $installedOwner -PathType Leaf
      if (-not $hasOwnerApp -or -not (Test-Path -LiteralPath $installedHome -PathType Leaf) -or
          -not (Test-TradeLoomAppAssets -PackageRoot $assetPackage -InstalledRoot $existing.app_root -AssetMarker $assetMarker)) {
        # The previous edition's installed Django code lives separately in Data\app.
        # Do not start that backend or stop a live service before consent.
        $package = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
        if ($existing.https_enabled -isnot [bool] -or $existing.https_enabled -or
            -not (Test-TradeLoomAppAssets -PackageRoot $package -AssetMarker $assetMarker) -or
            (Test-Path -LiteralPath (Join-Path $root 'cloudflare-private')) -or
            (-not $hasOwnerApp -and (Test-Path -LiteralPath (Join-Path $root 'secrets\local-owner.dpapi'))) -or
            -not (Test-Path -LiteralPath (Join-Path $package 'enterprise_portal\templates\enterprise_portal\service_home.html') -PathType Leaf) -or
            -not (Test-Path -LiteralPath (Join-Path $existing.app_root 'enterprise_portal\email_login.py') -PathType Leaf) -or
            -not (Test-Path -LiteralPath (Join-Path $package 'enterprise_portal\local_owner.py') -PathType Leaf) -or
            -not (Test-Path -LiteralPath (Join-Path $package 'Update-LocalOwnerServer.ps1') -PathType Leaf)) {
          throw 'Cannot confirm a supported private Local Owner upgrade.'
        }
        if (-not $UpgradeLocalOwner) {
          @{ok=$false; reason='local-owner-upgrade-required'} | ConvertTo-Json -Compress
          exit 0
        }
        # The startup mutex spans shutdown, the standard cold updater and revalidation.
        # Recheck process paths, Windows owners and listeners before touching a service.
        foreach ($item in @(Get-ChildItem -LiteralPath $root -Recurse -Force)) {
          if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked installation contents are not supported.' }
        }
        $previous = Get-OwnedState -BatchListeners
        if ($previous.running -and -not (Test-WarmLocalHttpReuse $previous $root)) {
          throw 'Unable to verify the previous private Local Owner service.'
        }
        if ($previous.running -or $previous.database_running) {
          & (Join-Path $PSScriptRoot 'Stop-EnterpriseServer.ps1') -DataRoot $root *> $null
        }
        & (Join-Path $package 'Update-LocalOwnerServer.ps1') *> $null
        if (-not (Test-Path -LiteralPath $installedOwner -PathType Leaf) -or
            -not (Test-TradeLoomAppAssets -PackageRoot $package -InstalledRoot $existing.app_root -AssetMarker $assetMarker) -or
            -not (Test-Path -LiteralPath $installedHome -PathType Leaf)) { throw 'Local Owner upgrade did not finish.' }
      } elseif ($UpgradeLocalOwner) { throw 'Local Owner installation has changed since confirmation.' }
    } elseif ($UpgradeLocalOwner) { throw 'No Local Owner installation to upgrade.' }
  } elseif ($Action -in @('status','status-console-target','start','open','manage-start','manage-restart','manage-activate-https') -and
            (Test-Path -LiteralPath $configFile -PathType Leaf)) {
    # A recovery window cannot consent to a backend upgrade. Keep stop and backup available.
    $installedApp = Join-Path $root 'app'
    if (-not (Test-TradeLoomAppAssets -PackageRoot $assetPackage -InstalledRoot $installedApp -AssetMarker $assetMarker) -or
        -not (Test-Path -LiteralPath (Join-Path $installedApp 'enterprise_portal\templates\enterprise_portal\service_home.html') -PathType Leaf)) {
      throw '本机服务需要升级。请先从开始菜单打开新版织贸服务端，确认保留数据并升级，再重试。'
    }
  }
  if ($backup) { Assert-PrivateBackupPath }
  if (-not (Test-Path -LiteralPath $configFile -PathType Leaf)) {
    if ($backup) { throw 'Missing installation configuration.' }
    if (Test-Path -LiteralPath $root) {
      if (@(Get-ChildItem -LiteralPath $root -Force).Count -gt 0) {
        if ($LocalOwnerSession) { $ownerStartFailure = 'local-owner-incomplete-data' }
        throw '数据目录非空但缺少安装配置，可能是未完成安装。已保留全部文件；请另选空目录，或由管理员核查并备份后处理。'
      }
    }
    if ($operation -ne 'start') { @{ ok=$true; installed=$false; running=$false; message='尚未安装。点击“启动服务”准备本机服务，再自行创建首个管理员。' } | ConvertTo-Json -Compress; exit 0 }
    if (-not (Test-TradeLoomAppAssets -PackageRoot $assetPackage -AssetMarker $assetMarker)) {
      throw '安装文件不完整，请使用同一版本的完整安装包。'
    }
    if (-not $RuntimeSource) { $RuntimeSource = Join-Path $PSScriptRoot '..\enterprise-runtime-bundle' }
    if (-not (Test-Path -LiteralPath $RuntimeSource -PathType Container)) { throw '缺少服务运行库。请使用完整服务器包，或通过 -RuntimeSource 指定受信运行库目录。' }
    if ($EmitStartupStages) { Write-ServerStartupStage 'runtime-files' }
    $installArgs = @{ DataRoot = $root; RuntimeSource = $RuntimeSource; Port = $Port; PostgresPort = $PostgresPort; DeferAdministratorSetup = $true }
    if ($LocalOwnerSession) {
      # A new Server may still be copying its runtime or applying migrations.
      # Its intended ports are not necessarily listening yet.
      if ($Port -eq 27417 -and $PostgresPort -ne 27418) { $installArgs.Port = 27418 }
      if ($PostgresPort -eq 56427 -and $Port -ne 56428) { $installArgs.PostgresPort = 56428 }
      $installArgs.SelectAvailablePorts = $true
    }
    if ($EmitStartupStages) { $installArgs.EmitStartupStages = $true }
    & (Join-Path $PSScriptRoot 'Install-EnterpriseServer.ps1') @installArgs *> $null
    $freshInstallCompleted = $true
  }
  if ($operation -eq 'native-account-scope') {
    $scope = Read-NativeAccountScope ([Console]::ReadLine() | ConvertFrom-Json)
    $scope | ConvertTo-Json -Compress
    exit 0
  }
  $state = Get-OwnedState -BeforeConfirmedStop:($Action -ceq 'manage-stop') -AllowUnhealthy:$management -AllowStaleWebPid:($operation -in @('status','status-console-target','start')) -AllowStoppedDatabase:($operation -eq 'start') -BatchListeners:($operation -in @('status','status-console-target','company-read','stop') -or $Action -eq 'start') -IncludeConsoleTarget:($Action -in @('status-console-target','manage-status','company-read'))
  if ($backup) {
    if (-not ($state.running -and $state.healthy)) { throw 'The owned server is not healthy.' }
    $payload = [Console]::ReadLine()
    if (-not $payload -or $payload.Length -gt 1024) {
      @{ ok=$false; code='denied' } | ConvertTo-Json -Compress
      exit 1
    }
    if ($operation -eq 'backup-verify' -and ($payload | ConvertFrom-Json).copy -ceq 'offline') {
      Assert-PrivateBackupPath -Offline
    }
    Invoke-AdminHelper $state $operation $payload | ConvertTo-Json -Compress
    exit 0
  }
  if ($operation -eq 'activate-https') {
    $activation = [Console]::ReadLine() | ConvertFrom-Json
    $fields = @($activation.PSObject.Properties.Name | Sort-Object) -join ','
    if (($fields -cne 'current,origin' -and $fields -cne 'cloudflare,current,origin') -or
        ($fields -ceq 'cloudflare,current,origin' -and ($activation.cloudflare -isnot [bool] -or -not $activation.cloudflare)) -or
        $activation.origin -isnot [string] -or $activation.current -isnot [string] -or
        $activation.origin.Length -gt 254 -or $activation.current.Length -gt 254) { throw '连接地址请求无效。' }
    $target = Get-EnterpriseHttpsConfiguration -ExternalHttpsUrl $activation.origin
    if (-not $target.Enabled -or $activation.origin -cne $target.Origin) { throw '请输入有效的 HTTPS 服务器地址。' }
    if (-not ($state.running -and $state.healthy)) { throw '请先启动本安装的服务并检查健康状态。' }
    if (Get-EnterpriseHttpsEnabled -Configuration $state.config) { throw 'HTTPS 已启用。请使用服务器维护脚本更换或关闭当前地址。' }
    $current = "http://127.0.0.1:$($state.config.http_port)"
    if ($activation.current -ine $current) { throw '当前连接地址已经变化，请重新登录后再试。' }
    $externalVerificationDiagnostic = $null
    $postCommitRecoveryDiagnostic = $null
    $verifyOptions = @{
      ExternalVerificationDiagnostic = [ref]$externalVerificationDiagnostic
      PostCommitRecoveryDiagnostic = [ref]$postCommitRecoveryDiagnostic
    }
    if ($activation.cloudflare) {
      $identity = Invoke-AdminHelper $state 'company-read' ''
      if (-not $identity.ok -or $identity.company.companyId -cnotmatch $script:EnterpriseCompanyIdPattern) {
        throw '暂时无法读取本安装的公司身份。'
      }
      $verifyOptions.ExpectedCompanyId = $identity.company.companyId
    }
    $originalConfiguration = Get-Content -LiteralPath $configFile -Raw -Encoding UTF8
    try {
      $connectorStopped = $true
      & (Join-Path $PSScriptRoot 'Stop-EnterpriseServer.ps1') -DataRoot $root -ConnectorStopped ([ref]$connectorStopped) *> $null
      $stopped = Get-OwnedState -AllowUnhealthy
      if ($stopped.running -or $stopped.database_running -or -not $connectorStopped) { throw '无法确认本安装的服务和连接器已停止。' }
      & (Join-Path $PSScriptRoot 'Start-EnterpriseServer.ps1') -DataRoot $root -EnableHttps -ExternalHttpsUrl $activation.origin -VerifyExternalHttps @verifyOptions *> $null
    } catch {
      if ($postCommitRecoveryDiagnostic -ceq 'windows-login-recovery-enable-failed') {
        @{ok=$false; reason='windows-login-recovery-enable-failed'; message='HTTPS 已验证并保存，但 Windows 登录恢复任务未能启用。请从同一安装的常规服务器入口重新启动以重试。'} | ConvertTo-Json -Compress
        exit 1
      }
      if ((Get-Content -LiteralPath $configFile -Raw -Encoding UTF8) -cne $originalConfiguration) {
        throw '连接设置已在启用期间变化。请核对当前设置和服务状态。'
      }
      try {
        $recovery = Get-OwnedState -AllowUnhealthy
        if (-not ($recovery.running -and $recovery.healthy)) {
          & (Join-Path $PSScriptRoot 'Start-EnterpriseServer.ps1') -DataRoot $root *> $null
        }
        $recovery = Get-OwnedState
        if (-not ($recovery.running -and $recovery.healthy)) { throw '服务未恢复。' }
      } catch { throw '无法启用 HTTPS，原连接设置仍保留。请在服务器启动页面重新启动服务。' }
      $message = 'HTTPS 地址未通过本安装身份及连通检查，原连接已恢复。'
      $detail = Get-EnterpriseHttpsActivationFailureMessage -Diagnostic $externalVerificationDiagnostic
      if ($detail) { $message += $detail }
      @{ok=$false; message=$message} | ConvertTo-Json -Compress
      exit 1
    }
    $message = if ($activation.cloudflare) { '已发布并验证公司身份与数据库健康。请使用发布地址重新登录，再复制公司连接。' } else { '已确认 HTTPS 地址连接到本安装。请使用新地址重新登录。' }
    @{ok=$true; message=$message} | ConvertTo-Json -Compress
    exit 0
  }
  $connectorStopped = $true
  if ($management -and $operation -in @('stop','restart')) {
    & (Join-Path $PSScriptRoot 'Stop-EnterpriseServer.ps1') -DataRoot $root -ConnectorStopped ([ref]$connectorStopped) *> $null
    $state = Get-OwnedState -AllowUnhealthy -BatchListeners
    if ($state.running -or $state.database_running) { throw '停止后仍检测到本安装服务；未继续重启，请刷新状态。' }
  }
  if ($operation -in @('start','restart')) {
    # A fresh install already starts the service; skip only after full ownership and health readback.
    $freshInstallReady = $freshInstallCompleted -and $operation -eq 'start' -and
      $state.installed -and $state.running -and $state.healthy -and $state.database_running
    $warmLocalHttpReuseReady = -not $freshInstallReady -and (Test-WarmLocalHttpReuse $state $root)
    if (-not ($freshInstallReady -or $warmLocalHttpReuseReady)) {
      $databaseOnly = $operation -eq 'start' -and $state.running -and -not $state.database_running
      $startConfig = $state.config
      if ($null -eq $startConfig) { $startConfig = Read-OwnedConfiguration }
      $startFailure = Invoke-StandardServerStart $startConfig $root -RecoverDatabaseOnly:$databaseOnly
      if ($startFailure -ceq 'windows-login-recovery-enable-failed') {
        @{ok=$false; reason='windows-login-recovery-enable-failed'; message='公网连接已配置，但 Windows 登录时自动恢复任务未能启用。请在此重试。'} | ConvertTo-Json -Compress
        exit 1
      }
      $state = Get-OwnedState -BatchListeners:($Action -eq 'start')
    }
  }
  if ($LocalOwnerSession) {
    Assert-PrivateBackupPath -RootOnly
    if (-not (Test-WarmLocalHttpReuse $state $root)) { throw 'Local Owner service identity unavailable.' }
    # The upgrade process exits before opening a window. Only the relaunched
    # desktop should create a session, after it verifies the installation again.
    if ($UpgradeLocalOwner) {
      @{ok=$true; upgraded=$true} | ConvertTo-Json -Compress
      exit 0
    }
    $sessionResult = Invoke-AdminHelper $state 'local-owner-session'
    if (-not $sessionResult.ok -or $sessionResult.sessionKey -cnotmatch '^[a-z0-9]{32}$') { throw 'Local Owner identity unavailable.' }
    @{ok=$true; sessionKey=$sessionResult.sessionKey; companyId=$sessionResult.companyId; port=[int]$state.config.http_port} | ConvertTo-Json -Compress
    exit 0
  }
  if ($operation -in @('company-read','company-save')) {
    if (-not ($state.running -and $state.healthy)) { throw '请先启动本安装的服务。' }
    $payload = if ($operation -eq 'company-save') { [Console]::ReadLine() } else { '' }
    $result = Invoke-AdminHelper $state $operation $payload
    if ($operation -eq 'company-read') {
      # Return only public fields from the same checked installation.
      $result = @{
        ok=($result.ok -eq $true); company=$result.company; console_target=$state.console_target
        installed=$true; running=[bool]$state.running; database_running=[bool]$state.database_running; healthy=[bool]$state.healthy
      }
    }
    $result | ConvertTo-Json -Compress
    exit 0
  }
  if ($management) {
    $message = if ($state.running -and $state.healthy) { '本安装网页服务和数据库运行正常，健康检查通过。' } elseif ($state.running) { '本安装网页进程存在，但健康检查未通过；可确认停止或重启。' } elseif ($state.database_running) { '网页服务未运行，数据库仍在运行；可启动或确认停止。' } else { '本安装网页服务和数据库均已停止。' }
    if (-not $connectorStopped) { $message += ' 未能确认本安装的 Cloudflare 连接器已停止，请检查连接器状态。' }
    $response = @{ok=$true; installed=$true; running=[bool]$state.running; database_running=[bool]$state.database_running; healthy=[bool]$state.healthy; message=$message}
    if ($Action -eq 'manage-status') { $response.console_target = $state.console_target }
    if ($Action -eq 'manage-stop' -and -not $connectorStopped) { $response.ok = $false }
    $response | ConvertTo-Json -Compress
    exit 0
  }
  if (-not $state.running) {
    if ($operation -in @('create','open','mail')) { throw '请先启动本安装的服务。' }
    $state.ok=$true; $state | ConvertTo-Json -Compress; exit 0
  }
  if ($operation -in @('create','mail')) {
    $payload = [Console]::ReadLine()
    $result = Invoke-AdminHelper $state $operation $payload
    $payload = $null
  } else { $result = Invoke-AdminHelper $state 'status' }
  $response = @{
    ok=[bool]$result.ok; installed=$true; running=$true; database_running=$true; healthy=$true; message=[string]$result.message
  }
  foreach ($key in @('has_admin','smtp_configured','admin_binding_pending','admin_email_verified','binding_confirmation_required')) {
    if ($result.PSObject.Properties[$key]) { $response[$key]=[bool]$result.$key }
  }
  foreach ($key in @('smtp_from_email','admin_email_state')) {
    if ($result.PSObject.Properties[$key]) { $response[$key]=[string]$result.$key }
  }
  if (-not $result.ok) { $response | ConvertTo-Json -Compress; exit 1 }
  if ($operation -eq 'open') {
    if (-not ($result.has_admin -and $result.admin_email_state -eq 'ready' -and $result.smtp_configured -and $result.smtp_from_email)) {
      throw '请先完成 SMTP 和管理员邮箱设置。'
    }
    & (Join-Path $PSScriptRoot 'Open-ServerConsole.ps1') -DataRoot $root -SignIn
    $response.message = '已打开登录。'
  }
  if (-not $response.message) {
    $response.message = if (-not ($result.smtp_configured -and $result.smtp_from_email)) {
      if ($result.smtp_configured) {
        '已保存的发信配置无法读取。请在下方重置并保存可访问的 SMTP 配置，再继续管理员邮箱设置。'
      } else {
        '服务和数据库已就绪。请先填写并保存可访问的 SMTP 发信配置，再继续管理员邮箱验证。'
      }
    } elseif (-not $result.has_admin) {
      '发信配置已保存。请发送验证码并验证邮箱，再创建首位管理员。'
    } elseif ($result.admin_email_state -eq 'inactive') {
      '服务运行正常。没有已启用的密码管理员，请由维护人员恢复原有账号。'
    } elseif ($result.admin_email_state -ne 'ready') {
      '服务运行正常。请完成已有管理员的邮箱绑定与验证。'
    } else {
      '服务和管理员登录已就绪。'
    }
  }
  if ($operation -eq 'status-console-target') {
    if ($state.console_target) { $response.console_target = $state.console_target }
    if ($state.local_console_target) { $response.local_console_target = $state.local_console_target }
  }
  $response | ConvertTo-Json -Compress
} catch {
  if ($operation -eq 'native-account-scope') { '{}' }
  elseif ($backup) { @{ ok=$false; code='failed' } | ConvertTo-Json -Compress }
  elseif ($LocalOwnerSession -and $Action -ceq 'start' -and -not $UpgradeLocalOwner -and -not $UpgradeServer) {
    @{ ok=$false; reason=$ownerStartFailure } | ConvertTo-Json -Compress
  }
  else { @{ ok=$false; message=$_.Exception.Message } | ConvertTo-Json -Compress }
  exit 1
}
finally {
  if ($startupLock) { $startupMutex.ReleaseMutex() }
  if ($null -ne $startupMutex) { $startupMutex.Dispose() }
}
