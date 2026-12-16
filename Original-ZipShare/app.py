#!/usr/bin/env python3
"""
ZipShare V2 — Neon Community Edition
Flask + SQLite. Designed for Termux / Python 3.10+.

Existing V1 database and upload files are preserved. New uploads are scanned
before publication. If ClamAV is unavailable, uploads remain quarantined.
Never executes uploaded files.
"""
import os
import json
import re
import sys
import uuid
import sqlite3
import zipfile
import shutil
import subprocess
from pathlib import Path, PurePosixPath
from datetime import datetime, timezone
from functools import wraps

from flask import (
    Flask, render_template, request, redirect, url_for, session, flash,
    send_from_directory, abort, g
)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "zipshare.db"
UPLOAD_ROOT = BASE_DIR / "uploads"
FILE_FOLDER = UPLOAD_ROOT / "files"
ZIP_FOLDER = UPLOAD_ROOT / "zips"       # V1 files remain here
THUMB_FOLDER = UPLOAD_ROOT / "thumbs"
QUARANTINE_FOLDER = UPLOAD_ROOT / "quarantine"
SECRET_FILE = BASE_DIR / ".secret_key"

for folder in (FILE_FOLDER, ZIP_FOLDER, THUMB_FOLDER, QUARANTINE_FOLDER):
    folder.mkdir(parents=True, exist_ok=True)

def load_secret():
    env_secret = os.environ.get("ZIPSHARE_SECRET_KEY")
    if env_secret:
        return env_secret
    if SECRET_FILE.exists():
        return SECRET_FILE.read_text(encoding="utf-8").strip()
    value = os.urandom(32).hex()
    SECRET_FILE.write_text(value, encoding="utf-8")
    try:
        SECRET_FILE.chmod(0o600)
    except OSError:
        pass
    return value

app = Flask(__name__)
app.secret_key = load_secret()
app.config.update(
    MAX_CONTENT_LENGTH=90 * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("ZIPSHARE_HTTPS", "0") == "1",
)

MAX_FILE_BYTES = 80 * 1024 * 1024
MAX_USER_STORAGE = 500 * 1024 * 1024
MAX_ZIP_ENTRIES = 5000
MAX_ZIP_UNPACKED = 500 * 1024 * 1024
MAX_ZIP_RATIO = 200

# These formats are blocked for all accounts. Uploads are never executed.
BLOCKED_EXTS = set()  # All file extensions are accepted.
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
DEFAULT_THUMB = "default.svg"
PROFANITY = {
    "fuck", "fucking", "shit", "bitch", "bastard", "asshole", "cunt",
    "motherfucker", "nigger", "faggot"
}

def now_text():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=60)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
        g.db.execute("PRAGMA busy_timeout = 60000")
    return g.db

@app.teardown_appcontext
def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()

