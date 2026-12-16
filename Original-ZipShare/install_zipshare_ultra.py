from pathlib import Path
from datetime import datetime, timezone, timedelta
import sqlite3
import shutil
import sys
import py_compile

ROOT = Path(__file__).resolve().parent
APP = ROOT / "app.py"
TEMPLATES = ROOT / "templates"
BACKUPS = ROOT / "admin_system_backups"

OWNER_IDS = {
    4: "AuriCuki1",
    5: "auricuki1",
    2: "test",
}

def stop(message):
    print("\nINSTALLATION STOPPED:", message)
    sys.exit(1)

if not APP.exists():
    stop("app.py was not found. Run this from ~/zipshare.")

if not (ROOT / "zipshare.db").exists():
    stop("zipshare.db was not found. Your database was not changed.")

for filename in ("admin.html", "creator.html", "base.html"):
    if not (TEMPLATES / filename).exists():
        stop("Missing template: " + filename)

print("ZIPSHARE ULTRA INSTALLER")
print("========================")

# --------------------------------------------------
# 1. BACKUP
# --------------------------------------------------

stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
backup = BACKUPS / stamp
backup.mkdir(parents=True, exist_ok=True)

for filename in ("app.py",):
    shutil.copy2(ROOT / filename, backup / filename)

for filename in ("admin.html", "creator.html", "base.html"):
    shutil.copy2(TEMPLATES / filename, backup / filename)

source_db = sqlite3.connect(str(ROOT / "zipshare.db"))
backup_db = sqlite3.connect(str(backup / "zipshare.db"))
source_db.backup(backup_db)
backup_db.close()
source_db.close()

print("[OK] Project and database backed up:", backup)

# --------------------------------------------------
# 2. CHECK OWNER ACCOUNTS
# --------------------------------------------------

conn = sqlite3.connect(str(ROOT / "zipshare.db"))
conn.row_factory = sqlite3.Row

for uid, expected_name in OWNER_IDS.items():
    row = conn.execute(
        "SELECT id, username FROM users WHERE id=?", (uid,)
    ).fetchone()

    if not row or row["username"].casefold() != expected_name.casefold():
        conn.close()
        stop(
            "Owner account verification failed for ID "
            + str(uid) + ". No owner permissions were assigned."
        )

conn.close()
print("[OK] All three owner accounts verified.")

# --------------------------------------------------
# 3. ACCOUNT MODERATION SYSTEM
# --------------------------------------------------

ADMIN_CODE = r'''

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

'''

# --------------------------------------------------
# 4. PATCH APP.PY SAFELY
# --------------------------------------------------

app_text = APP.read_text(encoding="utf-8")

if "ZIPSHARE ULTRA ACCOUNT MODERATION SYSTEM" in app_text:
    stop("The account moderation system already appears installed.")

marker = 'if __name__ == "__main__":'

if marker not in app_text:
    stop("Could not locate the application startup section.")

# Add the system before the startup block.
app_text = app_text.replace(
    marker,
    ADMIN_CODE + "\n\n" + marker,
    1
)

# Seed owner accounts immediately after the existing init_db call.
old_startup = "    init_db()\n"
new_startup = "    init_db()\n    ensure_account_moderation_db()\n"

if old_startup not in app_text:
    stop("Could not locate init_db() in startup section.")

app_text = app_text.replace(old_startup, new_startup, 1)

APP.write_text(app_text, encoding="utf-8")

print("[OK] Account moderation routes installed.")

# --------------------------------------------------
# 5. ADD PROFILE MODERATION CONTROLS
# --------------------------------------------------

creator_path = TEMPLATES / "creator.html"
creator = creator_path.read_text(encoding="utf-8")

