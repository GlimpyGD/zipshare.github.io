from pathlib import Path
from datetime import datetime
import sqlite3
import shutil
import sys

ROOT = Path.home() / "zipshare"
MODULE = ROOT / "security_center.py"
DB = ROOT / "zipshare.db"

MARKER = "# ZIPSHARE_NEW_DEVICE_ALERTS_V1"

if not MODULE.exists():
    print("ERROR: security_center.py was not found.")
    sys.exit(1)

source = MODULE.read_text()

if MARKER in source:
    print("Device alerts are already installed!")
    sys.exit(0)

if "def install_security_center(app, get_db, logged_in):" not in source:
    print("ERROR: Could not locate the security installer.")
    sys.exit(1)

if "    @app.after_request\n    def zs_security_cleanup_session(response):" not in source:
    print("ERROR: Could not locate the session cleanup hook.")
    sys.exit(1)

if "    app.jinja_env.globals[\"zs_security_csrf\"] = csrf_token" not in source:
    print("ERROR: Could not locate the end of the installer.")
    sys.exit(1)

# Make a backup before modifying anything.
stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
backup = ROOT / "backups" / f"device_alerts_{stamp}"
backup.mkdir(parents=True, exist_ok=True)

shutil.copy2(MODULE, backup / "security_center.py")

if DB.exists():
    try:
        src = sqlite3.connect(str(DB))
        dst = sqlite3.connect(str(backup / "zipshare.db"))
        src.backup(dst)
        dst.close()
        src.close()
    except Exception as exc:
        print("Database backup failed:", exc)
        print("No changes were made.")
        sys.exit(1)

print("Backup created:", backup)

helpers = r'''

# ZIPSHARE_NEW_DEVICE_ALERTS_V1
ZS_DEVICE_COOKIE = "zs_device_id"


def zs_device_label(user_agent):
    ua = (user_agent or "").lower()

    if "ipad" in ua:
        device = "iPad"
    elif "iphone" in ua:
        device = "iPhone"
    elif "android" in ua:
        device = "Android device"
    elif "windows" in ua:
        device = "Windows computer"
    elif "macintosh" in ua or "mac os" in ua:
        device = "Mac computer"
    elif "linux" in ua:
        device = "Linux computer"
    else:
        device = "Unknown device"

    if "edg/" in ua:
        browser = "Microsoft Edge"
    elif "firefox/" in ua:
        browser = "Firefox"
    elif "opr/" in ua or "opera" in ua:
        browser = "Opera"
    elif "chrome/" in ua and "chromium" not in ua:
        browser = "Chrome"
    elif "safari/" in ua and "chrome/" not in ua:
        browser = "Safari"
    else:
        browser = "Unknown browser"

    return f"{device} · {browser}"


def create_device_tables():
    db = GET_DB()
    db.executescript("""
        CREATE TABLE IF NOT EXISTS zs_known_devices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            device_hash TEXT NOT NULL,
            device_name TEXT NOT NULL DEFAULT '',
            user_agent TEXT NOT NULL DEFAULT '',
            ip_address TEXT NOT NULL DEFAULT '',
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            UNIQUE(user_id, device_hash),
            FOREIGN KEY(user_id) REFERENCES users(id)
                ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_zs_known_devices_user
        ON zs_known_devices(user_id);
    """)
    db.commit()


def zs_detect_new_device():
    if not session.get("user_id") or session.get("is_guest"):
        return None

    uid = session.get("user_id")
    token = request.cookies.get(ZS_DEVICE_COOKIE)

    # Generate a browser token only when this browser has none.
    if not token:
        token = secrets.token_urlsafe(32)
        g.zs_device_cookie_value = token

    digest = hash_sid(token)
    db = GET_DB()

    existing = db.execute("""
        SELECT id FROM zs_known_devices
        WHERE user_id=? AND device_hash=?
    """, (uid, digest)).fetchone()

    current_time = now()
    ip = request.remote_addr or ""
    ua = request.headers.get("User-Agent", "")[:300]
    label = zs_device_label(ua)

    if existing:
        db.execute("""
            UPDATE zs_known_devices
            SET last_seen_at=?, ip_address=?, user_agent=?
            WHERE user_id=? AND device_hash=?
        """, (current_time, ip, ua, uid, digest))
        db.commit()
        return None

    db.execute("""
        INSERT INTO zs_known_devices
        (user_id, device_hash, device_name, user_agent,
         ip_address, first_seen_at, last_seen_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (uid, digest, label, ua, ip, current_time, current_time))
    db.commit()

    log_event(
        db,
        uid,
        "new_device_login",
        "New device detected: " + label
    )

    return None


def zs_set_device_cookie(response):
    token = getattr(g, "zs_device_cookie_value", None)

    if token:
        response.set_cookie(
            ZS_DEVICE_COOKIE,
            token,
            max_age=365 * 24 * 60 * 60,
            httponly=True,
            secure=request.is_secure,
            samesite="Lax",
            path="/"
        )

    return response

'''

# Add helper functions before the main installer.
source = source.replace(
    "def install_security_center(app, get_db, logged_in):",
    helpers + "\ndef install_security_center(app, get_db, logged_in):",
    1
)

# Create the device table during installation.
source = source.replace(
    "        create_tables()\n",
    "        create_tables()\n        create_device_tables()\n",
    1
)

# Register device detection after the existing session validator.
device_hook = r'''    @app.before_request
    def zs_security_detect_device():
        return zs_detect_new_device()

'''

source = source.replace(
    "    @app.after_request\n    def zs_security_cleanup_session(response):",
    device_hook + "    @app.after_request\n    def zs_security_cleanup_session(response):",
    1
)

# Register the cookie setter after the existing response cleanup hook.
cookie_hook = r'''    @app.after_request
    def zs_security_device_cookie(response):
        return zs_set_device_cookie(response)

'''

source = source.replace(
    '    app.jinja_env.globals["zs_security_csrf"] = csrf_token',
    cookie_hook + '    app.jinja_env.globals["zs_security_csrf"] = csrf_token',
    1
)

MODULE.write_text(source)

print("\nChecking Python syntax...")

import py_compile

try:
    py_compile.compile(str(MODULE), doraise=True)
except Exception as exc:
    print("\nSYNTAX CHECK FAILED:", exc)
    print("Restoring original security module...")
    shutil.copy2(backup / "security_center.py", MODULE)
    sys.exit(1)

print("\nSUCCESS!")
print("New-device detection installed.")
print("Database table: zs_known_devices")
print("Event type: new_device_login")
print("Backup:", backup)
print("\nRestart your ZipShare Flask server.")
