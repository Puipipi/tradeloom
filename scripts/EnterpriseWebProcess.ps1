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
