Option Explicit
Dim args, i, name, command, shell, fso, root, ps, exitCode, nativeCommand, workbench, first, forceLegacy, useElectron, secondaryCount, secondaryPrefix, hasSecondary
Set args = WScript.Arguments
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
root = fso.GetParentFolderName(WScript.ScriptFullName)
ps = shell.ExpandEnvironmentStrings("%WINDIR%") & "\System32\WindowsPowerShell\v1.0\powershell.exe"
nativeCommand = Q(ps) & " -NoLogo -NoProfile -STA -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File " & Q(root & "\scripts\ServerWindow.ps1")
If args.Count = 1 Then
  If LCase(args(0)) = "-probe" Then WScript.Quit shell.Run(nativeCommand & " -Probe", 0, True)
  If LCase(args(0)) = "-visibilityprobe" Then WScript.Quit shell.Run(nativeCommand & " -VisibilityProbe", 1, True)
End If
first = 0: forceLegacy = False
If args.Count > 0 Then
  If LCase(args(0)) = "-winforms" Then first = 1: forceLegacy = True
End If
secondaryPrefix = "--tradeloom-cua-secondary-inactive="
secondaryCount = 0
i = first
Do While i < args.Count
  If Left(args(i), Len(secondaryPrefix)) = secondaryPrefix Then
    secondaryCount = secondaryCount + 1
    i = i + 1
  Else
    i = i + 2
  End If
Loop
hasSecondary = (secondaryCount > 0)
If fso.FileExists(root & "\local-owner-edition.json") Then
  workbench = root & "\server-workbench\TradeLoom Local Owner.exe"
  If Not fso.FileExists(workbench) Then
    MsgBox "The Local Owner application files are incomplete. Extract the complete Local Owner package and try again.", 16, "TradeLoom Local Owner"
    WScript.Quit 1
  End If
Else
  workbench = root & "\server-workbench\TradeLoom Enterprise Server.exe"
End If
command = nativeCommand
useElectron = (Not forceLegacy) And fso.FileExists(workbench)
If useElectron Then command = Q(workbench)
If hasSecondary And Not useElectron Then WScript.Quit 1
If (args.Count - first - secondaryCount) Mod 2 <> 0 Then
  If hasSecondary Then WScript.Quit 1
  MsgBox "Invalid arguments: each option requires a value.", 16, "TradeLoom Enterprise Server"
  WScript.Quit 1
End If
i = first
Do While i < args.Count
  If Left(args(i), Len(secondaryPrefix)) = secondaryPrefix Then
    command = command & " " & Q(args(i))
    i = i + 1
  Else
    name = LCase(args(i))
    Select Case name
      Case "-dataroot", "-runtimesource", "-port", "-postgresport"
        command = command & " " & args(i) & " " & Q(args(i+1))
      Case "-profileroot"
        If Not useElectron Then
          If hasSecondary Then WScript.Quit 1
          MsgBox "-ProfileRoot requires the Electron server window.", 16, "TradeLoom Enterprise Server"
          WScript.Quit 1
        End If
        command = command & " " & args(i) & " " & Q(args(i+1))
      Case Else
        If hasSecondary Then WScript.Quit 1
        MsgBox "Unknown option: " & args(i), 16, "TradeLoom Enterprise Server"
        WScript.Quit 1
    End Select
    i = i + 2
  End If
Loop
' Keep normal first-window intent; PowerShell hides only its own console.
' Wait for the window process so an immediate failure cannot disappear silently.
On Error Resume Next
exitCode = shell.Run(command, 1, True)
If Err.Number <> 0 Then
  Err.Clear
  If hasSecondary Then WScript.Quit 1
  MsgBox "The server window could not start. Please contact server support with this Server package version.", 16, "TradeLoom Enterprise Server"
  WScript.Quit 1
End If
On Error GoTo 0
' Electron has already shown the argument error for exit code 64.
If useElectron And exitCode = 64 Then WScript.Quit exitCode
If exitCode <> 0 Then
  If hasSecondary Then WScript.Quit exitCode
  MsgBox "The server window closed unexpectedly. Please contact server support with this Server package version.", 16, "TradeLoom Enterprise Server"
  WScript.Quit exitCode
End If
Function Q(value)
  Dim j, c, n, result
  result = Chr(34): n = 0
  For j = 1 To Len(value)
    c = Mid(value,j,1)
    If c = "\" Then
      n = n + 1
    Else
      If c = Chr(34) Then
        result = result & String(n * 2 + 1, "\") & c
      Else
        result = result & String(n, "\") & c
      End If
      n = 0
    End If
  Next
  Q = result & String(n * 2, "\") & Chr(34)
End Function
