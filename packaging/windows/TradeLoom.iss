; Compile with ISCC --define=Edition=Server --define=ProductVersion=6.18.0-rc.36
; --define=BinaryVersion=6.18.0.36 --define=PayloadDir=... --define=InstallerDir=... TradeLoom.iss
; PayloadDir points to a newly staged package for the selected edition.
#if Edition == "LocalOwner"
  #define ProductID "AA4EAA9F-5413-4F05-ACB9-2DAF9E721AB7"
  #define ProductName "TradeLoom Local Owner"
  #define GroupName ProductName
  #define ShortcutName "织贸工作台 - 老板合并版"
  #define Launcher "Start-LocalOwner.vbs"
  #define ApplicationIcon "server-workbench\TradeLoom Local Owner.exe"
#elif Edition == "Server"
  #define ProductID "4A78D336-9F3D-466D-A5A0-0A5F5D31D801"
  #define ProductName "TradeLoom Enterprise Server"
  #define GroupName "TradeLoom Server"
  #define ShortcutName "织贸工作台 - 服务端"
  #define Launcher "Start-ServerGui.vbs"
  #define ApplicationIcon "server-workbench\TradeLoom Enterprise Server.exe"
#elif Edition == "Personal"
  #define ProductID "6D8663A2-47B0-4A29-9A5E-99EAB52E61B2"
  #define ProductName "TradeLoom Personal"
  #define GroupName ProductName
  #define ShortcutName "织贸工作台 - 个人端"
  #define Launcher "TradeLoom 企业服务器客户端.exe"
  #define ApplicationIcon Launcher
#else
  #error Unsupported TradeLoom edition
#endif

#if Edition == "Personal"
  #define ShellRoot ""
#else
  #define ShellRoot "server-workbench\"
#endif
#if Edition == "Server"
  #define Brand "server"
#else
  #define Brand "workbench"
#endif
#define Adapter ShellRoot + "resources\app\enterprise-dsh\"
#define BrandIcon Adapter + "workbench.ico"

