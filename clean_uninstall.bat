@echo off
echo ==========================================
echo  PenDrive Tracker — Complete Clean Up Tool
echo ==========================================
echo.
echo Please make sure this script is run as Administrator.
echo.

echo 1. Stopping and deleting service...
sc stop PenDriveTrackerSvc >nul 2>&1
sc delete PenDriveTrackerSvc >nul 2>&1

echo 2. Terminating active processes...
taskkill /F /IM PenDriveTracker.exe >nul 2>&1
taskkill /F /IM PenDriveTrackerSvc.exe >nul 2>&1
taskkill /F /IM PenDriveTracker-Setup.exe >nul 2>&1
taskkill /F /IM PenDriveTracker-Setup-New.exe >nul 2>&1

echo 3. Cleaning up startup registry keys...
reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v "PenDriveTrackerTray" /f >nul 2>&1

echo 4. Removing Uninstall registry entries...
reg delete "HKLM\Software\Microsoft\Windows\CurrentVersion\Uninstall\PenDriveTracker" /f >nul 2>&1

echo 5. Removing shortcuts...
del /F /Q "%USERPROFILE%\Desktop\PenDrive Tracker.lnk" >nul 2>&1
rmdir /S /Q "%APPDATA%\Microsoft\Windows\Start Menu\Programs\PenDrive Tracker" >nul 2>&1

echo 6. Deleting installation directory...
rmdir /S /Q "C:\Program Files\PenDrive Tracker" >nul 2>&1

echo.
echo ==========================================
echo  CLEAN UP COMPLETE!
echo ==========================================
echo.
echo All files, registry keys, and services have been wiped.
pause
