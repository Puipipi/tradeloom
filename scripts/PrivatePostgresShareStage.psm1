$script:StageOwner = [Security.Principal.WindowsIdentity]::GetCurrent().User

function Get-PrivatePostgresStageOwner([string]$Path) {
  if ($PSVersionTable.PSEdition -eq 'Desktop') {
    return [IO.Directory]::GetAccessControl($Path).GetOwner([Security.Principal.SecurityIdentifier])
  }
  return [IO.FileSystemAclExtensions]::GetAccessControl([IO.DirectoryInfo]::new($Path)).GetOwner([Security.Principal.SecurityIdentifier])
}

function Get-PrivatePostgresStageAcl([string]$Path) {
  if ($PSVersionTable.PSEdition -eq 'Desktop') { return [IO.Directory]::GetAccessControl($Path) }
  return [IO.FileSystemAclExtensions]::GetAccessControl([IO.DirectoryInfo]::new($Path))
}

function Test-PrivatePostgresStageRootAcl([string]$Path) {
  $acl = Get-PrivatePostgresStageAcl $Path
  $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
  $inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit,ObjectInherit'
  return $acl.AreAccessRulesProtected -and $rules.Count -eq 1 -and
    $rules[0].IdentityReference -eq $script:StageOwner -and
    $rules[0].AccessControlType -eq [Security.AccessControl.AccessControlType]::Allow -and
    $rules[0].FileSystemRights -eq [Security.AccessControl.FileSystemRights]::FullControl -and
    $rules[0].InheritanceFlags -eq $inherit -and
    $rules[0].PropagationFlags -eq [Security.AccessControl.PropagationFlags]::None -and
    -not $rules[0].IsInherited
}

function Test-PrivatePostgresOwnerOnlyTree([string]$Path) {
  $pending = [Collections.Generic.Stack[string]]::new()
  $pending.Push($Path)
  while ($pending.Count) {
    $current = $pending.Pop()
    $item = Get-Item -LiteralPath $current -Force -ErrorAction Stop
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
    if ((Get-PrivatePostgresStageOwner $current) -ne $script:StageOwner) { return $false }
    $rules = @( (Get-PrivatePostgresStageAcl $current).GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]) )
    if ($rules.Count -ne 1 -or $rules[0].IdentityReference -ne $script:StageOwner -or
        $rules[0].AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow -or
        $rules[0].FileSystemRights -ne [Security.AccessControl.FileSystemRights]::FullControl) { return $false }
    if ($item.PSIsContainer) {
      foreach ($child in Get-ChildItem -LiteralPath $current -Force -ErrorAction Stop) { $pending.Push($child.FullName) }
    }
  }
  return $true
}

function Test-PrivatePostgresOrdinaryTree([string]$Path) {
  $pending = [Collections.Generic.Stack[string]]::new()
  $pending.Push($Path)
  while ($pending.Count) {
    $current = $pending.Pop()
    $item = Get-Item -LiteralPath $current -Force -ErrorAction Stop
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
    if ($item.PSIsContainer) {
      foreach ($child in Get-ChildItem -LiteralPath $current -Force -ErrorAction Stop) { $pending.Push($child.FullName) }
    }
  }
  return $true
}

function Remove-PrivatePostgresShareStage([string]$StagePath) {
  $full = [IO.Path]::GetFullPath($StagePath)
  if ($full -cne $StagePath -or [IO.Path]::GetFileName($full) -notmatch '^tradeloom-initdb-[0-9a-f]{32}$' -or
      $full -match '[^\x00-\x7f]') { throw 'Stage path identity is invalid.' }
  $item = Get-Item -LiteralPath $full -Force -ErrorAction Stop
  if (-not $item.PSIsContainer -or $item.FullName -cne $full -or
      ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
      (Get-PrivatePostgresStageOwner $full) -ne $script:StageOwner -or
      -not (Test-PrivatePostgresStageRootAcl $full) -or
      -not (Test-PrivatePostgresOwnerOnlyTree $full)) { throw 'Private stage ownership or tree validation failed.' }
  Remove-Item -LiteralPath $full -Recurse -Force -ErrorAction Stop
  if (Test-Path -LiteralPath $full) { throw 'Private stage cleanup was not confirmed.' }
}

