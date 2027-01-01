param(
  [Parameter(Mandatory=$true)][string]$Scratch,
  [string]$Python = 'python.exe'
)
$ErrorActionPreference = 'Stop'
$repo = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$parent = Get-Item -LiteralPath $Scratch
if (-not $parent.PSIsContainer -or ($parent.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Use an isolated test folder.' }
$root = Join-Path $parent.FullName ('asset-fixture-' + [guid]::NewGuid().ToString('N'))
$src = Join-Path $root 'source'
$pkg = Join-Path $root 'package'
$app = Join-Path $root 'app'
$marker = 'enterprise_portal/desktop-assets-v14.json'
$index = 'enterprise_portal/desktop-business-v1.txt'
$tool = 'scripts/desktop_business_assets.py'
$utf8 = [Text.UTF8Encoding]::new($false)

function Read-TestFunction($name, $file) {
  $err = $null
  $tree = [Management.Automation.Language.Parser]::ParseFile((Join-Path $repo $file),[ref]$null,[ref]$err)
  if ($err.Count) { throw "Cannot parse $file" }
  $functions = @($tree.FindAll({ param($n)
    $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name
  },$true))
  if ($functions.Count -ne 1) { throw "Expected $name" }
  [scriptblock]::Create($functions[0].Extent.Text)
}
# Extract two pure functions. Do not execute a launcher, installer or packaging entry point.
. (Read-TestFunction 'Test-TradeLoomAppAssets' 'scripts/ServerGuiBackend.ps1')
. (Read-TestFunction 'Copy-ServerProjectEntry' 'scripts/package-enterprise-server.ps1')
function Write-TestFile($base, $key, [string]$text) {
  $file = [IO.Path]::GetFullPath((Join-Path $base $key))
  if (-not $file.StartsWith($root + '\',[StringComparison]::OrdinalIgnoreCase)) { throw 'Outside test' }
  [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($file)) | Out-Null
  [IO.File]::WriteAllText($file,$text,$utf8)
}
function Assert-Assets([string]$source, [string]$installed, [bool]$expected, [string]$case) {
  $actual = Test-TradeLoomAppAssets $source $installed $marker
  if ($actual -isnot [bool] -or $actual -ne $expected) { throw "Unexpected $case ($actual versus $expected)" }
}
function Invoke-InventoryCheck([string]$case, [int]$expected, [string[]]$options) {
  # Capture expected negative diagnostics without treating stderr as a PowerShell exception.
  $old = $ErrorActionPreference
  try {
    $ErrorActionPreference = 'Continue'
    $message = & $Python -IBS -X utf8 (Join-Path $src $tool) @options 2>&1
    $code = $LASTEXITCODE
  } finally { $ErrorActionPreference = $old }
  if ($code -ne $expected) { throw "Unexpected inventory result $code in $case. $message" }
  Write-Output "PASS $case ($code) $message"
}
try {
  Assert-Assets $repo '' $true 'unmodified source'
  $raw = [IO.File]::ReadAllText((Join-Path $repo $marker))
  $v14 = $raw | ConvertFrom-Json
  $names = [IO.File]::ReadAllLines((Join-Path $repo $index))
  $latest = 'enterprise_portal/migrations/0070_staff_review.py'
  $empty = 'workbench/templatetags/__init__.py'
  Write-TestFile $src $tool ([IO.File]::ReadAllText((Join-Path $repo $tool)))
  Write-TestFile $src $marker $raw
  foreach ($name in ($v14.required + $v14.updateFiles + $names)) {
    if ($name -ne $latest) { Write-TestFile $src $name 'A' }
  }
  Write-TestFile $src $empty ''
  foreach ($name in 'workbench/tests/demo.py','enterprise_portal/tests/test_new.py',
            'enterprise_portal/tests_example.py','workbench/test_sample.py','workbench/tests.py',
            'workbench/__pycache__/demo.pyc','config/demo.pyo') { Write-TestFile $src $name 'excluded' }
  Invoke-InventoryCheck 'earlier synthetic tree until 0069' 0 @('--write')
  Assert-Assets $src '' $true 'no invented 0070 requirement'
  Write-TestFile $src $latest 'A'
  Invoke-InventoryCheck 'stale after adding 0070' 1 @()
  Invoke-InventoryCheck 'regenerate actual baseline' 0 @('--write')
  Assert-Assets $src '' $true 'current tree'
  if (($raw | ConvertFrom-Json).businessIndex -cne
      ([IO.File]::ReadAllText((Join-Path $src $marker)) | ConvertFrom-Json).businessIndex) { throw 'Inventory drift' }

  $future = @('enterprise_portal/trade_synthetic_stage.py', 'enterprise_portal/migrations/9900_synthetic_stage.py',
              'enterprise_portal/templates/enterprise_portal/synthetic_stage.html', 'workbench/static/workbench/synthetic-stage.js')
  foreach ($name in $future) { Write-TestFile $src $name 'A' }
  Invoke-InventoryCheck 'new files need review' 1 @()
  Invoke-InventoryCheck 'explicit inventory regeneration' 0 @('--write')
  foreach ($dir in $pkg,$app) {
    [IO.Directory]::CreateDirectory($dir) | Out-Null
    foreach ($name in 'config','enterprise_portal','workbench','manage.py') {
      Copy-ServerProjectEntry (Get-Item -LiteralPath (Join-Path $src $name)) $dir $name
    }
  }
  Invoke-InventoryCheck 'real copy filter' 0 @('--package',$pkg)
  Assert-Assets $pkg '' $true 'package preflight'
  Assert-Assets $pkg $app $true 'current copy'
  $cases = @('enterprise_portal/models.py','enterprise_portal/trade_backplan.py',
             'enterprise_portal/trade_erp.py','enterprise_portal/trade_shop_card.py',
             'enterprise_portal/migrations/0069_signed_return.py',$latest,
             'workbench/static/workbench/tradeloom-mark.svg','enterprise_portal/static/enterprise_portal/trade-readiness.js',
             'workbench/intent/rules.json','config/enterprise_urls.py','manage.py',$empty) + $future
  foreach ($name in $cases) {
    $source = Join-Path $pkg $name
    $local = Join-Path $app $name
    $original = [IO.File]::ReadAllBytes($local)
    [IO.File]::Delete($local)
    Assert-Assets $pkg $app $false "missing private $name"
    Write-TestFile $app $name 'B'
    Assert-Assets $pkg $app $false "stale private $name"
    [IO.File]::WriteAllBytes($local,$original)
    [IO.File]::Delete($source)
    Assert-Assets $pkg '' $false "missing source $name"
    if ($name -eq $latest) {
      Invoke-InventoryCheck 'missing staged migration' 1 @('--package',$pkg)
      Write-TestFile $pkg $name 'B'
      Invoke-InventoryCheck 'same length stale staged migration' 1 @('--package',$pkg)
      Write-TestFile $pkg $name ''
      Assert-Assets $pkg '' $false 'empty migration'
    }
    [IO.File]::WriteAllBytes($source,$original)
    Write-Output "PASS missing and changed private, missing package $name"
  }
  $text = [IO.File]::ReadAllText((Join-Path $pkg $index))
  $legacy = [IO.File]::ReadAllText((Join-Path $pkg $marker)) | ConvertFrom-Json
  $legacy.PSObject.Properties.Remove('businessIndex')
  $earlier = $legacy | ConvertTo-Json -Depth 4 -Compress
  Write-TestFile $app $marker $earlier
  [IO.File]::Delete((Join-Path $app $index))
  Assert-Assets $pkg $app $false 'recovery cannot accept old private tree'
  Write-TestFile $pkg $index ($text.Replace('/trade_backplan.py','/trade_backplax.py'))
  Write-TestFile $pkg 'enterprise_portal/trade_backplax.py' 'A'
  Assert-Assets $pkg '' $false 'renamed entry cannot keep previous digest'
  [IO.File]::Delete((Join-Path $pkg 'enterprise_portal/trade_backplax.py'))
  [IO.File]::Delete((Join-Path $pkg $index))
  Assert-Assets $pkg '' $false 'missing index'
  Write-TestFile $pkg $marker $earlier
  Assert-Assets $pkg '' $false 'legacy fallback refused'
  Assert-Assets $pkg $app $false 'two legacy trees do not establish current'
  foreach ($dir in $pkg,$app) {
    [IO.File]::Copy((Join-Path $src $marker),(Join-Path $dir $marker),$true)
    Write-TestFile $dir $index $text
  }
  Assert-Assets $pkg $app $true 'restored current'
  Invoke-InventoryCheck 'restored release' 0 @('--package',$pkg)
  Write-Output "PASS $($cases.Count) path controls, restoration and fallback. PowerShell $($PSVersionTable.PSVersion)"
} finally {
  if (Test-Path -LiteralPath $root) {
    $entry = Get-Item -LiteralPath $root
    if ($entry.Parent.FullName -ine $parent.FullName -or $entry.Name -notmatch '^asset-fixture-[0-9a-f]{32}$' -or
        ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        (Get-ChildItem -LiteralPath $root -Recurse -Force -Attributes ReparsePoint)) { throw 'Unexpected scratch' }
    Remove-Item -LiteralPath $entry.FullName -Recurse -Force
  }
}
