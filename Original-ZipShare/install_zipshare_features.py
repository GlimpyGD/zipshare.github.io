from pathlib import Path
import sqlite3
import shutil
import time

ROOT = Path.home() / "zipshare"
APP = ROOT / "app.py"
DB = ROOT / "zipshare.db"

if not APP.exists() or not DB.exists():
    raise SystemExit("ZipShare app.py or database not found.")

backup = ROOT / f"app.py.backup_{int(time.time())}"
shutil.copy2(APP, backup)

with sqlite3.connect(DB) as con:
    con.execute("""
        CREATE TABLE IF NOT EXISTS creator_follows (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            follower_id INTEGER NOT NULL,
            creator_id INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(follower_id, creator_id),
            CHECK(follower_id != creator_id),
            FOREIGN KEY(follower_id) REFERENCES users(id),
            FOREIGN KEY(creator_id) REFERENCES users(id)
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS project_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            upload_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            version_number INTEGER NOT NULL,
            zip_filename TEXT NOT NULL,
            original_zip_name TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            notes TEXT DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(upload_id, version_number),
            FOREIGN KEY(upload_id) REFERENCES uploads(id),
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
    """)

print("Database tables created.")
print("Backup:", backup)
print("Next: integrate routes and templates using your existing upload validation.")
