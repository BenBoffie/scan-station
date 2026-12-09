#!/usr/bin/env python3
"""Stand-in for scanimage that makes A4 300 dpi test pages, for working without a scanner.

Use: SCANSTATION_SCANIMAGE=tools/fake_scanimage.py SCANSTATION_DATA=/tmp/scan-test python app.py

FAKE_DEVICES picks the scanners it pretends to be, comma separated, from the option lists in
tools/sane_samples: canon_dr (the default), fujitsu, epson_flatbed. Like the real scanimage,
it lists them with -L, prints their options with -A, and refuses options a scanner lacks.
FAKE_KINDS picks the pages (text, bleed, oneline, blank), comma separated, in feed order.
"""
import os
import random
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEVICES = {
    "canon_dr": ("canon_dr:libusb:001:099", "CANON DR-C125 scanner"),
    "fujitsu": ("fujitsu:fi-6130dj:12345", "FUJITSU fi-6130dj scanner"),
    "epson_flatbed": ("epson2:libusb:002:004", "Epson PID 0x0131 flatbed scanner"),
}
args = sys.argv[1:]
chosen = [d.strip() for d in os.environ.get("FAKE_DEVICES", "canon_dr").split(",") if d.strip()]

if "-L" in args:
    for key in chosen:
        name, desc = DEVICES[key]
        print(f"device `{name}' is a {desc}")
    sys.exit()

device = args[args.index("-d") + 1] if "-d" in args else DEVICES[chosen[0]][0]
key = next((k for k, (name, _) in DEVICES.items() if name == device), None)
if key is None or key not in chosen:
    print(f"scanimage: open of device {device} failed: Invalid argument", file=sys.stderr)
    sys.exit(1)
sample = (HERE / "sane_samples" / f"{key}.txt").read_text()

if "-A" in args:
    print(sample)
    sys.exit()

# Refuse any option this scanner does not list, as the real scanimage does.
known = set(re.findall(r"^\s{4}(--?[\w-]+)", sample, re.M)) | {"-d", "--format", "--batch", "--batch-count"}
values = {}
i = 0
while i < len(args):
    a = args[i]
    opt = a.split("=", 1)[0]
    if opt not in known:
        print(f"scanimage: unrecognized option '{a}'", file=sys.stderr)
        sys.exit(1)
    if "=" in a:
        values[opt] = a.split("=", 1)[1]
    elif i + 1 < len(args) and not args[i + 1].startswith("-"):
        values[opt] = args[i + 1]
        i += 1
    i += 1
for opt in ("--source", "--mode"):
    if opt in values:
        allowed = re.search(rf"^\s{{4}}{opt} (.*?) \[", sample, re.M).group(1).split("|")
        if values[opt] not in allowed:
            print(f"scanimage: setting of option {opt} failed (Invalid argument)", file=sys.stderr)
            sys.exit(1)

from PIL import Image, ImageDraw, ImageFont  # after the checks, so -L and -A stay quick

pattern = values["--batch"]
mode = values.get("--mode", "Lineart")
font = ImageFont.load_default(size=40)
kinds = os.environ.get("FAKE_KINDS", "text,bleed,oneline,blank,text,blank").split(",")
if "--batch-count" in values:
    kinds = kinds[: int(values["--batch-count"])]
for n, kind in enumerate(kinds, 1):
    img = Image.new("L", (2480, 3508), 250)
    d = ImageDraw.Draw(img)
    rnd = random.Random(n)
    for _ in range(4000):  # sensor noise and dust
        x, y = rnd.randrange(2480), rnd.randrange(3508)
        d.point((x, y), fill=rnd.randrange(120, 240))
    if kind == "text":
        d.text((250, 250), f"Test invoice, sheet {n}", font=ImageFont.load_default(size=90), fill=20)
        for i in range(40):
            d.text((250, 450 + i * 70), "Lorem ipsum dolor sit amet consectetur adipiscing elit sed do", font=font, fill=30)
    elif kind == "bleed":
        for i in range(40):
            d.text((250, 450 + i * 70), "show-through from the other side of the paper", font=font, fill=215)
    elif kind == "oneline":
        d.text((250, 1600), "Signed: B.", font=font, fill=25)
    if mode == "Color":
        img = img.convert("RGB")
    img.save(pattern % n)
    time.sleep(0.4)
if "--batch-count" not in values:
    print("scanimage: sane_start: Document feeder out of documents", file=sys.stderr)
