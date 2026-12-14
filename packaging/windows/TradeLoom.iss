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

[Setup]
AppId={{{#ProductID}}
AppName={#ProductName}
AppVersion={#ProductVersion}
AppVerName={#ProductName} v{#ProductVersion}
DefaultDirName={localappdata}\Programs\TradeLoom\{#Edition}-{#ProductVersion}
DefaultGroupName={#GroupName}
OutputDir="{#InstallerDir}"
OutputBaseFilename=TradeLoom-{#Edition}-Windows-x64-v{#ProductVersion}-Setup
UninstallDisplayName={#ProductName} v{#ProductVersion}
UninstallDisplayIcon="{app}\{#ApplicationIcon}"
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

[Icons]
Name: "{group}\{#ProductName}"; Filename: "{app}\{#Launcher}"; WorkingDir: "{app}"; IconFilename: "{app}\{#ApplicationIcon}"
Name: "{userdesktop}\{#ShortcutName}"; Filename: "{app}\{#Launcher}"; WorkingDir: "{app}"; IconFilename: "{app}\{#ApplicationIcon}"; Comment: "{#ShortcutName}"; Tasks: desktopicon
