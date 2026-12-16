from pathlib import Path
import shutil
import re
import sys

app_file = Path("app.py")
base_file = Path("templates/base.html")
admin_file = Path("templates/admin.html")

files = [app_file, base_file, admin_file]
for f in files:
    if not f.exists():
        raise SystemExit(f"Missing required file: {f}")

original = {f: f.read_text() for f in files}
app, base, admin = original[app_file], original[base_file], original[admin_file]

MARKER = "# ZIPSHARE_COMMUNITY_PATCH_V1"
if MARKER in app:
    raise SystemExit("Community patch already appears to be installed.")

def replace_once(source, old, new, label):
    count = source.count(old)
    if count != 1:
        raise RuntimeError(f"{label}: expected 1 match, found {count}. No files changed.")
    return source.replace(old, new, 1)

# Database tables
old = '''        conn.execute("""
            CREATE TABLE IF NOT EXISTS admins (
                user_id INTEGER PRIMARY KEY,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)'''

new = old + '''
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
        ")'''

app = replace_once(app, old, new, "database tables")

# Roles and permissions
old = '''def is_admin(user_id=None):
    uid = user_id if user_id is not None else session.get("user_id")
    if not uid or session.get("is_guest"):
        return False
    return get_db().execute("SELECT 1 FROM admins WHERE user_id=?", (uid,)).fetchone() is not None

@app.context_processor
def inject_globals():
    return {"is_admin": is_admin, "current_user": session.get("username")}'''

new = '''def is_admin(user_id=None):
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
    return get_db().execute("SELECT 1 FROM moderators WHERE user_id=?", (uid,)).fetchone() is not None

@app.context_processor
def inject_globals():
    return {
        "is_admin": is_admin,
        "is_moderator": is_moderator,
        "current_user": session.get("username")
    }'''

app = replace_once(app, old, new, "role functions")

old = '''def admin_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not is_admin():
            abort(403)
        return fn(*args, **kwargs)
    return wrapped'''

new = '''def admin_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not is_moderator():
            abort(403)
        return fn(*args, **kwargs)
    return wrapped'''

app = replace_once(app, old, new, "moderator access decorator")

# Community chat
old = '''@app.route("/chat")
@registered_only
def chat():
    flash("Community chat is planned for a later update.", "success")
    return redirect(url_for("index"))'''

new = r'''# ZIPSHARE_COMMUNITY_PATCH_V1
def chat_message_blocked(message):
    if has_profanity(message):
        return True

    block_file = Path("chat_blocklist.txt")
    if block_file.exists():
        terms = [
            line.strip().casefold()
            for line in block_file.read_text(errors="ignore").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        lowered = message.casefold()
        for term in terms:
            if re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", lowered):
                return True
    return False


@app.route("/chat", methods=["GET", "POST"])
@registered_only
def chat():
    import time
    from datetime import datetime

    db = get_db()

    if request.method == "POST":
        message = request.form.get("message", "").strip()

        if not message:
            flash("Write a message first.", "error")
        elif len(message) > 500:
            flash("Messages must be 500 characters or fewer.", "error")
        elif chat_message_blocked(message):
            flash("Your message was blocked by the automatic chat filter.", "error")
        else:
            now_ts = time.time()
            recent = db.execute(
                "SELECT created_ts FROM chat_messages WHERE user_id=? ORDER BY id DESC LIMIT 1",
                (session["user_id"],)
            ).fetchone()

            if recent and now_ts - recent["created_ts"] < 3:
                flash("Please wait a few seconds before sending another message.", "error")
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
        FROM chat_messages
        JOIN users ON users.id=chat_messages.user_id
        ORDER BY chat_messages.id DESC LIMIT 100
    """).fetchall()

    return render_template("chat.html", messages=list(reversed(messages)))


@app.route("/chat/report/<int:message_id>", methods=["POST"])
@registered_only
def report_chat_message(message_id):
    from datetime import datetime

    db = get_db()
    item = db.execute(
        "SELECT id,user_id FROM chat_messages WHERE id=?",
        (message_id,)
    ).fetchone()

    if not item or item["user_id"] == session["user_id"]:
        abort(404)

    reason = request.form.get("reason", "Inappropriate message").strip()[:200]
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    db.execute("""
        INSERT INTO chat_reports(message_id,reporter_id,reason,created_at)
        VALUES(?,?,?,?)
    """, (message_id, session["user_id"], reason or "Inappropriate message", now))
    db.commit()
    flash("Message reported to the moderators.", "success")
    return redirect(url_for("chat"))


@app.route("/chat/delete/<int:message_id>", methods=["POST"])
@admin_required
def delete_chat_message(message_id):
    db = get_db()
    db.execute("DELETE FROM chat_messages WHERE id=?", (message_id,))
    db.commit()
    flash("Chat message removed.", "success")
    return redirect(url_for("chat"))'''

