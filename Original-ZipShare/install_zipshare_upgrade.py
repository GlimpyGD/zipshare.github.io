from pathlib import Path
from datetime import datetime
import shutil
import sqlite3
import re
import json
import getpass
import os
import sys

ROOT = Path(__file__).resolve().parent
APP = ROOT / "app.py"
LOGIN = ROOT / "templates" / "login.html"
BASE = ROOT / "templates" / "base.html"
TEMPLATES = ROOT / "templates"

MARKER = "# ZIPSHARE_EMAIL_NEWS_UPGRADE_V1"

if not APP.exists() or not LOGIN.exists() or not BASE.exists():
    sys.exit("ERROR: ZipShare files not found. No changes made.")

source = APP.read_text(encoding="utf-8")

if MARKER in source:
    sys.exit("This upgrade is already installed.")

if 'def auth():' not in source or '@app.route("/guest", methods=["POST"])' not in source:
    sys.exit("Could not safely locate the existing authentication route. No changes made.")

if 'add_column(conn, "users", "created_at"' not in source:
    sys.exit("Could not locate the users migration section. No changes made.")

stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
backup = ROOT / "upgrade_backups" / stamp
backup.mkdir(parents=True, exist_ok=True)

for path in [
    APP, LOGIN, BASE,
    TEMPLATES / "news.html",
    TEMPLATES / "news_form.html",
    TEMPLATES / "forgot_password.html",
    TEMPLATES / "reset_password.html",
    TEMPLATES / "set_email.html",
]:
    if path.exists():
        shutil.copy2(path, backup / path.name)

print("Backup created:", backup)

# ------------------------------------------------------------------
# Local Gmail configuration
# ------------------------------------------------------------------

print("\nZIPSHARE GMAIL SENDER SETUP")
print("Use a Gmail account you control.")
print("Enable 2-Step Verification and create a Gmail App Password.")
print("Do not use your normal Gmail password.")

sender = input("Gmail sender address: ").strip().lower()
if not re.fullmatch(r"[^@\s]+@gmail\.com", sender):
    sys.exit("A valid Gmail sender address is required. Backup is available.")

app_password = getpass.getpass("Gmail App Password (input hidden): ").replace(" ", "")
if len(app_password) < 16:
    sys.exit("The App Password looks too short. No application changes made.")

public_url = input(
    "Public ZipShare URL (example https://example.tunnl.gg): "
).strip().rstrip("/")

if not re.match(r"^https://", public_url, re.I):
    sys.exit("Use an HTTPS public URL for password-reset links.")

mail_config = ROOT / ".mail_config.json"
if mail_config.exists():
    shutil.copy2(mail_config, backup / ".mail_config.json")

mail_config.write_text(json.dumps({
    "sender": sender,
    "app_password": app_password,
    "public_url": public_url
}, indent=2), encoding="utf-8")

try:
    mail_config.chmod(0o600)
except OSError:
    pass

# ------------------------------------------------------------------
# Database migration inside init_db()
# ------------------------------------------------------------------

migration = '''
        add_column(conn, "users", "email", "TEXT")
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_unique
            ON users(email COLLATE NOCASE)
            WHERE email IS NOT NULL AND email != ''
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS password_reset_tokens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                expires_ts REAL NOT NULL,
                created_ts REAL NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS password_reset_limits (
                email_hash TEXT PRIMARY KEY,
                last_sent_ts REAL NOT NULL,
                send_count INTEGER NOT NULL DEFAULT 1
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS announcements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                author_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'NEWS',
                created_at TEXT NOT NULL,
                FOREIGN KEY(author_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
'''

needle = """        add_column(conn, "users", "created_at", "TEXT NOT NULL DEFAULT ''")\n"""
if needle not in source:
    sys.exit("Users migration anchor changed. No application code modified.")

source = source.replace(needle, needle + migration, 1)

# ------------------------------------------------------------------
# Replace only the existing auth() route
# ------------------------------------------------------------------

