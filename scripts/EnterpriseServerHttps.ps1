function Get-EnterpriseHttpsConfiguration {
  param([AllowEmptyString()][string]$ExternalHttpsUrl = '')

  if ([string]::IsNullOrEmpty($ExternalHttpsUrl)) {
    return [pscustomobject]@{ Enabled = $false; Url = ''; Origin = ''; Host = ''; Authority = '' }
  }
  if ($ExternalHttpsUrl -cne $ExternalHttpsUrl.Trim() -or
      $ExternalHttpsUrl.Contains('?') -or $ExternalHttpsUrl.Contains('#')) {
    throw 'ExternalHttpsUrl must not contain surrounding whitespace, a query, or a fragment.'
  }

  $uri = $null
  if (-not [Uri]::TryCreate($ExternalHttpsUrl, [UriKind]::Absolute, [ref]$uri) -or
      $uri.Scheme -cne 'https' -or [string]::IsNullOrWhiteSpace($uri.Host) -or
      $uri.Port -lt 1 -or $uri.Port -gt 65535 -or
      -not [string]::IsNullOrEmpty($uri.UserInfo) -or
      $uri.AbsolutePath -notin @('/', '/enterprise/')) {
    throw 'ExternalHttpsUrl must be an HTTPS origin with no credentials, query, or fragment; an empty path, /, or /enterprise/ is allowed.'
  }

  $hostName = $uri.DnsSafeHost
  $allowedHost = if ($uri.HostNameType -eq [UriHostNameType]::IPv6) { "[$hostName]" } else { $hostName }
  $origin = $uri.GetLeftPart([UriPartial]::Authority)
  return [pscustomobject]@{
    Enabled = $true
    Url = $ExternalHttpsUrl
    Origin = $origin
    Host = $allowedHost
    Authority = $uri.Authority
  }
}

function Get-EnterpriseHttpsEnabled {
  param([Parameter(Mandatory)]$Configuration)
  $property = $Configuration.PSObject.Properties['https_enabled']
  if ($null -eq $property) { return $false }
  return [bool]$property.Value
}

function Get-EnterpriseConsoleTarget {
  param([Parameter(Mandatory)]$Configuration)

  if (Get-EnterpriseHttpsEnabled -Configuration $Configuration) {
    $https = Get-EnterpriseHttpsConfiguration -ExternalHttpsUrl ([string]$Configuration.external_https_url)
    if (-not $https.Enabled) { throw '服务器 HTTPS 配置无效；未打开浏览器。' }
    $origin = $https.Origin
  } else {
    $port = 0
    if (-not [int]::TryParse([string]$Configuration.http_port, [ref]$port) -or $port -lt 1024 -or $port -gt 65535) {
      throw '服务器本地端口配置无效；未打开浏览器。'
    }
    $origin = "http://127.0.0.1:$port"
  }
  return "$origin/enterprise/console/"
}

function Set-EnterpriseHttpsMode {
  param(
    [Parameter(Mandatory)]$Configuration,
    [Parameter(Mandatory)][bool]$Enabled,
    [AllowEmptyString()][string]$ExternalHttpsUrl = ''
  )
  if ($null -eq $Configuration.PSObject.Properties['https_enabled']) {
    $Configuration | Add-Member -NotePropertyName https_enabled -NotePropertyValue $Enabled
  } else {
    $Configuration.https_enabled = $Enabled
  }
  if ($PSBoundParameters.ContainsKey('ExternalHttpsUrl')) {
    if ($null -eq $Configuration.PSObject.Properties['external_https_url']) {
      $Configuration | Add-Member -NotePropertyName external_https_url -NotePropertyValue $ExternalHttpsUrl
    } else {
      $Configuration.external_https_url = $ExternalHttpsUrl
    }
  }
}

function Write-EnterpriseServerConfiguration {
  param(
    [Parameter(Mandatory)][string]$Path,
    [Parameter(Mandatory)]$Configuration
  )
  $Configuration | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $Path -Encoding UTF8
}