def add_column(conn, table, column, definition):
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS uploads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                description TEXT,
                zip_filename TEXT NOT NULL,
                original_zip_name TEXT NOT NULL,
                thumb_filename TEXT NOT NULL DEFAULT 'default.svg',
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id)
            )
        """)
        # Safe, additive V2 migrations. Existing V1 rows remain approved.
        migrations = [
            ("file_kind", "TEXT NOT NULL DEFAULT 'zip'"),
            ("status", "TEXT NOT NULL DEFAULT 'approved'"),
            ("scan_note", "TEXT NOT NULL DEFAULT 'Imported from ZipShare V1'"),
            ("size_bytes", "INTEGER NOT NULL DEFAULT 0"),
            ("downloads", "INTEGER NOT NULL DEFAULT 0"),
            ("category", "TEXT NOT NULL DEFAULT 'Other'"),
            ("featured", "INTEGER NOT NULL DEFAULT 0"),
        ]
        for col, definition in migrations:
            add_column(conn, "uploads", col, definition)
        add_column(conn, "users", "bio", "TEXT NOT NULL DEFAULT ''")
        add_column(conn, "users", "avatar", "TEXT NOT NULL DEFAULT ''")
        add_column(conn, "users", "created_at", "TEXT NOT NULL DEFAULT ''")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS ratings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                upload_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                stars INTEGER NOT NULL CHECK(stars BETWEEN 1 AND 5),
                created_at TEXT NOT NULL,
                UNIQUE(upload_id, user_id),
                FOREIGN KEY(upload_id) REFERENCES uploads(id) ON DELETE CASCADE,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                upload_id INTEGER NOT NULL,
                reporter_id INTEGER NOT NULL,
                reason TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                created_at TEXT NOT NULL,
                FOREIGN KEY(upload_id) REFERENCES uploads(id) ON DELETE CASCADE,
                FOREIGN KEY(reporter_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS admins (
                user_id INTEGER PRIMARY KEY,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS moderators (
                user_id INTEGER PRIMARY KEY,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL,
                created_ts REAL NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS chat_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id INTEGER NOT NULL,
                reporter_id INTEGER NOT NULL,
                reason TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                created_at TEXT NOT NULL,
                FOREIGN KEY(message_id) REFERENCES chat_messages(id) ON DELETE CASCADE,
                FOREIGN KEY(reporter_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        
        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_preferences (
                user_id INTEGER PRIMARY KEY,
                preferences TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL DEFAULT '',
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)

        guest = conn.execute("SELECT id FROM users WHERE username='Guest'").fetchone()
        if not guest:
            conn.execute(
                "INSERT INTO users(username,password_hash) VALUES(?,?)",
                ("Guest", "GUEST_NO_PASSWORD")
            )
        conn.commit()

def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = uuid.uuid4().hex
    return session["_csrf"]

app.jinja_env.globals["csrf_token"] = csrf_token

@app.before_request
def protect_posts():
    if request.method == "POST":
        sent = request.form.get("_csrf", "")
        expected = session.get("_csrf", "")
        if not sent or not expected or not __import__("hmac").compare_digest(sent, expected):
            abort(400, "Security token expired. Refresh the page and try again.")

def logged_in():
    return "user_id" in session

def is_admin(user_id=None):
    uid = user_id if user_id is not None else session.get("user_id")
    if not uid or session.get("is_guest"):
        return False
    return get_db().execute("SELECT 1 FROM admins WHERE user_id=?", (uid,)).fetchone() is not None

def is_moderator(user_id=None):
    uid = user_id if user_id is not None else session.get("user_id")
    if not uid or session.get("is_guest"):
        return False
    if is_admin(uid):
        return True
    return get_db().execute(
        "SELECT 1 FROM moderators WHERE user_id=?", (uid,)
    ).fetchone() is not None


@app.context_processor
def inject_globals():
    return {"is_admin": is_admin, "is_moderator": is_moderator,
                "current_user": session.get("username")}

def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not logged_in():
            flash("Please log in or continue as Guest.", "error")
            return redirect(url_for("auth"))
        return fn(*args, **kwargs)
    return wrapped

def registered_only(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not logged_in() or session.get("is_guest"):
            flash("This feature requires a registered account.", "error")
            return redirect(url_for("index"))
        return fn(*args, **kwargs)
    return wrapped

def admin_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not is_moderator():
            abort(403)
        return fn(*args, **kwargs)
    return wrapped

def clean_name(name):
    name = secure_filename(name or "")
    return name[:120] if name else ""

def has_profanity(value):
    words = re.findall(r"[a-z0-9']+", (value or "").lower())
    return any(word in PROFANITY for word in words)

def zip_safety_check(file_path):
    """Reject malformed archives, path traversal, dangerous extensions and ZIP bombs."""
    try:
        with zipfile.ZipFile(file_path) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                return False, "Archive contains too many entries."
            total = 0
            for info in infos:
                raw = info.filename.replace("\\", "/")
                path = PurePosixPath(raw)
                if path.is_absolute() or ".." in path.parts or (path.parts and ":" in path.parts[0]):
                    return False, "Archive contains an unsafe file path."
                ext = Path(raw).suffix.lower()
                if ext in BLOCKED_EXTS:
                    return False, f"Archive contains a blocked file type: {ext}"
                total += info.file_size
                if total > MAX_ZIP_UNPACKED:
                    return False, "Archive expands beyond the allowed size."
                if info.compress_size == 0 and info.file_size > 1024 * 1024:
                    return False, "Archive has a suspicious compression ratio."
                if info.compress_size and info.file_size / info.compress_size > MAX_ZIP_RATIO:
                    return False, "Archive has a suspicious compression ratio."
        return True, "ZIP structure checks passed."
    except (zipfile.BadZipFile, OSError, RuntimeError):
        return False, "The ZIP archive is damaged or invalid."

def antivirus_scan(file_path):
    """Return clean/infected/unavailable. No scanner means quarantine, never 'clean'."""
    scanner = shutil.which("clamscan")
    if not scanner:
        return "unavailable", "ClamAV is not installed; upload held for review."
    try:
        result = subprocess.run(
            [scanner, "--no-summary", str(file_path)],
            capture_output=True, text=True, timeout=45
        )
        output = (result.stdout + "\n" + result.stderr).strip()
        if result.returncode == 0:
            return "clean", "ClamAV scan passed."
        if result.returncode == 1:
            return "infected", "ClamAV detected a possible threat."
        return "unavailable", "ClamAV could not complete the scan; upload held."
    except (subprocess.TimeoutExpired, OSError):
        return "unavailable", "Antivirus scan timed out or failed; upload held."

def user_storage_used(user_id):
    row = get_db().execute(
        "SELECT COALESCE(SUM(size_bytes),0) AS total FROM uploads WHERE user_id=?",
        (user_id,)
    ).fetchone()
    return int(row["total"] or 0)

def save_thumbnail(upload_id, file):
    if not file or not file.filename:
        return DEFAULT_THUMB
    ext = Path(clean_name(file.filename)).suffix.lower()
    if ext not in IMAGE_EXTS:
        raise ValueError("Thumbnail must be PNG, JPG, JPEG, WEBP or GIF.")
    data = file.read(16)
    file.seek(0)
    valid = (
        data.startswith(b"\x89PNG\r\n\x1a\n") or
        data.startswith(b"\xff\xd8\xff") or
        data.startswith(b"RIFF") and data[8:12] == b"WEBP" or
        data.startswith((b"GIF87a", b"GIF89a"))
    )
    if not valid:
        raise ValueError("Thumbnail content does not match an allowed image format.")
    name = f"{uuid.uuid4().hex}{ext}"
    file.save(THUMB_FOLDER / name)
    return name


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

@app.route("/")
def index():
    db = get_db()
    q = request.args.get("q", "").strip()[:80]
    category = request.args.get("category", "").strip()[:30]
    sql = """
        SELECT u.*, users.username,
               COALESCE(AVG(r.stars),0) AS average_rating,
               COUNT(DISTINCT r.id) AS rating_count
        FROM uploads u
        JOIN users ON u.user_id=users.id
        LEFT JOIN ratings r ON r.upload_id=u.id
        WHERE u.status='approved'
    """
    args = []
    if q:
        sql += " AND (u.title LIKE ? OR u.description LIKE ? OR users.username LIKE ?)"
        args += [f"%{q}%"] * 3
    if category and category != "All":
        sql += " AND u.category=?"
        args.append(category)
    sql += " GROUP BY u.id ORDER BY u.featured DESC, u.id DESC"
    items = db.execute(sql, args).fetchall()
    categories = ["All", "Games", "Tools", "Art", "Mods", "Documents", "Other"]
    return render_template("index.html", items=items, q=q, category=category or "All", categories=categories)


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

@app.route("/guest", methods=["POST"])
def guest_login():
    guest = get_db().execute("SELECT id FROM users WHERE username='Guest'").fetchone()
    session.clear()
    session["user_id"] = guest["id"]
    session["username"] = f"Guest_{uuid.uuid4().hex[:5]}"
    session["is_guest"] = True
    flash("Guest mode: browse, download and upload basic ZIP archives. Other features are locked.", "success")
    return redirect(url_for("index"))

@app.route("/logout")
def logout():
    session.clear()
    flash("Logged out.", "success")
    return redirect(url_for("index"))


@app.route("/upload", methods=["GET", "POST"])
@login_required
def upload():
    if request.method == "POST":
        files = request.files.getlist("files")

        # Backwards compatibility with the V1 upload form.
        if not files or not any(f.filename for f in files):
            old = request.files.get("zip_file")
            files = [old] if old and old.filename else []

        files = [f for f in files if f and f.filename]
        title = request.form.get("title", "").strip()[:80]
        description = request.form.get("description", "").strip()[:500]
        category = request.form.get("category", request.args.get("category", "Other"))

        if category not in {"Games", "Tools", "Art", "Mods", "Documents", "Other", "Projects"}:
            category = "Other"


        if category == "Projects" and (
            len(files) != 1
            or Path(clean_name(files[0].filename)).suffix.lower() != ".zip"
        ):
            flash("A project must be uploaded as one ZIP package.", "error")
            return redirect(url_for("upload", category="Projects"))

        if not title or not files:
            flash("Add a title and at least one file.", "error")
            return redirect(url_for("upload"))

        if has_profanity(title) or has_profanity(description):
            flash("Text moderation: profanity detected. Submission rejected.", "error")
            return redirect(url_for("upload"))

        if len(files) > 10:
            flash("Maximum 10 files per upload batch.", "error")
            return redirect(url_for("upload"))

        if session.get("is_guest") and any(
            Path(clean_name(f.filename)).suffix.lower() != ".zip"
            for f in files
        ):
            flash("Guests can upload ZIP files only.", "error")
            return redirect(url_for("upload"))

        thumb = DEFAULT_THUMB
        try:
            thumb = save_thumbnail(uuid.uuid4().hex, request.files.get("thumb_file"))
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("upload"))

        db = get_db()
        accepted = []
        errors = []

        for uploaded in files:
            original = clean_name(uploaded.filename)

            if not original:
                errors.append("One filename was invalid.")
                continue

            if has_profanity(original):
                errors.append(f"{original}: filename rejected by text moderation.")
                continue

            ext = Path(original).suffix.lower()

            if ext in BLOCKED_EXTS:
                errors.append(f"{original}: blocked file type.")
                continue

            temp_name = uuid.uuid4().hex + (ext if len(ext) <= 12 else "")
            temp_path = QUARANTINE_FOLDER / temp_name

            try:
                uploaded.save(temp_path)
                size = temp_path.stat().st_size

                if size == 0 or size > MAX_FILE_BYTES:
                    errors.append(f"{original}: empty or larger than 80 MB.")
                    continue

                if session.get("is_guest") and ext != ".zip":
                    errors.append(f"{original}: guests can only upload ZIP files.")
                    continue

                if (
                    user_storage_used(session["user_id"])
                    + sum(item[3] for item in accepted)
                    + size
                    > MAX_USER_STORAGE
                ):
                    errors.append("Your account storage limit (500 MB) would be exceeded.")
                    continue

                if ext == ".zip":
                    structural_ok, structural_note = zip_safety_check(temp_path)
                    if not structural_ok:
                        errors.append(f"{original}: {structural_note}")
                        continue

                scan_status, scan_note = antivirus_scan(temp_path)

                if scan_status == "infected":
                    errors.append(
                        f"{original}: antivirus detected a possible threat. Upload rejected."
                    )
                    continue

                if scan_status != "clean":
                    errors.append(
                        f"{original}: antivirus scan unavailable or failed. Upload rejected."
                    )
                    continue

                final_name = uuid.uuid4().hex + (ext if len(ext) <= 12 else "")
                final_path = FILE_FOLDER / final_name

                shutil.move(str(temp_path), str(final_path))

                accepted.append((
                    final_name,
                    original,
                    "approved",
                    size,
                    "ClamAV scan passed; ZIP structure checks passed where applicable. "
                    "No known threat detected.",
                    ext
                ))

            except (OSError, RuntimeError) as exc:
                errors.append(f"{original}: upload processing failed.")
                continue

            finally:
                if temp_path.exists():
                    temp_path.unlink(missing_ok=True)

        if not accepted:
            if thumb != DEFAULT_THUMB:
                (THUMB_FOLDER / thumb).unlink(missing_ok=True)

            message = "No files were accepted. " + " ".join(errors)
            flash(message, "error")
            return redirect(url_for("upload"))

        try:
            for filename, original, status, size, note, ext in accepted:
                title_for_item = (
                    title if len(accepted) == 1
                    else f"{title} — {Path(original).stem[:50]}"
                )

                db.execute("""
                    INSERT INTO uploads
                    (user_id,title,description,zip_filename,original_zip_name,
                     thumb_filename,created_at,file_kind,status,scan_note,
                     size_bytes,category)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                """, (
                    session["user_id"],
                    title_for_item,
                    description,
                    filename,
                    original,
                    thumb,
                    now_text(),
                    ext.lstrip(".") or "file",
                    status,
                    note,
                    size,
                    category
                ))

            db.commit()

        except Exception:
            db.rollback()

            for filename, *_ in accepted:
                (FILE_FOLDER / filename).unlink(missing_ok=True)

            if thumb != DEFAULT_THUMB:
                (THUMB_FOLDER / thumb).unlink(missing_ok=True)

            flash("Database error. Uploads were not published.", "error")
            return redirect(url_for("upload"))

        message = f"{len(accepted)} file(s) passed checks and were published."
        if errors:
            message += " Some files were rejected: " + " ".join(errors)

        flash(message, "success" if not errors else "error")
        return redirect(url_for("index"))

    return render_template("upload.html", selected_category=request.args.get("category", "Other"))



@app.route("/projects")
def projects_page():
    items = get_db().execute("""
        SELECT uploads.*, users.username
        FROM uploads
        JOIN users ON users.id = uploads.user_id
        WHERE uploads.category='Projects'
          AND uploads.status='approved'
        ORDER BY uploads.id DESC
        LIMIT 100
    """).fetchall()
    return render_template("projects.html", items=items)


@app.route("/projects/new")
@login_required
def new_project():
    return redirect(url_for("upload", category="Projects"))


@app.route("/library")
@registered_only
def library():
    items = get_db().execute("""
        SELECT * FROM uploads WHERE user_id=? ORDER BY id DESC
    """, (session["user_id"],)).fetchall()
    return render_template("library.html", items=items)

@app.route("/creator/<username>")
def creator(username):
    user = get_db().execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if not user:
        abort(404)
    items = get_db().execute("""
        SELECT u.*, COALESCE(AVG(r.stars),0) average_rating,
               COUNT(r.id) rating_count
        FROM uploads u LEFT JOIN ratings r ON r.upload_id=u.id
        WHERE u.user_id=? AND u.status='approved'
        GROUP BY u.id ORDER BY u.id DESC
    """, (user["id"],)).fetchall()
    return render_template("creator.html", creator=user, items=items)

@app.route("/profile", methods=["GET", "POST"])
@registered_only
def profile():
    db = get_db()
    if request.method == "POST":
        bio = request.form.get("bio", "").strip()[:160]
        if has_profanity(bio):
            flash("Please remove profanity from your bio.", "error")
            return redirect(url_for("profile"))
        db.execute("UPDATE users SET bio=? WHERE id=?", (bio, session["user_id"]))
        db.commit()
        flash("Profile updated.", "success")
        return redirect(url_for("profile"))
    user = db.execute("SELECT * FROM users WHERE id=?", (session["user_id"],)).fetchone()
    return render_template("profile.html", user=user)

@app.route("/rate/<int:upload_id>", methods=["POST"])
@registered_only
def rate(upload_id):
    stars = request.form.get("stars", type=int)
    if stars not in range(1, 6):
        abort(400)
    db = get_db()
    item = db.execute("SELECT id FROM uploads WHERE id=? AND status='approved'", (upload_id,)).fetchone()
    if not item:
        abort(404)
    db.execute("""
        INSERT INTO ratings(upload_id,user_id,stars,created_at) VALUES(?,?,?,?)
        ON CONFLICT(upload_id,user_id) DO UPDATE SET stars=excluded.stars, created_at=excluded.created_at
    """, (upload_id, session["user_id"], stars, now_text()))
    db.commit()
    flash("Your rating has been saved.", "success")
    return redirect(request.referrer or url_for("index"))

@app.route("/report/<int:upload_id>", methods=["POST"])
@registered_only
def report(upload_id):
    reason = request.form.get("reason", "").strip()[:300]
    if not reason or has_profanity(reason):
        flash("Please provide a respectful report reason.", "error")
        return redirect(request.referrer or url_for("index"))
    db = get_db()
    if not db.execute("SELECT id FROM uploads WHERE id=? AND status='approved'", (upload_id,)).fetchone():
        abort(404)
    db.execute("INSERT INTO reports(upload_id,reporter_id,reason,created_at) VALUES(?,?,?,?)",
               (upload_id, session["user_id"], reason, now_text()))
    db.commit()
    flash("Report sent to moderators.", "success")
    return redirect(request.referrer or url_for("index"))

@app.route("/download/<int:upload_id>")
def download(upload_id):
    db = get_db()
    item = db.execute("SELECT * FROM uploads WHERE id=? AND status='approved'", (upload_id,)).fetchone()
    if not item:
        abort(404)
    filename = item["zip_filename"]
    path = FILE_FOLDER / filename
    if not path.exists():
        path = ZIP_FOLDER / filename  # V1 storage location
    if not path.exists():
        abort(404)
    db.execute("UPDATE uploads SET downloads=downloads+1 WHERE id=?", (upload_id,))
    db.commit()
    # Always deliver as an attachment; never execute or render user content.
    return send_from_directory(path.parent, path.name, as_attachment=True,
                               download_name=item["original_zip_name"], max_age=0)

@app.route("/thumbs/<path:filename>")
def thumbs(filename):
    if filename == DEFAULT_THUMB:
        return send_from_directory(BASE_DIR / "static", DEFAULT_THUMB)
    return send_from_directory(THUMB_FOLDER, filename)

@app.route("/delete/<int:upload_id>", methods=["POST"])
@registered_only
def delete_upload(upload_id):
    db = get_db()
    item = db.execute("SELECT * FROM uploads WHERE id=? AND user_id=?", (upload_id, session["user_id"])).fetchone()
    if not item:
        abort(404)
    for folder in (FILE_FOLDER, ZIP_FOLDER, QUARANTINE_FOLDER):
        (folder / item["zip_filename"]).unlink(missing_ok=True)
    if item["thumb_filename"] != DEFAULT_THUMB:
        (THUMB_FOLDER / item["thumb_filename"]).unlink(missing_ok=True)
    db.execute("DELETE FROM uploads WHERE id=?", (upload_id,))
    db.commit()
    flash("Upload deleted.", "success")
    return redirect(url_for("library"))

@app.route("/admin/test/auri/auricuki1.com")
@app.route("/admin")
@admin_required
def admin():
    db = get_db()
    quarantined = db.execute("""
        SELECT uploads.*, users.username FROM uploads JOIN users ON users.id=uploads.user_id
        WHERE status='quarantined' ORDER BY uploads.id DESC
    """).fetchall()
    reports = db.execute("""
        SELECT reports.*, uploads.title, users.username reporter
        FROM reports JOIN uploads ON uploads.id=reports.upload_id
        JOIN users ON users.id=reports.reporter_id
        WHERE reports.status='open' ORDER BY reports.id DESC
    """).fetchall()
    chat_reports = db.execute("""
        SELECT chat_reports.*, chat_messages.message, users.username reporter
        FROM chat_reports
        JOIN chat_messages ON chat_messages.id=chat_reports.message_id
        JOIN users ON users.id=chat_reports.reporter_id
        WHERE chat_reports.status='open'
        ORDER BY chat_reports.id DESC
    """).fetchall()
    published = db.execute("""
        SELECT uploads.*, users.username
        FROM uploads JOIN users ON users.id=uploads.user_id
        WHERE uploads.status='approved'
        ORDER BY uploads.id DESC LIMIT 100
    """).fetchall()
    return render_template(
        "admin.html", quarantined=quarantined, reports=reports,
        chat_reports=chat_reports, published=published
    )

@app.route("/admin/review/<int:upload_id>", methods=["POST"])
@admin_required
def admin_review(upload_id):
    action = request.form.get("action")
    db = get_db()
    item = db.execute("SELECT * FROM uploads WHERE id=?", (upload_id,)).fetchone()
    if not item:
        abort(404)
    if action == "approve":
        # Admin approval is an explicit manual override if antivirus is unavailable.
        src = QUARANTINE_FOLDER / item["zip_filename"]
        if src.exists():
            shutil.move(str(src), str(FILE_FOLDER / item["zip_filename"]))
        db.execute("UPDATE uploads SET status='approved',scan_note='Manually approved by moderator' WHERE id=?", (upload_id,))
        flash("Upload approved and published.", "success")
    elif action == "reject":
        (QUARANTINE_FOLDER / item["zip_filename"]).unlink(missing_ok=True)
        db.execute("UPDATE uploads SET status='rejected',scan_note='Rejected by moderator' WHERE id=?", (upload_id,))
        flash("Upload rejected.", "success")
    else:
        abort(400)
    db.commit()
    return redirect(url_for("admin"))

@app.route("/admin/report/<int:report_id>", methods=["POST"])
@admin_required
def close_report(report_id):
    get_db().execute("UPDATE reports SET status='closed' WHERE id=?", (report_id,))
    get_db().commit()
    flash("Report marked as reviewed.", "success")
    return redirect(url_for("admin"))


# ZIPSHARE_COMMUNITY_INSTALLED

def chat_message_blocked(message):
    if has_profanity(message):
        return True
    block_file = BASE_DIR / "chat_blocklist.txt"
    if block_file.exists():
        terms = [
            x.strip().casefold()
            for x in block_file.read_text(errors="ignore").splitlines()
            if x.strip() and not x.lstrip().startswith("#")
        ]
        for term in terms:
            if re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", message.casefold()):
                return True
    return False


@app.route("/chat", methods=["GET", "POST"])
@registered_only
def chat():
    db = get_db()

    if request.method == "POST":
        message = request.form.get("message", "").strip()

        if not message:
            flash("Write a message first.", "error")
        elif len(message) > 500:
            flash("Messages must be 500 characters or fewer.", "error")
        elif chat_message_blocked(message):
            flash("Message blocked by the automatic filter.", "error")
        else:
            now = datetime.now().astimezone()
            now_ts = now.timestamp()

            previous = db.execute(
                "SELECT created_ts FROM chat_messages "
                "WHERE user_id=? ORDER BY id DESC LIMIT 1",
                (session["user_id"],)
            ).fetchone()

            if previous and now_ts - float(previous["created_ts"]) < 3:
                flash("Please wait before sending another message.", "error")
            else:
                created_at = now.isoformat(timespec="seconds")
                try:
                    db.execute(
                        "INSERT INTO chat_messages "
                        "(user_id, message, created_at, created_ts) "
                        "VALUES (?, ?, ?, ?)",
                        (session["user_id"], message, created_at, now_ts)
                    )
                    db.commit()
                    flash("Message sent!", "success")
                    return redirect(url_for("chat"))
                except Exception:
                    db.rollback()
                    app.logger.exception("ZipShare chat message insert failed")
                    flash("Message could not be saved. Please try again.", "error")

    messages = db.execute("""
        SELECT chat_messages.*, users.username
        FROM chat_messages
        JOIN users ON users.id = chat_messages.user_id
        ORDER BY chat_messages.id DESC
        LIMIT 100
    """).fetchall()

    return render_template(
        "chat.html",
        messages=list(reversed(messages))
    )


@app.route("/chat/report/<int:message_id>", methods=["POST"])
@registered_only
def report_chat_message(message_id):
    db = get_db()
    item = db.execute(
        "SELECT id,user_id FROM chat_messages WHERE id=?", (message_id,)
    ).fetchone()
    if not item or item["user_id"] == session["user_id"]:
        abort(404)
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    reason = request.form.get("reason", "Inappropriate message").strip()[:200]
    db.execute(
        "INSERT INTO chat_reports(message_id,reporter_id,reason,created_at) VALUES(?,?,?,?)",
        (message_id, session["user_id"], reason or "Inappropriate message", now)
    )
    db.commit()
    flash("Report submitted.", "success")
    return redirect(url_for("chat"))


@app.route("/chat/delete/<int:message_id>", methods=["POST"])
@admin_required
def delete_chat_message(message_id):
    db = get_db()
    db.execute("DELETE FROM chat_messages WHERE id=?", (message_id,))
    db.commit()
    flash("Message removed.", "success")
    return redirect(url_for("chat"))


@app.route("/admin/chat-report/<int:report_id>", methods=["POST"])
@admin_required
def close_chat_report(report_id):
    db = get_db()
    db.execute("UPDATE chat_reports SET status='closed' WHERE id=?", (report_id,))
    db.commit()
    flash("Report reviewed.", "success")
    return redirect(url_for("admin"))


@app.route("/admin/remove/<int:upload_id>", methods=["POST"])
@admin_required
def moderator_remove_upload(upload_id):
    db = get_db()
    item = db.execute("SELECT * FROM uploads WHERE id=?", (upload_id,)).fetchone()
    if not item:
        abort(404)
    for folder in (FILE_FOLDER, ZIP_FOLDER, QUARANTINE_FOLDER):
        (folder / item["zip_filename"]).unlink(missing_ok=True)
    if item["thumb_filename"] != DEFAULT_THUMB:
        (THUMB_FOLDER / item["thumb_filename"]).unlink(missing_ok=True)
    db.execute(
        "UPDATE uploads SET status='rejected', scan_note='Removed by moderator' WHERE id=?",
        (upload_id,)
    )
    db.commit()
    flash("Upload removed.", "success")
    return redirect(url_for("admin"))


def make_moderator(username):
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
        if not row:
            print("Account not found:", username)
            return
        conn.execute("INSERT OR IGNORE INTO moderators(user_id) VALUES(?)", (row[0],))
        conn.commit()
    print(username, "is now a moderator.")


@app.errorhandler(413)
def too_large(_error):
    return (
        "ZipShare: request too large. "
        "The request limit is 90 MiB and each file limit is 80 MiB. "
        "Try uploading fewer or smaller files.",
        413
    )

@app.errorhandler(403)
def forbidden(_error):
    return render_template("error.html", code=403, message="You do not have permission to access this page."), 403

@app.errorhandler(404)
def not_found(_error):
    return render_template("error.html", code=404, message="That page or upload could not be found."), 404

def make_admin(username):
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
        if not row:
            print(f"User {username!r} does not exist. Create the account first.")
            return
        conn.execute("INSERT OR IGNORE INTO admins(user_id) VALUES(?)", (row[0],))
        conn.commit()
        print(f"{username} is now a ZipShare admin.")



# ==================================================
# ZIPSHARE ULTRA ACCOUNT MODERATION SYSTEM
# ==================================================

from datetime import timedelta

OWNER_IDENTITIES = {
    4: "AuriCuki1",
    5: "auricuki1",
    2: "test",
}

def ensure_account_moderation_db():
    """Create additive moderation tables and seed protected owners."""
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("PRAGMA foreign_keys=ON")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS owner_admins (
                user_id INTEGER PRIMARY KEY,
                FOREIGN KEY(user_id) REFERENCES users(id)
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS account_state (
                user_id INTEGER PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'active',
                expires_at TEXT,
                reason TEXT NOT NULL DEFAULT '',
                updated_by INTEGER,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id)
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS moderation_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                target_user_id INTEGER NOT NULL,
                actor_user_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                expires_at TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(target_user_id) REFERENCES users(id),
                FOREIGN KEY(actor_user_id) REFERENCES users(id)
            )
        """)

        for uid, expected_name in OWNER_IDENTITIES.items():
            row = conn.execute(
                "SELECT username FROM users WHERE id=?", (uid,)
            ).fetchone()

            if not row or row[0].casefold() != expected_name.casefold():
                raise RuntimeError(
                    "Protected owner verification failed for ID " + str(uid)
                )

            conn.execute(
                "INSERT OR IGNORE INTO owner_admins(user_id) VALUES(?)",
                (uid,)
            )
            conn.execute(
                "INSERT OR IGNORE INTO admins(user_id) VALUES(?)",
                (uid,)
            )

        conn.commit()