app = replace_once(app, old, new, "chat routes")

# Add chat reports and approved uploads to moderation page
old = '''    reports = db.execute("""
        SELECT reports.*, uploads.title, users.username reporter
        FROM reports JOIN uploads ON uploads.id=reports.upload_id
        JOIN users ON users.id=reports.reporter_id
        WHERE reports.status='open' ORDER BY reports.id DESC
    """).fetchall()
    return render_template("admin.html", quarantined=quarantined, reports=reports)'''

new = '''    reports = db.execute("""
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
        "admin.html",
        quarantined=quarantined,
        reports=reports,
        chat_reports=chat_reports,
        published=published
    )'''

app = replace_once(app, old, new, "moderation page data")

# Remove suspicious already-published uploads while retaining database records.
needle = '''@app.route("/admin/report/<int:report_id>", methods=["POST"])'''

addition = '''@app.route("/admin/remove/<int:upload_id>", methods=["POST"])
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
    flash("Suspicious upload removed from Explore.", "success")
    return redirect(url_for("admin"))


@app.route("/admin/chat-report/<int:report_id>", methods=["POST"])
@admin_required
def close_chat_report(report_id):
    db = get_db()
    db.execute("UPDATE chat_reports SET status='closed' WHERE id=?", (report_id,))
    db.commit()
    flash("Chat report marked as reviewed.", "success")
    return redirect(url_for("admin"))


@app.route("/admin/report/<int:report_id>", methods=["POST"])'''

app = replace_once(app, needle, addition, "moderation actions")

# Moderator promotion command
needle = '''def make_admin(username):
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
        if not row:
            print(f"User {username!r} does not exist. Create the account first.")
            return
        conn.execute("INSERT OR IGNORE INTO admins(user_id) VALUES(?)", (row[0],))
        conn.commit()
        print(f"{username} is now a ZipShare admin.")'''

addition = needle + '''

def make_moderator(username):
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
        if not row:
            print(f"User {username!r} does not exist. Create the account first.")
            return
        conn.execute("INSERT OR IGNORE INTO moderators(user_id) VALUES(?)", (row[0],))
        conn.commit()
        print(f"{username} is now a ZipShare moderator.")'''

app = replace_once(app, needle, addition, "moderator promotion command")

old = '''    if len(sys.argv) == 3 and sys.argv[1] == "--make-admin":
        make_admin(sys.argv[2])
    else:'''

new = '''    if len(sys.argv) == 3 and sys.argv[1] == "--make-admin":
        make_admin(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--make-moderator":
        make_moderator(sys.argv[2])
    else:'''

app = replace_once(app, old, new, "command-line role option")

# Navigation
old = '''        {% if not session.get('is_guest') %}<a href="{{ url_for('library') }}">My Library</a><a href="{{ url_for('profile') }}">Profile</a>{% endif %}'''
new = '''        {% if not session.get('is_guest') %}<a href="{{ url_for('library') }}">My Library</a><a href="{{ url_for('profile') }}">Profile</a><a href="{{ url_for('chat') }}">Chat</a>{% endif %}'''
base = replace_once(base, old, new, "chat navigation")

