block_cipher = None

a = Analysis(
    ['tray/tray_app.py'],
    pathex=['.'],
    binaries=[],
    datas=[
        ('dashboard/templates', 'dashboard/templates'),
        ('dashboard/static', 'dashboard/static'),
        ('db/schema.sql', 'db'),
        ('config/user_settings.json', 'config'),
    ],
    hiddenimports=[
        'wmi',
        'win32timezone',
        'win32serviceutil',
        'win32service',
        'win32event',
        'servicemanager',
        'pystray',
        'plyer.platforms.win.notification',
        'uvicorn.logging',
        'uvicorn.loops',
        'uvicorn.loops.auto',
        'uvicorn.protocols',
        'uvicorn.protocols.http',
        'uvicorn.protocols.http.auto',
        'uvicorn.lifespan',
        'uvicorn.lifespan.on',
        'watchdog.observers',
        'watchdog.observers.winapi',
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='PenDriveTracker',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    icon='assets/icon.ico'
)

a_svc = Analysis(
    ['service/windows_service.py'],
    pathex=['.'],
    binaries=[],
    datas=[
        ('db/schema.sql', 'db'),
        ('config/user_settings.json', 'config'),
    ],
    hiddenimports=[
        'wmi',
        'win32timezone',
        'win32serviceutil',
        'win32service',
        'win32event',
        'servicemanager',
        'watchdog.observers',
        'watchdog.observers.winapi',
        'uvicorn.logging',
        'uvicorn.loops',
        'uvicorn.loops.auto',
        'uvicorn.protocols',
        'uvicorn.protocols.http',
        'uvicorn.protocols.http.auto',
        'uvicorn.lifespan',
        'uvicorn.lifespan.on',
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz_svc = PYZ(a_svc.pure, a_svc.zipped_data, cipher=block_cipher)

exe_svc = EXE(
    pyz_svc,
    a_svc.scripts,
    [],
    exclude_binaries=True,
    name='PenDriveTrackerSvc',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    icon='assets/icon.ico'
)

coll = COLLECT(
    exe,
    exe_svc,
    a.binaries,
    a.zipfiles,
    a.datas,
    a_svc.binaries,
    a_svc.zipfiles,
    a_svc.datas,
    strip=False,
    upx=True,
    name='PenDriveTracker'
)