def is_owner_admin(user_id=None):
    uid = user_id if user_id is not None else session.get("user_id")
    if not uid or session.get("is_guest"):
        return False

    return get_db().execute(
        "SELECT 1 FROM owner_admins WHERE user_id=?", (uid,)
    ).fetchone() is not None


def is_protected_owner(user_id):
    return is_owner_admin(user_id)


def account_admin_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not is_admin():
            abort(403)
        return fn(*args, **kwargs)
    return wrapped


def owner_admin_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not is_owner_admin():
            abort(403)
        return fn(*args, **kwargs)
    return wrapped


@app.context_processor
def inject_owner_permissions():
    return {
        "is_owner_admin": is_owner_admin,
        "is_protected_owner": is_protected_owner,
    }


def moderation_expiry(duration):
    now = datetime.now(timezone.utc)

    durations = {
        "1h": timedelta(hours=1),
        "1d": timedelta(days=1),
        "7d": timedelta(days=7),
        "30d": timedelta(days=30),
        "90d": timedelta(days=90),
    }

    if duration == "permanent":
        return None

    if duration not in durations:
        raise ValueError("Invalid moderation duration.")

    return (now + durations[duration]).isoformat()


def moderation_expired(value):
    if not value:
        return False

    try:
        expiry = datetime.fromisoformat(value)
        return datetime.now(timezone.utc) >= expiry
    except (ValueError, TypeError):
        return True


