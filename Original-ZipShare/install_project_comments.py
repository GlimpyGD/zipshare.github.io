from pathlib import Path
import sqlite3
import shutil
import time

ROOT = Path.home() / "zipshare"
APP = ROOT / "app.py"
DB = ROOT / "zipshare.db"
TEMPLATE = ROOT / "templates" / "projects.html"

if not all(p.exists() for p in (APP, DB, TEMPLATE)):
    raise SystemExit("Required ZipShare files missing. Nothing changed.")

source = APP.read_text()
html = TEMPLATE.read_text()

MARKER = "# ZIPSHARE_PROJECT_COMMENTS_V1"
HTML_MARKER = "<!-- ZIPSHARE_PROJECT_COMMENTS_V1 -->"

if MARKER in source or HTML_MARKER in html:
    raise SystemExit("Comments patch already installed. Nothing changed.")

main_marker = 'if __name__ == "__main__":'
if main_marker not in source:
    raise SystemExit("Could not locate app startup section. Nothing changed.")

if "</article>" not in html or '<article class="project-item">' not in html:
    raise SystemExit("Unexpected projects.html structure. Nothing changed.")

stamp = str(int(time.time()))
app_backup = ROOT / f"app.py.comments_backup_{stamp}"
html_backup = ROOT / f"projects.html.comments_backup_{stamp}"
db_backup = ROOT / f"zipshare.db.comments_backup_{stamp}"

shutil.copy2(APP, app_backup)
shutil.copy2(TEMPLATE, html_backup)

# Use SQLite's backup API for a consistent database backup.
with sqlite3.connect(DB) as original:
    with sqlite3.connect(db_backup) as backup:
        original.backup(backup)

routes = r'''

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
'''

new_source = source.replace(main_marker, routes + "\n" + main_marker, 1)
new_html = html.replace(
    '<article class="project-item">',
    '<article class="project-item" id="project-{{ item[\'id\'] }}">',
    1
)

comment_section = r'''
        <!-- ZIPSHARE_PROJECT_COMMENTS_V1 -->
        <section class="project-comments">
          {% set project_comments = zipshare_project_comments(item['id']) %}
          <h3>Comments ({{ project_comments|length }})</h3>

          {% if session.get('user_id') and not session.get('is_guest') %}
          <form method="POST"
                action="{{ url_for('zipshare_add_project_comment', upload_id=item['id']) }}">
            <input type="hidden" name="_csrf" value="{{ csrf_token() }}">
            <textarea name="comment" maxlength="1000" required
                      placeholder="Write a comment..."
                      rows="3"></textarea>
            <button class="button primary" type="submit">Post comment</button>
          </form>
          {% else %}
          <p class="subtle">Log in with a registered account to comment.</p>
          {% endif %}

          {% for comment in project_comments %}
          <div class="project-comment">
            <p><strong>{{ comment['username'] }}</strong></p>
            <p>{{ comment['comment'] }}</p>
            <p class="subtle">{{ comment['created_at'] }}</p>
          </div>
          {% else %}
          <p class="subtle">No comments yet. Start the conversation!</p>
          {% endfor %}
        </section>
'''

new_html = new_html.replace("</article>", comment_section + "\n        </article>", 1)

# Validate Python before changing the app file.
compile(new_source, str(APP), "exec")

try:
    with sqlite3.connect(DB) as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS project_comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                upload_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                comment TEXT NOT NULL,
                created_at TEXT NOT NULL,
                created_ts REAL NOT NULL
            )
        """)
        con.execute("""
            CREATE INDEX IF NOT EXISTS idx_project_comments_upload
            ON project_comments(upload_id, id)
        """)
        con.execute("""
            CREATE INDEX IF NOT EXISTS idx_project_comments_user_time
            ON project_comments(user_id, created_ts)
        """)

    APP.write_text(new_source)
    TEMPLATE.write_text(new_html)

    compile(APP.read_text(), str(APP), "exec")

except Exception:
    APP.write_text(source)
    TEMPLATE.write_text(html)
    with sqlite3.connect(db_backup) as backup:
        with sqlite3.connect(DB) as original:
            backup.backup(original)
    raise

print("SUCCESS: Project Comments installed!")
print("App backup:", app_backup)
print("Template backup:", html_backup)
print("Database backup:", db_backup)
print("Python syntax check: PASSED")
