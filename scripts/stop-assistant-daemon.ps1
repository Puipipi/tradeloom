# 停止中心助手轮询守护进程（manage.py assistant_daemon）。
$ErrorActionPreference = "Stop"
$python = if ($env:TRADELOOM_PYTHON) {
  $env:TRADELOOM_PYTHON
} else {
  Join-Path $env:LOCALAPPDATA "TradeLoom\python-env\Scripts\python.exe"
}
$found = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -match 'assistant_daemon' -and $_.ExecutablePath -eq $python }
if (-not $found) {
  Write-Output "assistant_daemon_stopped=false (not running)"
  exit 0
}
foreach ($process in $found) {
  Stop-Process -Id $process.ProcessId -Force
  Write-Output "assistant_daemon_stopped pid=$($process.ProcessId)"
}
