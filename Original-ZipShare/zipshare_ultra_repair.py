from pathlib import Path
from datetime import datetime
import shutil
import subprocess
import sys

app = Path("app.py")

if not app.exists():
    print("ERROR: Run this inside ~/zipshare")
    sys.exit(1)

source = app.read_text(encoding="utf-8")

replacements = [
    (
        "MAX_CONTENT_LENGTH=300 * 1024 * 1024,",
        "MAX_CONTENT_LENGTH=90 * 1024 * 1024,"
    ),
    (
        "MAX_FILE_BYTES = 100 * 1024 * 1024",
        "MAX_FILE_BYTES = 80 * 1024 * 1024"
    ),
    (
        "sqlite3.connect(DB_PATH, timeout=20)",
        "sqlite3.connect(DB_PATH, timeout=60)"
    ),
]

for old, new in replacements:
    count = source.count(old)
    if count != 1:
        print("PATCH STOPPED: Expected exactly one occurrence of:")
        print(old)
        print("Found:", count)
        sys.exit(1)

old_db = '''        g.db.execute("PRAGMA foreign_keys = ON")'''

new_db = '''        g.db.execute("PRAGMA foreign_keys = ON")
        g.db.execute("PRAGMA busy_timeout = 60000")'''

if source.count(old_db) != 1:
    print("PATCH STOPPED: Database setup did not match.")
    sys.exit(1)

old_handler = '''@app.errorhandler(413)
def too_large(_error):
    return "Upload too large. Request limit is 300 MB; each file is limited to 100 MB.", 413'''

new_handler = '''@app.errorhandler(413)
def too_large(_error):
    return (
        "ZipShare: request too large. "
        "The request limit is 90 MiB and each file limit is 80 MiB. "
        "Try uploading fewer or smaller files.",
        413
    )'''

if source.count(old_handler) != 1:
    print("PATCH STOPPED: Existing 413 handler did not match.")
    sys.exit(1)

backup = Path(
    "app.py.backup_" + datetime.now().strftime("%Y%m%d_%H%M%S")
)

shutil.copy2(app, backup)

for old, new in replacements:
    source = source.replace(old, new, 1)

source = source.replace(old_db, new_db, 1)
source = source.replace(old_handler, new_handler, 1)

try:
    app.write_text(source, encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-m", "py_compile", "app.py"],
        capture_output=True,
        text=True
    )

    if result.returncode != 0:
        raise RuntimeError(result.stderr or "Python syntax check failed")

except Exception as error:
    shutil.copy2(backup, app)
    print("PATCH FAILED. Original app.py restored.")
    print(error)
    sys.exit(1)

print()
print("======================================")
print(" ZIPSHARE ULTRA REPAIR INSTALLED")
print("======================================")
print("Cloudflare-friendly request limit: 90 MiB")
print("Individual file limit: 80 MiB")
print("Existing 413 handler: UPDATED")
print("SQLite timeout: 60 seconds")
print("SQLite busy timeout: 60 seconds")
print("Chat and database contents: PRESERVED")
print("Admin and moderator code: PRESERVED")
print("Antivirus checks: PRESERVED")
print("Backup:", backup)
print("Python syntax: VERIFIED")
print("======================================")
