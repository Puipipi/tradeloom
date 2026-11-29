$ErrorActionPreference = 'Stop'
. (Join-Path (Split-Path $PSScriptRoot -Parent) 'EnterpriseServerHttps.ps1')

function Assert-True([bool]$Condition, [string]$Message) {
  if (-not $Condition) { throw $Message }
}

foreach ($url in @('https://example.org', 'https://example.org/', 'https://example.org/enterprise/', 'https://localhost:29443/enterprise/')) {
  $config = Get-EnterpriseHttpsConfiguration -ExternalHttpsUrl $url
  Assert-True $config.Enabled "Expected HTTPS URL to enable proxy mode: $url"
  Assert-True ($config.Origin -like 'https://*') "Expected HTTPS origin: $url"
}

foreach ($url in @('http://example.org', 'https://user@example.org', 'https://example.org/path', 'https://example.org/enterprise/login', 'https://example.org/?x=1', 'https://example.org/#fragment', ' https://example.org')) {
  $rejected = $false
  try { $null = Get-EnterpriseHttpsConfiguration -ExternalHttpsUrl $url } catch { $rejected = $true }
  Assert-True $rejected "Expected unsafe or unsupported HTTPS URL to be rejected: $url"
}

$empty = Get-EnterpriseHttpsConfiguration -ExternalHttpsUrl ''
Assert-True (-not $empty.Enabled) 'An empty URL must retain local HTTP mode.'
$legacy = [pscustomobject]@{ external_https_url = 'https://example.org/enterprise/' }
Assert-True (-not (Get-EnterpriseHttpsEnabled -Configuration $legacy)) 'Legacy handoff-only configuration must keep HTTP mode.'
$enabled = [pscustomobject]@{ https_enabled = $true; external_https_url = 'https://example.org/enterprise/' }
Assert-True (Get-EnterpriseHttpsEnabled -Configuration $enabled) 'Persisted opt-in must enable HTTPS mode.'

Write-Host 'Enterprise HTTPS URL and legacy-mode checks passed.'

$scriptsRoot = Split-Path $PSScriptRoot -Parent
$fixture = Join-Path ([IO.Path]::GetTempPath()) ('TradeLoom-Https-Failure-' + [guid]::NewGuid().ToString('N'))
$listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
$listener.Start()
$port = $listener.LocalEndpoint.Port
$listener.Stop()
try {
  $configFile = Join-Path $fixture 'server-config.json'
  $secretsFolder = Join-Path $fixture 'secrets'
  New-Item -ItemType Directory -Path $secretsFolder -Force | Out-Null
  '{}' | Set-Content -LiteralPath (Join-Path $secretsFolder 'service-secrets.json')
  $config = @{
    runtime_root = Join-Path $fixture 'missing-runtime'
    app_root = Join-Path $fixture 'app'
    postgres_data = Join-Path $fixture 'postgres-data'
    http_port = $port
    postgres_port = 56427
    external_https_url = 'https://127.0.0.1:39443'
    test_unrelated = @{ value = 'preserve this' }
  }
  foreach ($case in @(
    @{ enabled=$false; arguments=@{ EnableHttps=$true; ExternalHttpsUrl='https://127.0.0.1:39444' }; origin="http://127.0.0.1:$port" },
    @{ enabled=$true; arguments=@{ EnableHttps=$true; ExternalHttpsUrl='https://127.0.0.1:39444' }; origin=$config.external_https_url },
    @{ enabled=$true; arguments=@{ DisableHttps=$true }; origin=$config.external_https_url },
    @{ enabled=$false; arguments=@{}; origin="http://127.0.0.1:$port" }
  )) {
    $config.https_enabled = $case.enabled
    $config | ConvertTo-Json | Set-Content -LiteralPath $configFile -Encoding UTF8
    $originalHash = (Get-FileHash -LiteralPath $configFile).Hash
    $startupError = ''
    $externalDiagnostic = [pscustomobject]@{ Stage = 'health-validation' }
    $switchArguments = $case.arguments
    try {
      & (Join-Path $scriptsRoot 'Start-EnterpriseServer.ps1') -DataRoot $fixture -ExternalVerificationDiagnostic ([ref]$externalDiagnostic) @switchArguments
    } catch { $startupError = $_.Exception.Message }
    Assert-True ($startupError -like 'Enterprise installation file is missing:*') "Expected the original runtime error, got: $startupError"
    Assert-True ($null -eq $externalDiagnostic) 'A local startup failure must not report a public verification failure.'
    Assert-True ((Get-FileHash -LiteralPath $configFile).Hash -eq $originalHash) 'A failed startup changed the active server configuration.'
    $console = & (Join-Path $scriptsRoot 'Open-ServerConsole.ps1') -DataRoot $fixture -PrintUrlOnly
    Assert-True ($console -ceq "$($case.origin)/enterprise/console/") "A failed startup redirected the console to $console"
  }
} finally {
  if (Test-Path -LiteralPath $fixture) { [IO.Directory]::Delete($fixture, $true) }
}

