#!/usr/bin/env python3
"""Stand-in for scanimage that makes A4 300 dpi test pages, for working without a scanner.

Use: SCANSTATION_SCANIMAGE=tools/fake_scanimage.py SCANSTATION_DATA=/tmp/scan-test .venv/bin/python app.py
FAKE_KINDS picks the pages (text, bleed, oneline, blank), comma separated, in feed order.
"""
import sys, random, time
from PIL import Image, ImageDraw, ImageFont
args = sys.argv[1:]
if "-L" in args:
    print("device `canon_dr:libusb:001:099' is a CANON DR-C125 scanner"); sys.exit()
pattern = next(a.split("=",1)[1] for a in args if a.startswith("--batch="))
mode = args[args.index("--mode")+1]
font = ImageFont.load_default(size=40)
import os; kinds = os.environ.get("FAKE_KINDS", "text,bleed,oneline,blank,text,blank").split(",")
for n, kind in enumerate(kinds, 1):
    img = Image.new("L", (2480, 3508), 250)
    d = ImageDraw.Draw(img)
    rnd = random.Random(n)
    for _ in range(4000):  # sensor noise and dust
        x, y = rnd.randrange(2480), rnd.randrange(3508); d.point((x, y), fill=rnd.randrange(120, 240))
    if kind == "text":
        d.text((250, 250), f"Test invoice, sheet {n}", font=ImageFont.load_default(size=90), fill=20)
        for i in range(40): d.text((250, 450 + i*70), "Lorem ipsum dolor sit amet consectetur adipiscing elit sed do", font=font, fill=30)
    elif kind == "bleed":
        for i in range(40): d.text((250, 450 + i*70), "show-through from the other side of the paper", font=font, fill=215)
    elif kind == "oneline":
        d.text((250, 1600), "Signed: B.", font=font, fill=25)
    if mode == "Color": img = img.convert("RGB")
    img.save(pattern % n); time.sleep(0.4)
print("scanimage: sane_start: Document feeder out of documents", file=sys.stderr)
