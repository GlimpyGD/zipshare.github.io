from pathlib import Path
from datetime import datetime
import shutil
import sys

root = Path.home() / "zipshare"
app = root / "app.py"
client = root / "google_oauth_client.json"

if not app.exists():
    sys.exit("ERROR: app.py not found.")
if not client.exists():
    sys.exit("ERROR: Gmail OAuth client file not found.")

source = app.read_text()

required = [
    "def _zs_send_email(",
    "def _zs_access_token(",
    "def _zs_send_any_email(",
    "def _zs_forgot_password_new(",
    "_ZS_REDIRECT",
]

for marker in required:
    if marker not in source:
        sys.exit("ERROR: Missing expected code: " + marker)

start = source.index("def _zs_send_any_email(")
end = source.index("\n_ZS_AUTH_PAGE =", start)

replacement = '''def _zs_send_any_email(recipient, subject, body):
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
'''

updated = source[:start] + replacement + source[end:]

# Validate before touching the original file.
try:
    compile(updated, str(app), "exec")
except SyntaxError as exc:
    sys.exit(f"Syntax check failed. Original file untouched: {exc}")

backup_dir = Path.home() / "zipshare_backups"
backup_dir.mkdir(exist_ok=True)
stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
backup = backup_dir / f"app_before_gmail_repair_{stamp}.py"

shutil.copy2(app, backup)
app.write_text(updated)

print("GMAIL REPAIR INSTALLED!")
print("Backup:", backup)
print("Python syntax: OK")
print("Existing login page: preserved")
print("Existing database: untouched")
print("Existing Gmail OAuth sender: reused")
print("SMTP fallback: preserved")
print()
print("OAuth callback configured in your code:")
print("http://127.0.0.1:3000/oauth/google/callback")
