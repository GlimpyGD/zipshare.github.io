from pathlib import Path
from datetime import datetime
import shutil
import json
import re
import sys

ROOT = Path.cwd()
APP = ROOT / "app.py"
OAUTH = ROOT / "google_oauth_client.json"
TEMPLATES = ROOT / "templates"

if not APP.exists():
    raise SystemExit("ERROR: app.py not found. Run this from ~/zipshare.")

if not OAUTH.exists():
    raise SystemExit("ERROR: google_oauth_client.json not found.")

try:
    oauth = json.loads(OAUTH.read_text())
    client = oauth.get("web") or oauth.get("installed")
    if not client or not client.get("client_id") or not client.get("client_secret"):
        raise ValueError("Missing OAuth client credentials.")
except Exception as e:
    raise SystemExit("OAuth credentials problem: " + str(e))

source = APP.read_text()

if "ZIPSHARE_EMAIL_NEWS_OAUTH_V1" in source:
    raise SystemExit("This upgrade is already installed. No changes made.")

auth_start = source.find('@app.route("/auth", methods=["GET", "POST"])')
guest_start = source.find('@app.route("/guest", methods=["POST"])')

if auth_start < 0 or guest_start < 0 or guest_start <= auth_start:
    raise SystemExit("Could not safely locate the existing auth and guest routes.")

backup_dir = ROOT / "upgrade_backups" / datetime.now().strftime("%Y%m%d_%H%M%S")
backup_dir.mkdir(parents=True, exist_ok=True)
shutil.copy2(APP, backup_dir / "app.py")
if (TEMPLATES / "login.html").exists():
    shutil.copy2(TEMPLATES / "login.html", backup_dir / "login.html")

# Replace only the existing auth route.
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
                flash("Username must be 3–20 letters, numbers or underscores.", "error")
                return redirect(url_for("auth"))

            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
                flash("Enter a valid email address.", "error")
                return redirect(url_for("auth"))

            if len(password) < 8:
                flash("Password must contain at least 8 characters.", "error")
                return redirect(url_for("auth"))

            if password != request.form.get("confirm_password", ""):
                flash("Passwords do not match.", "error")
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
                "SELECT * FROM users WHERE username=? OR lower(email)=lower(?)",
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
        return redirect(url_for("auth"))

    return render_template("zs_auth.html")

'''

source = source[:auth_start] + new_auth + source[guest_start:]

imports = r'''
# ZIPSHARE_EMAIL_NEWS_OAUTH_V1
import hashlib as _zs_hashlib
import secrets as _zs_secrets
import json as _zs_json
import base64 as _zs_base64
import urllib.parse as _zs_urlparse
import urllib.request as _zs_urlrequest
import urllib.error as _zs_urlerror
from pathlib import Path as _zs_Path
from datetime import datetime as _zs_datetime, timedelta as _zs_timedelta, timezone as _zs_timezone
from email.message import EmailMessage as _zs_EmailMessage

'''

# Insert imports immediately before the first route.
first_route = source.find("@app.route")
if first_route < 0:
    raise SystemExit("Could not find Flask routes.")
source = source[:first_route] + imports + source[first_route:]

routes = r'''

# ZIPSHARE_EMAIL_NEWS_OAUTH_V1

_ZS_ROOT = _zs_Path(__file__).resolve().parent
_ZS_CLIENT_FILE = _ZS_ROOT / "google_oauth_client.json"
_ZS_TOKEN_FILE = _ZS_ROOT / ".zipshare_gmail_token.json"
_ZS_REDIRECT = "http://127.0.0.1:3000/oauth/google/callback"
_ZS_SCOPE = "https://www.googleapis.com/auth/gmail.send"
_ZS_NEWS_AUTHORS = {"AuriCuki1", "auricuki1", "test"}


def _zs_client():
    data = _zs_json.loads(_ZS_CLIENT_FILE.read_text())
    return data.get("web") or data.get("installed")