old = '''        {% if is_admin() %}<a href="{{ url_for('admin') }}" class="admin-link">Moderation</a>{% endif %}'''
new = '''        {% if is_moderator() %}<a href="{{ url_for('admin') }}" class="admin-link">Moderation</a>{% endif %}'''
base = replace_once(base, old, new, "moderation navigation")

# Add moderation sections without removing the existing page.
admin += r"""

<h2 class="section-title spaced">Chat reports ({{ chat_reports|length }})</h2>
<div class="library-list">
{% for report in chat_reports %}
  <article class="library-item">
    <div>
      <strong>Reported by @{{ report['reporter'] }}</strong>
      <p>{{ report['message'] }}</p>
      <small>{{ report['reason'] }} · {{ report['created_at'] }}</small>
    </div>
    <form method="POST" action="{{ url_for('close_chat_report', report_id=report['id']) }}">
      <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
      <button class="button ghost small">Mark reviewed</button>
    </form>
  </article>
{% else %}
  <p class="subtle">No open chat reports.</p>
{% endfor %}
</div>

<h2 class="section-title spaced">Published uploads ({{ published|length }})</h2>
<div class="library-list">
{% for item in published %}
  <article class="library-item">
    <div>
      <strong>{{ item['title'] }}</strong>
      <p>@{{ item['username'] }} · {{ item['original_zip_name'] }}</p>
      <span class="status approved">PUBLISHED</span>
    </div>
    <form method="POST" action="{{ url_for('moderator_remove_upload', upload_id=item['id']) }}"
          onsubmit="return confirm('Remove this upload from Explore?')">
      <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
      <button class="button danger small">Remove suspicious upload</button>
    </form>
  </article>
{% else %}
  <p class="subtle">No published uploads.</p>
{% endfor %}
</div>
"""

# Create chat page and optional word/phrase blocklist.
chat_template = r'''{% extends "base.html" %}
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
    <label for="message">Your message</label>
    <textarea id="message" name="message" maxlength="500" required
      placeholder="Say something friendly..." rows="3"></textarea>
    <button class="button primary" type="submit">Send message</button>
  </form>
</section>

<h2 class="section-title spaced">Latest messages</h2>
<div class="library-list">
{% for item in messages %}
  <article class="library-item">
    <div>
      <strong>@{{ item['username'] }}</strong>
      <small>{{ item['created_at'] }}</small>
      <p>{{ item['message'] }}</p>
    </div>
    {% if is_moderator() %}
      <form method="POST" action="{{ url_for('delete_chat_message', message_id=item['id']) }}">
        <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
        <button class="button danger small">Remove</button>
      </form>
    {% elif item['user_id'] != session.get('user_id') %}
      <form method="POST" action="{{ url_for('report_chat_message', message_id=item['id']) }}">
        <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
        <input type="hidden" name="reason" value="Inappropriate or disturbing message">
        <button class="button ghost small">Report</button>
      </form>
    {% endif %}
  </article>
{% else %}
  <p class="subtle">No messages yet. Start the conversation!</p>
{% endfor %}
</div>
{% endblock %}
'''

# Validate Python before touching project files.
compile(app, "app.py", "exec")

# Backups and writes, with rollback if a write fails.
backups = {
    app_file: Path("app.py.community-backup"),
    base_file: Path("templates/base.html.community-backup"),
    admin_file: Path("templates/admin.html.community-backup"),
}
chat_file = Path("templates/chat.html")
old_chat = chat_file.read_text() if chat_file.exists() else None

for source, backup in backups.items():
    shutil.copy2(source, backup)

try:
    app_file.write_text(app)
    base_file.write_text(base)
    admin_file.write_text(admin)
    chat_file.write_text(chat_template)
    Path("chat_blocklist.txt").touch(exist_ok=True)
    compile(app_file.read_text(), "app.py", "exec")
except Exception:
    for source, backup in backups.items():
        shutil.copy2(backup, source)
    if old_chat is None:
        chat_file.unlink(missing_ok=True)
    else:
        chat_file.write_text(old_chat)
    raise

print("SUCCESS: ZipShare community chat and moderator system installed.")
print("Backups saved as *.community-backup")
print("Next: run python app.py --make-moderator test")