start = source.index('@app.route("/auth", methods=["GET", "POST"])')
end = source.index('@app.route("/guest", methods=["POST"])', start)

new_auth = r'''
@app.route("/auth", methods=["GET", "POST"])
def auth():
    if request.method == "POST":
        action = request.form.get("action", "")
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        email = request.form.get("email", "").strip().lower()
        db = get_db()

        if action == "register":
            if not re.fullmatch(r"[A-Za-z0-9_]{3,20}", username) or username.lower() == "guest":
                flash("Username must be 3–20 letters, numbers or underscores, and cannot be Guest.", "error")
                return redirect(url_for("auth"))

            if len(password) < 8:
                flash("Password must contain at least 8 characters.", "error")
                return redirect(url_for("auth"))

            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
                flash("Enter a valid email address.", "error")
                return redirect(url_for("auth"))

            try:
                cur = db.execute(
                    "INSERT INTO users(username,password_hash,created_at,email) VALUES(?,?,?,?)",
                    (username, generate_password_hash(password), now_text(), email)
                )
                db.commit()
                session.clear()
                session["user_id"] = cur.lastrowid
                session["username"] = username
                session["is_guest"] = False
                flash("Welcome to ZipShare! Your account is ready.", "success")
                return redirect(url_for("index"))
            except sqlite3.IntegrityError:
                flash("That username or email is already registered.", "error")
                return redirect(url_for("auth"))

        if action == "login":
            user = db.execute(
                """SELECT * FROM users
                   WHERE username=? COLLATE NOCASE
                      OR email=? COLLATE NOCASE
                   LIMIT 1""",
                (username, username)
            ).fetchone()

            if user and user["password_hash"] != "GUEST_NO_PASSWORD" and check_password_hash(user["password_hash"], password):
                session.clear()
                session["user_id"] = user["id"]
                session["username"] = user["username"]
                session["is_guest"] = False
                flash("Logged in successfully.", "success")
                return redirect(url_for("index"))

            flash("Invalid username/email or password.", "error")
            return redirect(url_for("auth"))

        flash("Unknown account action.", "error")

    return render_template("login.html")

'''

source = source[:start] + new_auth + source[end:]

# ------------------------------------------------------------------
# New helpers and routes
# ------------------------------------------------------------------

