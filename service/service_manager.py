import sys
import os
import subprocess
import winreg

# Ensure project root is in sys.path
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

SERVICE_NAME = "PenDriveTrackerSvc"
SERVICE_FILE = "service/windows_service.py"

def install():
    print("Installing PenDrive Tracker Service...")
    try:
        if getattr(sys, 'frozen', False):
            exe_dir = os.path.dirname(sys.executable)
            svc_exe = os.path.join(exe_dir, "PenDriveTrackerSvc.exe")
            if not os.path.exists(svc_exe):
                print(f"Error: Service executable not found at '{svc_exe}'.")
                return
            
            # 1. Install service
            subprocess.run([svc_exe, "install"], check=True)
            # 2. Configure service to start automatically
            print("Configuring service auto-startup...")
            subprocess.run([svc_exe, "--startup", "auto", "update"], check=True)
            # 3. Start the service
            print("Starting service...")
            subprocess.run([svc_exe, "start"], check=True)
        else:
            service_script_abs = os.path.join(PROJECT_ROOT, SERVICE_FILE)
            if not os.path.exists(service_script_abs):
                print(f"Error: Service script not found at '{service_script_abs}'.")
                return
            
            # 1. Install service via pywin32
            subprocess.run([sys.executable, service_script_abs, "install"], check=True)
            # 2. Configure service to start automatically on system boot
            print("Configuring service auto-startup...")
            subprocess.run([sys.executable, service_script_abs, "--startup", "auto", "update"], check=True)
            # 3. Start the service
            print("Starting service...")
            subprocess.run([sys.executable, service_script_abs, "start"], check=True)
    except Exception as e:
        print(f"An unexpected error occurred during service installation: {e}")

    # 4. Add the tray app to Windows startup registry (auto-start on next login/reboot)
    try:
        _add_to_startup()
    except Exception as e:
        print(f"Failed to add tray app to startup registry: {e}")

    tray_script = os.path.join(PROJECT_ROOT, "tray", "tray_app.py")
    print()
    print("=" * 60)
    print("  Service installed and running!")
    print()
    print("  The dashboard is accessible at:")
    print("    http://localhost:8080")
    print()
    print("  To show the system tray icon, run in a NEW terminal:")
    print(f"    python \"{tray_script}\"")
    print()
    print("  The tray icon will auto-start on your NEXT Windows login.")
    print("=" * 60)



def remove():
    print("Stopping and removing PenDrive Tracker Service...")
    try:
        if getattr(sys, 'frozen', False):
            exe_dir = os.path.dirname(sys.executable)
            svc_exe = os.path.join(exe_dir, "PenDriveTrackerSvc.exe")
            if os.path.exists(svc_exe):
                # 1. Try to stop the service first
                try:
                    subprocess.run([svc_exe, "stop"], check=True)
                except Exception:
                    print("Service was not running or failed to stop.")
                # 2. Remove the service registration
                try:
                    subprocess.run([svc_exe, "remove"], check=True)
                except Exception as e:
                    print(f"Failed to remove service: {e}")
            else:
                print(f"Service executable not found at '{svc_exe}'. Service might have already been removed.")
        else:
            service_script_abs = os.path.join(PROJECT_ROOT, SERVICE_FILE)
            if os.path.exists(service_script_abs):
                # 1. Try to stop the service first
                try:
                    subprocess.run([sys.executable, service_script_abs, "stop"], check=True)
                except Exception:
                    print("Service was not running or failed to stop.")
                # 2. Remove the service registration
                try:
                    subprocess.run([sys.executable, service_script_abs, "remove"], check=True)
                except Exception as e:
                    print(f"Failed to remove service: {e}")
            else:
                print(f"Service script not found at '{service_script_abs}'.")
    except Exception as e:
        print(f"An unexpected error occurred during service removal: {e}")
        
    # 3. Remove tray app from user startup registry
    try:
        _remove_from_startup()
    except Exception as e:
        print(f"Failed to remove tray app from startup registry: {e}")

    # 4. Kill any running tray app process
    try:
        _kill_tray_process()
    except Exception as e:
        print(f"Failed to terminate tray process: {e}")

    print("Service removed, tray app cleared from startup, and tray process terminated.")


def _kill_tray_process():
    """Find and terminate any running Python process that is executing tray_app.py.
    Uses cmd.exe tasklist + taskkill for maximum compatibility on Windows 10/11.
    """
    print("Looking for running tray_app.py process...")
    try:
        # tasklist returns CSV with image name and PID — use cmd.exe to ensure it works in any shell
        result = subprocess.run(
            ["cmd.exe", "/c", "tasklist", "/FI", "IMAGENAME eq python.exe", "/FO", "CSV"],
            capture_output=True, text=True, timeout=10
        )
        lines = result.stdout.strip().splitlines()
        pids = [line.strip('"').split('","')[1] for line in lines[1:] if '","' in line]

        if not pids:
            print("No running Python processes found.")
            return

        # For each python PID, check if its command line contains tray_app.py
        killed = []
        for pid in pids:
            try:
                wmi_result = subprocess.run(
                    ["cmd.exe", "/c", "wmic", "process", "where",
                     f"ProcessId={pid}", "get", "CommandLine", "/format:value"],
                    capture_output=True, text=True, timeout=10
                )
                if "tray_app.py" in wmi_result.stdout:
                    print(f"Terminating tray process PID {pid}...")
                    subprocess.run(
                        ["cmd.exe", "/c", "taskkill", "/PID", pid, "/F"],
                        check=False, timeout=5
                    )
                    killed.append(pid)
            except Exception:
                pass

        if killed:
            print(f"Tray process(es) terminated: {', '.join(killed)}")
        else:
            print("No tray_app.py process found among running Python processes.")

    except Exception as e:
        print(f"Could not kill tray process automatically: {e}")
        print("Please close the tray icon manually by right-clicking it and selecting Exit.")


def status():
    print("Checking service status via Windows Service Control (sc)...")
    sc_exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "sc.exe")
    subprocess.run([sc_exe, "query", SERVICE_NAME])

def _add_to_startup():
    """Add the system tray application script to HKCU run registry so it boots on user login."""
    exe_path = sys.executable
    script_path = os.path.join(PROJECT_ROOT, "tray", "tray_app.py")
    
    logger_msg = f"Adding to Windows startup registry: '{exe_path}' '{script_path}'"
    print(logger_msg)
    
    key = winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Run", 
        0, 
        winreg.KEY_SET_VALUE
    )
    winreg.SetValueEx(
        key, 
        "PenDriveTrackerTray", 
        0, 
        winreg.REG_SZ,
        f'"{exe_path}" "{script_path}"'
    )
    winreg.CloseKey(key)

def _remove_from_startup():
    """Remove the system tray app from HKCU run registry key."""
    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run", 
            0, 
            winreg.KEY_SET_VALUE
        )
        winreg.DeleteValue(key, "PenDriveTrackerTray")
        winreg.CloseKey(key)
        print("Removed tray app from startup registry.")
    except FileNotFoundError:
        pass


if __name__ == "__main__":
    commands = {"install": install, "remove": remove, "status": status}
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    
    if cmd in ("install", "remove"):
        import ctypes
        if not ctypes.windll.shell32.IsUserAnAdmin():
            print("Administrator privileges required. Requesting elevation...")
            ctypes.windll.shell32.ShellExecuteW(
                None, "runas", sys.executable, 
                " ".join(sys.argv), None, 1
            )
            sys.exit(0)

    if cmd in commands:
        commands[cmd]()
    else:
        print("Usage: python service_manager.py [install|remove|status]")