function Invoke-EnterpriseHealthRequest {
  param(
    [Parameter(Mandatory)][int]$Port,
    [string]$HostHeader = "127.0.0.1:$Port",
    [switch]$TrustedHttpsProxyHeader
  )

  Add-Type -AssemblyName System.Net.Http
  $handler = [System.Net.Http.HttpClientHandler]::new()
  # This request is always to our loopback health endpoint, never an external origin.
  $handler.UseProxy = $false
  $handler.AllowAutoRedirect = $false
  $client = [System.Net.Http.HttpClient]::new($handler)
  $client.Timeout = [TimeSpan]::FromSeconds(2)
  $request = $null
  $response = $null
  try {
    $request = [System.Net.Http.HttpRequestMessage]::new(
      [System.Net.Http.HttpMethod]::Get,
      [Uri]"http://127.0.0.1:$Port/api/health"
    )
    $request.Headers.Host = $HostHeader
    if ($TrustedHttpsProxyHeader) {
      $null = $request.Headers.TryAddWithoutValidation('X-Forwarded-Proto', 'https')
    }
    $response = $client.SendAsync($request).GetAwaiter().GetResult()
    $body = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
    return [pscustomobject]@{
      StatusCode = [int]$response.StatusCode
      Location = if ($null -eq $response.Headers.Location) { '' } else { $response.Headers.Location.ToString() }
      Body = $body
    }
  } finally {
    if ($null -ne $request) { $request.Dispose() }
    if ($null -ne $response) { $response.Dispose() }
    $client.Dispose()
    $handler.Dispose()
  }
}

function Test-EnterpriseServerHealthMode {
  param(
    [Parameter(Mandatory)][int]$Port,
    [Parameter(Mandatory)][bool]$HttpsEnabled,
    [string]$PublicAuthority = ''
  )

  try {
    if ($HttpsEnabled) {
      if ([string]::IsNullOrWhiteSpace($PublicAuthority)) { return $false }
      $proxied = Invoke-EnterpriseHealthRequest -Port $Port -HostHeader $PublicAuthority -TrustedHttpsProxyHeader
      if ($proxied.StatusCode -ne 200) { return $false }
      $health = $proxied.Body | ConvertFrom-Json
      if ($health.status -ne 'ok' -or -not $health.database_ok) { return $false }
      $direct = Invoke-EnterpriseHealthRequest -Port $Port -HostHeader $PublicAuthority
      return ($direct.StatusCode -in @(301, 302, 307, 308) -and
        $direct.Location.StartsWith("https://$PublicAuthority/", [StringComparison]::OrdinalIgnoreCase))
    }

    $direct = Invoke-EnterpriseHealthRequest -Port $Port
    if ($direct.StatusCode -ne 200) { return $false }
    $health = $direct.Body | ConvertFrom-Json
    return ($health.status -eq 'ok' -and [bool]$health.database_ok)
  } catch {
    return $false
  }
}

$script:EnterpriseCompanyIdPattern = '^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'

function Wait-EnterpriseActivationTask {
  param([Threading.Tasks.Task]$Task, [Diagnostics.Stopwatch]$Elapsed)

  $remaining = 6000 - $Elapsed.ElapsedMilliseconds
  if ($remaining -le 0 -or -not $Task.Wait([int]$remaining) -or $Elapsed.ElapsedMilliseconds -ge 6000) {
    throw [TimeoutException]::new('HTTPS activation request timed out.')
  }
}

function Read-EnterpriseActivationBody {
  param([IO.Stream]$Stream, [Diagnostics.Stopwatch]$Elapsed)

  $buffer = [byte[]]::new(4097)
  $size = 0
  while ($size -lt $buffer.Length) {
    $pending = $Stream.ReadAsync($buffer, $size, $buffer.Length - $size)
    Wait-EnterpriseActivationTask -Task $pending -Elapsed $Elapsed
    $count = $pending.GetAwaiter().GetResult()
    if ($count -eq 0) { break }
    $size += $count
  }
  if ($size -lt $buffer.Length) {
    return [Text.Encoding]::UTF8.GetString($buffer, 0, $size)
  }
  return $null
}