routes = r'''

# ZIPSHARE_EMAIL_NEWS_UPGRADE_V1

import hashlib as _zs_hashlib
import secrets as _zs_secrets
import smtplib as _zs_smtplib
import ssl as _zs_ssl
import json as _zs_json
import time as _zs_time
from email.message import EmailMessage as _ZS_EmailMessage

def _zs_mail_config():
    path = BASE_DIR / ".mail_config.json"
    try:
        data = _zs_json.loads(path.read_text(encoding="utf-8"))
        if not data.get("sender") or not data.get("app_password") or not data.get("public_url"):
            return None
        return data
    except Exception:
        return None

def _zs_send_email(destination, subject, body):
    config = _zs_mail_config()
    if not config:
        raise RuntimeError("Email sender is not configured.")

    message = _ZS_EmailMessage()
    message["Subject"] = subject
    message["From"] = f"ZipShare <{config['sender']}>"
    message["To"] = destination
    message.set_content(body)

    context = _zs_ssl.create_default_context()
    with _zs_smtplib.SMTP_SSL("smtp.gmail.com", 465, context=context, timeout=20) as server:
        server.login(config["sender"], config["app_password"])
        server.send_message(message)

def _zs_news_allowed():
    if session.get("is_guest") or not session.get("user_id"):
        return False
    username = str(session.get("username", "")).lower()
    return username in {"auricuki1", "test"}

def _zs_get_news_authorized():
    if not session.get("user_id") or session.get("is_guest"):
        return False
    user = get_db().execute(
        "SELECT username FROM users WHERE id=?",
        (session["user_id"],)
    ).fetchone()
    return bool(user and user["username"] in {"AuriCuki1", "auricuki1", "test"})

@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        generic = "If an account matches that email, a reset message will be sent."

        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            flash(generic, "success")
            return redirect(url_for("forgot_password"))

        db = get_db()
        user = db.execute(
            "SELECT id,email FROM users WHERE email=? COLLATE NOCASE",
            (email,)
        ).fetchone()

        if user:
            now = _zs_time.time()
            email_hash = _zs_hashlib.sha256(email.encode()).hexdigest()
            limit = db.execute(
                "SELECT * FROM password_reset_limits WHERE email_hash=?",
                (email_hash,)
            ).fetchone()

            allowed = True
            if limit:
                if now - limit["last_sent_ts"] < 900 and limit["send_count"] >= 3:
                    allowed = False
                elif now - limit["last_sent_ts"] >= 900:
                    db.execute(
                        "UPDATE password_reset_limits SET last_sent_ts=?,send_count=1 WHERE email_hash=?",
                        (now, email_hash)
                    )
                else:
                    db.execute(
                        "UPDATE password_reset_limits SET last_sent_ts=?,send_count=send_count+1 WHERE email_hash=?",
                        (now, email_hash)
                    )
            else:
                db.execute(
                    "INSERT INTO password_reset_limits(email_hash,last_sent_ts,send_count) VALUES(?,?,1)",
                    (email_hash, now)
                )

            if allowed:
                raw_token = _zs_secrets.token_urlsafe(32)
                token_hash = _zs_hashlib.sha256(raw_token.encode()).hexdigest()
                db.execute(
                    "DELETE FROM password_reset_tokens WHERE user_id=?",
                    (user["id"],)
                )
                db.execute(
                    """INSERT INTO password_reset_tokens
                       (user_id,token_hash,expires_ts,created_ts)
                       VALUES(?,?,?,?)""",
                    (user["id"], token_hash, now + 1800, now)
                )
                db.commit()

                config = _zs_mail_config()
                if config:
                    link = config["public_url"] + url_for("reset_password", token=raw_token)
                    try:
                        _zs_send_email(
                            email,
                            "Reset your ZipShare password",
                            "A password reset was requested for your ZipShare account.\n\n"
                            "Use this one-time link within 30 minutes:\n"
                            + link +
                            "\n\nIf you did not request this, you can ignore this email."
                        )
                    except Exception:
                        app.logger.exception("ZipShare password reset email failed.")
            else:
                db.commit()

        flash(generic, "success")
        return redirect(url_for("forgot_password"))

    return render_template("forgot_password.html")

@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    token_hash = _zs_hashlib.sha256(token.encode()).hexdigest()
    db = get_db()
    record = db.execute(
        """SELECT id,user_id,expires_ts FROM password_reset_tokens
           WHERE token_hash=?""",
        (token_hash,)
    ).fetchone()

    if not record or record["expires_ts"] < _zs_time.time():
        if record:
            db.execute("DELETE FROM password_reset_tokens WHERE id=?", (record["id"],))
            db.commit()
        flash("That reset link is invalid or expired. Request a new one.", "error")
        return redirect(url_for("forgot_password"))

    if request.method == "POST":
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")

        if len(password) < 8:
            flash("Password must contain at least 8 characters.", "error")
            return redirect(url_for("reset_password", token=token))

        if password != confirm:
            flash("The passwords do not match.", "error")
            return redirect(url_for("reset_password", token=token))

        db.execute(
            "UPDATE users SET password_hash=? WHERE id=?",
            (generate_password_hash(password), record["user_id"])
        )
        db.execute("DELETE FROM password_reset_tokens WHERE user_id=?", (record["user_id"],))
        db.commit()
        flash("Your password has been changed. You can now log in.", "success")
        return redirect(url_for("auth"))

    return render_template("reset_password.html")

@app.route("/account/email", methods=["GET", "POST"])
@login_required
def set_account_email():
    if session.get("is_guest"):
        flash("Guest accounts cannot attach an email address.", "error")
        return redirect(url_for("auth"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            flash("Enter a valid email address.", "error")
            return redirect(url_for("set_account_email"))

        db = get_db()
        user = db.execute(
            "SELECT * FROM users WHERE id=?",
            (session["user_id"],)
        ).fetchone()

        if not user or not check_password_hash(user["password_hash"], password):
            flash("Your current password was incorrect.", "error")
            return redirect(url_for("set_account_email"))

        try:
            db.execute(
                "UPDATE users SET email=? WHERE id=?",
                (email, session["user_id"])
            )
            db.commit()
            flash("Your email address has been saved.", "success")
            return redirect(url_for("index"))
        except sqlite3.IntegrityError:
            flash("That email is already connected to another account.", "error")

    return render_template("set_email.html")

@app.route("/news")
def news():
    items = get_db().execute("""
        SELECT announcements.*, users.username
        FROM announcements
        JOIN users ON users.id=announcements.author_id
        ORDER BY announcements.id DESC
        LIMIT 100
    """).fetchall()
    return render_template("news.html", items=items, can_publish=_zs_get_news_authorized())

@app.route("/news/new", methods=["GET", "POST"])
@login_required
def news_new():
    if not _zs_get_news_authorized():
        abort(403)

    if request.method == "POST":
        title = request.form.get("title", "").strip()
        body = request.form.get("body", "").strip()
        kind = request.form.get("kind", "NEWS").upper()

        if kind not in {"NEWS", "ALERT", "UPDATE", "EVENT"}:
            kind = "NEWS"

        if not title or len(title) > 100 or not body or len(body) > 5000:
            flash("Add a title (up to 100 characters) and message (up to 5000).", "error")
            return redirect(url_for("news_new"))

        db = get_db()
        db.execute(
            """INSERT INTO announcements(author_id,title,body,kind,created_at)
               VALUES(?,?,?,?,?)""",
            (session["user_id"], title, body, kind, now_text())
        )
        db.commit()
        flash("Announcement published.", "success")
        return redirect(url_for("news"))

    return render_template("news_form.html", item=None)

@app.route("/news/delete/<int:item_id>", methods=["POST"])
@login_required
def news_delete(item_id):
    if not _zs_get_news_authorized():
        abort(403)
    db = get_db()
    db.execute("DELETE FROM announcements WHERE id=?", (item_id,))
    db.commit()
    flash("Announcement deleted.", "success")
    return redirect(url_for("news"))

'''

