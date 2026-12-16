from pathlib import Path
import shutil
import time

app = Path("app.py")
source = app.read_text()

old = '''                _zs_send_email(
                    user["email"],
                    "Reset your ZipShare password",
                    "Hello!\\n\\nWe received a request to reset your ZipShare password.\\n\\n"
                    "Use this link within 30 minutes:\\n" + link +
                    "\\n\\nIf you did not request this, you can ignore this email."
                )'''

new = '''                sent, detail = _zs_send_any_email(
                    user["email"],
                    "Reset your ZipShare password",
                    "Hello!\\n\\nWe received a request to reset your ZipShare password.\\n\\n"
                    "Use this link within 30 minutes:\\n" + link +
                    "\\n\\nIf you did not request this, you can ignore this email."
                )
                if not sent:
                    raise RuntimeError(detail)'''

if old not in source:
    raise SystemExit("Expected email call not found. No changes made.")

backup = app.with_name(f"app.py.email_backup_{int(time.time())}")
shutil.copy2(app, backup)

updated = source.replace(old, new, 1)
compile(updated, str(app), "exec")
app.write_text(updated)

print("SUCCESS: Forgot Password now uses SMTP + Gmail OAuth fallback.")
print("Backup:", backup)
print("Python syntax: OK")
