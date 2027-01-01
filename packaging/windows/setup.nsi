Unicode true
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "x64.nsh"
!include "FileFunc.nsh"
!include "WinMessages.nsh"
!define VERSION "1.0.0"
!define APPKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\TradeLoom-${ROLE}-${VERSION}"
!define LABEL "织贸工作台 · ${CAPTION}"
Name "${LABEL} ${VERSION}"
OutFile "${OUTPUT}"
RequestExecutionLevel user
ManifestDPIAware true
SetCompressor zlib
SetCompress off
SetDatablockOptimize off
CRCCheck force
InstallDir "$LOCALAPPDATA\Programs\TradeLoom\${ROLE}-${VERSION}"
VIProductVersion "1.0.0.0"
VIAddVersionKey "ProductName" "TradeLoom ${ROLE}"
VIAddVersionKey "FileDescription" "${LABEL} 安装程序"
VIAddVersionKey "FileVersion" "1.0.0.0"
VIAddVersionKey "ProductVersion" "1.0.0"
VIAddVersionKey "CompanyName" "Puipipi"
VIAddVersionKey "LegalCopyright" "Puipipi and TradeLoom contributors"
!define MUI_ICON "${ICONFILE}"
!define MUI_UNICON "${ICONFILE}"
!define MUI_WELCOMEPAGE_TITLE "安装${LABEL}"
!define MUI_WELCOMEPAGE_TEXT "${DESCRIPTION}$\r$\n$\r$\n开发者  Puipipi$\r$\n安装范围为当前 Windows 用户。请先备份已有数据，退出正在运行的程序，并留出至少 ${SPACE} GB 可用空间。安装过程无需另行解压文件。"
!define MUI_FINISHPAGE_TITLE "${LABEL} 已安装"
!define MUI_FINISHPAGE_TEXT "从开始菜单或桌面快捷方式打开${LABEL}。$\r$\n$\r$\n${TL_NEXT_STEP}"
!define MUI_ABORTWARNING
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_OK|MB_ICONSTOP "需要 64 位 Windows。" /SD IDOK
    SetErrorLevel 10
    Abort
  ${EndIf}
  SetShellVarContext current
  SetRegView 64
  ${DisableX64FSRedirection}
  IfFileExists "$SYSDIR\tar.exe" +4
    MessageBox MB_OK|MB_ICONSTOP "未找到 Windows 自带的 tar.exe，请使用 Windows 10 1803 或更新版本。" /SD IDOK
    SetErrorLevel 11
    Abort
  ReadRegStr $0 HKCU "${APPKEY}" "InstallLocation"
  ${If} $0 != ""
    MessageBox MB_OK|MB_ICONSTOP "此版本已登记。请先在 Windows 设置中卸载同一版本，业务资料请另行备份。" /SD IDOK
    SetErrorLevel 12
    Abort
  ${EndIf}
  IfFileExists "$INSTDIR\*.*" 0 +4
    MessageBox MB_OK|MB_ICONSTOP "安装目录已存在，请保留其中的资料并先处理旧安装。$\r$\n$INSTDIR" /SD IDOK
    SetErrorLevel 13
    Abort
FunctionEnd

Section
  SetDetailsPrint textonly
  DetailPrint "正在准备${LABEL}…"
  InitPluginsDir
  SetOutPath "$PLUGINSDIR"
  SetDetailsPrint listonly
  File /oname=package.zip "${ZIPFILE}"
  SetDetailsPrint textonly
  DetailPrint "正在安装应用及运行组件，请稍候…"
  ClearErrors
  SetOutPath "$INSTDIR"
  IfErrors failure
  nsExec::ExecToStack '"$SYSDIR\tar.exe" -xf "$PLUGINSDIR\package.zip" --strip-components 1'
  Pop $0
  Pop $1
  StrCmp $0 "0" 0 failure
  IfFileExists "$INSTDIR\${LAUNCHER}" 0 failure
  IfFileExists "$INSTDIR\${PRODUCTICON}" 0 failure
  ClearErrors
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  IfErrors failure
  WriteRegStr HKCU "${APPKEY}" "DisplayName" "${LABEL}"
  WriteRegStr HKCU "${APPKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${APPKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${APPKEY}" "DisplayIcon" "$INSTDIR\${PRODUCTICON}"
  WriteRegStr HKCU "${APPKEY}" "Publisher" "Puipipi"
  WriteRegStr HKCU "${APPKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${APPKEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKCU "${APPKEY}" "EstimatedSize" ${KBYTES}
  WriteRegDWORD HKCU "${APPKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${APPKEY}" "NoRepair" 1
  IfErrors failure
  CreateDirectory "$SMPROGRAMS\TradeLoom"
  CreateShortcut "$SMPROGRAMS\TradeLoom\${LABEL} ${VERSION}.lnk" "$INSTDIR\${LAUNCHER}" "" "$INSTDIR\${PRODUCTICON}"
  CreateShortcut "$DESKTOP\${LABEL} ${VERSION}.lnk" "$INSTDIR\${LAUNCHER}" "" "$INSTDIR\${PRODUCTICON}"
  DetailPrint "安装完成"
  Goto done
 failure:
  SetErrorLevel 20
  DetailPrint "$0 $1"
  MessageBox MB_OK|MB_ICONSTOP "安装未完成。请检查磁盘空间、文件占用和目录写入权限。$\r$\n$INSTDIR$\r$\n$1" /SD IDOK
  Abort
 done:
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  SetRegView 64
  ReadRegStr $0 HKCU "${APPKEY}" "InstallLocation"
  StrCmp $0 "$INSTDIR" +3
    SetErrorLevel 21
    Abort
  SetDetailsPrint textonly
  DetailPrint "正在移除应用文件，保留数据和自行添加的文件…"
  SetDetailsPrint none
  ClearErrors
  !include "${LISTFILE}"
  IfErrors 0 +4
    MessageBox MB_OK|MB_ICONSTOP "部分文件仍在使用。请退出该版本的程序及服务后重新卸载。" /SD IDOK
    SetErrorLevel 22
    Abort
  Delete "$DESKTOP\${LABEL} ${VERSION}.lnk"
  Delete "$SMPROGRAMS\TradeLoom\${LABEL} ${VERSION}.lnk"
  RMDir "$SMPROGRAMS\TradeLoom"
  DeleteRegKey HKCU "${APPKEY}"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  SetErrorLevel 0
SectionEnd
