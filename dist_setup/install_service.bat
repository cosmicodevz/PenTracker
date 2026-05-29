@echo off
echo Installing PenDrive Tracker Service...
PenDriveTracker.exe --install-service
echo Starting tray application...
start PenDriveTracker.exe
echo Done! PenDrive Tracker is now running.
pause