if 'if __name__ == "__main__":' not in source:
    sys.exit("Could not find application startup section. No app code modified.")

source = source.replace(
    'if __name__ == "__main__":',
    routes + '\nif __name__ == "__main__":',
    1
)

# ------------------------------------------------------------------
# Update login template
# ------------------------------------------------------------------

login_html = r'''{% extends "base.html" %}
{% block title %}Welcome{% endblock %}
{% block content %}
<div class="auth-layout">
  <div class="auth-intro">
    <div class="eyebrow">YOUR CREATOR SPACE</div>
    <h1>Make it.<br><span class="gradient-text">Share it.</span></h1>
    <p>Join a friendly community for games, experiments, tools and creative projects.</p>
    <div class="mini-stats"><span>🎮 Indie games</span><span>📦 Shared projects</span><span>🌈 Friendly creators</span></div>
  </div>
  <div class="auth-card">
    <div class="auth-tabs">
      <button type="button" class="tab active" data-tab="loginPanel">Log in</button>
      <button type="button" class="tab" data-tab="registerPanel">Create account</button>
    </div>

    <form id="loginPanel" method="POST" action="{{ url_for('auth') }}" class="auth-panel">
      <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
      <input type="hidden" name="action" value="login">
      <label>Username or email</label>
      <input name="username" required maxlength="254" autocomplete="username">
      <label>Password</label>
      <input type="password" name="password" required autocomplete="current-password">
      <p><a href="{{ url_for('forgot_password') }}">Forgot password?</a></p>
      <button class="button primary full">Log in</button>
    </form>

    <form id="registerPanel" method="POST" action="{{ url_for('auth') }}" class="auth-panel hidden">
      <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
      <input type="hidden" name="action" value="register">
      <label>Choose a username</label>
      <input name="username" required minlength="3" maxlength="20" pattern="[A-Za-z0-9_]+" autocomplete="username">
      <label>Email address</label>
      <input type="email" name="email" required maxlength="254" autocomplete="email" placeholder="you@example.com">
      <label>Create a password</label>
      <input type="password" name="password" required minlength="8" autocomplete="new-password">
      <small>Use at least 8 characters. Never reuse an important password.</small>
      <button class="button primary full">Create my account</button>
    </form>

    <div class="auth-divider"><span>or</span></div>
    <form method="POST" action="{{ url_for('guest_login') }}">
      <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
      <button class="button guest full">Continue as Guest</button>
    </form>
    <p class="fine-print">Guests can browse, download and upload basic ZIP archives. Account-only features are locked.</p>
  </div>
</div>
<script>
document.querySelectorAll(".auth-tabs .tab").forEach(function(button) {
  button.addEventListener("click", function() {
    document.querySelectorAll(".auth-tabs .tab").forEach(function(b) { b.classList.remove("active"); });
    document.querySelectorAll(".auth-panel").forEach(function(p) { p.classList.add("hidden"); });
    button.classList.add("active");
    document.getElementById(button.dataset.tab).classList.remove("hidden");
  });
});
</script>
{% endblock %}
'''

