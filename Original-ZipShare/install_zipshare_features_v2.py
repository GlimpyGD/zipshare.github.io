from pathlib import Path
import shutil
import time
import sqlite3

ROOT = Path.home() / "zipshare"
APP = ROOT / "app.py"
DB = ROOT / "zipshare.db"
TEMPLATES = ROOT / "templates"

if not APP.exists() or not DB.exists():
    raise SystemExit("ZipShare files not found.")

source = APP.read_text()

if "ZIPSHARE_ADDITIVE_FEATURES_V2" in source:
    raise SystemExit("These routes are already installed.")

backup = ROOT / f"app.py.backup_{int(time.time())}"
shutil.copy2(APP, backup)

with sqlite3.connect(DB) as con:
    con.execute("""
        CREATE TABLE IF NOT EXISTS creator_follows (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            follower_id INTEGER NOT NULL,
            creator_id INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(follower_id, creator_id),
            CHECK(follower_id != creator_id)
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS project_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            upload_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            version_number INTEGER NOT NULL,
            zip_filename TEXT NOT NULL,
            original_zip_name TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            notes TEXT DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(upload_id, version_number)
        )
    """)
    con.execute("""
        CREATE INDEX IF NOT EXISTS idx_creator_follows_creator
        ON creator_follows(creator_id)
    """)
    con.execute("""
        CREATE INDEX IF NOT EXISTS idx_creator_follows_follower
        ON creator_follows(follower_id)
    """)

routes = r'''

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
'''

source += routes
APP.write_text(source)

TEMPLATES.mkdir(exist_ok=True)

(TEMPLATES / "following.html").write_text(r'''{% extends "base.html" %}
{% block title %}Following | ZipShare{% endblock %}
{% block content %}
<div class="page-heading">
  <div class="eyebrow">YOUR COMMUNITY</div>
  <h1>Creators <span class="gradient-text">you follow.</span></h1>
  <p>Discover the latest projects from creators you follow.</p>
</div>

<div class="form-card wide">
  <h2>Following</h2>
  {% if creators %}
    {% for creator in creators %}
      <p>
        <a href="{{ url_for('creator', username=creator['username']) }}">
          @{{ creator['username'] }}
        </a>
        · {{ creator['project_count'] }} projects
      </p>
    {% endfor %}
  {% else %}
    <p>You are not following any creators yet.</p>
  {% endif %}
</div>

<div class="form-card wide">
  <h2>Recent projects</h2>
  {% if projects %}
    {% for item in projects %}
      <article class="project-item">
        <h3>{{ item['title'] }}</h3>
        <p>{{ item['description'] or 'No description provided.' }}</p>
        <p class="subtle">
          By <a href="{{ url_for('creator', username=item['username']) }}">
            {{ item['username'] }}
          </a>
        </p>
        <a class="button primary"
           href="{{ url_for('download', upload_id=item['id']) }}">
          Download project
        </a>
        <a class="button"
           href="{{ url_for('zipshare_project_versions', upload_id=item['id']) }}">
          Version history
        </a>
      </article>
      <hr>
    {% endfor %}
  {% else %}
    <p>No projects from followed creators yet.</p>
  {% endif %}
</div>
{% endblock %}
''')

(TEMPLATES / "project_versions.html").write_text(r'''{% extends "base.html" %}
{% block title %}Version History | ZipShare{% endblock %}
{% block content %}
<div class="page-heading">
  <div class="eyebrow">PROJECT DETAILS</div>
  <h1>{{ item['title'] }} <span class="gradient-text">Versions.</span></h1>
  <p>Published by {{ item['username'] }}</p>
</div>

<div class="form-card wide">
  <h2>Version history</h2>
  {% for version in versions %}
    <article class="project-item">
      <h3>Version {{ version['version_number'] }}</h3>
      <p>{{ version['notes'] or 'No release notes.' }}</p>
      <p class="subtle">{{ version['created_at'] }}</p>
      <p class="subtle">{{ version['size_bytes'] }} bytes</p>
      <a class="button primary"
         href="{{ url_for('zipshare_download_project_version',
                          upload_id=item['id'],
                          version_id=version['id']) }}">
        Download this version
      </a>
    </article>
    <hr>
  {% else %}
    <p>No versions have been recorded yet.</p>
  {% endfor %}
  <a class="button" href="{{ url_for('projects_page') }}">Back to projects</a>
</div>
{% endblock %}
''')

print("Added routes and templates.")
print("Backup:", backup)
