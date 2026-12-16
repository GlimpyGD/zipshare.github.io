from pathlib import Path
import sqlite3
import shutil
import datetime
import sys

ROOT = Path(__file__).resolve().parent
DB = ROOT / "zipshare.db"

try:
    import app as zipshare
    QUARANTINE = Path(zipshare.QUARANTINE_FOLDER)
    PUBLISHED = Path(zipshare.FILE_FOLDER)
except Exception as e:
    print("Could not load ZipShare configuration:", e)
    sys.exit(1)

BACKUPS = ROOT / "moderation_backups"
REJECTED = ROOT / "uploads" / "rejected"

def backup(conn):
    BACKUPS.mkdir(exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    target = sqlite3.connect(str(BACKUPS / f"zipshare_{stamp}.db"))
    conn.backup(target)
    target.close()

def main():
    conn = sqlite3.connect(str(DB))
    conn.row_factory = sqlite3.Row

    while True:
        print("\n" + "=" * 38)
        print("       ZIPSHARE MODERATOR")
        print("=" * 38)

        items = conn.execute("""
            SELECT uploads.*, users.username
            FROM uploads
            JOIN users ON users.id = uploads.user_id
            WHERE uploads.status = 'quarantined'
            ORDER BY uploads.id DESC
        """).fetchall()

        if not items:
            print("\nNo pending uploads!")
            break

        for i, item in enumerate(items, 1):
            print(f"\n[{i}] {item['title']}")
            print(f"    Creator: @{item['username']}")
            print(f"    File: {item['original_zip_name']}")
            print(f"    Note: {item['scan_note']}")

        print("\n--------------------------------------")
        print("1. ACCEPT")
        print("2. DECLINE")
        print("0. EXIT")
        print("--------------------------------------")

        choice = input("Choose action: ").strip()

        if choice == "0":
            break

        if choice not in ("1", "2"):
            print("Invalid option.")
            continue

        selected = input("Enter upload number: ").strip()

        if not selected.isdigit() or not 1 <= int(selected) <= len(items):
            print("Invalid upload number.")
            continue

        item = items[int(selected) - 1]
        filename = item["zip_filename"]

        if Path(filename).name != filename:
            print("ERROR: Unsafe stored filename. No changes made.")
            continue

        source = QUARANTINE / filename

        if not source.is_file():
            print("ERROR: Quarantined file is missing.")
            continue

        action = "ACCEPT" if choice == "1" else "DECLINE"

        print(f"\nSelected: {item['title']}")
        if input(f"Confirm {action}? (yes/no): ").strip().lower() != "yes":
            print("Cancelled.")
            continue

        destination = None
        moved = False

        try:
            backup(conn)
            conn.execute("BEGIN IMMEDIATE")

            check = conn.execute(
                "SELECT status FROM uploads WHERE id=?",
                (item["id"],)
            ).fetchone()

            if not check or check["status"] != "quarantined":
                raise RuntimeError("Upload is no longer pending.")

            if choice == "1":
                PUBLISHED.mkdir(parents=True, exist_ok=True)
                destination = PUBLISHED / filename

                if destination.exists():
                    raise RuntimeError("Published filename already exists.")

                shutil.move(str(source), str(destination))
                moved = True

                conn.execute("""
                    UPDATE uploads
                    SET status='approved',
                        scan_note='Manually approved by local moderator'
                    WHERE id=?
                """, (item["id"],))

            else:
                REJECTED.mkdir(parents=True, exist_ok=True)
                destination = REJECTED / filename

                if destination.exists():
                    raise RuntimeError("Rejected filename already exists.")

                shutil.move(str(source), str(destination))
                moved = True

                conn.execute("""
                    UPDATE uploads
                    SET status='rejected',
                        scan_note='Rejected by local moderator'
                    WHERE id=?
                """, (item["id"],))

            conn.commit()
            print("\nSUCCESS:", action)
            print("Upload:", item["title"])
            print("Database backup created.")

        except Exception as e:
            conn.rollback()

            if moved and destination and destination.exists():
                try:
                    shutil.move(str(destination), str(source))
                except OSError:
                    print("WARNING: Could not restore moved file!")

            print("\nERROR:", e)
            print("Database transaction rolled back.")

    conn.close()
    print("\nZipShare Moderator closed.")

if __name__ == "__main__":
    main()
