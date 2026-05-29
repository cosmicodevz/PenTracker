# scratch/test_settings_api.py
import sys
from pathlib import Path

# Ensure project root is on sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

print("Importing modules...")
try:
    from dashboard.routes.events import save_tracking_config, TrackingConfigPayload
    from agent.usb_monitor import USBMonitor
    print("Imports successful!")
    
    # Initialize a mock monitor instance to see if disable_all_tracking works
    print("Instantiating dummy USBMonitor...")
    monitor = USBMonitor()
    
    payload = TrackingConfigPayload(tracking_enabled=False)
    print("Calling save_tracking_config(tracking_enabled=False)...")
    res = save_tracking_config(payload)
    print("Result:", res)
    
except Exception as e:
    import traceback
    print("EXCEPTION RAISED:")
    traceback.print_exc()