Write-Host 'Failed HTTPS switches and normal startup preserve the original configuration and console URL.'

$companyId = 'df42f2af-06ed-4d13-85fd-d447e39116e1'
$wrongCompanyId = 'df42f2af-06ed-4d13-85fd-d447e39116e2'
$company = [pscustomobject]@{ companyId=$companyId; companyName='Synthetic company'; product='tradeloom-enterprise'; protocol=1 }
Assert-True (Test-EnterpriseActivationCompany $company $companyId) 'The expected CompanyID must pass the public identity gate.'
Assert-True (-not (Test-EnterpriseActivationCompany $company $wrongCompanyId)) 'A different CompanyID must fail the public identity gate.'
$company.protocol = '1'
Assert-True (-not (Test-EnterpriseActivationCompany $company $companyId)) 'An unexpected company protocol must fail the public identity gate.'
$mitigated = [pscustomobject]@{ StatusCode=200; MediaType='application/json'; Mitigated=$true; Body='{}' }
Assert-True ($null -eq (Read-EnterpriseActivationJson $mitigated)) 'A Cloudflare challenge must fail the public identity gate.'

$stopFixture = Join-Path ([IO.Path]::GetTempPath()) ('TradeLoom-Connector-Stop-' + [guid]::NewGuid().ToString('N'))
try {
  New-Item -ItemType Directory -Path $stopFixture | Out-Null
  foreach ($script in @('Stop-EnterpriseServer.ps1','EnterpriseWebProcess.ps1')) {
    Copy-Item -LiteralPath (Join-Path $scriptsRoot $script) -Destination $stopFixture
  }
  'throw "Synthetic private connector failure"' | Set-Content -LiteralPath (Join-Path $stopFixture 'CloudflareConnector.ps1')
  @{ runtime_root=(Join-Path $stopFixture 'missing-runtime'); app_root=$stopFixture; postgres_data=$stopFixture; http_port=27417 } |
    ConvertTo-Json | Set-Content -LiteralPath (Join-Path $stopFixture 'server-config.json')
  $connectorStopped = $true
  $shutdownError = ''
  try {
    & (Join-Path $stopFixture 'Stop-EnterpriseServer.ps1') -DataRoot $stopFixture -ConnectorStopped ([ref]$connectorStopped) -WarningAction SilentlyContinue
  } catch { $shutdownError = $_.Exception.Message }
  Assert-True (-not $connectorStopped) 'The failed connector shutdown must be reported separately.'
  Assert-True ($shutdownError -like 'Enterprise PostgreSQL control binary is missing*') 'Connector failure must not skip independent web and database shutdown.'
} finally {
  if (Test-Path -LiteralPath $stopFixture) { [IO.Directory]::Delete($stopFixture, $true) }
}
Write-Host 'Company identity and connector shutdown isolation checks passed.'

foreach ($size in @(4096, 4097, 8192)) {
  $stream = [IO.MemoryStream]::new([Text.Encoding]::UTF8.GetBytes('x' * $size))
  try {
    $body = Read-EnterpriseActivationBody -Stream $stream -Elapsed ([Diagnostics.Stopwatch]::StartNew())
    if ($size -eq 4096) {
      Assert-True ($body.Length -eq $size) 'The activation body limit must permit 4096 bytes.'
    } else {
      Assert-True ($null -eq $body -and $stream.Position -eq 4097) 'Oversized bodies must stop at the first byte over the limit.'
    }
  } finally { $stream.Dispose() }
}

