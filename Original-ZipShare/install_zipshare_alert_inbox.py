from pathlib import Path
from datetime import datetime
import sqlite3
import shutil
import py_compile
import sys

ROOT = Path.home() / "zipshare"
MODULE = ROOT / "security_center.py"
DB = ROOT / "zipshare.db"
MARKER = "# ZIPSHARE_ALERT_INBOX_V1"

if not MODULE.exists():
    sys.exit("ERROR: security_center.py not found.")

source = MODULE.read_text()

if MARKER in source:
    sys.exit("Alert Inbox is already installed.")

required = [
    "def log_event(db, user_id, event, details=\"\"):",
    "def create_tables():",
    "def security_center():",
    'app.jinja_env.globals["zs_security_csrf"] = csrf_token',
]

for item in required:
    if item not in source:
        sys.exit("ERROR: Missing expected code: " + item)

stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
backup = ROOT / "backups" / ("alert_inbox_" + stamp)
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
        sys.exit("Database backup failed: " + str(exc))

print("Backup created:", backup)

# Add the alert table to the existing database setup.
source = source.replace(
    "        CREATE INDEX IF NOT EXISTS idx_zs_security_user_events\n"
    "        ON zs_security_events(user_id, id DESC);",
    """        CREATE INDEX IF NOT EXISTS idx_zs_security_user_events
        ON zs_security_events(user_id, id DESC);

        CREATE TABLE IF NOT EXISTS zs_security_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            source_event_id INTEGER UNIQUE,
            event TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            is_read INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(user_id) REFERENCES users(id)
                ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_zs_alerts_user
        ON zs_security_alerts(user_id, is_read, id DESC);""",
    1
)

# Make log_event create inbox notifications for important events.
old_log = '''    db.commit()


def csrf_token():'''

new_log = '''    event_id = db.execute(
        "SELECT last_insert_rowid()"
    ).fetchone()[0]

    if user_id and event in (
        "new_device_login",
        "password_changed",
        "session_revoked",
        "other_sessions_revoked",
    ):
        db.execute("""
            INSERT OR IGNORE INTO zs_security_alerts
            (user_id, source_event_id, event, details, created_at)
            VALUES (?, ?, ?, ?, ?)
        """, (
            user_id, event_id, event, details[:300], now()
        ))

    db.commit()


def csrf_token():'''

if old_log not in source:
    sys.exit("ERROR: Could not safely patch log_event.")

source = source.replace(old_log, new_log, 1)

# Add an unread counter to the Security Center page.
old_heading = '<h1>🔐 Security Center</h1>'

new_heading = '''<h1>🔐 Security Center</h1>
<p>
<a href="{{ url_for('zs_security.alert_inbox') }}">
🔔 Alert Inbox · {{ unread_alerts }} unread
</a>
</p>'''

if old_heading not in source:
    sys.exit("ERROR: Could not find Security Center heading.")

source = source.replace(old_heading, new_heading, 1)

# Pass the unread count into the existing Security Center template.
old_render = '''        events=events,
        csrf=csrf_token()
    )'''

new_render = '''        events=events,
        unread_alerts=db.execute(
            "SELECT COUNT(*) FROM zs_security_alerts "
            "WHERE user_id=? AND is_read=0",
            (uid,)
        ).fetchone()[0],
        csrf=csrf_token()
    )'''

if old_render not in source:
    sys.exit("ERROR: Could not find Security Center template arguments.")

source = source.replace(old_render, new_render, 1)