function Invoke-EnterpriseActivationWebRequest {
  param([uri]$Uri, [string]$UserAgent, [Diagnostics.Stopwatch]$Elapsed, [switch]$ReadJson)

  if ($Uri.Scheme -cne 'https') { throw 'HTTPS activation requires an HTTPS origin.' }
  $request = [Net.HttpWebRequest][Net.WebRequest]::Create($Uri)
  $request.AllowAutoRedirect = $false
  $request.CookieContainer = $null
  $request.UserAgent = $UserAgent
  $request.Headers['Cache-Control'] = 'no-store'
  $response = $null
  try {
    if ($Elapsed.ElapsedMilliseconds -ge 6000) { throw [TimeoutException]::new('HTTPS activation request timed out.') }
    $pending = $request.GetResponseAsync()
    try {
      Wait-EnterpriseActivationTask -Task $pending -Elapsed $Elapsed
      $response = $pending.GetAwaiter().GetResult()
    } catch {
      $networkError = $_.Exception.GetBaseException()
      if ($networkError -isnot [Net.WebException] -or $null -eq $networkError.Response) { throw }
      $response = $networkError.Response
    }

    $result = [pscustomobject]@{
      StatusCode = [int]$response.StatusCode
      MediaType = ([string]$response.ContentType -split ';', 2)[0].Trim()
      Mitigated = $null -ne $response.Headers.GetValues('cf-mitigated')
      Body = $null
    }
    if ($ReadJson -and $result.StatusCode -eq 200 -and -not $result.Mitigated -and $result.MediaType -eq 'application/json') {
      $result.Body = Read-EnterpriseActivationBody -Stream $response.GetResponseStream() -Elapsed $Elapsed
    }
    return $result
  } finally {
    $request.Abort()
    if ($null -ne $response) { $response.Dispose() }
  }
}

function Read-EnterpriseActivationJson {
  param($Response)
  if ($Response.StatusCode -ne 200 -or $Response.Mitigated -or $null -eq $Response.Body) { return $null }
  return ($Response.Body | ConvertFrom-Json)
}

function Test-EnterpriseActivationCompany {
  param($Company, [string]$ExpectedCompanyId)
  return ($ExpectedCompanyId -cmatch $script:EnterpriseCompanyIdPattern -and
    $Company -is [pscustomobject] -and
    (@($Company.PSObject.Properties.Name | Sort-Object) -join ',') -ceq 'companyId,companyName,product,protocol' -and
    $Company.companyId -is [string] -and $Company.companyId -ceq $ExpectedCompanyId -and
    $Company.product -is [string] -and $Company.product -ceq 'tradeloom-enterprise' -and
    ($Company.protocol -is [int] -or $Company.protocol -is [long]) -and $Company.protocol -eq 1 -and
    $Company.companyName -is [string] -and -not [string]::IsNullOrWhiteSpace($Company.companyName) -and
    $Company.companyName -ceq $Company.companyName.Trim())
}

function Get-EnterpriseActivationResponseDiagnostic {
  param($Response, [long]$ElapsedMilliseconds)

  $type = switch ($Response.MediaType) {
    'application/json' { 'json' }
    'text/html' { 'html' }
    'text/plain' { 'plain' }
    default { 'other' }
  }
  return [pscustomobject]@{
    StatusCode = $Response.StatusCode
    Mitigated = $Response.Mitigated
    Type = $type
    ElapsedMilliseconds = $ElapsedMilliseconds
  }
}

