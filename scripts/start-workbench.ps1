param(
  [string]$Bind = "127.0.0.1",
  [int]$Port = 8000,
  [string]$Database = "tradeloom_dev",
  [switch]$WithAssistant
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$python = if ($env:TRADELOOM_PYTHON) {
  $env:TRADELOOM_PYTHON
} else {
  Join-Path $env:LOCALAPPDATA "TradeLoom\python-env\Scripts\python.exe"
}
$passwordFile = Join-Path $env:LOCALAPPDATA "PostgreSQL\tradeloom\superuser-password.txt"
if (-not (Test-Path -LiteralPath $python)) { throw "Python runtime missing: $python" }
if (-not (Test-Path -LiteralPath $passwordFile)) { throw "Local PG password file missing" }

$env:TRADELOOM_DB_NAME = $Database
$env:TRADELOOM_DB_USER = if ($env:TRADELOOM_DB_USER) { $env:TRADELOOM_DB_USER } else { "tradeloom" }
$env:TRADELOOM_DB_PASSWORD = Get-Content -LiteralPath $passwordFile -Raw
$env:TRADELOOM_DB_HOST = if ($env:TRADELOOM_DB_HOST) { $env:TRADELOOM_DB_HOST } else { "127.0.0.1" }
$env:TRADELOOM_DB_PORT = if ($env:TRADELOOM_DB_PORT) { $env:TRADELOOM_DB_PORT } else { "55432" }
$env:TRADELOOM_DB_TEST_NAME = if ($env:TRADELOOM_DB_TEST_NAME) { $env:TRADELOOM_DB_TEST_NAME } else { "tradeloom_test" }
$env:TRADELOOM_SECRET_KEY = if ($env:TRADELOOM_SECRET_KEY) { $env:TRADELOOM_SECRET_KEY } else { "local-development-only" }

Set-Location $projectRoot

if ($WithAssistant) {
  # 中心助手轮询守护进程：独立常驻进程，先于 runserver 拉起（继承上面全部环境变量）。
  $logDir = Join-Path $projectRoot "logs"
  New-Item -ItemType Directory -Force -Path $logDir | Out-Null
  $assistantOut = Join-Path $logDir "assistant-daemon.out.log"
  $assistantErr = Join-Path $logDir "assistant-daemon.err.log"
  Start-Process -FilePath $python -ArgumentList "manage.py", "assistant_daemon" `
    -WorkingDirectory $projectRoot -WindowStyle Hidden `
    -RedirectStandardOutput $assistantOut -RedirectStandardError $assistantErr
  Write-Output "assistant_daemon_started=true"
}

& $python manage.py runserver "$Bind`:$Port"
