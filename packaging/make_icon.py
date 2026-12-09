"""Draw the app icon (a page passing a scan line) and write packaging/ScanStation.icns."""
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
S = 1024
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((100, 100, 924, 924), radius=185, fill=(47, 111, 79))          # tile
d.rounded_rectangle((300, 190, 724, 760), radius=28, fill=(255, 255, 255))          # page
for i, y in enumerate(range(280, 700, 62)):                                         # text
    d.rounded_rectangle((360, y, 664 - (110 if i % 3 == 2 else 0), y + 24), radius=12,
                        fill=(196, 205, 199))
d.rounded_rectangle((210, 560, 814, 600), radius=20, fill=(255, 205, 64))           # scan line
d.rounded_rectangle((250, 780, 774, 836), radius=28, fill=(28, 70, 49))             # slot

iconset = HERE / "ScanStation.iconset"
shutil.rmtree(iconset, ignore_errors=True)
iconset.mkdir()
for size in (16, 32, 128, 256, 512):
    img.resize((size, size), Image.LANCZOS).save(iconset / f"icon_{size}x{size}.png")
    img.resize((size * 2, size * 2), Image.LANCZOS).save(iconset / f"icon_{size}x{size}@2x.png")
subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(HERE / "ScanStation.icns")], check=True)
shutil.rmtree(iconset)
img.save(HERE / "icon.png")