# ------------------------------------------------------------------
# News and account templates
# ------------------------------------------------------------------

news_html = r'''{% extends "base.html" %}
{% block title %}News & Alerts{% endblock %}
{% block content %}
<section class="section-head">
  <div><div class="eyebrow">ZIPSHARE COMMUNITY</div><h1>News & Alerts</h1><p>Updates, announcements and community notices.</p></div>
  {% if can_publish %}<a class="button primary" href="{{ url_for('news_new') }}">＋ Publish</a>{% endif %}
</section>
<div class="card-grid">
{% for item in items %}
  <article class="card">
    <div class="eyebrow">{{ item.kind }} · {{ item.created_at }}</div>
    <h2>{{ item.title }}</h2>
    <p style="white-space:pre-wrap">{{ item.body }}</p>
    <small>Published by {{ item.username }}</small>
    {% if can_publish %}
    <form method="POST" action="{{ url_for('news_delete', item_id=item.id) }}" onsubmit="return confirm('Delete this announcement?')">
      <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
      <button class="button">Delete</button>
    </form>
    {% endif %}
  </article>
{% else %}
  <p>No announcements yet. Check back soon!</p>
{% endfor %}
</div>
{% endblock %}
'''

news_form_html = r'''{% extends "base.html" %}
{% block title %}Publish announcement{% endblock %}
{% block content %}
<div class="auth-card">
  <h1>Publish an announcement</h1>
  <form method="POST">
    <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
    <label>Type</label>
    <select name="kind">
      <option>NEWS</option><option>ALERT</option><option>UPDATE</option><option>EVENT</option>
    </select>
    <label>Title</label>
    <input name="title" maxlength="100" required>
    <label>Message</label>
    <textarea name="body" maxlength="5000" rows="8" required></textarea>
    <button class="button primary full">Publish</button>
  </form>
</div>
{% endblock %}
'''

forgot_html = r'''{% extends "base.html" %}
{% block title %}Forgot password{% endblock %}
{% block content %}
<div class="auth-card">
  <h1>Forgot password?</h1>
  <p>Enter the email address connected to your ZipShare account.</p>
  <form method="POST">
    <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
    <label>Email address</label>
    <input type="email" name="email" required autocomplete="email">
    <button class="button primary full">Send reset email</button>
  </form>
  <p><a href="{{ url_for('auth') }}">Back to login</a></p>
</div>
{% endblock %}
'''

