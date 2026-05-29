@echo off
echo Building PenDrive Tracker...
pip install pyinstaller pillow pystray plyer pywin32 watchdog wmi fastapi uvicorn
python -c "from assets.generate_icon import create_icon; create_icon()"
pyinstaller build.spec --clean --noconfirm
echo Copying service installer to dist folder...
copy dist_setup\install_service.bat dist\PenDriveTracker\ /Y
echo.
echo Build complete!
echo Output: dist\PenDriveTracker\PenDriveTracker.exe