creator_panel = r'''
{% if is_admin() and session.get('user_id') != creator['id'] and not is_protected_owner(creator['id']) %}
<section class="form-card wide spaced">
  <h2>🔐 Account moderation</h2>
  <p>Manage this creator's account.</p>

  <form method="POST" action="{{ url_for('account_moderation_action', user_id=creator['id']) }}">
    <input type="hidden" name="_csrf" value="{{ csrf_token() }}">

    <label>Action</label>
    <select name="action" required>
      <option value="warn">Issue warning</option>
      <option value="suspend">Suspend account</option>
      <option value="ban">Ban account</option>
      <option value="delete">Disable account</option>
      {% if is_owner_admin() %}
      <option value="promote">Grant administrator</option>
      <option value="revoke_admin">Revoke administrator</option>
      {% endif %}
      <option value="unban">Remove ban</option>
      <option value="unsuspend">Remove suspension</option>
    </select>

    <label>Duration</label>
    <select name="duration">
      <option value="1h">1 hour</option>
      <option value="1d">1 day</option>
      <option value="7d" selected>7 days</option>
      <option value="30d">30 days</option>
      <option value="90d">90 days</option>
      <option value="permanent">Permanent</option>
    </select>

    <label>Reason</label>
    <textarea name="reason" maxlength="300" rows="3"
      placeholder="Explain the moderation decision..."></textarea>

    <button class="button danger full" type="submit"
      onclick="return confirm('Apply this account action?')">
      Apply moderation action
    </button>
  </form>

  <a class="button ghost full spaced"
     href="{{ url_for('account_moderation_history', user_id=creator['id']) }}">
    View moderation history
  </a>
</section>
{% endif %}
'''

if "Account moderation" not in creator:
    if "{% endblock %}" not in creator:
        stop("Could not find creator template endblock.")
    creator = creator.replace(
        "{% endblock %}",
        creator_panel + "\n{% endblock %}",
        1
    )
    creator_path.write_text(creator, encoding="utf-8")

print("[OK] Creator profile controls added.")

# --------------------------------------------------
# 6. ADD ADMIN NAVIGATION
# --------------------------------------------------

base_path = TEMPLATES / "base.html"
base = base_path.read_text(encoding="utf-8")

nav_item = '''
        {% if is_owner_admin() %}
        <a href="{{ url_for('admin_users') }}" class="admin-link">User Management</a>
        {% endif %}
'''

if "User Management" not in base:
    anchor = '        {% if is_moderator() %}'
    if anchor not in base:
        stop("Could not locate navigation moderation link.")
    base = base.replace(anchor, nav_item + anchor, 1)
    base_path.write_text(base, encoding="utf-8")

print("[OK] Owner navigation added.")

# --------------------------------------------------
# 7. ADD USER MANAGEMENT PAGE
# --------------------------------------------------

users_template = r'''{% extends "base.html" %}
{% block title %}User Management{% endblock %}
{% block content %}

<div class="page-heading">
  <div class="eyebrow">ZIPSHARE OWNER CONTROL</div>
  <h1>User <span class="gradient-text">Management.</span></h1>
  <p>Review accounts and manage community permissions.</p>
</div>

<div class="library-list">
{% for user in users %}
<article class="library-item">
  <div>
    <strong>@{{ user['username'] }}</strong>
    <p>Account ID: {{ user['id'] }}</p>
    <span class="status">{{ user['account_status']|upper }}</span>

    {% if user['is_owner'] %}
      <p>Protected owner administrator</p>
    {% elif user['is_admin'] %}
      <p>Administrator</p>
    {% endif %}

    {% if user['reason'] %}
      <small>{{ user['reason'] }}</small>
    {% endif %}
  </div>

  <div class="admin-actions">
    <a class="button ghost small"
       href="{{ url_for('creator', username=user['username']) }}">
       Profile
    </a>
    <a class="button ghost small"
       href="{{ url_for('account_moderation_history', user_id=user['id']) }}">
       History
    </a>
  </div>

  {% if not user['is_owner'] and user['id'] != session.get('user_id') %}
  <form method="POST"
        action="{{ url_for('account_moderation_action', user_id=user['id']) }}"
        onsubmit="return confirm('Apply this action to @{{ user['username'] }}?')">

    <input type="hidden" name="_csrf" value="{{ csrf_token() }}">

    <label>Moderation action</label>
    <select name="action">
      <option value="warn">Warning</option>
      <option value="suspend">Suspend</option>
      <option value="ban">Ban</option>
      <option value="delete">Disable account</option>
      {% if is_owner_admin() %}
      <option value="promote">Grant administrator</option>
      <option value="revoke_admin">Revoke administrator</option>
      {% endif %}
      <option value="unban">Remove ban</option>
      <option value="unsuspend">Remove suspension</option>
    </select>

    <label>Duration</label>
    <select name="duration">
      <option value="1h">1 hour</option>
      <option value="1d">1 day</option>
      <option value="7d" selected>7 days</option>
      <option value="30d">30 days</option>
      <option value="90d">90 days</option>
      <option value="permanent">Permanent</option>
    </select>

    <label>Reason</label>
    <input name="reason" maxlength="300"
           placeholder="Reason for action">

    <button class="button danger small" type="submit">
      Apply
    </button>
  </form>
  {% endif %}
</article>
{% else %}
<p>No accounts found.</p>
{% endfor %}
</div>

{% endblock %}
'''

