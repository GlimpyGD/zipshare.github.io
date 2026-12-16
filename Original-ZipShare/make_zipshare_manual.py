from pathlib import Path
import zipfile

# ==========================================
# ZIPSHARE MANUAL GENERATOR
# Version 1.0
# Created for ZipShare
# ==========================================

FOLDER = Path("ZipShare_Manual")
OUTPUT = Path("ZipShare_Manual_v1.0.zip")

FOLDER.mkdir(exist_ok=True)

FILES = {

"README.txt": """# ZipShare

ZipShare is a website where you import files, people can download them, rate them, or report them.
They can also view people's profiles, you can search for multiple stuff!
""",

"Getting_Started.txt": """# Welcome to ZipShare!
ZipShare is an online website where you can upload files, the admins can accept or declime your request of the downloaded file you made.

# Accounts
You can choose between Guest, Log In and Create Account.

# Explore
You can explore player's, if the player misbehaves, then they will result in a suspension!
""",

"Uploading_Files.txt": """# A guide how to upload files

# Step 1: Open ZipShare
You need to sign in, create account or be a guest, note: guest cannot upload other files, only zip files.

# Step 2: Uploading
You need to click the Upload File button (or whatever), can chose files, put it inside there.

# Step 3: Naming
You need ti name your project, add a description.

# Step 4: Waiting for moderation
If the moderator declimes, check your file carefully or the mods made a mistake, if accepted then will be shown and can be downloaded.
""",

"Profiles_and_Accounts.txt": """# Profiles and Accounts
You need to make an acc, sign in or be a guest.

# Profiles
You can add a description to your profile (if non esistente then it will be in the third patch)

# Profile Safety
Never reveal your private info to people! Bye! (It doesnt mean u cant log in]
""",

"Downloads_and_Ratings.txt": """# Downloads
 • You can download files that have been accepted by the moderators.
• Click the Download button on the file you want.
• Check the file name before downloading.

# Ratings
You can rate projects uploaded by other users.
Ratings help creators understand what people think about their projects.
 # Be fair when rating. Don't use ratings to bully other creators!
""",

"Reports_and_Community_Safety.txt": """# 🛡️ ZipShare — Reports & Community Safety
ZipShare wants to provide a safe and friendly environment for everyone!

# 1. Reporting files 🚩 (may come at third patch)
# You can report files that:
Contain harmful or inappropriate content.
Include suspicious or misleading downloads.
# Violate ZipShare rules.
Contain content uploaded without permission.

# How to report:
Find the file.
Click the Report button.
Select a reason.
Submit your report.
""",

"Rules_and_Moderation.txt": """# ZipShare rules
1. No malware
2. Respect your boundaries
3. No misleading files
4. Respect people
5. No spam
6. Follow mods

# Moderation
Breaking rules may result in:
Warning
Ban
Account Deleted

# Remember
Make the community friendly!
"""
}

# ==========================================
# WRITE ALL TEXT FILES
# ==========================================

print("\nZIPSHARE MANUAL GENERATOR")
print("=========================\n")

for filename, content in FILES.items():
    path = FOLDER / filename
    path.write_text(content, encoding="utf-8")
    print("[CREATED]", filename)

# ==========================================
# CREATE ZIP ARCHIVE
# ==========================================

with zipfile.ZipFile(
    OUTPUT,
    "w",
    compression=zipfile.ZIP_DEFLATED
) as archive:

    for filename in sorted(FILES):
        archive.write(
            FOLDER / filename,
            arcname=FOLDER.name + "/" + filename
        )

# ==========================================
# VERIFY ARCHIVE
# ==========================================

with zipfile.ZipFile(OUTPUT, "r") as archive:
    bad_file = archive.testzip()

    if bad_file:
        raise RuntimeError("ZIP verification failed: " + bad_file)

print("\n=========================")
print("ZIPSHARE MANUAL COMPLETE!")
print("=========================")
print("Version: 1.0")
print("Sections:", len(FILES))
print("Archive:", OUTPUT)
print("Folder:", FOLDER)
print("ZIP integrity: OK")
print("\nFiles inside:")
for filename in sorted(FILES):
    print(" -", filename)

print("\nAURIOS? NO. AURITERM? NO.")
print("THIS IS ZIPSHARE!")
