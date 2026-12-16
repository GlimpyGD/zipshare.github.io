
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
    event_id = db.execute(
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
        ON zs_security_alerts(user_id, is_read, id DESC);
    """)
    db.commit()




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


def install_security_center(app, get_db, logged_in):
    global GET_DB, LOGGED_IN
    GET_DB = get_db
    LOGGED_IN = logged_in

    with app.app_context():
        create_tables()
        create_device_tables()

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

    @app.before_request
    def zs_security_detect_device():
        return zs_detect_new_device()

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

    @app.after_request
    def zs_security_device_cookie(response):
        return zs_set_device_cookie(response)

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
<p>
<a href="{{ url_for('zs_security.alert_inbox') }}">
🔔 Alert Inbox · {{ unread_alerts }} unread
</a>
</p>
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
        unread_alerts=db.execute(
            "SELECT COUNT(*) FROM zs_security_alerts "
            "WHERE user_id=? AND is_read=0",
            (uid,)
        ).fetchone()[0],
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

