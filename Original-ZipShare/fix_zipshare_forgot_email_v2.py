from pathlib import Path
import shutil
import time

app = Path("app.py")
source = app.read_text()

start = source.find("def zs_forgot_password():")
if start < 0:
    raise SystemExit("Forgot Password function not found.")

end = source.find("\n@app.route(", start)
if end < 0:
    end = len(source)

section = source[start:end]

old = "_zs_send_email("
new = "_zs_send_any_email("

if old not in section:
    if new in section:
        raise SystemExit("Forgot Password already uses the fallback.")
    raise SystemExit("Email call not found. No changes made.")

# Locate the email call and its complete parenthesized arguments.
pos = section.index(old)
open_pos = section.index("(", pos)
depth = 0
close_pos = None

for i in range(open_pos, len(section)):
    if section[i] == "(":
        depth += 1
    elif section[i] == ")":
        depth -= 1
        if depth == 0:
            close_pos = i
            break

if close_pos is None:
    raise SystemExit("Could not safely locate email call. No changes made.")

indent = section[section.rfind("\n", 0, pos) + 1:pos]
call = section[pos:close_pos + 1].replace(old, new, 1)

replacement = (
    "sent, detail = " + call +
    "\n" + indent + "if not sent:\n" +
    indent + "    raise RuntimeError(detail)"
)

updated_section = section[:pos] + replacement + section[close_pos + 1:]
updated_source = source[:start] + updated_section + source[end:]

compile(updated_source, str(app), "exec")

backup = app.with_name(f"app.py.email_backup_{int(time.time())}")
shutil.copy2(app, backup)
app.write_text(updated_source)

print("SUCCESS: Forgot Password now uses the SMTP/Gmail fallback.")
print("Backup:", backup)
print("Syntax check: PASSED")