def set_account_status(uid, status, expiry, reason, actor):
    db = get_db()
    timestamp = datetime.now(timezone.utc).isoformat()

    db.execute("""
        INSERT INTO account_state
        (user_id,status,expires_at,reason,updated_by,updated_at)
        VALUES(?,?,?,?,?,?)
        ON CONFLICT(user_id) DO UPDATE SET
            status=excluded.status,
            expires_at=excluded.expires_at,
            reason=excluded.reason,
            updated_by=excluded.updated_by,
            updated_at=excluded.updated_at
    """, (uid, status, expiry, reason, actor, timestamp))


def log_moderation(uid, actor, action, reason="", expiry=None):
    get_db().execute("""
        INSERT INTO moderation_events
        (target_user_id,actor_user_id,action,reason,expires_at,created_at)
        VALUES(?,?,?,?,?,?)
    """, (
        uid,
        actor,
        action,
        reason,
        expiry,
        datetime.now(timezone.utc).isoformat()
    ))


@app.before_request
def enforce_account_moderation():
    uid = session.get("user_id")

    if not uid or session.get("is_guest"):
        return None

    try:
        state = get_db().execute(
            "SELECT * FROM account_state WHERE user_id=?", (uid,)
        ).fetchone()
    except sqlite3.OperationalError:
        return None

    if not state or state["status"] == "active":
        return None

    if state["status"] in ("banned", "suspended"):
        if moderation_expired(state["expires_at"]):
            db = get_db()
            db.execute("""
                UPDATE account_state
                SET status='active', expires_at=NULL, reason=''
                WHERE user_id=?
            """, (uid,))
            db.commit()
            return None

    if state["status"] in ("banned", "suspended", "deleted"):
        reason = state["reason"] or "Account restriction."
        status = state["status"]
        session.clear()
        flash(
            "Your account is " + status + ". Reason: " + reason,
            "error"
        )
        return redirect(url_for("auth"))

    return None


