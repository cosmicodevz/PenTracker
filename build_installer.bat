@echo off
echo ==========================================
echo  PenDrive Tracker — Full Build Pipeline
echo ==========================================
echo.

echo Step 1: Building executable with PyInstaller...
call build.bat
if errorlevel 1 (
    echo ERROR: PyInstaller build failed.
    pause
    exit /b 1
)

echo.
echo Step 2: Building installer with NSIS...
"C:\Program Files (x86)\NSIS\makensis.exe" installer\pendrive_tracker.nsi
if errorlevel 1 (
    echo ERROR: NSIS installer build failed.
    echo Make sure NSIS is installed at C:\Program Files ^(x86^)\NSIS\
    exit /b 1
)

echo.
echo ==========================================
echo  BUILD COMPLETE
echo ==========================================
echo.
echo Deliverable: PenDriveTracker-Setup.exe
echo Size: (check file size)
echo.
echo This file is ready to deliver to the client.
