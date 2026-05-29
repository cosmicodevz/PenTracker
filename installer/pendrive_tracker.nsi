;--------------------------------
; PenDrive Tracker NSIS Installer
;--------------------------------

!define APP_NAME "PenDrive Tracker"
!define APP_VERSION "1.0.0"
!define APP_PUBLISHER "PenDrive Tracker Publisher"
!define APP_EXE "PenDriveTracker.exe"
!define APP_INSTALL_DIR "$PROGRAMFILES64\PenDrive Tracker"
!define REGISTRY_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\PenDriveTracker"

;--- Installer Settings ---
Name "${APP_NAME} ${APP_VERSION}"
OutFile "..\PenDriveTracker-Setup.exe"
InstallDir "${APP_INSTALL_DIR}"
InstallDirRegKey HKLM "${REGISTRY_KEY}" "InstallLocation"
RequestExecutionLevel admin
SetCompressor /SOLID lzma
ShowInstDetails show
ShowUnInstDetails show

;--- Modern UI ---
!include "MUI2.nsh"
!include "FileFunc.nsh"

!define MUI_ABORTWARNING
!define MUI_ICON "..\assets\icon.ico"
!define MUI_UNICON "..\assets\icon.ico"

;--- Installer Pages ---
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "..\LICENSE.txt"
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

;--- Uninstaller Pages ---
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

;--- Welcome Page Settings ---
!define MUI_WELCOMEPAGE_TITLE "Welcome to PenDrive Tracker ${APP_VERSION}"
!define MUI_WELCOMEPAGE_TEXT "This wizard will install PenDrive Tracker on your computer.$\r$\n$\r$\nPenDrive Tracker silently monitors all USB pen drive activity — tracking every file copied, moved, or deleted — and provides a dashboard to review complete logs.$\r$\n$\r$\nClick Next to continue."

;--- Finish Page Settings ---
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APP_EXE}"
!define MUI_FINISHPAGE_RUN_TEXT "Launch PenDrive Tracker"
!define MUI_FINISHPAGE_SHOWREADME ""
!define MUI_FINISHPAGE_TEXT "PenDrive Tracker has been installed successfully.$\r$\n$\r$\nThe application will start automatically every time Windows boots.$\r$\n$\r$\nClick Finish to complete installation."

;================================
; INSTALLER SECTION
;================================

Section "Install" SecMain

  ;--- Stop service and kill tray app if already installed to prevent file locks ---
  DetailPrint "Stopping existing services and apps to prevent file locks..."
  nsExec::ExecToLog 'net stop PenDriveTrackerSvc'
  nsExec::ExecToLog 'taskkill /F /IM PenDriveTracker.exe'
  nsExec::ExecToLog 'taskkill /F /IM PenDriveTrackerSvc.exe'
  Sleep 1000

  SetOutPath "$INSTDIR"

  ;--- Copy all files from dist/PenDriveTracker/ ---
  File /r "..\dist\PenDriveTracker\*.*"

  ;--- Create db and logs directories ---
  CreateDirectory "$INSTDIR\db"
  CreateDirectory "$INSTDIR\logs"
  CreateDirectory "$INSTDIR\config"

  ;--- Create desktop shortcut ---
  CreateShortcut "$DESKTOP\PenDrive Tracker.lnk" \
    "$INSTDIR\${APP_EXE}" "" \
    "$INSTDIR\${APP_EXE}" 0

  ;--- Create Start Menu shortcut ---
  CreateDirectory "$SMPROGRAMS\PenDrive Tracker"
  CreateShortcut "$SMPROGRAMS\PenDrive Tracker\PenDrive Tracker.lnk" \
    "$INSTDIR\${APP_EXE}" "" \
    "$INSTDIR\${APP_EXE}" 0
  CreateShortcut "$SMPROGRAMS\PenDrive Tracker\Uninstall PenDrive Tracker.lnk" \
    "$INSTDIR\Uninstall.exe"

  ;--- Register Windows Service ---
  DetailPrint "Installing Windows Service..."
  nsExec::ExecToLog '"$INSTDIR\${APP_EXE}" --install-service'

  ;--- Add tray app to Windows startup (registry) ---
  WriteRegStr HKCU \
    "Software\Microsoft\Windows\CurrentVersion\Run" \
    "PenDriveTrackerTray" \
    '"$INSTDIR\${APP_EXE}"'

  ;--- Write uninstall registry entries ---
  WriteRegStr HKLM "${REGISTRY_KEY}" "DisplayName" "${APP_NAME}"
  WriteRegStr HKLM "${REGISTRY_KEY}" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKLM "${REGISTRY_KEY}" "Publisher" "${APP_PUBLISHER}"
  WriteRegStr HKLM "${REGISTRY_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKLM "${REGISTRY_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKLM "${REGISTRY_KEY}" "DisplayIcon" "$INSTDIR\${APP_EXE}"
  WriteRegDWORD HKLM "${REGISTRY_KEY}" "NoModify" 1
  WriteRegDWORD HKLM "${REGISTRY_KEY}" "NoRepair" 1

  ;--- Calculate and store install size ---
  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  IntFmt $0 "0x%08X" $0
  WriteRegDWORD HKLM "${REGISTRY_KEY}" "EstimatedSize" "$0"

  ;--- Create uninstaller ---
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  DetailPrint "Installation complete!"

SectionEnd

;================================
; UNINSTALLER SECTION
;================================

Section "Uninstall"

  ;--- Stop and remove Windows Service ---
  DetailPrint "Stopping service..."
  nsExec::ExecToLog '"$INSTDIR\${APP_EXE}" --remove-service'

  ;--- Kill tray app if running ---
  nsExec::ExecToLog 'taskkill /F /IM ${APP_EXE}'

  ;--- Remove startup registry entry ---
  DeleteRegValue HKCU \
    "Software\Microsoft\Windows\CurrentVersion\Run" \
    "PenDriveTrackerTray"

  ;--- Remove uninstall registry entries ---
  DeleteRegKey HKLM "${REGISTRY_KEY}"

  ;--- Delete shortcuts ---
  Delete "$DESKTOP\PenDrive Tracker.lnk"
  RMDir /r "$SMPROGRAMS\PenDrive Tracker"

  ;--- Delete installed files ---
  ;--- Keep db/ folder so logs are preserved ---
  RMDir /r "$INSTDIR\agent"
  RMDir /r "$INSTDIR\dashboard"
  RMDir /r "$INSTDIR\service"
  RMDir /r "$INSTDIR\tray"
  RMDir /r "$INSTDIR\config"
  RMDir /r "$INSTDIR\logs"
  Delete "$INSTDIR\PenDriveTracker.exe"
  Delete "$INSTDIR\Uninstall.exe"
  
  ;--- Ask user if they want to delete logs ---
  MessageBox MB_YESNO \
    "Do you want to delete all activity logs?$\r$\nYour monitoring history will be permanently lost." \
    IDNO skip_db_delete
  RMDir /r "$INSTDIR\db"
  skip_db_delete:
  
  RMDir "$INSTDIR"

  DetailPrint "PenDrive Tracker has been uninstalled."

SectionEnd