@app.route("/admin/users")
@account_admin_required
def admin_users():
    users = get_db().execute("""
        SELECT
            users.id,
            users.username,
            users.created_at,
            COALESCE(account_state.status,'active') AS account_status,
            account_state.expires_at,
            account_state.reason,
            CASE WHEN admins.user_id IS NULL THEN 0 ELSE 1 END AS is_admin,
            CASE WHEN owner_admins.user_id IS NULL THEN 0 ELSE 1 END AS is_owner
        FROM users
        LEFT JOIN account_state ON account_state.user_id=users.id
        LEFT JOIN admins ON admins.user_id=users.id
        LEFT JOIN owner_admins ON owner_admins.user_id=users.id
        WHERE users.username != 'Guest'
        ORDER BY users.id DESC
    """).fetchall()

    return render_template("admin_users.html", users=users)


@app.route("/admin/user/<int:user_id>/action", methods=["POST"])
@account_admin_required
def account_moderation_action(user_id):
    db = get_db()
    actor = session["user_id"]

    target = db.execute(
        "SELECT id,username FROM users WHERE id=?", (user_id,)
    ).fetchone()

    if not target:
        abort(404)

    action = request.form.get("action", "").strip()
    reason = request.form.get("reason", "").strip()[:300]
    duration = request.form.get("duration", "7d")

    # No account may moderate itself.
    if actor == user_id:
        flash("You cannot moderate your own account.", "error")
        return redirect(request.referrer or url_for("admin_users"))

    # Protected owner accounts cannot be moderated or demoted.
    if is_owner_admin(user_id):
        flash("Protected owner accounts cannot be modified.", "error")
        return redirect(request.referrer or url_for("admin_users"))

    # Only owner admins may change administrator permissions.
    if action in ("promote", "revoke_admin") and not is_owner_admin():
        abort(403)

    try:
        expiry = moderation_expiry(duration)
    except ValueError:
        abort(400)

    if action == "warn":
        log_moderation(user_id, actor, "warning", reason, expiry)
        flash("Warning recorded.", "success")

    elif action in ("suspend", "ban"):
        set_account_status(
            user_id, action + "ned" if action == "ban" else "suspended",
            expiry, reason, actor
        )
        log_moderation(user_id, actor, action, reason, expiry)
        flash("Account restriction applied.", "success")

    elif action == "delete":
        # Soft deletion preserves uploads, messages and account history.
        set_account_status(
            user_id, "deleted", None,
            reason or "Account deleted by moderation.", actor
        )
        log_moderation(user_id, actor, "delete", reason, None)
        flash("Account disabled. Its data has been preserved.", "success")

    elif action in ("unban", "unsuspend"):
        current = db.execute(
            "SELECT status FROM account_state WHERE user_id=?",
            (user_id,)
        ).fetchone()

        expected = "banned" if action == "unban" else "suspended"

        if not current or current["status"] != expected:
            flash("That account does not have this restriction.", "error")
            return redirect(request.referrer or url_for("admin_users"))

        set_account_status(user_id, "active", None, "", actor)
        log_moderation(user_id, actor, action, reason, None)
        flash("Account restriction removed.", "success")

    elif action == "promote":
        db.execute(
            "INSERT OR IGNORE INTO admins(user_id) VALUES(?)", (user_id,)
        )
        log_moderation(user_id, actor, "promote", reason, None)
        flash("Administrator permissions granted.", "success")

    elif action == "revoke_admin":
        db.execute("DELETE FROM admins WHERE user_id=?", (user_id,))
        db.execute("DELETE FROM moderators WHERE user_id=?", (user_id,))
        log_moderation(user_id, actor, "revoke_admin", reason, None)
        flash("Administrator permissions revoked.", "success")

    else:
        abort(400)

    db.commit()
    return redirect(request.referrer or url_for("admin_users"))


