import sqlite3

conn = sqlite3.connect(r"C:\Users\harmanjit singh\HarmanSingh (Laptop)\The CODE\Code\My Project\pendrive-tracker\db\pendrive_tracker.db")

print("\n===== DEVICES TABLE =====")
devices = conn.execute("SELECT * FROM devices").fetchall()
cols = [d[0] for d in conn.execute("PRAGMA table_info(devices)").fetchall()]
print(cols)
for row in devices:
    print(row)

print("\n===== FILE EVENTS TABLE =====")
events = conn.execute("SELECT * FROM file_events").fetchall()
cols2 = [d[0] for d in conn.execute("PRAGMA table_info(file_events)").fetchall()]
print(cols2)
for row in events:
    print(row)

print("\n===== SUMMARY =====")
print("Total devices recorded  :", conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0])
print("Total file events logged:", conn.execute("SELECT COUNT(*) FROM file_events").fetchone()[0])

conn.close()