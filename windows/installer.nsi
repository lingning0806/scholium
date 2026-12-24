Unicode True
!include "MUI2.nsh"

!ifndef SOURCE_DIR
  !define SOURCE_DIR "..\dist-win"
!endif
!ifndef OUT_FILE
  !define OUT_FILE "Scholium-Setup-win-x64.exe"
!endif
!ifndef APP_VERSION
  !define APP_VERSION "v0.1.0-alpha"
!endif
!ifndef APP_ICON
  !define APP_ICON "..\docs\brand\scholium_app_icon.ico"
!endif

!define APP_NAME "Konstellation · Scholium"
!define APP_PUBLISHER "Konstellation"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\Scholium"

Name "${APP_NAME} ${APP_VERSION}"
OutFile "${OUT_FILE}"
InstallDir "$LOCALAPPDATA\Programs\Scholium"
InstallDirRegKey HKCU "Software\Scholium" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma
ShowInstDetails show
ShowUninstDetails show

!define MUI_ABORTWARNING
!define MUI_ICON "${APP_ICON}"
!define MUI_UNICON "${APP_ICON}"
!define MUI_FINISHPAGE_RUN "$INSTDIR\Scholium.cmd"
!define MUI_FINISHPAGE_RUN_TEXT "立即启动星注 (Scholium)"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "SimpChinese"
!insertmacro MUI_LANGUAGE "English"

Section "MainSection" SEC01
  SetOutPath "$INSTDIR"
  File /r "${SOURCE_DIR}\*.*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  File /oname=scholium.ico "${APP_ICON}"

  CreateDirectory "$SMPROGRAMS\Scholium"
  SetOutPath "$INSTDIR"
  CreateShortCut "$SMPROGRAMS\Scholium\Scholium.lnk" "$INSTDIR\Scholium.cmd" "" "$INSTDIR\scholium.ico" 0
  CreateShortCut "$SMPROGRAMS\Scholium\Scholium (Gemini Key).lnk" "$INSTDIR\Scholium-Gemini.cmd" "" "$INSTDIR\scholium.ico" 0
  CreateShortCut "$SMPROGRAMS\Scholium\卸载 Scholium.lnk" "$INSTDIR\Uninstall.exe"
  CreateShortCut "$DESKTOP\Scholium.lnk" "$INSTDIR\Scholium.cmd" "" "$INSTDIR\scholium.ico" 0

  WriteRegStr HKCU "Software\Scholium" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "${APP_NAME}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "${APP_PUBLISHER}"
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\scholium.ico"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  Delete "$DESKTOP\Scholium.lnk"
  Delete "$SMPROGRAMS\Scholium\Scholium.lnk"
  Delete "$SMPROGRAMS\Scholium\Scholium (Gemini Key).lnk"
  Delete "$SMPROGRAMS\Scholium\卸载 Scholium.lnk"
  RMDir "$SMPROGRAMS\Scholium"

  RMDir /r "$INSTDIR\python"
  RMDir /r "$INSTDIR\app"
  RMDir /r "$INSTDIR\dist"
  Delete "$INSTDIR\Scholium.cmd"
  Delete "$INSTDIR\Scholium-Gemini.cmd"
  Delete "$INSTDIR\launch.py"
  Delete "$INSTDIR\scholium.ico"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"

  DeleteRegKey HKCU "${UNINST_KEY}"
  DeleteRegKey HKCU "Software\Scholium"
SectionEnd
