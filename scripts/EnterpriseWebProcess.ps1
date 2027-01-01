function Test-EnterpriseStaleWebPid {
  param($Process, [IO.FileInfo]$Marker, [int]$SavedPid, [string]$Root, $Config)
  try {
    if (-not $Marker -or $SavedPid -le 0 -or $Process.ProcessId -ne $SavedPid) { return $false }
    if ($Marker.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
    $port = [int]$Config.http_port
    if ($port -lt 1 -or $port -gt 65535) { return $false }
    foreach ($pair in @(@('install_root', $Root), @('app_root', (Join-Path $Root 'app')), @('runtime_root', (Join-Path $Root 'runtime')))) {
      $configured = [string]$Config.($pair[0])
      if ($configured -notmatch '^[A-Za-z]:[\\/]' -or [IO.Path]::GetFullPath($configured).TrimEnd('\') -ine $pair[1].TrimEnd('\')) { return $false }
    }
    $expectedMarker = Join-Path $Root 'django.pid'
    if ($Marker.FullName -ine $expectedMarker) { return $false }
    $python = Join-Path $Root 'runtime\python\python.exe'
    $pythonName = [IO.Path]::GetFileName($python)
    $executable = [string]$Process.ExecutablePath
    if ($executable) {
      if ($executable -notmatch '^[A-Za-z]:[\\/]' -or
          [IO.Path]::GetFileName([IO.Path]::GetFullPath($executable)) -ieq $pythonName) { return $false }
    } else {
      # Protected processes can hide ExecutablePath; only their kernel process-name
      # basename is available. Keep the fallback narrow and never accept bundled Python.
      $processName = [string]$Process.Name
      if ([string]::IsNullOrWhiteSpace($processName) -or
          [IO.Path]::GetFileName($processName) -cne $processName -or
          $processName.IndexOfAny([IO.Path]::GetInvalidFileNameChars()) -ge 0 -or
          $processName -notmatch '(?i)\.exe$' -or
          $processName -ieq $pythonName) { return $false }
    }
    $written = $Marker.LastWriteTimeUtc
    $length = $Marker.Length
    $created = $Process.CreationDate
    if ($created -isnot [datetime] -or $written.Ticks -le 0) { return $false }
    if ($created.Kind -ne [DateTimeKind]::Utc -and
        ([TimeZoneInfo]::Local.IsAmbiguousTime($created) -or [TimeZoneInfo]::Local.IsInvalidTime($created))) { return $false }
    $birth = $created.ToUniversalTime()
    if ($birth -le $written -or $birth -gt [datetime]::UtcNow) { return $false }
    $owner = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $securityModule = Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1'
    Import-Module -Name $securityModule -Scope Local -ErrorAction Stop
    foreach ($path in @($Root, $expectedMarker)) {
      $entry = Get-Item -LiteralPath $path -Force -ErrorAction Stop
      if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
      $acl = Microsoft.PowerShell.Security\Get-Acl -LiteralPath $path -ErrorAction Stop
      if ($acl.GetOwner([Security.Principal.SecurityIdentifier]) -ne $owner) { return $false }
    }
    # The port must be free on every address, and an unreadable table is ambiguous.
    if (Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object LocalPort -eq $port) { return $false }
    $livePid = (Get-Content -LiteralPath $expectedMarker -Raw -ErrorAction Stop).Trim()
    $current = Get-Item -LiteralPath $expectedMarker -Force -ErrorAction Stop
    return ($livePid -ceq [string]$SavedPid -and $current -is [IO.FileInfo] -and
      -not ($current.Attributes -band [IO.FileAttributes]::ReparsePoint) -and
      $current.Length -eq $length -and $current.LastWriteTimeUtc -eq $written)
  } catch { return $false }
}

# Standard GUI startup only. Cache the compiled reader, never a listener verdict.
# A null snapshot means use the original cmdlet, not "no listener".
function Get-EnterpriseStartupSnapshot([int[]]$Ports) {
  if ($env:PROCESSOR_ARCHITECTURE -cne 'AMD64' -or [IntPtr]::Size -ne 8 -or
      [Environment]::OSVersion.Platform -ne 'Win32NT') { return }
  try {
    if (-not (Get-Variable -Scope Script -Name enterpriseStartupReader -ErrorAction SilentlyContinue)) {
      $script:enterpriseStartupReader = $null
      $script:enterpriseStartupReader = Add-Type -PassThru -ErrorAction Stop -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Net;
using System.Runtime.InteropServices;
public sealed class TradeLoomStartupListener {
    public int LocalPort;
    public string LocalAddress;
    public uint OwningProcess;

    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [DllImport("iphlpapi.dll", ExactSpelling=true)]
    static extern uint GetExtendedTcpTable([Out] byte[] buffer, ref int size, bool sort, int family, int table, int reserved);

    public static TradeLoomStartupListener[] Read(int[] ports) {
        var rows = new List<TradeLoomStartupListener>();
        foreach (int family in new int[] { 2, 23 }) {
            // TCP_TABLE_OWNER_PID_LISTENER, MIB_TCP{,6}ROW_OWNER_PID.
            bool v6 = family == 23;
            int size = 0, stride = v6 ? 56 : 24;
            if (GetExtendedTcpTable(null, ref size, false, family, 3, 0) != 122 ||
                size < 4 || size > 1048576) return null;
            byte[] table = new byte[size];
            if (GetExtendedTcpTable(table, ref size, false, family, 3, 0) != 0 ||
                size < 4 || size > table.Length) return null;
            // The size query is an estimate. Use only the reported valid bytes.
            // Windows can return an eight-byte tail after the counted rows.
            int count = BitConverter.ToInt32(table, 0);
            if (count < 0 || count > (size - 4) / stride) return null;
            int end = 4 + count * stride;
            if (size != end && size != end + 8) return null;
            for (int pos = 4; pos < end; pos += stride) {
                if (BitConverter.ToInt32(table, pos + (v6 ? 48 : 0)) != 2) return null;
                int at = pos + (v6 ? 20 : 8);
                int port = table[at] * 256 + table[at + 1];
                uint pid = BitConverter.ToUInt32(table, pos + stride - 4);
                if (port == 0 || pid == 0) return null;
                if (Array.IndexOf(ports, port) < 0) continue;
                byte[] ip = new byte[v6 ? 16 : 4];
                Array.Copy(table, pos + (v6 ? 0 : 4), ip, 0, ip.Length);
                IPAddress address = v6
                    ? new IPAddress(ip, (uint)IPAddress.NetworkToHostOrder(BitConverter.ToInt32(table, pos + 16)))
                    : new IPAddress(ip);
                rows.Add(new TradeLoomStartupListener { LocalPort=port, LocalAddress=address.ToString(), OwningProcess=pid });
            }
        }
        return rows.ToArray();
    }
}
'@
    }
    if ($script:enterpriseStartupReader) {
      $rows = $script:enterpriseStartupReader::Read($Ports)
      if ($null -ne $rows) { return @{ Rows = $rows } }
    }
  } catch { return }
}

function Get-EnterpriseHttpListeners([int]$Port) {
  # On Windows SO_REUSEADDR can produce two identical TCP endpoints with
  # different process IDs. Do not deduplicate by endpoint or trust CIM alone.
  $rows = & (Join-Path $env:SystemRoot 'System32\netstat.exe') -ano -p TCP
  if ($LASTEXITCODE -ne 0) { throw 'Cannot verify HTTP listener ownership.' }
  foreach ($row in $rows) {
    if ($row -match '^\s*TCP\s+([\d.]+):(\d+)\s+0\.0\.0\.0:0\s+\S+\s+(\d+)\s*$' -and [int]$Matches[2] -eq $Port) {
      [pscustomobject]@{ LocalAddress=$Matches[1]; OwningProcess=[int]$Matches[3] }
    }
  }
}

function Get-EnterpriseWebProcessKind {
  param($Process, [string]$Python, [string]$AppRoot, [int]$Port)
  if (-not $Process -or $Process.ExecutablePath -ine $Python -or -not $Process.CommandLine) { return }
  $scriptPath = Join-Path $AppRoot 'manage.py'
  $script = [regex]::Escape($scriptPath)
  $scriptArg = if ($scriptPath -match '\s') { '"' + $script + '"' } else { '(?:"' + $script + '"|' + $script + ')' }
  $prefix = '(?:^|\s)-B\s+' + $scriptArg + '\s+'
  $listen = [regex]::Escape("127.0.0.1:$Port")
  $listenArg = '(?:"' + $listen + '"|' + $listen + ')'
  if ($Process.CommandLine -match ($prefix + 'serve_enterprise\s+' + $listenArg + '\s*$')) { return 'waitress' }
  # The new manager must still be able to stop an owned pre-upgrade service.
  if ($Process.CommandLine -match ($prefix + 'runserver\s+' + $listenArg + '\s+--noreload\s+--insecure\s*$')) { return 'legacy' }
}