function New-PrivatePostgresShareStage([string]$AnchorPath, [string]$SharePath) {
  if (-not $AnchorPath -or -not $SharePath) { throw 'Anchor and share paths are required.' }
  $source = [IO.Path]::GetFullPath($SharePath)
  $sourceItem = Get-Item -LiteralPath $source -Force -ErrorAction Stop
  if (-not $sourceItem.PSIsContainer -or ($sourceItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
      -not (Test-PrivatePostgresOrdinaryTree $source)) { throw 'PostgreSQL share source is not an ordinary tree.' }
  if ($source -notmatch '[^\x00-\x7f]') {
    return [pscustomobject]@{ Path = $null; Share = $source }
  }
  $candidates = [Collections.Generic.List[string]]::new()
  $candidates.Add([IO.Path]::GetTempPath())
  if ($env:LOCALAPPDATA) { $candidates.Add((Join-Path $env:LOCALAPPDATA 'Temp')) }
  for ($ancestor = [IO.DirectoryInfo]::new($AnchorPath).Parent; $null -ne $ancestor; $ancestor = $ancestor.Parent) {
    $candidates.Add($ancestor.FullName)
  }
  if ($env:ProgramData) { $candidates.Add($env:ProgramData) }
  if ($env:PUBLIC) { $candidates.Add((Join-Path $env:PUBLIC 'Documents')); $candidates.Add($env:PUBLIC) }
  $seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
  foreach ($candidate in $candidates) {
    try { $parent = [IO.Path]::GetFullPath($candidate) } catch { continue }
    if (-not $seen.Add($parent) -or $parent -notmatch '^[A-Za-z]:\\' -or $parent -match '[^\x00-\x7f]' -or
        -not (Test-Path -LiteralPath $parent -PathType Container)) { continue }
    try { if ([IO.DriveInfo]::new([IO.Path]::GetPathRoot($parent)).DriveType -ne 'Fixed') { continue } } catch { continue }
    $ordinary = $true
    for ($ancestor = [IO.DirectoryInfo]::new($parent); $null -ne $ancestor; $ancestor = $ancestor.Parent) {
      if (-not $ancestor.Exists -or ($ancestor.Attributes -band [IO.FileAttributes]::ReparsePoint)) { $ordinary = $false; break }
    }
    if (-not $ordinary) { continue }
    $stage = Join-Path $parent ('tradeloom-initdb-' + [guid]::NewGuid().ToString('N'))
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetOwner($script:StageOwner)
    $acl.SetAccessRuleProtection($true, $false)
    $inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit,ObjectInherit'
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($script:StageOwner, 'FullControl', $inherit, 'None', 'Allow'))
    try {
      if ($PSVersionTable.PSEdition -eq 'Desktop') { [IO.Directory]::CreateDirectory($stage, $acl) | Out-Null }
      else { [IO.FileSystemAclExtensions]::Create([IO.DirectoryInfo]::new($stage), $acl) | Out-Null }
    } catch {
      if (Test-Path -LiteralPath $stage) {
        try { Remove-PrivatePostgresShareStage $stage } catch { throw 'New PostgreSQL staging directory could not be safely removed; preserved.' }
      }
      continue
    }
    try {
      $created = Get-Item -LiteralPath $stage -Force -ErrorAction Stop
      if ($created.FullName -cne $stage -or ($created.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
          (Get-PrivatePostgresStageOwner $stage) -ne $script:StageOwner -or -not (Test-PrivatePostgresStageRootAcl $stage)) {
        throw 'Private stage creation validation failed.'
      }
      $destination = Join-Path $stage 'share'
      Copy-Item -LiteralPath $source -Destination $destination -Recurse -Force -ErrorAction Stop | Out-Null
      if (-not (Test-PrivatePostgresOwnerOnlyTree $stage)) { throw 'Private stage contents did not retain owner-only access.' }
      return [pscustomobject]@{ Path = $stage; Share = $destination }
    } catch {
      try { Remove-PrivatePostgresShareStage $stage } catch { throw 'PostgreSQL staging failed and the unverified stage was preserved.' }
      throw 'PostgreSQL share staging failed.'
    }
  }
  throw 'Could not create a private ASCII staging directory for PostgreSQL initialization.'
}

Export-ModuleMember -Function New-PrivatePostgresShareStage, Remove-PrivatePostgresShareStage