@app.route("/admin/user/<int:user_id>/history")
@account_admin_required
def account_moderation_history(user_id):
    target = get_db().execute(
        "SELECT id,username FROM users WHERE id=?", (user_id,)
    ).fetchone()

    if not target:
        abort(404)

    events = get_db().execute("""
        SELECT moderation_events.*, users.username AS actor_name
        FROM moderation_events
        JOIN users ON users.id=moderation_events.actor_user_id
        WHERE target_user_id=?
        ORDER BY moderation_events.id DESC LIMIT 100
    """, (user_id,)).fetchall()

    return render_template(
        "admin_history.html", target=target, events=events
    )




# ZIPSHARE_CUSTOMIZATION_V1
CUSTOMIZATION_DEFAULTS = {
    "theme": "dark",
    "accent": "#39e7ff",
    "font": "normal",
    "density": "comfortable",
    "corners": "rounded",
    "contrast": "normal",
    "motion": "normal"
}

def clean_preferences(value):
    import re
    if not isinstance(value, dict):
        value = {}
    result = dict(CUSTOMIZATION_DEFAULTS)

    allowed = {
        "theme": {"dark", "light", "system"},
        "font": {"small", "normal", "large", "xlarge"},
        "density": {"compact", "comfortable"},
        "corners": {"rounded", "square"},
        "contrast": {"normal", "high"},
        "motion": {"normal", "reduced"}
    }

    for key, choices in allowed.items():
        candidate = value.get(key)
        if isinstance(candidate, str) and candidate in choices:
            result[key] = candidate

    accent = value.get("accent")
    if isinstance(accent, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", accent):
        result["accent"] = accent.lower()

    return result


def get_saved_preferences():
    if not session.get("user_id") or session.get("is_guest"):
        return dict(CUSTOMIZATION_DEFAULTS)

    row = get_db().execute(
        "SELECT preferences FROM user_preferences WHERE user_id=?",
        (session["user_id"],)
    ).fetchone()

    if not row:
        return dict(CUSTOMIZATION_DEFAULTS)

    try:
        return clean_preferences(json.loads(row["preferences"]))
    except (ValueError, TypeError):
        return dict(CUSTOMIZATION_DEFAULTS)


@app.context_processor
def inject_customization_preferences():
    prefs = dict(CUSTOMIZATION_DEFAULTS)
    if session.get("user_id") and not session.get("is_guest"):
        try:
            prefs = get_saved_preferences()
        except sqlite3.Error:
            pass
    return {"zipshare_server_preferences": prefs}


@app.route("/settings", methods=["GET"])
def settings():
    return render_template(
        "settings.html",
        preferences=get_saved_preferences()
    )


@app.route("/settings/save", methods=["POST"])
def save_settings():
    raw = request.form.get("preferences", "")
    try:
        submitted = json.loads(raw)
    except (ValueError, TypeError):
        return ("Invalid preferences", 400)

    prefs = clean_preferences(submitted)

    # Browser storage is the primary preference store, including for guests.
    # Registered users also receive a server-side copy for other devices.
    if session.get("user_id") and not session.get("is_guest"):
        get_db().execute("""
            INSERT INTO user_preferences(user_id, preferences, updated_at)
            VALUES(?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                preferences=excluded.preferences,
                updated_at=excluded.updated_at
        """, (
            session["user_id"],
            json.dumps(prefs),
            now_text()
        ))
        get_db().commit()

    return ("OK", 200)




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
                sent, detail = _zs_send_any_email(
                    user["email"],
                    "Reset your ZipShare password",
                    "Hello!\n\nWe received a request to reset your ZipShare password.\n\n"
                    "Use this link within 30 minutes:\n" + link +
                    "\n\nIf you did not request this, you can ignore this email."
                )
                if not sent:
                    raise RuntimeError(detail)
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



@app.route("/forgot-password/connect-gmail")
@login_required
def zs_reset_gmail_connection():
    uid = session.get("user_id")
    if not uid:
        abort(403)

    user = get_db().execute(
        "SELECT username FROM users WHERE id=?", (uid,)
    ).fetchone()

    if not user or user["username"].lower() not in {
        name.lower() for name in _ZS_NEWS_AUTHORS
    }:
        abort(403)

    return redirect("/oauth/google/start")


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





# ZIPSHARE_ANY_EMAIL_SYSTEM_V1
# Universal email login, password reset and configurable SMTP sender.
import hashlib as _zs_hashlib
import secrets as _zs_secrets
import smtplib as _zs_smtplib
import ssl as _zs_ssl
import json as _zs_json
import os as _zs_os
import re as _zs_re
import time as _zs_time
from pathlib import Path as _ZSPath
from email.message import EmailMessage as _ZSEmailMessage
from flask import render_template_string as _zs_render
from werkzeug.security import generate_password_hash as _zs_make_hash
from werkzeug.security import check_password_hash as _zs_check_hash

_ZS_EMAIL_CONFIG = _ZSPath(__file__).with_name("zipshare_email_settings.json")
_ZS_EMAIL_READY = False

def _zs_email_config():
    try:
        return _zs_json.loads(_ZS_EMAIL_CONFIG.read_text())
    except Exception:
        return {"enabled": False}

def _zs_save_email_config(data):
    _ZS_EMAIL_CONFIG.write_text(_zs_json.dumps(data, indent=2))
    try:
        _ZS_EMAIL_CONFIG.chmod(0o600)
    except Exception:
        pass

def _zs_email_database():
    global _ZS_EMAIL_READY
    if _ZS_EMAIL_READY:
        return
    db = get_db()
    columns = [r[1] for r in db.execute("PRAGMA table_info(users)").fetchall()]
    if "email" not in columns:
        db.execute("ALTER TABLE users ADD COLUMN email TEXT")
    db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_zipshare_users_email
        ON users(email) WHERE email IS NOT NULL AND email != ''
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS zipshare_password_resets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            token_hash TEXT NOT NULL UNIQUE,
            expires_at REAL NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL
        )
    """)
    db.commit()
    _ZS_EMAIL_READY = True

@app.before_request
def _zs_email_prepare():
    _zs_email_database()

def _zs_send_any_email(recipient, subject, body):
    """
    Send through configured SMTP first.
    If SMTP is disabled or fails, use the existing Gmail OAuth connection.
    """
    config = _zs_email_config()
    required = ("host", "port", "username", "password", "sender")

    if config.get("enabled") and all(config.get(k) for k in required):
        try:
            message = _ZSEmailMessage()
            message["Subject"] = subject
            message["From"] = config["sender"]
            message["To"] = recipient
            message.set_content(body)

            context = _zs_ssl.create_default_context()
            with _zs_smtplib.SMTP(
                config["host"], int(config["port"]), timeout=20
            ) as server:
                server.ehlo()
                if config.get("tls", True):
                    server.starttls(context=context)
                    server.ehlo()
                server.login(config["username"], config["password"])
                server.send_message(message)

            return True, "Email sent through SMTP."

        except Exception as exc:
            print("ZipShare SMTP error:", type(exc).__name__)

    # SMTP is unavailable or failed: try the existing Gmail OAuth sender.
    try:
        _zs_send_email(recipient, subject, body)
        return True, "Email sent through connected Gmail."
    except Exception as exc:
        print("ZipShare Gmail OAuth error:", type(exc).__name__)
        return False, (
            "Email could not be sent. Connect Gmail using "
            "/oauth/google/start and try again."
        )

_ZS_AUTH_PAGE = r"""
{% extends "base.html" %}
{% block title %}Account · ZipShare{% endblock %}
{% block content %}
<div class="auth-wrap">
  <h1>Welcome to ZipShare</h1>
  <p>Share projects and files with your community.</p>
  <h2>Create account</h2>
  <form method="post" action="{{ url_for('auth') }}">
    <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
    <input type="hidden" name="action" value="register">
    <label>Username</label>
    <input name="username" minlength="3" maxlength="20" required autocomplete="username">
    <label>Email address</label>
    <input name="email" type="email" maxlength="254" required autocomplete="email"
           placeholder="you@example.com">
    <label>Password</label>
    <input name="password" type="password" minlength="8" required autocomplete="new-password">
    <button type="submit">Create account</button>
  </form>
  <hr>
  <h2>Log in</h2>
  <form method="post" action="{{ url_for('auth') }}">
    <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
    <input type="hidden" name="action" value="login">
    <label>Username or email</label>
    <input name="username" required autocomplete="username">
    <label>Password</label>
    <input name="password" type="password" required autocomplete="current-password">
    <button type="submit">Log in</button>
  </form>
  <p><a href="{{ url_for('zs_forgot_password') }}">Forgot Password?</a></p>
  <p>Works with Gmail, Outlook, Yahoo, iCloud and other email providers.</p>
  <form method="post" action="{{ url_for('guest_login') }}">
    <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
    <button type="submit">Continue as Guest</button>
  </form>