routes = r'''

# ZIPSHARE_ALERT_INBOX_V1

ALERT_PAGE = """
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#090b18">
<title>Alert Inbox · ZipShare</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#090b18;color:#f5f4ff;
font-family:system-ui,-apple-system,sans-serif}
main{max-width:760px;margin:35px auto;padding:18px}
a{color:#d5a5ff;text-decoration:none}
.card{background:#15172a;border:1px solid #30314a;
border-radius:16px;padding:18px;margin:14px 0}
.alert{border-bottom:1px solid #38384c;padding:15px 0}
.alert:last-child{border:0}
.unread{border-left:3px solid #c17aff;padding-left:12px}
small,.muted{color:#aaaac2}
button{border:0;border-radius:9px;padding:10px 14px;
background:#c17aff;color:#170b22;font-weight:700;cursor:pointer}
.danger{background:#ff657d;color:#280711}
.actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
input[type=hidden]{display:none}
.notice{padding:12px;background:#242440;border-radius:10px}
</style>
</head>
<body>
<main>
<a href="{{ url_for('zs_security.security_center') }}">
← Security Center
</a>
<h1>🔔 Alert Inbox</h1>
<p class="muted">
Your private account security notifications.
</p>

<div class="card">
<strong>{{ unread }} unread alerts</strong>
{% if unread %}
<form method="post"
action="{{ url_for('zs_security.alerts_read_all') }}">
<input type="hidden" name="csrf_token" value="{{ csrf }}">
<button type="submit">Mark all as read</button>
</form>
{% endif %}
</div>

<div class="card">
{% for alert in alerts %}
<div class="alert {% if not alert.is_read %}unread{% endif %}">
<strong>
{% if alert.event == 'new_device_login' %}
📱 New device detected
{% elif alert.event == 'password_changed' %}
🔑 Password changed
{% elif alert.event == 'session_revoked' %}
🔒 Session revoked
{% elif alert.event == 'other_sessions_revoked' %}
🛡️ Other sessions revoked
{% else %}
🔔 {{ alert.event }}
{% endif %}
</strong>

{% if not alert.is_read %}
<span class="muted"> · UNREAD</span>
{% else %}
<span class="muted"> · Read</span>
{% endif %}

<p>{{ alert.details }}</p>
<small>{{ alert.created_at }}</small>

<div class="actions">
{% if not alert.is_read %}
<form method="post"
action="{{ url_for('zs_security.alert_read', alert_id=alert.id) }}">
<input type="hidden" name="csrf_token" value="{{ csrf }}">
<button type="submit">Mark as read</button>
</form>
{% endif %}

<form method="post"
action="{{ url_for('zs_security.alert_delete', alert_id=alert.id) }}">
<input type="hidden" name="csrf_token" value="{{ csrf }}">
<button class="danger" type="submit">Delete</button>
</form>
</div>
</div>
{% else %}
<p class="muted">You're all caught up! No alerts yet. ✨</p>
{% endfor %}
</div>
</main>
</body>
</html>
"""


@bp.route("/security/alerts")
def alert_inbox():
    if not registered_user():
        return redirect(url_for("auth"))

    db = GET_DB()
    uid = session["user_id"]

    alerts = db.execute("""
        SELECT id, event, details, created_at, is_read
        FROM zs_security_alerts
        WHERE user_id=?
        ORDER BY id DESC
        LIMIT 100
    """, (uid,)).fetchall()

    unread = db.execute("""
        SELECT COUNT(*) FROM zs_security_alerts
        WHERE user_id=? AND is_read=0
    """, (uid,)).fetchone()[0]

    return render_template_string(
        ALERT_PAGE,
        alerts=alerts,
        unread=unread,
        csrf=csrf_token()
    )


@bp.route("/security/alerts/<int:alert_id>/read", methods=["POST"])
def alert_read(alert_id):
    if not registered_user():
        return redirect(url_for("auth"))

    check_csrf()
    db = GET_DB()
    db.execute("""
        UPDATE zs_security_alerts
        SET is_read=1
        WHERE id=? AND user_id=?
    """, (alert_id, session["user_id"]))
    db.commit()

    flash("Alert marked as read.", "success")
    return redirect(url_for("zs_security.alert_inbox"))


@bp.route("/security/alerts/read-all", methods=["POST"])
def alerts_read_all():
    if not registered_user():
        return redirect(url_for("auth"))

    check_csrf()
    db = GET_DB()
    db.execute("""
        UPDATE zs_security_alerts
        SET is_read=1
        WHERE user_id=?
    """, (session["user_id"],))
    db.commit()

    flash("All alerts marked as read.", "success")
    return redirect(url_for("zs_security.alert_inbox"))


@bp.route("/security/alerts/<int:alert_id>/delete", methods=["POST"])
def alert_delete(alert_id):
    if not registered_user():
        return redirect(url_for("auth"))

    check_csrf()
    db = GET_DB()
    db.execute("""
        DELETE FROM zs_security_alerts
        WHERE id=? AND user_id=?
    """, (alert_id, session["user_id"]))
    db.commit()

    flash("Alert deleted from your inbox.", "success")
    return redirect(url_for("zs_security.alert_inbox"))

'''

source = source.rstrip() + "\n\n" + routes
MODULE.write_text(source)

print("Checking Python syntax...")

try:
    py_compile.compile(str(MODULE), doraise=True)
except Exception as exc:
    print("Syntax check failed:", exc)
    shutil.copy2(backup / "security_center.py", MODULE)
    print("Original module restored.")
    sys.exit(1)

print()
print("SUCCESS: ZIPSHARE ALERT INBOX INSTALLED!")
print("New route: /security/alerts")
print("New database table: zs_security_alerts")
print("Security history preserved.")
print("Backup:", backup)
print()
print("Restart your Flask server.")
