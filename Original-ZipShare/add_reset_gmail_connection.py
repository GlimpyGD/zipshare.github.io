from pathlib import Path
import shutil
import time

app = Path("app.py")
source = app.read_text()

if "def zs_reset_gmail_connection():" in source:
    raise SystemExit("Connection route already exists. No changes made.")

marker = '\n@app.route("/news")'
if marker not in source:
    raise SystemExit("Could not locate insertion point. No changes made.")

route = '''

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

'''

updated = source.replace(marker, route + marker, 1)
compile(updated, str(app), "exec")

backup = app.with_name(f"app.py.gmail_route_backup_{int(time.time())}")
shutil.copy2(app, backup)
app.write_text(updated)

print("SUCCESS: Protected Gmail connection route added.")
print("Backup:", backup)
print("Syntax check: PASSED")
