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
zhcn.UninstalledAll=%1 的程序卸载已结束。业务数据和个人设置需另行核对。如有残留提示，请按提示检查安装目录。
zhcn.UninstalledMost=部分安装内容未能移除。请保留无法确认用途的文件。若发现残留文件，清单会列出完整路径。

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Root: String;
begin
  Root := AddBackslash(ExpandConstant('{app}'));
  Result := '';
#if Edition != "LocalOwner"
  if FileExists(Root + 'local-owner-edition.json') or
     FileExists(Root + 'Start-LocalOwner.vbs') or
     FileExists(Root + 'server-workbench\TradeLoom Local Owner.exe') then
    Result := '老板合并版';
#endif
#if Edition != "Server"
  if FileExists(Root + 'Start-ServerGui.vbs') or
     FileExists(Root + 'server-workbench\TradeLoom Enterprise Server.exe') then
    Result := '服务端';
#endif
#if Edition != "Personal"
  if FileExists(Root + 'TradeLoom 企业服务器客户端.exe') then
    Result := '个人端';
#endif
  if Result <> '' then
    Result := '所选目录中已有织贸' + Result + '的文件。请为{#ShortcutName}选择单独的安装目录。' + #13#10 + Root;
end;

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

#if Edition != "Personal"
#if Edition == "LocalOwner"
  #define DefaultPgFolder "TradeLoomLocalOwner\Data\postgres-data"
#else
  #define DefaultPgFolder "TradeLoomEnterpriseServer\postgres-data"
#endif
function ProfileAttributes(FileName: String): LongInt;
  external 'GetFileAttributesW@kernel32.dll stdcall uninstallonly';

// The per-user PostgreSQL copy can outlive the launcher. A marker may be
// stale. Inspect attributes only and never follow a linked profile directory.
function DefaultDatabaseMarkerAbsent(): Boolean;
var
  Folder: String;
  Parts: TArrayOfString;
  I, Attr, ErrorCode: LongInt;
begin
  Result := False;
  Folder := ExpandConstant('{localappdata}');
  Attr := ProfileAttributes(Folder);
  if (Attr = -1) or ((Attr and $400) <> 0) or ((Attr and FILE_ATTRIBUTE_DIRECTORY) = 0) then Exit;
  Parts := StringSplit('{#DefaultPgFolder}\postmaster.pid', ['\'], stAll);
  for I := 0 to GetArrayLength(Parts) - 1 do begin
    Folder := AddBackslash(Folder) + Parts[I];
    if Length(Folder) >= 260 then Exit;
    Attr := ProfileAttributes(Folder);
    if Attr = -1 then begin
      ErrorCode := DLLGetLastError;
      Result := (ErrorCode = 2) or (ErrorCode = 3);
      Exit;
    end;
    if ((Attr and $400) <> 0) or ((Attr and FILE_ATTRIBUTE_DIRECTORY) = 0) then Exit;
  end;
end;

function CheckDefaultDatabase(): Boolean;
begin
  Result := DefaultDatabaseMarkerAbsent();
  if not Result then begin
    Log('Default database marker present or path unavailable. Uninstall cancelled.');
    SuppressibleMsgBox('无法确认{#ShortcutName}默认数据目录中的数据库已停止，已取消卸载。' + #13#10 +
      '请保存工作，在对应版本的托盘菜单选择「彻底退出」，待服务停止后重新卸载。' + #13#10 +
      '如仍有提示，请联系管理员核对服务状态。以下目录存有业务数据，不要手动删除。' + #13#10 +
      '%LOCALAPPDATA%\{#DefaultPgFolder}', mbError, MB_OK, IDOK);
  end;
end;
#endif
function InitializeUninstall(): Boolean;
begin
  Result := CheckAvailable('{#ApplicationIcon}') and
    CheckAvailable('{#Adapter}original-runtime\resources\app.asar') and
    CheckAvailable('{#Adapter}original-runtime-stage617\resources\app.asar');
#if Edition != "Personal"
  if Result then Result := CheckDefaultDatabase();
#endif
end;

procedure ListFiles(const Folder: String; Remaining: TStringList; IsRoot: Boolean);
var
  Entry: TFindRec;
  FullPath: String;
  BeforeScan: Integer;
begin
  BeforeScan := Remaining.Count;
  if FindFirst(AddBackslash(Folder) + '*', Entry) then begin
    try
      repeat
        FullPath := AddBackslash(Folder) + Entry.Name;
        if (Entry.Name <> '.') and (Entry.Name <> '..') then begin
          if (Entry.Attributes and $400) <> 0 then
            Remaining.Add('链接或重解析点（未进入）  ' + FullPath)
          else if (Entry.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0 then
            ListFiles(FullPath, Remaining, False)
          else if (CompareText(FullPath, ExpandConstant('{uninstallexe}')) <> 0) and
                  (CompareText(FullPath, ChangeFileExt(ExpandConstant('{uninstallexe}'), '.dat')) <> 0) then begin
            Remaining.Add('文件  ' + FullPath);
          end;
        end;
      until not FindNext(Entry);
    finally
      FindClose(Entry);
    end;
    if not IsRoot and (Remaining.Count = BeforeScan) then
      Remaining.Add('文件夹  ' + Folder);
  end else if not IsRoot or DirExists(Folder) then
    Remaining.Add('文件夹（空或无法读取）  ' + Folder);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ReportDir, Report, Stem, Note, Root: String;
  Remaining: TStringList;
  I: Integer;
begin
#if Edition != "Personal"
  // Confirmation can stay open while a database starts.
  if CurUninstallStep = usUninstall then begin
    if not CheckDefaultDatabase() then Abort;
  end;
#endif
  if CurUninstallStep <> usPostUninstall then Exit;
  Root := ExpandConstant('{app}');
  Remaining := TStringList.Create;
  try
    ListFiles(Root, Remaining, True);
    if Remaining.Count = 0 then Exit;
    ReportDir := ExpandConstant('{localappdata}\TradeLoom\UninstallReports');
    Stem := AddBackslash(ReportDir) + '{#Edition}-' + GetDateTimeString('yyyymmdd-hhnnss', '-', '-');
    Report := Stem + '.txt';
    I := 0;
    while FileExists(Report) do begin
      I := I + 1;
      Report := Stem + '-' + IntToStr(I) + '.txt';
    end;
    Note := '{#ShortcutName} v{#ProductVersion} 卸载后发现 ' + IntToStr(Remaining.Count) + ' 项需要核对。' + #13#10 +
      '安装目录  ' + Root + #13#10 +
      '请保留自行保存的文件和用途不明的内容。不要直接删除整个目录。' + #13#10 +
      '若程序文件仍被占用，请退出织贸后重新安装同一版本再卸载。' + #13#10#13#10;
    if ForceDirectories(ReportDir) and SaveStringToFile(Report, Utf8Encode(#$FEFF + Note + Remaining.Text), False) then
      Note := Note + '完整清单已保存到' + #13#10 + Report
    else begin
      Note := Note + '清单写入失败，请在上面的安装目录核对。' + #13#10;
      for I := 0 to Remaining.Count - 1 do begin
        Log(Remaining[I]);
        if I < 3 then Note := Note + Remaining[I] + #13#10;
      end;
      if Remaining.Count > 3 then
        Note := Note + '另有 ' + IntToStr(Remaining.Count - 3) + ' 项未在此处显示。';
    end;
    Log(Note);
    SuppressibleMsgBox(Note, mbInformation, MB_OK, IDOK);
  finally
    Remaining.Free;
  end;
end;