& {
  $activationKey = 'a' * 64
  $companyId = 'a1a1a1a1-0a00-4000-8000-a0a0a0a0a0a0'
  $origin = 'https://example.org'
  function Invoke-EnterpriseActivationWebRequest {
    param([uri]$Uri, [string]$UserAgent, [Diagnostics.Stopwatch]$Elapsed, [switch]$ReadJson)

    $requests.Add($Uri.AbsolutePath)
    $result = [pscustomobject]@{ StatusCode = 200; MediaType = 'application/json'; Mitigated = $false; Body = $null }
    switch ($Uri.AbsolutePath) {
      '/api/health' {
        if ($Uri.Query -cnotmatch '^\?activation_challenge=([0-9a-f]{32})$') { throw 'Expected a fresh nonce.' }
        $hmac = [Security.Cryptography.HMACSHA256]::new([Text.Encoding]::ASCII.GetBytes($activationKey))
        try {
          $proof = [BitConverter]::ToString($hmac.ComputeHash([Text.Encoding]::ASCII.GetBytes("TradeLoom HTTPS activation v1:$($Matches[1])"))).Replace('-', '').ToLowerInvariant()
        } finally { $hmac.Dispose() }
        $result.Body = @{
          status = 'ok'
          database = if ($case -eq 'wrong-database') { 'sqlite' } else { 'postgresql' }
          database_ok = $true
          activation_proof = if ($case -eq 'wrong-proof') { 'invalid' } else { $proof }
        } | ConvertTo-Json -Compress
        if ($case -eq 'tunnel-unavailable') { $result.StatusCode = 530 }
        if ($case -eq 'mitigated-health') { $result.StatusCode = 403; $result.Mitigated = $true }
        if ($case -eq 'oversized-health') { $result.Body = $null }
      }
      '/accounts/login/' {
        $result.MediaType = 'text/html'
        if ($case -eq 'mitigated-login') { $result.Mitigated = $true }
        if ($case -eq 'redirected-login') { $result.StatusCode = 302 }
      }
      '/api/connection-info/' {
        $result.Body = @{
          companyId = if ($case -eq 'wrong-company') { 'b1a1a1a1-0a00-4000-8000-a0a0a0a0a0a0' } else { $companyId }
          companyName = 'Synthetic Enterprise'
          product = 'tradeloom-enterprise'
          protocol = 1
        } | ConvertTo-Json -Compress
        if ($case -eq 'mitigated-company') { $result.Mitigated = $true }
      }
      default { throw 'Unexpected activation path.' }
    }
    return $result
  }

  $expectedFailureMessages = @{
    'wrong-proof' = '公网健康与安装身份验证失败。请检查公网地址与对应服务后重试。'
    'wrong-database' = '公网健康与安装身份验证失败。请检查公网地址与对应服务后重试。'
    'tunnel-unavailable' = '公网健康与安装身份验证收到 HTTP 530，公网路径暂不可用。请检查隧道或反向代理，恢复公网访问后重试。'
    'mitigated-health' = '公网健康与安装身份验证遇到 Cloudflare 挑战。请在该请求可正常通过后重试。'
    'oversized-health' = '公网健康与安装身份验证失败。请检查公网地址与对应服务后重试。'
    'mitigated-login' = '公网登录页验证遇到 Cloudflare 挑战。请在该请求可正常通过后重试。'
    'redirected-login' = '公网登录页验证失败。请检查公网地址与对应服务后重试。'
    'wrong-company' = '公网公司身份验证失败。请检查公网地址与对应服务后重试。'
    'mitigated-company' = '公网公司身份验证遇到 Cloudflare 挑战。请在该请求可正常通过后重试。'
  }

  foreach ($case in @('ok', 'wrong-proof', 'wrong-database', 'tunnel-unavailable', 'mitigated-health', 'oversized-health',
      'mitigated-login', 'redirected-login', 'wrong-company', 'mitigated-company')) {
    $requests = [Collections.Generic.List[string]]::new()
    $diagnostic = $null
    $confirmed = Confirm-EnterpriseHttpsActivation -Origin $origin -Key $activationKey -ExpectedCompanyId $companyId -Diagnostic ([ref]$diagnostic)
    $message = Get-EnterpriseHttpsActivationFailureMessage -Diagnostic $diagnostic
    Assert-True ($message -ceq $expectedFailureMessages[$case]) "Expected fixed, stage-specific failure text for $case."
    Assert-True ($confirmed -eq ($case -eq 'ok')) "Unexpected activation result for $case."
    $expectedPaths = switch ($case) {
      { $_ -in @('ok', 'wrong-company', 'mitigated-company') } { '/api/health,/accounts/login/,/api/connection-info/' }
      { $_ -in @('mitigated-login', 'redirected-login') } { '/api/health,/accounts/login/' }
      default { '/api/health' }
    }
    Assert-True (($requests -join ',') -ceq $expectedPaths) "Unexpected activation requests for $case."
  }
}
$unrelatedDiagnostic = [pscustomobject]@{ Stage = 'client-setup'; ErrorType = 'Synthetic private exception' }
Assert-True ($null -eq (Get-EnterpriseHttpsActivationFailureMessage -Diagnostic $unrelatedDiagnostic)) 'An unrelated failure must keep the existing generic message.'
Assert-True ($null -eq (Get-EnterpriseHttpsActivationFailureMessage -Diagnostic $null)) 'Missing public verification detail must keep the existing generic message.'

Write-Host 'HTTPS activation response bounds, live proof, mitigation, redirect, and company identity checks passed.'
