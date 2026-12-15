param([string]$ElectronDist, [string]$OutputRoot, [ValidateSet('generic','owner','factory')][string]$Edition = 'generic', [string]$OriginalDshArchive, [string]$OriginalStage617Archive)
$ErrorActionPreference = 'Stop'
$Edition = $Edition.ToLowerInvariant()
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$clientRoot = Join-Path $repoRoot 'apps\tradeloom-enterprise-client'
$electronRoot = if ([string]::IsNullOrWhiteSpace($ElectronDist)) { Join-Path $clientRoot 'node_modules\electron\dist' } else { [IO.Path]::GetFullPath($ElectronDist) }
$outputRoot = if ([string]::IsNullOrWhiteSpace($OutputRoot)) { Join-Path $repoRoot 'dist\TradeLoom-Enterprise-Client' } else { [IO.Path]::GetFullPath($OutputRoot) }
$appRoot = Join-Path $outputRoot 'resources\app'
if (-not (Test-Path -LiteralPath (Join-Path $electronRoot 'electron.exe') -PathType Leaf)) { throw '未找到 Electron 45.4.1 runtime。请先在客户端运行 npm install。' }
$version = (Get-Content -LiteralPath (Join-Path $electronRoot 'version') -Raw).Trim()
if ($version -ne '45.4.1') { throw "Electron 版本不匹配：$version" }
if (Test-Path -LiteralPath $outputRoot) { throw '输出目录已存在，请使用新的目录。现有文件未改动。' }
if ($outputRoot.StartsWith($electronRoot.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
  throw '输出目录不能位于 Electron 运行库内。'
}
New-Item -ItemType Directory -Path $outputRoot,$appRoot | Out-Null
Copy-Item -Path (Join-Path $electronRoot '*') -Destination $outputRoot -Recurse -Force
Copy-Item -LiteralPath (Join-Path $clientRoot 'package.json') -Destination (Join-Path $appRoot 'package.json')
foreach ($file in @('main.cjs','startup-presentation.cjs','preload.cjs','renderer.js','index.html','security.cjs','login.cjs','local-provider-store.cjs')) { Copy-Item -LiteralPath (Join-Path $clientRoot $file) -Destination (Join-Path $appRoot $file) }
& (Join-Path $PSScriptRoot 'stage-enterprise-dsh.ps1') -ApplicationRoot $appRoot -OriginalDshArchive $OriginalDshArchive -OriginalStage617Archive $OriginalStage617Archive
if ($Edition -ne 'generic') { [IO.File]::WriteAllText((Join-Path $appRoot 'edition.json'), ('{"edition":"' + $Edition + '"}'), (New-Object Text.UTF8Encoding($false))) }
Move-Item -LiteralPath (Join-Path $outputRoot 'electron.exe') -Destination (Join-Path $outputRoot 'TradeLoom 企业服务器客户端.exe')
& python -B (Join-Path $PSScriptRoot 'set-windows-icon.py') (Join-Path $outputRoot 'TradeLoom 企业服务器客户端.exe') (Join-Path $appRoot 'enterprise-dsh\workbench.ico')
if ($LASTEXITCODE) { throw 'Cannot set the Personal application icon.' }
$runtimeNote = if ($Edition -ne 'factory' -and $OriginalStage617Archive) {
  '本包另附 Stage 6.17 原生 DSH 工作区和设置，供授权老板按需打开，使用独立账号配置目录。'
} elseif ($Edition -ne 'factory' -and $OriginalDshArchive) {
  '本包另附旧版原生 DSH 工作区和设置，供授权老板按需打开。'
} else {
  '此程序不会启动本机 DSH。'
}
if ($Edition -ne 'factory' -and $OriginalDshArchive) { $runtimeNote += '场景 AI 会话助手继续使用原有运行库与配置目录。' }
Set-Content -LiteralPath (Join-Path $outputRoot '使用说明.txt') -Encoding utf8 -Value "在个人电脑完整解压 Personal ZIP，双击 TradeLoom 企业服务器客户端.exe，粘贴管理员提供的整条 HTTPS 公司链接，点击「检查连接」，核对显示的企业名称、企业标识和连接地址是否与管理员提供的信息一致，如有不符请停止，一致时点击「确认连接」后输入织贸账号和密码，再填写绑定邮箱收到的六位登录验证码。认证后直接进入同一企业工作台，场景和功能按账号权限显示。在个人端工作台选择「工作台工具 → 服务器与账号 → 切换账号 → 退出并切换账号」，即可用另一个账号登录同一服务器。本机保存已确认的服务器地址与公司标识。需配套支持公司身份与邮箱验证的新版服务器。此程序不会启动本机 PostgreSQL 或 Django。$runtimeNote"
Write-Output "Package: $outputRoot"
Write-Output "Electron: v$version"
