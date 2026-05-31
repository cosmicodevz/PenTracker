import os
import sys
import tempfile
from pathlib import Path
from watchdog.events import FileMovedEvent

# Add project root to path
sys.path.insert(0, os.getcwd())

from agent.file_watcher import PenDriveEventHandler

def test_temp_file_rename_conversion():
    print("[Verification] Starting temporary file rename conversion test...")
    
    with tempfile.TemporaryDirectory() as tmpdir:
        usb_root = os.path.normpath(tmpdir)
        
        events = []
        handler = PenDriveEventHandler(
            session_id="test-session-uuid",
            usb_root=usb_root,
            db_write_callback=events.append,
        )
        
        # Scenario 1: standard rename (e.g. old.txt to new.txt) -> should emit RENAMED
        print("\n[Case 1] Standard rename: old.txt -> new.txt")
        src_path = os.path.join(usb_root, "old.txt")
        dest_path = os.path.join(usb_root, "new.txt")
        Path(dest_path).write_text("hello")
        
        ev = FileMovedEvent(src_path, dest_path)
        handler.on_moved(ev)
        
        assert len(events) == 1, "Should emit one event"
        assert events[0]["event_type"] == "RENAMED", f"Expected RENAMED, got {events[0]['event_type']}"
        assert events[0]["src_path"] == src_path
        assert events[0]["dst_path"] == dest_path
        print("-> OK: Standard rename remained as RENAMED event.")
        
        events.clear()
        
        # Scenario 2: rename from temp file (e.g. file.crdownload to file.mp4) -> should convert to CREATED
        print("\n[Case 2] Rename from temp file: file.crdownload -> file.mp4")
        src_temp = os.path.join(usb_root, "file.crdownload")
        dest_final = os.path.join(usb_root, "file.mp4")
        Path(dest_final).write_text("dummy binary data")
        
        ev_temp = FileMovedEvent(src_temp, dest_final)
        handler.on_moved(ev_temp)
        
        assert len(events) == 1, "Should emit one event"
        assert events[0]["event_type"] == "CREATED", f"Expected CREATED, got {events[0]['event_type']}"
        assert events[0]["src_path"] == dest_final
        assert events[0]["dst_path"] is None
        assert events[0]["file_name"] == "file.mp4"
        print("-> OK: Rename from temp file successfully converted to CREATED event.")
        
        events.clear()
        
        # Scenario 3: rename from normal to temp file (e.g. file.mp4 to file.tmp) -> should be ignored/swallowed
        print("\n[Case 3] Rename to temp file: file.mp4 -> file.tmp")
        src_norm = os.path.join(usb_root, "file.mp4")
        dest_temp = os.path.join(usb_root, "file.tmp")
        Path(dest_temp).write_text("dummy binary data")
        
        ev_to_temp = FileMovedEvent(src_norm, dest_temp)
        handler.on_moved(ev_to_temp)
        
        assert len(events) == 0, f"Rename to temp file should be ignored, but got: {events}"
        print("-> OK: Rename to temporary file was successfully ignored.")
        
    print("\nSUCCESS: Temporary file rename conversion logic verified with 100% correctness!")

if __name__ == "__main__":
    test_temp_file_rename_conversion()