reset_html = r'''{% extends "base.html" %}
{% block title %}Reset password{% endblock %}
{% block content %}
<div class="auth-card">
  <h1>Choose a new password</h1>
  <form method="POST">
    <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
    <label>New password</label>
    <input type="password" name="password" minlength="8" required autocomplete="new-password">
    <label>Confirm password</label>
    <input type="password" name="confirm_password" minlength="8" required autocomplete="new-password">
    <button class="button primary full">Save new password</button>
  </form>
</div>
{% endblock %}
'''

email_html = r'''{% extends "base.html" %}
{% block title %}Add account email{% endblock %}
{% block content %}
<div class="auth-card">
  <h1>Account email</h1>
  <p>Add an email address so you can recover your account if you forget your password.</p>
  <form method="POST">
    <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
    <label>Email address</label>
    <input type="email" name="email" required autocomplete="email">
    <label>Current password</label>
    <input type="password" name="password" required autocomplete="current-password">
    <button class="button primary full">Save email</button>
  </form>
</div>
{% endblock %}
'''

# ------------------------------------------------------------------
# Add navigation links without replacing the rest of the base template
# ------------------------------------------------------------------

base_html = BASE.read_text(encoding="utf-8")
if 'url_for("news")' not in base_html:
    anchor = '      <a href="{{ url_for(\'index\') }}">Explore</a>'
    if anchor not in base_html:
        sys.exit("Could not locate navigation anchor. App code has not been written.")
    base_html = base_html.replace(
        anchor,
        anchor + '\n      <a href="{{ url_for(\'news\') }}">News & Alerts</a>',
        1
    )

anchor2 = '        {% if not session.get(\'is_guest\') %}<a href="{{ url_for(\'library\') }}">My Library</a>'
if anchor2 in base_html and 'url_for("set_account_email")' not in base_html:
    base_html = base_html.replace(
        anchor2,
        '        {% if not session.get(\'is_guest\') %}<a href="{{ url_for(\'set_account_email\') }}">Account Email</a><a href="{{ url_for(\'library\') }}">My Library</a>',
        1
    )

# ------------------------------------------------------------------
# Write changed files only after all patch checks have passed
# ------------------------------------------------------------------

APP.write_text(source, encoding="utf-8")
LOGIN.write_text(login_html, encoding="utf-8")
BASE.write_text(base_html, encoding="utf-8")

(TEMPLATES / "news.html").write_text(news_html, encoding="utf-8")
(TEMPLATES / "news_form.html").write_text(news_form_html, encoding="utf-8")
(TEMPLATES / "forgot_password.html").write_text(forgot_html, encoding="utf-8")
(TEMPLATES / "reset_password.html").write_text(reset_html, encoding="utf-8")
(TEMPLATES / "set_email.html").write_text(email_html, encoding="utf-8")

# Syntax check before reporting success
import py_compile
try:
    py_compile.compile(str(APP), doraise=True)
except Exception as error:
    print("\nPYTHON SYNTAX CHECK FAILED:", error)
    print("Restoring backed-up application files.")
    shutil.copy2(backup / "app.py", APP)
    shutil.copy2(backup / "login.html", LOGIN)
    shutil.copy2(backup / "base.html", BASE)
    for name in [
        "news.html", "news_form.html", "forgot_password.html",
        "reset_password.html", "set_email.html"
    ]:
        old = backup / name
        target = TEMPLATES / name
        if old.exists():
            shutil.copy2(old, target)
        elif target.exists():
            target.unlink()
    sys.exit("Upgrade rolled back. Backup retained.")

print("\nZIPSHARE UPGRADE FILES INSTALLED.")
print("Backup:", backup)
print("Gmail configuration:", mail_config)
print("\nNext: restart ZipShare to apply the database migrations.")
print("Existing accounts are preserved.")