function Confirm-EnterpriseHttpsActivation {
  param(
    [Parameter(Mandatory)][string]$Origin,
    [Parameter(Mandatory)][string]$Key,
    [string]$ExpectedCompanyId,
    [ref]$Diagnostic
  )

  $trace = $null
  $elapsed = $null
  if ($null -ne $Diagnostic) {
    $trace = [pscustomobject]@{
      Stage = 'key-validation'
      ElapsedMilliseconds = $null
      Health = $null
      Login = $null
      Company = $null
      HmacPresent = $null
      HmacMatches = $null
      PostgreSqlHealthy = $null
      CompanyMatches = $null
      ErrorType = $null
    }
    $Diagnostic.Value = $trace
  }

  if ($Key -cnotmatch '^[0-9a-f]{64}$') { throw 'Invalid activation key.' }
  $nonce = [guid]::NewGuid().ToString('N')
  $hmac = [Security.Cryptography.HMACSHA256]::new([Text.Encoding]::ASCII.GetBytes($Key))
  try {
    $expected = [BitConverter]::ToString($hmac.ComputeHash([Text.Encoding]::ASCII.GetBytes("TradeLoom HTTPS activation v1:$nonce"))).Replace('-', '').ToLowerInvariant()
  } finally { $hmac.Dispose() }

  try {
    if ($trace) { $trace.Stage = 'client-setup' }
    # Use the PowerShell web client identity supplied by this runtime.
    $null = Get-Command Microsoft.PowerShell.Utility\Invoke-WebRequest
    $userAgent = [Microsoft.PowerShell.Commands.WebRequestSession]::new().UserAgent
    if ($trace) { $trace.Stage = 'health-request' }
    $elapsed = [Diagnostics.Stopwatch]::StartNew()
    $response = Invoke-EnterpriseActivationWebRequest -Uri "$Origin/api/health?activation_challenge=$nonce" -UserAgent $userAgent -Elapsed $elapsed -ReadJson
    if ($trace) {
      $trace.Health = Get-EnterpriseActivationResponseDiagnostic -Response $response -ElapsedMilliseconds $elapsed.ElapsedMilliseconds
      $trace.Stage = 'health-validation'
    }
    $health = Read-EnterpriseActivationJson $response
    $databaseHealthy = ($health -is [pscustomobject] -and $health.database -is [string] -and $health.database -ceq 'postgresql' -and
      $health.database_ok -is [bool] -and $health.database_ok)
    $proofMatches = ($health -is [pscustomobject] -and $health.activation_proof -is [string] -and $health.activation_proof -ceq $expected)
    if ($trace) {
      $trace.HmacPresent = ($health -is [pscustomobject] -and $health.activation_proof -is [string] -and $health.activation_proof.Length -gt 0)
      $trace.HmacMatches = $proofMatches
      $trace.PostgreSqlHealthy = $databaseHealthy
    }
    if ($health -isnot [pscustomobject] -or $health.status -isnot [string] -or $health.status -cne 'ok' -or
        -not $databaseHealthy -or -not $proofMatches) { return $false }

    if ($trace) { $trace.Stage = 'login-request' }
    $requestStarted = $elapsed.ElapsedMilliseconds
    $login = Invoke-EnterpriseActivationWebRequest -Uri "$Origin/accounts/login/" -UserAgent $userAgent -Elapsed $elapsed
    if ($trace) {
      $trace.Login = Get-EnterpriseActivationResponseDiagnostic -Response $login -ElapsedMilliseconds ($elapsed.ElapsedMilliseconds - $requestStarted)
      $trace.Stage = 'login-validation'
    }
    if ($login.StatusCode -ne 200 -or $login.Mitigated -or $login.MediaType -ne 'text/html') { return $false }
    if ($ExpectedCompanyId) {
      if ($trace) { $trace.Stage = 'company-request' }
      $requestStarted = $elapsed.ElapsedMilliseconds
      $response = Invoke-EnterpriseActivationWebRequest -Uri "$Origin/api/connection-info/" -UserAgent $userAgent -Elapsed $elapsed -ReadJson
      if ($trace) {
        $trace.Company = Get-EnterpriseActivationResponseDiagnostic -Response $response -ElapsedMilliseconds ($elapsed.ElapsedMilliseconds - $requestStarted)
        $trace.Stage = 'company-validation'
      }
      $identity = Read-EnterpriseActivationJson $response
      $companyMatches = Test-EnterpriseActivationCompany -Company $identity -ExpectedCompanyId $ExpectedCompanyId
      if ($trace) { $trace.CompanyMatches = $companyMatches }
      if (-not $companyMatches) { return $false }
    }
    if ($trace) { $trace.Stage = 'passed' }
    return $true
  } catch {
    if ($trace) { $trace.ErrorType = $_.Exception.GetBaseException().GetType().FullName }
    return $false
  } finally {
    if ($trace -and $elapsed) { $trace.ElapsedMilliseconds = $elapsed.ElapsedMilliseconds }
  }
}


function Get-EnterpriseHttpsActivationFailureMessage {
  param($Diagnostic)

  if ($null -eq $Diagnostic) { return }
  switch -CaseSensitive ($Diagnostic.Stage) {
    { $_ -in @('health-request', 'health-validation') } {
      $step = '公网健康与安装身份验证'
      $response = $Diagnostic.Health
    }
    { $_ -in @('login-request', 'login-validation') } {
      $step = '公网登录页验证'
      $response = $Diagnostic.Login
    }
    { $_ -in @('company-request', 'company-validation') } {
      $step = '公网公司身份验证'
      $response = $Diagnostic.Company
    }
    default { return }
  }

  if ($response.Mitigated -eq $true) {
    return "${step}遇到 Cloudflare 挑战。请在该请求可正常通过后重试。"
  }
  if ($response.StatusCode -eq 530) {
    return "${step}收到 HTTP 530，公网路径暂不可用。请检查隧道或反向代理，恢复公网访问后重试。"
  }
  return "${step}失败。请检查公网地址与对应服务后重试。"
}
