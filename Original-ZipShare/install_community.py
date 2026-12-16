from pathlib import Path
import shutil
import sqlite3
import re
import sys
import time
from datetime import datetime

ROOT = Path(__file__).resolve().parent
APP = ROOT / "app.py"
BASE = ROOT / "templates/base.html"
ADMIN = ROOT / "templates/admin.html"
CHAT = ROOT / "templates/chat.html"

for path in (APP, BASE, ADMIN):
    if not path.exists():
        raise SystemExit("Missing required file: " + str(path))

app = APP.read_text()
base = BASE.read_text()
admin = ADMIN.read_text()

if "ZIPSHARE_COMMUNITY_INSTALLED" in app:
    raise SystemExit("Community installer is already installed.")

# Verify compatibility before modifying anything.
required = [
    "def init_db():",
    "def is_admin(",
    "def admin_required(",
    "def registered_only(",
    "def has_profanity(",
    "def get_db(",
    "@app.route(\"/chat\")",
    "def admin():",
    'if len(sys.argv) == 3 and sys.argv[1] == "--make-admin":',
]
for marker in required:
    if marker not in app:
        raise SystemExit("Compatibility check failed: " + marker)

# Create backups.
backups = {
    APP: ROOT / "app.py.community-backup",
    BASE: ROOT / "templates/base.html.community-backup",
    ADMIN: ROOT / "templates/admin.html.community-backup",
}
for source, backup in backups.items():
    if not backup.exists():
        shutil.copy2(source, backup)

# Add database tables before init_db commits.
marker = '''        guest = conn.execute("SELECT id FROM users WHERE username='Guest'").fetchone()'''
db_add = '''        conn.execute("""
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
'''
if app.count(marker) != 1:
    raise SystemExit("Could not safely locate database migration point.")
app = app.replace(marker, db_add + marker, 1)

# Add moderator role.
old = '''def is_admin(user_id=None):
    uid = user_id if user_id is not None else session.get("user_id")
    if not uid or session.get("is_guest"):
        return False
    return get_db().execute("SELECT 1 FROM admins WHERE user_id=?", (uid,)).fetchone() is not None'''
new = old + '''

def is_moderator(user_id=None):
    uid = user_id if user_id is not None else session.get("user_id")
    if not uid or session.get("is_guest"):
        return False
    if is_admin(uid):
        return True
    return get_db().execute(
        "SELECT 1 FROM moderators WHERE user_id=?", (uid,)
    ).fetchone() is not None
'''
if app.count(old) != 1:
    raise SystemExit("Could not safely locate is_admin.")
app = app.replace(old, new, 1)

old = '''        if not is_admin():
            abort(403)'''
if app.count(old) != 1:
    raise SystemExit("Could not safely locate admin permission check.")
app = app.replace(old, '''        if not is_moderator():
            abort(403)''', 1)

# Update context processor.
old = '''return {"is_admin": is_admin, "current_user": session.get("username")}'''
if app.count(old) != 1:
    raise SystemExit("Could not locate template context processor.")
app = app.replace(
    old,
    '''return {"is_admin": is_admin, "is_moderator": is_moderator,
                "current_user": session.get("username")}''',
    1
)

# Replace the placeholder chat route.
placeholder = '''@app.route("/chat")
@registered_only
def chat():
    flash("Community chat is planned for a later update.", "success")
    return redirect(url_for("index"))'''

routes = r'''
# ZIPSHARE_COMMUNITY_INSTALLED

def chat_message_blocked(message):
    if has_profanity(message):
        return True
    block_file = ROOT / "chat_blocklist.txt"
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
            now_ts = time.time()
            previous = db.execute(
                "SELECT created_ts FROM chat_messages WHERE user_id=? ORDER BY id DESC LIMIT 1",
                (session["user_id"],)
            ).fetchone()
            if previous and now_ts - previous["created_ts"] < 3:
                flash("Please wait before sending another message.", "error")
            else:
                now = datetime.now().astimezone().isoformat(timespec="seconds")
                db.execute(
                    "INSERT INTO chat_messages(user_id,message,created_at,created_ts) VALUES(?,?,?,?)",
                    (session["user_id"], message, now, now_ts)
                )
                db.commit()
                return redirect(url_for("chat"))

    messages = db.execute("""
        SELECT chat_messages.*, users.username
        FROM chat_messages JOIN users ON users.id=chat_messages.user_id
        ORDER BY chat_messages.id DESC LIMIT 100
    """).fetchall()
    return render_template("chat.html", messages=list(reversed(messages)))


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
'''
if app.count(placeholder) != 1:
    raise SystemExit("Could not safely locate the existing chat placeholder.")
app = app.replace(placeholder, routes, 1)