[Setup]
SetupIconFile=..\..\apps\tradeloom-launcher\branding\{#Brand}.ico
AppId={{{#ProductID}}
AppName={#ProductName}
AppVersion={#ProductVersion}
AppVerName={#ProductName} v{#ProductVersion}
DefaultDirName={localappdata}\Programs\TradeLoom\{#Edition}-{#ProductVersion}
DefaultGroupName={#GroupName}
OutputDir="{#InstallerDir}"
OutputBaseFilename=TradeLoom-{#Edition}-Windows-x64-v{#ProductVersion}-Setup
UninstallDisplayName={#ProductName} v{#ProductVersion}
UninstallDisplayIcon="{app}\{#BrandIcon}"
PrivilegesRequired=lowest
SetupArchitecture=x64
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
MinVersion=10.0
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
UsePreviousGroup=yes
UsePreviousTasks=yes
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
VersionInfoVersion={#BinaryVersion}
VersionInfoProductVersion={#BinaryVersion}
VersionInfoCompany=TradeLoom
VersionInfoDescription={#ProductName} Setup
VersionInfoProductName={#ProductName}

[Languages]
Name: "zhcn"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式（{#ShortcutName}）"; GroupDescription: "快捷方式"

[Files]
Source: "{#PayloadDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Registry]
; The toast header is resolved by Windows independently of the body image.
Root: HKCU; Subkey: "Software\Classes\AppUserModelId\TradeLoom.{#Edition}"; ValueType: string; ValueName: "DisplayName"; ValueData: "{#ShortcutName}"; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\AppUserModelId\TradeLoom.{#Edition}"; ValueType: string; ValueName: "IconUri"; ValueData: "{app}\{#Adapter}notification.png"; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Classes\AppUserModelId\TradeLoom.{#Edition}"; ValueType: string; ValueName: "IconBackgroundColor"; ValueData: "0"; Flags: uninsdeletevalue uninsdeletekeyifempty

[Icons]
Name: "{group}\{#ProductName}"; Filename: "{app}\{#Launcher}"; WorkingDir: "{app}"; IconFilename: "{app}\{#BrandIcon}"; AppUserModelID: "TradeLoom.{#Edition}"
Name: "{userdesktop}\{#ShortcutName}"; Filename: "{app}\{#Launcher}"; WorkingDir: "{app}"; IconFilename: "{app}\{#BrandIcon}"; AppUserModelID: "TradeLoom.{#Edition}"; Comment: "{#ShortcutName}"; Tasks: desktopicon

[Messages]
zhcn.UninstalledMost=部分安装内容未能移除。请保留无法确认用途的文件。若发现残留文件，清单会列出完整路径。

[Code]
function CheckAvailable(const RelativeName: String): Boolean;
var
  FileName: String;
  Stream: TFileStream;
begin
  FileName := ExpandConstant('{app}\') + RelativeName;
  Result := True;
  while FileExists(FileName) do begin
    try
      Stream := TFileStream.Create(FileName, fmOpenRead or fmShareExclusive);
      Stream.Free;
      Exit;
    except
      Log('Cannot open for uninstall: ' + FileName);
    end;
    if SuppressibleMsgBox('文件被占用或无法读取，尚未开始卸载。' + #13#10 +
        FileName + #13#10#13#10 + '请保存工作，右键托盘中的织贸图标，选择「彻底退出」。待退出完成后重试，或取消卸载。',
        mbError, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY then begin
      Result := False;
      Exit;
    end;
  end;
end;

function InitializeUninstall(): Boolean;
begin
  Result := CheckAvailable('{#ApplicationIcon}') and
    CheckAvailable('{#Adapter}original-runtime\resources\app.asar') and
    CheckAvailable('{#Adapter}original-runtime-stage617\resources\app.asar');
end;

var
  Remaining: String;
  Count: Integer;

procedure ListFiles(const Folder: String);
var
  Entry: TFindRec;
  FullPath: String;
begin
  if FindFirst(AddBackslash(Folder) + '*', Entry) then begin
    try
      repeat
        FullPath := AddBackslash(Folder) + Entry.Name;
        if (Entry.Name <> '.') and (Entry.Name <> '..') then begin
          if ((Entry.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0) and
             ((Entry.Attributes and $400) = 0) then
            ListFiles(FullPath)
          else if (CompareText(FullPath, ExpandConstant('{uninstallexe}')) <> 0) and
                  (CompareText(FullPath, ChangeFileExt(ExpandConstant('{uninstallexe}'), '.dat')) <> 0) then begin
            Count := Count + 1;
            Remaining := Remaining + FullPath + #13#10;
          end;
        end;
      until not FindNext(Entry);
    finally
      FindClose(Entry);
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ReportDir, Report, Note: String;
begin
  if CurUninstallStep <> usPostUninstall then Exit;
  ListFiles(ExpandConstant('{app}'));
  if Count = 0 then Exit;
  ReportDir := ExpandConstant('{localappdata}\TradeLoom\UninstallReports');
  Report := AddBackslash(ReportDir) + '{#Edition}-' + GetDateTimeString('yyyymmdd-hhnnss', '-', '-') + '.txt';
  Note := '安装目录还有 ' + IntToStr(Count) + ' 项。可能包括自行保存的文件，请保留不确定的内容。' + #13#10 +
    '若程序文件仍被占用，请退出织贸后重新安装同一版本再卸载。' + #13#10#13#10;
  if ForceDirectories(ReportDir) and SaveStringToFile(Report, Utf8Encode(#$FEFF + Note + Remaining), False) then
    Note := Note + '清单已保存到' + #13#10 + Report
  else
    Note := Note + Remaining;
  Log(Note);
  SuppressibleMsgBox(Note, mbInformation, MB_OK, IDOK);
end;
