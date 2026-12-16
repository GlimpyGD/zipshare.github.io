
import zipfile
import re
import io
from pathlib import Path
from PIL import Image

print("==============================")
print("       PSMulti GIF MAKER")
print("==============================")

zip_path = input("ZIP file path: ").strip()
fps = float(input("Choose FPS: "))

if fps <= 0 or fps > 60:
    raise ValueError("FPS must be between 0 and 60.")

if not Path(zip_path).is_file():
    raise FileNotFoundError("ZIP file not found!")

frames = []

def natural_sort(name):
    return [int(x) if x.isdigit() else x.lower()
            for x in re.split(r"(\d+)", name)]

with zipfile.ZipFile(zip_path) as archive:
    files = [
        f for f in archive.namelist()
        if f.lower().endswith(".png")
        and not f.endswith("/")
    ]

    files.sort(key=natural_sort)

    for file in files:
        data = archive.read(file)
        img = Image.open(io.BytesIO(data)).convert("RGB")
        frames.append(img)

if not frames:
    raise ValueError("No PNG frames found!")

# Prepare Android Downloads folder
downloads = Path.home() / "storage" / "downloads"
downloads.mkdir(parents=True, exist_ok=True)

output = downloads / "PSMulti.gif"

# Convert using selected FPS
frames[0].save(
    output,
    save_all=True,
    append_images=frames[1:],
    duration=round(1000 / fps),
    loop=0,
    optimize=False
)

print("==============================")
print("       CONVERSION DONE!")
print("==============================")
print("Frames:", len(frames))
print("FPS:", fps)
print("Saved:", output)

