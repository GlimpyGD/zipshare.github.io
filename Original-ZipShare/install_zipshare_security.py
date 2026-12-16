from pathlib import Path
from datetime import datetime
import shutil
import sqlite3
import py_compile
import sys

ROOT = Path(__file__).resolve().parent
APP = ROOT / "app.py"
MODULE = ROOT / "security_center.py"
DB = ROOT / "zipshare.db"

MARKER = "# ZIPSHARE_SECURITY_CENTER_V1"

if not APP.exists():
    print("ERROR: app.py not found.")
    sys.exit(1)

source = APP.read_text()

if MARKER in source:
    print("Security Center is already installed.")
    sys.exit(0)

if "Flask" not in source or "app =" not in source:
    print("ERROR: Flask application not detected.")
    sys.exit(1)

stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
backup = ROOT / "backups" / ("security_" + stamp)
backup.mkdir(parents=True, exist_ok=True)

shutil.copy2(APP, backup / "app.py")
if DB.exists():
    shutil.copy2(DB, backup / "zipshare.db")

print("Backups created:", backup)

MODULE_CODE = r'''
import hashlib
import hmac
import secrets
from datetime import datetime, timezone, timedelta

from flask import (
    Blueprint, request, session, redirect, url_for,
    flash, render_template_string, abort, g
)
from werkzeug.security import (
    check_password_hash, generate_password_hash
)

bp = Blueprint("zs_security", __name__)

GET_DB = None
LOGGED_IN = None


def now():
    return datetime.now(timezone.utc).isoformat()


def hash_sid(value):
    return hashlib.sha256(value.encode()).hexdigest()


def log_event(db, user_id, event, details=""):
    db.execute("""
        INSERT INTO zs_security_events
        (user_id, event, details, ip_address, user_agent, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        user_id,
        event[:60],
        details[:300],
        request.remote_addr or "",
        request.headers.get("User-Agent", "")[:300],
        now()
    ))
    db.commit()


def csrf_token():
    if not session.get("zs_security_csrf"):
        session["zs_security_csrf"] = secrets.token_urlsafe(32)
    return session["zs_security_csrf"]


def check_csrf():
    supplied = request.form.get("csrf_token", "")
    expected = session.get("zs_security_csrf", "")
    if not expected or not hmac.compare_digest(supplied, expected):
        abort(400, description="Security token expired. Refresh the page.")


def create_tables():
    db = GET_DB()
    db.executescript("""
        CREATE TABLE IF NOT EXISTS zs_security_sessions (
            sid_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            ip_address TEXT NOT NULL DEFAULT '',
            user_agent TEXT NOT NULL DEFAULT '',
            revoked_at TEXT,
            FOREIGN KEY(user_id) REFERENCES users(id)
                ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_zs_security_user_sessions
        ON zs_security_sessions(user_id);

        CREATE TABLE IF NOT EXISTS zs_security_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            event TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '',
            ip_address TEXT NOT NULL DEFAULT '',
            user_agent TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_zs_security_user_events
        ON zs_security_events(user_id, id DESC);
    """)
    db.commit()


def install_security_center(app, get_db, logged_in):
    global GET_DB, LOGGED_IN
    GET_DB = get_db
    LOGGED_IN = logged_in

    with app.app_context():
        create_tables()

    if bp.name not in app.blueprints:
        app.register_blueprint(bp)

    @app.before_request
    def zs_security_validate_session():
        g.zs_old_security_sid = session.get("zs_security_sid")

        if not session.get("user_id") or session.get("is_guest"):
            return None

        uid = session.get("user_id")
        sid = session.get("zs_security_sid")
        db = GET_DB()

        if sid:
            digest = hash_sid(sid)
            row = db.execute("""
                SELECT user_id, revoked_at
                FROM zs_security_sessions
                WHERE sid_hash=?
            """, (digest,)).fetchone()

            if row and (
                row["revoked_at"] is not None
                or row["user_id"] != uid
            ):
                session.clear()
                flash(
                    "Your session has ended. Please log in again.",
                    "error"
                )
                if request.endpoint != "auth":
                    return redirect(url_for("auth"))
                return None

            if row:
                db.execute("""
                    UPDATE zs_security_sessions
                    SET last_seen_at=?
                    WHERE sid_hash=?
                """, (now(), digest))
                db.commit()
                g.zs_security_sid_hash = digest
                return None

        # Create a server-tracked session for this registered account.
        new_sid = secrets.token_urlsafe(32)
        digest = hash_sid(new_sid)
        session["zs_security_sid"] = new_sid

        db.execute("""
            INSERT INTO zs_security_sessions
            (sid_hash, user_id, created_at, last_seen_at,
             ip_address, user_agent)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            digest, uid, now(), now(),
            request.remote_addr or "",
            request.headers.get("User-Agent", "")[:300]
        ))
        db.commit()

        g.zs_security_sid_hash = digest
        log_event(db, uid, "login_or_session_created",
                  "A registered session was created.")
        return None

    @app.after_request
    def zs_security_cleanup_session(response):
        old_sid = getattr(g, "zs_old_security_sid", None)
        new_sid = session.get("zs_security_sid")

        # Detect logout or replacement of the previous login session.
        if old_sid and old_sid != new_sid:
            db = GET_DB()
            db.execute("""
                UPDATE zs_security_sessions
                SET revoked_at=?
                WHERE sid_hash=? AND revoked_at IS NULL
            """, (now(), hash_sid(old_sid)))
            db.commit()

        # Record failed and successful login attempts.
        if (
            request.endpoint == "auth"
            and request.method == "POST"
            and request.form.get("action") == "login"
        ):
            db = GET_DB()
            uid = session.get("user_id")
            if uid and not session.get("is_guest"):
                log_event(db, uid, "login_success",
                          "Login completed.")
            else:
                log_event(
                    db, None, "login_failed",
                    "Failed login for username: " +
                    request.form.get("username", "")[:80]
                )

        return response

    app.jinja_env.globals["zs_security_csrf"] = csrf_token


PAGE = """
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#090b18">
<title>Security Center · ZipShare</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#090b18;color:#f5f4ff;
font-family:system-ui,-apple-system,sans-serif}
main{max-width:850px;margin:35px auto;padding:18px}
a{color:#d5a5ff;text-decoration:none}
.card{background:#15172a;border:1px solid #30314a;
border-radius:16px;padding:20px;margin:16px 0}
h1{font-size:29px;margin-bottom:5px}
h2{font-size:19px}
small,.muted{color:#aaaac2}
input{display:block;width:100%;padding:13px;margin:9px 0;
border-radius:10px;border:1px solid #45445f;
background:#0d1020;color:white}
button{border:0;border-radius:10px;padding:11px 16px;
background:#c17aff;color:#170b22;font-weight:700;cursor:pointer}
.danger{background:#ff657d;color:#280711}
.session{border-bottom:1px solid #38384c;padding:14px 0}
.session:last-child{border:0}
.event{padding:10px 0;border-bottom:1px solid #38384c}
.tag{color:#a7f3c1;font-weight:700}
.notice{padding:12px;background:#242440;border-radius:10px}
</style>
</head>
<body>
<main>
<a href="/">← Back to ZipShare</a>
<h1>🔐 Security Center</h1>
<p class="muted">Manage your account protection and active sessions.</p>

{% with messages = get_flashed_messages(with_categories=true) %}
{% for category,message in messages %}
<div class="notice">{{ message }}</div>
{% endfor %}
{% endwith %}

<section class="card">
<h2>🛡️ Account status</h2>
<p>Account: <strong>{{ username }}</strong></p>
<p class="tag">Registered account protection enabled</p>
<p class="muted">Your registered login sessions are tracked by ZipShare.</p>
</section>

<section class="card">
<h2>🔑 Change password</h2>
<form method="post" action="{{ url_for('zs_security.change_password') }}">
<input type="hidden" name="csrf_token" value="{{ csrf }}">
<label>Current password</label>
<input type="password" name="current_password" required autocomplete="current-password">
<label>New password</label>
<input type="password" name="new_password" minlength="8" required autocomplete="new-password">
<label>Confirm new password</label>
<input type="password" name="confirm_password" minlength="8" required autocomplete="new-password">
<button type="submit">Update password</button>
</form>
<p class="muted">Use at least 8 characters. Never reuse your old password.</p>
</section>

<section class="card">
<h2>📱 Active sessions</h2>
<p class="muted">Revoke sessions you no longer recognize.</p>

{% for s in sessions %}
<div class="session">
<strong>{{ s.device }}</strong>
{% if s.current %}<span class="tag"> · CURRENT SESSION</span>{% endif %}
<p class="muted">IP: {{ s.ip or 'Unavailable' }}</p>
<p class="muted">Last active: {{ s.last_seen }}</p>
{% if not s.current %}
<form method="post" action="{{ url_for('zs_security.revoke_session', sid=s.sid_hash) }}">
<input type="hidden" name="csrf_token" value="{{ csrf }}">
<button class="danger">Revoke session</button>
</form>
{% endif %}
</div>
{% else %}
<p>No sessions found.</p>
{% endfor %}

<form method="post" action="{{ url_for('zs_security.revoke_others') }}">
<input type="hidden" name="csrf_token" value="{{ csrf }}">
<button class="danger">Log out all other sessions</button>
</form>
</section>

<section class="card">
<h2>📜 Security history</h2>
{% for e in events %}
<div class="event">
<strong>{{ e.event }}</strong>
<p>{{ e.details }}</p>
<small>{{ e.created_at }} · {{ e.ip_address or 'IP unavailable' }}</small>
</div>
{% else %}
<p class="muted">No security events yet.</p>
{% endfor %}
</section>
</main>
</body>
</html>
"""


def registered_user():
    if not LOGGED_IN() or session.get("is_guest"):
        flash("Log in with a registered account first.", "error")
        return False
    return True


@bp.route("/security")
def security_center():
    if not registered_user():
        return redirect(url_for("auth"))

    db = GET_DB()
    uid = session["user_id"]
    current = session.get("zs_security_sid")
    current_hash = hash_sid(current) if current else ""

    rows = db.execute("""
        SELECT * FROM zs_security_sessions
        WHERE user_id=? AND revoked_at IS NULL
        ORDER BY last_seen_at DESC
        LIMIT 50
    """, (uid,)).fetchall()

    sessions = []
    for row in rows:
        agent = row["user_agent"] or "Unknown device"
        sessions.append({
            "sid_hash": row["sid_hash"],
            "device": agent[:130],
            "ip": row["ip_address"],
            "last_seen": row["last_seen_at"],
            "current": row["sid_hash"] == current_hash
        })

    events = db.execute("""
        SELECT event, details, ip_address, created_at
        FROM zs_security_events
        WHERE user_id=?
        ORDER BY id DESC LIMIT 30
    """, (uid,)).fetchall()

    user = db.execute(
        "SELECT username FROM users WHERE id=?", (uid,)
    ).fetchone()

    return render_template_string(
        PAGE,
        username=user["username"] if user else session.get("username", ""),
        sessions=sessions,
        events=events,
        csrf=csrf_token()
    )


@bp.route("/security/password", methods=["POST"])
def change_password():
    if not registered_user():
        return redirect(url_for("auth"))

    check_csrf()
    db = GET_DB()
    uid = session["user_id"]

    user = db.execute(
        "SELECT password_hash FROM users WHERE id=?", (uid,)
    ).fetchone()

    current = request.form.get("current_password", "")
    new = request.form.get("new_password", "")
    confirm = request.form.get("confirm_password", "")

    if not user or not check_password_hash(user["password_hash"], current):
        flash("Your current password is incorrect.", "error")
        return redirect(url_for("zs_security.security_center"))

    if len(new) < 8:
        flash("New password must contain at least 8 characters.", "error")
        return redirect(url_for("zs_security.security_center"))

    if new != confirm:
        flash("New passwords do not match.", "error")
        return redirect(url_for("zs_security.security_center"))

    if new == current:
        flash("Choose a different password.", "error")
        return redirect(url_for("zs_security.security_center"))

    db.execute(
        "UPDATE users SET password_hash=? WHERE id=?",
        (generate_password_hash(new), uid)
    )
    db.commit()

    log_event(db, uid, "password_changed",
              "Account password was changed.")

    flash("Password updated successfully.", "success")
    return redirect(url_for("zs_security.security_center"))


@bp.route("/security/sessions/<sid>/revoke", methods=["POST"])
def revoke_session(sid):
    if not registered_user():
        return redirect(url_for("auth"))

    check_csrf()
    db = GET_DB()
    uid = session["user_id"]
    current = session.get("zs_security_sid")
    current_hash = hash_sid(current) if current else ""

    if not secrets.compare_digest(sid, sid):
        abort(400)

    if sid == current_hash:
        flash("You cannot revoke your current session here.", "error")
        return redirect(url_for("zs_security.security_center"))

    cur = db.execute("""
        UPDATE zs_security_sessions
        SET revoked_at=?
        WHERE sid_hash=? AND user_id=? AND revoked_at IS NULL
    """, (now(), sid, uid))
    db.commit()

    if cur.rowcount:
        log_event(db, uid, "session_revoked",
                  "Another session was revoked.")
        flash("Session revoked.", "success")
    else:
        flash("Session not found or already revoked.", "error")

    return redirect(url_for("zs_security.security_center"))


@bp.route("/security/sessions/revoke-others", methods=["POST"])
def revoke_others():
    if not registered_user():
        return redirect(url_for("auth"))

    check_csrf()
    db = GET_DB()
    uid = session["user_id"]
    current = session.get("zs_security_sid")
    current_hash = hash_sid(current) if current else ""

    db.execute("""
        UPDATE zs_security_sessions
        SET revoked_at=?
        WHERE user_id=? AND revoked_at IS NULL AND sid_hash != ?
    """, (now(), uid, current_hash))
    db.commit()

    log_event(db, uid, "other_sessions_revoked",
              "All other active sessions were revoked.")
    flash("All other sessions have been revoked.", "success")
    return redirect(url_for("zs_security.security_center"))
'''

MODULE.write_text(MODULE_CODE)

# Insert integration before app.run, if the file has a main guard.
integration = f'''
{MARKER}
from security_center import install_security_center
install_security_center(app, get_db, logged_in)
'''

main_guard = 'if __name__ == "__main__":'
if main_guard in source:
    source = source.replace(main_guard, integration + "\n" + main_guard, 1)
else:
    source += "\n" + integration + "\n"

APP.write_text(source)

try:
    py_compile.compile(str(MODULE), doraise=True)
    py_compile.compile(str(APP), doraise=True)
except Exception as exc:
    print("\nSYNTAX CHECK FAILED:", exc)
    print("Restoring app.py backup...")
    shutil.copy2(backup / "app.py", APP)
    sys.exit(1)

print()
print("======================================")
print(" ZIPSHARE SECURITY CENTER INSTALLED")
print("======================================")
print("Created:", MODULE.name)
print("Added route: /security")
print("Added password protection")
print("Added server-side session tracking")
print("Added session revocation")
print("Added security event history")
print("Added login event logging")
print("Backups:", backup)
print()
print("Restart your Flask server.")
print("Then log in and visit /security")