(TEMPLATES / "admin_users.html").write_text(
    users_template, encoding="utf-8"
)

# --------------------------------------------------
# 8. MODERATION HISTORY PAGE
# --------------------------------------------------

history_template = r'''{% extends "base.html" %}
{% block title %}Moderation History{% endblock %}
{% block content %}

<div class="page-heading">
  <div class="eyebrow">ACCOUNT RECORDS</div>
  <h1>Moderation <span class="gradient-text">History.</span></h1>
  <p>@{{ target['username'] }}</p>
</div>

<div class="library-list">
{% for event in events %}
<article class="library-item">
  <div>
    <strong>{{ event['action']|upper }}</strong>
    <p>By @{{ event['actor_name'] }}</p>
    <small>{{ event['created_at'] }}</small>
    {% if event['reason'] %}
      <p>{{ event['reason'] }}</p>
    {% endif %}
    {% if event['expires_at'] %}
      <small>Expires: {{ event['expires_at'] }}</small>
    {% else %}
      <small>No expiration recorded</small>
    {% endif %}
  </div>
</article>
{% else %}
<p>No moderation history.</p>
{% endfor %}
</div>

<a class="button ghost spaced" href="{{ url_for('admin_users') }}">
  Back to user management
</a>

{% endblock %}
'''

(TEMPLATES / "admin_history.html").write_text(
    history_template, encoding="utf-8"
)

# --------------------------------------------------
# 9. ADD LINK TO EXISTING ADMIN CENTER
# --------------------------------------------------

admin_path = TEMPLATES / "admin.html"
admin = admin_path.read_text(encoding="utf-8")

admin_link = '''
{% if is_admin() %}
<div class="form-card wide spaced">
  <h2>Account administration</h2>
  <p>Manage user accounts, restrictions and administrator roles.</p>
  <a class="button primary"
     href="{{ url_for('admin_users') }}">Open User Management</a>
</div>
{% endif %}
'''

if "Open User Management" not in admin:
    admin = admin.replace(
        "{% endblock %}",
        admin_link + "\n{% endblock %}",
        1
    )
    admin_path.write_text(admin, encoding="utf-8")

print("[OK] Admin center extended.")

# --------------------------------------------------
# 10. VALIDATE PYTHON
# --------------------------------------------------

try:
    py_compile.compile(str(APP), doraise=True)
except Exception as error:
    print("\n[ERROR] Python validation failed:", error)
    print("Restoring original app.py and templates...")

    shutil.copy2(backup / "app.py", APP)

    for filename in ("admin.html", "creator.html", "base.html"):
        shutil.copy2(backup / filename, TEMPLATES / filename)

    for filename in ("admin_users.html", "admin_history.html"):
        path = TEMPLATES / filename
        if path.exists():
            path.unlink()

    stop("Installation rolled back. Database backup remains available.")

print("[OK] app.py passed Python compilation.")

# --------------------------------------------------
# 11. MIGRATE AND VERIFY DATABASE
# --------------------------------------------------

try:
    import app as zipshare
    zipshare.init_db()
    zipshare.ensure_account_moderation_db()

    with sqlite3.connect(str(ROOT / "zipshare.db")) as conn:
        owner_count = conn.execute(
            "SELECT COUNT(*) FROM owner_admins"
        ).fetchone()[0]

        if owner_count != 3:
            raise RuntimeError("Expected exactly three protected owners.")

        print("[OK] Protected owner accounts:", owner_count)

except Exception as error:
    print("\n[ERROR] Database migration failed:", error)
    print("Your original database backup is at:", backup)
    stop("Do not start the website until this issue is checked.")

print()
print("======================================")
print(" ZIPSHARE ULTRA INSTALLATION COMPLETE")
print("======================================")
print("Protected owners:")
for uid, username in OWNER_IDS.items():
    print(" -", username, "(ID", uid, ")")
print()
print("New pages:")
print(" /admin/users")
print(" /admin/user/<id>/history")
print()
print("Backup:", backup)
print("Starting ZipShare...")
print()