# Add moderation reports and published-upload controls to dashboard.
admin += r"""

<h2 class="section-title spaced">Chat reports ({{ chat_reports|length }})</h2>
<div class="library-list">
{% for report in chat_reports %}
<article class="library-item">
  <div><strong>Reported by @{{ report['reporter'] }}</strong>
    <p>{{ report['message'] }}</p><small>{{ report['reason'] }}</small>
  </div>
  <form method="POST" action="{{ url_for('close_chat_report', report_id=report['id']) }}">
    <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
    <button class="button ghost small">Mark reviewed</button>
  </form>
</article>
{% else %}<p class="subtle">No open chat reports.</p>{% endfor %}
</div>

<h2 class="section-title spaced">Published uploads ({{ published|length }})</h2>
<div class="library-list">
{% for item in published %}
<article class="library-item">
  <div><strong>{{ item['title'] }}</strong><p>@{{ item['username'] }} · {{ item['original_zip_name'] }}</p></div>
  <form method="POST" action="{{ url_for('moderator_remove_upload', upload_id=item['id']) }}">
    <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
    <button class="button danger small">Remove upload</button>
  </form>
</article>
{% else %}<p class="subtle">No published uploads.</p>{% endfor %}
</div>
"""

# Add dashboard query data.
old = '''    return render_template("admin.html", quarantined=quarantined, reports=reports)'''
new = '''    chat_reports = db.execute("""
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
    )'''
if app.count(old) != 1:
    raise SystemExit("Could not locate admin dashboard return.")
app = app.replace(old, new, 1)

# Add CLI command for promoting moderators.
old = '''    if len(sys.argv) == 3 and sys.argv[1] == "--make-admin":
        make_admin(sys.argv[2])
    else:'''
new = '''    if len(sys.argv) == 3 and sys.argv[1] == "--make-admin":
        make_admin(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--make-moderator":
        make_moderator(sys.argv[2])
    else:'''
if app.count(old) != 1:
    raise SystemExit("Could not locate command-line admin promotion.")
app = app.replace(old, new, 1)

# Add navigation links.
old = '''        {% if not session.get('is_guest') %}<a href="{{ url_for('library') }}">My Library</a><a href="{{ url_for('profile') }}">Profile</a>{% endif %}'''
new = '''        {% if not session.get('is_guest') %}<a href="{{ url_for('library') }}">My Library</a><a href="{{ url_for('profile') }}">Profile</a><a href="{{ url_for('chat') }}">Chat</a>{% endif %}'''
if base.count(old) != 1:
    raise SystemExit("Could not locate navigation links.")
base = base.replace(old, new, 1)

old = '''        {% if is_admin() %}<a href="{{ url_for('admin') }}" class="admin-link">Moderation</a>{% endif %}'''
new = '''        {% if is_moderator() %}<a href="{{ url_for('admin') }}" class="admin-link">Moderation</a>{% endif %}'''
if base.count(old) != 1:
    raise SystemExit("Could not locate moderation navigation.")
base = base.replace(old, new, 1)

chat_html = r'''{% extends "base.html" %}
{% block title %}Community Chat{% endblock %}
{% block content %}
<div class="page-heading">
  <div class="eyebrow">ZIPSHARE COMMUNITY</div>
  <h1>Community <span class="gradient-text">chat.</span></h1>
  <p>Keep it friendly and respectful. Messages are automatically filtered.</p>
</div>
<section class="card">
<form method="POST" action="{{ url_for('chat') }}">
<input type="hidden" name="_csrf" value="{{ csrf_token() }}">
<textarea name="message" maxlength="500" required rows="3" placeholder="Write a message..."></textarea>
<button class="button primary">Send message</button>
</form>
</section>
<h2 class="section-title spaced">Latest messages</h2>
<div class="library-list">
{% for item in messages %}
<article class="library-item">
<div><strong>@{{ item['username'] }}</strong><small>{{ item['created_at'] }}</small><p>{{ item['message'] }}</p></div>
{% if is_moderator() %}
<form method="POST" action="{{ url_for('delete_chat_message', message_id=item['id']) }}">
<input type="hidden" name="_csrf" value="{{ csrf_token() }}"><button class="button danger small">Remove</button>
</form>
{% elif item['user_id'] != session.get('user_id') %}
<form method="POST" action="{{ url_for('report_chat_message', message_id=item['id']) }}">
<input type="hidden" name="_csrf" value="{{ csrf_token() }}"><button class="button ghost small">Report</button>
</form>
{% endif %}
</article>
{% else %}<p class="subtle">No messages yet.</p>{% endfor %}
</div>
{% endblock %}
'''

# Validate Python before any project file is replaced.
compile(app, "app.py", "exec")

# Preserve prior chat page, if any.
old_chat = CHAT.read_text() if CHAT.exists() else None
try:
    APP.write_text(app)
    BASE.write_text(base)
    ADMIN.write_text(admin)
    CHAT.write_text(chat_html)
    (ROOT / "chat_blocklist.txt").touch(exist_ok=True)
    compile(APP.read_text(), "app.py", "exec")
except Exception:
    for source, backup in backups.items():
        shutil.copy2(backup, source)
    if old_chat is None:
        CHAT.unlink(missing_ok=True)
    else:
        CHAT.write_text(old_chat)
    raise

print("COMMUNITY UPDATE INSTALLED.")
print("Backups created. Existing users and uploads preserved.")
print("Next, promote moderators with the commands below.")