def _zs_db_setup():
    db = get_db()
    columns = [r["name"] for r in db.execute("PRAGMA table_info(users)").fetchall()]
    if "email" not in columns:
        db.execute("ALTER TABLE users ADD COLUMN email TEXT")
    db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_zipshare_users_email
        ON users(email) WHERE email IS NOT NULL AND email != ''
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS zs_reset_tokens(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            token_hash TEXT NOT NULL UNIQUE,
            expires_at INTEGER NOT NULL,
            used INTEGER NOT NULL DEFAULT 0
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS zs_news(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            author TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    db.commit()


@app.before_request
def _zs_prepare_database():
    _zs_db_setup()


def _zs_token_data():
    if not _ZS_TOKEN_FILE.exists():
        return {}
    try:
        return _zs_json.loads(_ZS_TOKEN_FILE.read_text())
    except Exception:
        return {}


def _zs_save_token(data):
    _ZS_TOKEN_FILE.write_text(_zs_json.dumps(data, indent=2))
    try:
        _ZS_TOKEN_FILE.chmod(0o600)
    except OSError:
        pass


def _zs_http_json(url, data=None, headers=None):
    raw = None if data is None else _zs_urlparse.urlencode(data).encode()
    req = _zs_urlrequest.Request(url, data=raw, headers=headers or {})
    with _zs_urlrequest.urlopen(req, timeout=25) as response:
        return _zs_json.loads(response.read().decode())


def _zs_access_token():
    token = _zs_token_data()
    now = int(_zs_datetime.now().timestamp())

    if token.get("access_token") and token.get("expires_at", 0) > now + 60:
        return token["access_token"]

    refresh = token.get("refresh_token")
    if not refresh:
        raise RuntimeError("Gmail OAuth is not connected. Visit /oauth/google/start while logged in.")

    client = _zs_client()
    result = _zs_http_json("https://oauth2.googleapis.com/token", {
        "client_id": client["client_id"],
        "client_secret": client["client_secret"],
        "refresh_token": refresh,
        "grant_type": "refresh_token"
    })

    token["access_token"] = result["access_token"]
    token["expires_at"] = now + int(result.get("expires_in", 3600))
    _zs_save_token(token)
    return token["access_token"]


def _zs_send_email(recipient, subject, body):
    access = _zs_access_token()
    message = _zs_EmailMessage()
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)

    raw = _zs_base64.urlsafe_b64encode(message.as_bytes()).decode().rstrip("=")
    payload = _zs_json.dumps({"raw": raw}).encode()
    req = _zs_urlrequest.Request(
        "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
        data=payload,
        headers={
            "Authorization": "Bearer " + access,
            "Content-Type": "application/json"
        }
    )
    with _zs_urlrequest.urlopen(req, timeout=30) as response:
        return _zs_json.loads(response.read().decode())


@app.route("/oauth/google/start")
def zs_google_start():
    if not session.get("user_id") or session.get("is_guest"):
        flash("Log in with an owner account first.", "error")
        return redirect(url_for("auth"))

    if session.get("username") not in _ZS_NEWS_AUTHORS:
        abort(403)

    client = _zs_client()
    state = _zs_secrets.token_urlsafe(24)
    session["zs_oauth_state"] = state

    params = {
        "client_id": client["client_id"],
        "redirect_uri": _ZS_REDIRECT,
        "response_type": "code",
        "scope": _ZS_SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state
    }
    return redirect(
        "https://accounts.google.com/o/oauth2/v2/auth?" +
        _zs_urlparse.urlencode(params)
    )


@app.route("/oauth/google/callback")
def zs_google_callback():
    if request.args.get("error"):
        return "Google authorization was not completed. You can close this page.", 400

    state = request.args.get("state", "")
    expected = session.pop("zs_oauth_state", "")
    if not state or not expected or not _zs_secrets.compare_digest(state, expected):
        abort(400, "OAuth state check failed.")

    code = request.args.get("code")
    if not code:
        abort(400, "Missing Google authorization code.")

    client = _zs_client()
    result = _zs_http_json("https://oauth2.googleapis.com/token", {
        "code": code,
        "client_id": client["client_id"],
        "client_secret": client["client_secret"],
        "redirect_uri": _ZS_REDIRECT,
        "grant_type": "authorization_code"
    })

    old = _zs_token_data()
    refresh = result.get("refresh_token") or old.get("refresh_token")
    if not refresh:
        return "Google did not return a refresh token. Revoke the ZipShare connection in your Google account and try again.", 400

    now = int(_zs_datetime.now().timestamp())
    _zs_save_token({
        "access_token": result["access_token"],
        "refresh_token": refresh,
        "expires_at": now + int(result.get("expires_in", 3600))
    })

    return """
    <!doctype html><meta name="viewport" content="width=device-width">
    <body style="background:#090b18;color:#eee;font:18px Arial;padding:30px">
    <h1>ZipShare Gmail connected!</h1>
    <p>Gmail OAuth authorization succeeded. You can close this page and return to ZipShare.</p>
    <a style="color:#8be9fd" href="/">Return to ZipShare</a>
    </body>
    """


@app.route("/forgot-password", methods=["GET", "POST"])
def zs_forgot_password():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        user = get_db().execute(
            "SELECT id,email FROM users WHERE lower(email)=?",
            (email,)
        ).fetchone()

        # Always show the same message, whether or not the address exists.
        if user and user["email"]:
            token = _zs_secrets.token_urlsafe(32)
            digest = _zs_hashlib.sha256(token.encode()).hexdigest()
            expires = int((_zs_datetime.now() + _zs_timedelta(minutes=30)).timestamp())

            db = get_db()
            db.execute("UPDATE zs_reset_tokens SET used=1 WHERE user_id=?", (user["id"],))
            db.execute(
                "INSERT INTO zs_reset_tokens(user_id,token_hash,expires_at) VALUES(?,?,?)",
                (user["id"], digest, expires)
            )
            db.commit()

            link = request.url_root.rstrip("/") + url_for("zs_reset_password", token=token)
            try:
                _zs_send_email(
                    user["email"],
                    "Reset your ZipShare password",
                    "Hello!\n\nWe received a request to reset your ZipShare password.\n\n"
                    "Use this link within 30 minutes:\n" + link +
                    "\n\nIf you did not request this, you can ignore this email."
                )
            except Exception as exc:
                print("ZipShare email delivery error:", str(exc))

        flash("If that email belongs to an account, a password-reset link will be sent.", "success")
        return redirect(url_for("zs_forgot_password"))

    return render_template("zs_forgot.html")


@app.route("/reset-password/<token>", methods=["GET", "POST"])
def zs_reset_password(token):
    digest = _zs_hashlib.sha256(token.encode()).hexdigest()
    db = get_db()
    row = db.execute(
        "SELECT * FROM zs_reset_tokens WHERE token_hash=? AND used=0",
        (digest,)
    ).fetchone()

    now = int(_zs_datetime.now().timestamp())
    if not row or row["expires_at"] < now:
        return "This password-reset link is invalid or expired. Request a new one.", 400

    if request.method == "POST":
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        if len(password) < 8:
            flash("Password must contain at least 8 characters.", "error")
            return redirect(request.url)
        if password != confirm:
            flash("Passwords do not match.", "error")
            return redirect(request.url)

        db.execute(
            "UPDATE users SET password_hash=? WHERE id=?",
            (generate_password_hash(password), row["user_id"])
        )
        db.execute("UPDATE zs_reset_tokens SET used=1 WHERE id=?", (row["id"],))
        db.commit()
        flash("Your password has been changed. You can now log in.", "success")
        return redirect(url_for("auth"))

    return render_template("zs_reset.html", token=token)


@app.route("/news")
def zs_news():
    posts = get_db().execute(
        "SELECT * FROM zs_news ORDER BY id DESC LIMIT 100"
    ).fetchall()
    can_post = (
        session.get("username") in _ZS_NEWS_AUTHORS
        and not session.get("is_guest")
    )
    return render_template("zs_news.html", posts=posts, can_post=can_post)


@app.route("/news/new", methods=["GET", "POST"])
def zs_news_new():
    if not session.get("user_id") or session.get("is_guest"):
        flash("Log in to publish.", "error")
        return redirect(url_for("auth"))

    if session.get("username") not in _ZS_NEWS_AUTHORS:
        abort(403)

    if request.method == "POST":
        title = request.form.get("title", "").strip()
        body = request.form.get("body", "").strip()
        if not title or len(title) > 120 or not body or len(body) > 5000:
            flash("Enter a title (up to 120 characters) and message (up to 5000).", "error")
            return redirect(url_for("zs_news_new"))

        get_db().execute(
            "INSERT INTO zs_news(author,title,body,created_at) VALUES(?,?,?,?)",
            (session["username"], title, body, now_text())
        )
        get_db().commit()
        flash("News published!", "success")
        return redirect(url_for("zs_news"))

    return render_template("zs_news_new.html")


'''

main_marker = 'if __name__ == "__main__":'
pos = source.find(main_marker)
if pos < 0:
    raise SystemExit("Could not find application startup block.")

source = source[:pos] + routes + "\n" + source[pos:]

# Write new standalone templates. They retain the existing global CSRF protection.
TEMPLATES.mkdir(exist_ok=True)

templates = {
"zs_auth.html": r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Login · ZipShare</title><style>
*{box-sizing:border-box}body{margin:0;background:#090b18;color:#f5f6ff;font:16px Arial,sans-serif}
main{max-width:460px;margin:35px auto;padding:24px}h1{color:#8be9fd}h2{margin-top:24px}
.card{background:#151a30;border:1px solid #303957;border-radius:16px;padding:20px;margin:16px 0}
input{width:100%;padding:13px;margin:7px 0 13px;border-radius:9px;border:1px solid #47516d;background:#090f20;color:white}
button{padding:13px 18px;border:0;border-radius:9px;background:#8be9fd;color:#09111c;font-weight:bold;width:100%}
a{color:#8be9fd}.msg{padding:10px;background:#252e49;border-radius:8px;margin:8px 0}
</style></head><body><main>
<h1>ZipShare</h1><p>Your files, projects and community.</p>
{% with messages=get_flashed_messages(with_categories=true) %}{% for category,message in messages %}<div class="msg">{{message}}</div>{% endfor %}{% endwith %}
<div class="card"><h2>Log in</h2><form method="post">
<input type="hidden" name="_csrf" value="{{csrf_token()}}"><input type="hidden" name="action" value="login">
<label>Username or email</label><input name="username" required autocomplete="username">
<label>Password</label><input type="password" name="password" required autocomplete="current-password">
<button>Log in</button></form><p><a href="{{url_for('zs_forgot_password')}}">Forgot password?</a></p></div>
<div class="card"><h2>Create account</h2><form method="post">
<input type="hidden" name="_csrf" value="{{csrf_token()}}"><input type="hidden" name="action" value="register">
<label>Username</label><input name="username" required minlength="3" maxlength="20" autocomplete="username">
<label>Email address</label><input type="email" name="email" required autocomplete="email">
<label>Password (at least 8 characters)</label><input type="password" name="password" required minlength="8" autocomplete="new-password">
<label>Confirm password</label><input type="password" name="confirm_password" required minlength="8" autocomplete="new-password">
<button>Create account</button></form></div>
<p><a href="{{url_for('index')}}">Back to ZipShare</a> · <a href="{{url_for('zs_news')}}">News &amp; Alerts</a></p>
</main></body></html>''',

"zs_forgot.html": r'''<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>Forgot password · ZipShare</title>
<style>body{background:#090b18;color:#eee;font:16px Arial;padding:25px}main{max-width:430px;margin:35px auto;background:#151a30;padding:24px;border-radius:15px}input{width:100%;padding:13px;margin:12px 0;background:#090f20;color:white;border:1px solid #47516d;border-radius:8px}button{padding:13px;width:100%;background:#8be9fd;border:0;border-radius:8px;font-weight:bold}a{color:#8be9fd}</style></head><body><main>
<h1>Forgot password?</h1><p>Enter the email address linked to your ZipShare account.</p>
{% with messages=get_flashed_messages(with_categories=true) %}{% for category,message in messages %}<p>{{message}}</p>{% endfor %}{% endwith %}
<form method="post"><input type="hidden" name="_csrf" value="{{csrf_token()}}"><input type="email" name="email" placeholder="Email address" required><button>Send reset link</button></form>
<p><a href="{{url_for('auth')}}">Back to login</a></p></main></body></html>''',

"zs_reset.html": r'''<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>Reset password · ZipShare</title>
<style>body{background:#090b18;color:#eee;font:16px Arial;padding:25px}main{max-width:430px;margin:35px auto;background:#151a30;padding:24px;border-radius:15px}input{width:100%;padding:13px;margin:12px 0;background:#090f20;color:white;border:1px solid #47516d;border-radius:8px}button{padding:13px;width:100%;background:#8be9fd;border:0;border-radius:8px;font-weight:bold}a{color:#8be9fd}</style></head><body><main>
<h1>Choose a new password</h1><p>Use at least 8 characters.</p>
{% with messages=get_flashed_messages(with_categories=true) %}{% for category,message in messages %}<p>{{message}}</p>{% endfor %}{% endwith %}
<form method="post"><input type="hidden" name="_csrf" value="{{csrf_token()}}"><input type="password" name="password" placeholder="New password" minlength="8" required><input type="password" name="confirm_password" placeholder="Confirm password" minlength="8" required><button>Update password</button></form>
</main></body></html>''',

"zs_news.html": r'''<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>News & Alerts · ZipShare</title>
<style>body{background:#090b18;color:#eee;font:16px Arial;padding:20px}main{max-width:760px;margin:auto}article{background:#151a30;padding:18px;border-radius:12px;margin:15px 0}a{color:#8be9fd}</style></head><body><main>
<h1>ZipShare News &amp; Alerts</h1><p><a href="{{url_for('index')}}">Home</a> · <a href="{{url_for('auth')}}">Login</a></p>
{% if can_post %}<p><a href="{{url_for('zs_news_new')}}">+ Publish news or alert</a></p>{% endif %}
{% for post in posts %}<article><h2>{{post["title"]}}</h2><p>{{post["body"]}}</p><small>By {{post["author"]}} · {{post["created_at"]}}</small></article>{% else %}<p>No announcements yet.</p>{% endfor %}
</main></body></html>''',

"zs_news_new.html": r'''<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>Publish · ZipShare</title>
<style>body{background:#090b18;color:#eee;font:16px Arial;padding:20px}main{max-width:600px;margin:auto}input,textarea{width:100%;padding:12px;margin:10px 0;background:#151a30;color:white;border:1px solid #47516d;border-radius:8px}textarea{min-height:180px}button{padding:13px;background:#8be9fd;border:0;border-radius:8px;font-weight:bold}</style></head><body><main>
<h1>Publish News &amp; Alerts</h1><form method="post"><input type="hidden" name="_csrf" value="{{csrf_token()}}">
<input name="title" maxlength="120" placeholder="Announcement title" required>
<textarea name="body" maxlength="5000" placeholder="Write your announcement..." required></textarea>
<button>Publish</button></form><p><a href="{{url_for('zs_news')}}">Cancel</a></p>
</main></body></html>'''
}

for name, content in templates.items():
    path = TEMPLATES / name
    if path.exists():
        shutil.copy2(path, backup_dir / (name + ".before"))
    path.write_text(content)

APP.write_text(source)
try:
    APP.chmod(0o600)
except OSError:
    pass

print("\nZIPSHARE ALL-IN-ONE UPGRADE INSTALLED.")
print("Backup:", backup_dir)
print("OAuth credentials:", OAUTH.name)
print("\nIMPORTANT: Add this exact redirect URI in Google Cloud:")
print(_ZS_REDIRECT if False else "http://127.0.0.1:3000/oauth/google/callback")
print("\nNext: run python -m py_compile app.py")
print("Then restart ZipShare and visit /oauth/google/start while logged in as AuriCuki1 or auricuki1.")
