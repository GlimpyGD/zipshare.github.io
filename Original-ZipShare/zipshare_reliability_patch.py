from pathlib import Path
from datetime import datetime
import shutil
import sys

app = Path("app.py")

if not app.exists():
    print("ERROR: app.py not found. Run this from ~/zipshare.")
    sys.exit(1)

source = app.read_text(encoding="utf-8")

old_request = "MAX_CONTENT_LENGTH=300 * 1024 * 1024,"
old_file = "MAX_FILE_BYTES = 100 * 1024 * 1024"
main_marker = 'if __name__ == "__main__":'

if source.count(old_request) != 1:
    print("ERROR: Could not safely identify the request limit.")
    sys.exit(1)

if source.count(old_file) != 1:
    print("ERROR: Could not safely identify the file limit.")
    sys.exit(1)

if main_marker not in source:
    print("ERROR: Main startup section not found.")
    sys.exit(1)

if "@app.errorhandler(413)" in source:
    print("A 413 handler already exists. No changes made.")
    sys.exit(1)

backup = Path(
    "app.py.backup_" + datetime.now().strftime("%Y%m%d_%H%M%S")
)
shutil.copy2(app, backup)

source = source.replace(
    old_request,
    "MAX_CONTENT_LENGTH=95 * 1024 * 1024,"
)

source = source.replace(
    old_file,
    "MAX_FILE_BYTES = 90 * 1024 * 1024"
)

source = source.replace(
    "empty or larger than 100 MB.",
    "empty or larger than 90 MiB."
)

handler = '''

# ZipShare request-size protection for uploads and chat.
@app.errorhandler(413)
def handle_request_too_large(error):
    if request.path.startswith("/chat"):
        flash(
            "Chat request too large. Please shorten your message and retry.",
            "error"
        )
        return redirect(url_for("chat"))

    if request.path.startswith("/upload"):
        flash(
            "Upload request exceeds the 95 MiB request limit. "
            "Choose smaller files or upload in smaller batches.",
            "error"
        )
        return redirect(url_for("upload"))

    return "Request too large.", 413


'''

source = source.replace(main_marker, handler + main_marker, 1)

app.write_text(source, encoding="utf-8")

print("======================================")
print(" ZIPSHARE RELIABILITY PATCH INSTALLED")
print("======================================")
print("Request limit: 95 MiB")
print("Individual file limit: 90 MiB")
print("Upload 413 handling: enabled")
print("Chat 413 handling: enabled")
print("Database: untouched")
print("Moderation: untouched")
print("Backup:", backup)