</div>
{% endblock %}
"""

def _zs_auth_replacement():
    if request.method == "GET":
        return _zs_render(_ZS_AUTH_PAGE)
    action = request.form.get("action", "")
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    db = get_db()

    if action == "register":
        email = request.form.get("email", "").strip().lower()
        if not _zs_re.fullmatch(r"[A-Za-z0-9_]{3,20}", username) or username.lower() == "guest":
            flash("Username must be 3–20 letters, numbers or underscores, and cannot be Guest.", "error")
            return redirect(url_for("auth"))
        if not _zs_re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 254:
            flash("Enter a valid email address.", "error")
            return redirect(url_for("auth"))
        if len(password) < 8:
            flash("Password must contain at least 8 characters.", "error")
            return redirect(url_for("auth"))
        try:
            cur = db.execute(
                "INSERT INTO users(username,password_hash,created_at,email) VALUES(?,?,?,?)",
                (username, _zs_make_hash(password), now_text(), email)
            )
            db.commit()
            session.clear()
            session["user_id"] = cur.lastrowid
            session["username"] = username
            session["is_guest"] = False
            flash("Welcome to ZipShare! Your account is ready.", "success")
            return redirect(url_for("index"))
        except sqlite3.IntegrityError:
            flash("That username or email address is already registered.", "error")
            return redirect(url_for("auth"))

    if action == "login":
        user = db.execute(
            "SELECT * FROM users WHERE username=? COLLATE NOCASE OR email=? COLLATE NOCASE",
            (username, username.lower())
        ).fetchone()
        if user and user["password_hash"] != "GUEST_NO_PASSWORD" and _zs_check_hash(user["password_hash"], password):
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

def _zs_forgot_password_new():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        user = get_db().execute(
            "SELECT id, username, email FROM users WHERE email=? COLLATE NOCASE",
            (email,)
        ).fetchone()
        if user:
            raw_token = _zs_secrets.token_urlsafe(32)
            token_hash = _zs_hashlib.sha256(raw_token.encode()).hexdigest()
            db = get_db()
            db.execute(
                "INSERT INTO zipshare_password_resets(user_id,token_hash,expires_at,created_at) VALUES(?,?,?,?)",
                (user["id"], token_hash, _zs_time.time() + 3600, _zs_time.time())
            )
            db.commit()
            reset_url = request.url_root.rstrip("/") + url_for("zs_reset_password", token=raw_token)
            body = (
                f"Hello {user['username']},\n\n"
                "We received a request to reset your ZipShare password.\n"
                f"Use this link within 1 hour:\n{reset_url}\n\n"
                "If you did not request this, you can ignore this email."
            )
            ok, reason = _zs_send_any_email(email, "ZipShare password reset", body)
            if not ok:
                print("ZipShare reset email not delivered:", reason)
        flash("If that email belongs to an account and email delivery is activated, a reset link will be sent.", "success")
        return redirect(url_for("auth"))
    return _zs_render("""
    {% extends "base.html" %}
    {% block title %}Forgot Password · ZipShare{% endblock %}
    {% block content %}
    <h1>Forgot Password?</h1>
    <p>Enter the email address linked to your account.</p>
    <form method="post">
      <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
      <label>Email address</label>
      <input type="email" name="email" required autocomplete="email">
      <button type="submit">Send reset link</button>
    </form>
    <p><a href="{{ url_for('auth') }}">Back to login</a></p>
    {% endblock %}
    """)

def _zs_reset_password_new(token):
    token_hash = _zs_hashlib.sha256(token.encode()).hexdigest()
    db = get_db()
    row = db.execute(
        "SELECT * FROM zipshare_password_resets WHERE token_hash=? AND used=0 AND expires_at>?",
        (token_hash, _zs_time.time())
    ).fetchone()
    if not row:
        return _zs_render("""
        {% extends "base.html" %}{% block content %}
        <h1>Reset link expired</h1><p>Request a new password reset link.</p>
        <a href="{{ url_for('zs_forgot_password') }}">Forgot Password</a>
        {% endblock %}
        """), 400
    if request.method == "POST":
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        if len(password) < 8 or password != confirm:
            flash("Passwords must match and contain at least 8 characters.", "error")
            return redirect(url_for("zs_reset_password", token=token))
        db.execute("UPDATE users SET password_hash=? WHERE id=?",
                   (_zs_make_hash(password), row["user_id"]))
        db.execute("UPDATE zipshare_password_resets SET used=1 WHERE id=?", (row["id"],))
        db.commit()
        flash("Password changed. You can now log in.", "success")
        return redirect(url_for("auth"))
    return _zs_render("""
    {% extends "base.html" %}
    {% block title %}Reset Password · ZipShare{% endblock %}
    {% block content %}
    <h1>Choose a new password</h1>
    <form method="post">
      <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
      <label>New password</label>
      <input type="password" name="password" minlength="8" required autocomplete="new-password">
      <label>Confirm password</label>
      <input type="password" name="confirm_password" minlength="8" required autocomplete="new-password">
      <button type="submit">Update password</button>
    </form>
    {% endblock %}
    """)

@app.route("/settings/email", methods=["GET", "POST"])
def zs_email_settings():
    if not logged_in() or not is_admin():
        abort(403)
    config = _zs_email_config()
    if request.method == "POST":
        enabled = request.form.get("enabled") == "yes"
        host = request.form.get("host", "").strip()
        port = request.form.get("port", "587").strip()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        sender = request.form.get("sender", "").strip()
        try:
            port_num = int(port)
            if not 1 <= port_num <= 65535:
                raise ValueError()
        except ValueError:
            flash("SMTP port must be between 1 and 65535.", "error")
            return redirect(url_for("zs_email_settings"))
        if enabled and not all((host, username, password, sender)):
            flash("Complete all SMTP fields before activating email.", "error")
            return redirect(url_for("zs_email_settings"))
        _zs_save_email_config({
            "enabled": enabled, "host": host, "port": port_num,
            "username": username, "password": password, "sender": sender,
            "tls": request.form.get("tls") == "yes"
        })
        flash("Email sending activated." if enabled else "Email sending disabled.", "success")
        return redirect(url_for("zs_email_settings"))
    return _zs_render("""
    {% extends "base.html" %}
    {% block title %}Email Settings · ZipShare{% endblock %}
    {% block content %}
    <h1>ZipShare Email Settings</h1>
    <p>Configure an SMTP sender. Recipients can use Gmail, Outlook, Yahoo, iCloud or other providers.</p>
    <form method="post">
      <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
      <label><input type="checkbox" name="enabled" value="yes" {% if config.get('enabled') %}checked{% endif %}> Activate email sending</label>
      <label>SMTP server</label>
      <input name="host" value="{{ config.get('host','') }}" placeholder="smtp.example.com" required>
      <label>SMTP port</label>
      <input name="port" type="number" value="{{ config.get('port',587) }}" required>
      <label>SMTP username</label>
      <input name="username" value="{{ config.get('username','') }}" required>
      <label>SMTP password</label>
      <input name="password" type="password" value="{{ config.get('password','') }}" required>
      <label>Sender email address</label>
      <input name="sender" type="email" value="{{ config.get('sender','') }}" required>
      <label><input type="checkbox" name="tls" value="yes" {% if config.get('tls',True) %}checked{% endif %}> Use STARTTLS</label>
      <button type="submit">Save email settings</button>
    </form>
    <p><a href="{{ url_for('settings') }}">Back to Settings</a></p>
    {% endblock %}
    """, config=config)

# Replace the existing authentication and Google-dependent reset views.
app.view_functions["auth"] = _zs_auth_replacement
if "zs_forgot_password" in app.view_functions:
    app.view_functions["zs_forgot_password"] = _zs_forgot_password_new
if "zs_reset_password" in app.view_functions:
    app.view_functions["zs_reset_password"] = _zs_reset_password_new




# ZIPSHARE_SECURITY_CENTER_V1
from security_center import install_security_center
install_security_center(app, get_db, logged_in)



# ZIPSHARE_PROJECT_COMMENTS_V1

@app.context_processor
def zipshare_comments_template_helpers():
    def zipshare_project_comments(upload_id):
        try:
            return get_db().execute("""
                SELECT project_comments.id,
                       project_comments.comment,
                       project_comments.created_at,
                       users.username
                FROM project_comments
                JOIN users ON users.id=project_comments.user_id
                JOIN uploads ON uploads.id=project_comments.upload_id
                WHERE project_comments.upload_id=?
                  AND uploads.status='approved'
                  AND uploads.category='Projects'
                ORDER BY project_comments.id DESC
                LIMIT 100
            """, (upload_id,)).fetchall()
        except Exception:
            return []
    return {"zipshare_project_comments": zipshare_project_comments}


@app.route("/projects/<int:upload_id>/comments", methods=["POST"])
@registered_only
def zipshare_add_project_comment(upload_id):
    import time

    comment = (request.form.get("comment") or "").strip()

    if not comment or len(comment) > 1000:
        flash("Comments must contain between 1 and 1000 characters.", "error")
        return redirect(url_for("projects_page"))

    db = get_db()

    project = db.execute("""
        SELECT id FROM uploads
        WHERE id=?
          AND status='approved'
          AND category='Projects'
    """, (upload_id,)).fetchone()

    if not project:
        abort(404)

    # Basic per-account rate limit: 5 comments per 30 seconds.
    recent = db.execute("""
        SELECT COUNT(*) AS amount
        FROM project_comments
        WHERE user_id=? AND created_ts>?
    """, (session["user_id"], time.time() - 30)).fetchone()

    if recent["amount"] >= 5:
        flash("Please wait before posting another comment.", "error")
        return redirect(url_for("projects_page"))

    db.execute("""
        INSERT INTO project_comments
        (upload_id, user_id, comment, created_at, created_ts)
        VALUES (?, ?, ?, ?, ?)
    """, (
        upload_id,
        session["user_id"],
        comment,
        now_text(),
        time.time()
    ))
    db.commit()

    flash("Comment posted!", "success")
    return redirect(url_for("projects_page") + f"#project-{upload_id}")

if __name__ == "__main__":
    init_db()
    ensure_account_moderation_db()
    if len(sys.argv) == 3 and sys.argv[1] == "--make-admin":
        make_admin(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--make-moderator":
        make_moderator(sys.argv[2])
    else:
        print("ZipShare V2 starting at http://127.0.0.1:3000")
        print("For public access, start your Pinggy tunnel separately.")
        app.run(host="0.0.0.0", port=3000, debug=False)


# ZIPSHARE_ADDITIVE_FEATURES_V2

@app.route("/creator/<username>/follow", methods=["POST"])
@registered_only
def zipshare_follow_creator(username):
    db = get_db()
    creator = db.execute(
        "SELECT id FROM users WHERE username=? COLLATE NOCASE",
        (username,)
    ).fetchone()

    if not creator:
        abort(404)

    follower_id = session["user_id"]
    creator_id = creator["id"]

    if follower_id == creator_id:
        flash("You cannot follow yourself.", "error")
        return redirect(url_for("creator", username=username))

    db.execute("""
        INSERT OR IGNORE INTO creator_follows (follower_id, creator_id)
        VALUES (?, ?)
    """, (follower_id, creator_id))
    db.commit()

    flash("You are now following this creator.", "success")
    return redirect(url_for("creator", username=username))


@app.route("/creator/<username>/unfollow", methods=["POST"])
@registered_only
def zipshare_unfollow_creator(username):
    db = get_db()
    creator = db.execute(
        "SELECT id FROM users WHERE username=? COLLATE NOCASE",
        (username,)
    ).fetchone()

    if not creator:
        abort(404)

    db.execute("""
        DELETE FROM creator_follows
        WHERE follower_id=? AND creator_id=?
    """, (session["user_id"], creator["id"]))
    db.commit()

    flash("Creator unfollowed.", "success")
    return redirect(url_for("creator", username=username))


@app.route("/following")
@registered_only
def zipshare_following_page():
    db = get_db()
    creators = db.execute("""
        SELECT users.id, users.username,
               COUNT(DISTINCT uploads.id) AS project_count
        FROM creator_follows
        JOIN users ON users.id=creator_follows.creator_id
        LEFT JOIN uploads
          ON uploads.user_id=users.id
         AND uploads.category='Projects'
         AND uploads.status='approved'
        WHERE creator_follows.follower_id=?
        GROUP BY users.id
        ORDER BY users.username COLLATE NOCASE
    """, (session["user_id"],)).fetchall()

    projects = db.execute("""
        SELECT uploads.*, users.username
        FROM creator_follows
        JOIN uploads ON uploads.user_id=creator_follows.creator_id
        JOIN users ON users.id=uploads.user_id
        WHERE creator_follows.follower_id=?
          AND uploads.category='Projects'
          AND uploads.status='approved'
        ORDER BY uploads.id DESC
        LIMIT 100
    """, (session["user_id"],)).fetchall()

    return render_template(
        "following.html",
        creators=creators,
        projects=projects
    )


@app.route("/projects/<int:upload_id>/versions")
def zipshare_project_versions(upload_id):
    db = get_db()
    item = db.execute("""
        SELECT uploads.*, users.username
        FROM uploads JOIN users ON users.id=uploads.user_id
        WHERE uploads.id=?
          AND uploads.category='Projects'
          AND uploads.status='approved'
    """, (upload_id,)).fetchone()

    if not item:
        abort(404)

    # Preserve the original published ZIP as version 1.
    db.execute("""
        INSERT OR IGNORE INTO project_versions
        (upload_id, user_id, version_number, zip_filename,
         original_zip_name, size_bytes, notes)
        VALUES (?, ?, 1, ?, ?, ?, 'Original published version')
    """, (
        item["id"], item["user_id"], item["zip_filename"],
        item["original_zip_name"], item["size_bytes"]
    ))
    db.commit()

    versions = db.execute("""
        SELECT * FROM project_versions
        WHERE upload_id=?
        ORDER BY version_number DESC
    """, (upload_id,)).fetchall()

    return render_template(
        "project_versions.html",
        item=item,
        versions=versions
    )


@app.route("/projects/<int:upload_id>/versions/<int:version_id>/download")
def zipshare_download_project_version(upload_id, version_id):
    db = get_db()
    version = db.execute("""
        SELECT project_versions.*
        FROM project_versions
        JOIN uploads ON uploads.id=project_versions.upload_id
        WHERE project_versions.id=?
          AND project_versions.upload_id=?
          AND uploads.status='approved'
          AND uploads.category='Projects'
    """, (version_id, upload_id)).fetchone()

    if not version:
        abort(404)

    filename = version["zip_filename"]

    # Do not allow database filenames to escape the storage directories.
    if not filename or Path(filename).name != filename:
        abort(404)

    path = FILE_FOLDER / filename
    if not path.is_file():
        path = ZIP_FOLDER / filename
    if not path.is_file():
        abort(404)

    return send_from_directory(
        path.parent,
        path.name,
        as_attachment=True,
        download_name=version["original_zip_name"],
        max_age=0
    )
