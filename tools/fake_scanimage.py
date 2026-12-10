#!/usr/bin/env python3
"""Stand-in for scanimage that makes A4 300 dpi test pages, for working without a scanner.

Use: SCANSTATION_SCANIMAGE=tools/fake_scanimage.py SCANSTATION_DATA=/tmp/scan-test python app.py

FAKE_DEVICES picks the scanners it pretends to be, comma separated, from the option lists in
tools/sane_samples: canon_dr (the default), fujitsu, epson_flatbed. Like the real scanimage,
it lists them with -L, prints their options with -A, and refuses options a scanner lacks.
FAKE_KINDS picks the pages, comma separated, in feed order: test pages (text, bleed, oneline,
blank, holes, patcht, receipts) or made-up documents for screenshots (invoice, water, policy).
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
    # FAKE_BUTTON names a file: while it exists, the scan button reads as pressed.
    if os.environ.get("FAKE_BUTTON") and os.path.exists(os.environ["FAKE_BUTTON"]):
        sample = sample.replace("--start[=(yes|no)] [no]", "--start[=(yes|no)] [yes]")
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


def font(size, bold=False):
    """A real font if there is one (macOS, then common Linux paths), for realistic demo pages."""
    names = (["/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
             if bold else ["/System/Library/Fonts/Supplemental/Arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"])
    for name in names:
        if os.path.exists(name):
            return ImageFont.truetype(name, size)
    return ImageFont.load_default(size=size)


# Made-up companies for demo pages (screenshots), clearly fictional.
DEMO = {
    "invoice": ("Acme Energy", (232, 118, 34), "Tax invoice", [
        ("Account number", "4410 2207 18"), ("Billing period", "1 Oct to 31 Oct 2026"),
        ("Supply address", "12 Example Street, Sampleton"), ("Usage", "412 kWh"),
        ("Supply charge", "$31.20"), ("Usage charge", "$118.45"), ("GST", "$14.97")], "Total due  $164.62"),
    "water": ("Example Water Co", (32, 120, 190), "Water account", [
        ("Customer number", "88 2190 4471"), ("Reading date", "14 November 2026"),
        ("Water used", "38 kL"), ("Service charge", "$62.10"), ("Usage charge", "$71.44")], "Amount due  $133.54"),
    "policy": ("Sample Insurance", (46, 140, 90), "Renewal notice", [
        ("Policy", "Home and contents"), ("Policy number", "SI-55120983"),
        ("Period of cover", "1 Jan 2027 to 1 Jan 2028"), ("Sum insured", "$420,000")], "Annual premium  $1,284.00"),
}


def demo_page(kind, n):
    name, colour, title, rows, total = DEMO[kind]
    img = Image.new("RGB", (2480, 3508), (250, 250, 247))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, 2480, 330), fill=colour)
    d.text((180, 105), name, font=font(110, True), fill=(255, 255, 255))
    d.text((180, 470), title, font=font(96, True), fill=(30, 30, 30))
    d.text((180, 620), "Issued 18 November 2026", font=font(48), fill=(90, 90, 90))
    y = 820
    for label, value in rows:
        d.text((180, y), label, font=font(52), fill=(70, 70, 70))
        d.text((1300, y), value, font=font(52), fill=(25, 25, 25))
        d.line((180, y + 95, 2300, y + 95), fill=(215, 215, 210), width=3)
        y += 150
    d.rectangle((180, y + 60, 2300, y + 260), fill=tuple(min(255, c + 150) for c in colour))
    d.text((240, y + 105), total, font=font(78, True), fill=(20, 20, 20))
    for i in range(12):
        d.text((180, y + 420 + i * 72), "This is a made-up document for Scan Station's screenshots. "[: 40 + (i * 7) % 20],
               font=font(40), fill=(120, 120, 120))
    return img


pattern = values["--batch"]
mode = values.get("--mode", "Lineart")
small = ImageFont.load_default(size=40)
kinds = os.environ.get("FAKE_KINDS", "text,bleed,oneline,blank,text,blank").split(",")
if "--batch-count" in values:
    kinds = kinds[: int(values["--batch-count"])]
for n, kind in enumerate(kinds, 1):
    if kind in DEMO:
        img = demo_page(kind, n)
        if key == "canon_dr":
            img = img.rotate(180)  # the DR-C125 delivers pages upside down; its profile turns them back
        if mode != "Color":
            img = img.convert("L")
        img.save(pattern % n)
        time.sleep(0.4)
        continue
    img = Image.new("L", (2480, 3508), 250)
    d = ImageDraw.Draw(img)
    rnd = random.Random(n)
    for _ in range(4000):  # sensor noise and dust
        x, y = rnd.randrange(2480), rnd.randrange(3508)
        d.point((x, y), fill=rnd.randrange(120, 240))
    if kind == "text":
        d.text((250, 250), f"Test invoice, sheet {n}", font=ImageFont.load_default(size=90), fill=20)
        for i in range(40):
            d.text((250, 450 + i * 70), "Lorem ipsum dolor sit amet consectetur adipiscing elit sed do", font=small, fill=30)
    elif kind == "bleed":
        for i in range(40):
            d.text((250, 450 + i * 70), "show-through from the other side of the paper", font=small, fill=215)
    elif kind == "oneline":
        d.text((250, 1600), "Signed: B.", font=small, fill=25)
    elif kind == "patcht":  # a separator sheet: tools/fake_zbarimg.py reads the black square as PATCHT
        d.rectangle((900, 1400, 1500, 2000), fill=0)
        d.text((900, 2100), "PATCHT", font=ImageFont.load_default(size=90), fill=20)
    elif kind == "receipts":  # three receipts laid on a flatbed with a dark sheet over them
        img.paste(45, (0, 0, 2480, 3508))
        for x, y, angle in ((150, 200, 0), (1400, 260, 5), (500, 1900, -4)):
            slip = Image.new("L", (800, 1400), 252)
            sd = ImageDraw.Draw(slip)
            sd.text((40, 40), f"SHOP {x}", font=ImageFont.load_default(size=60), fill=20)
            for i in range(20):
                sd.text((40, 150 + i * 60), f"Item {i}   ${i * 3}.{i}0", font=small, fill=35)
            mask = Image.new("L", slip.size, 255).rotate(angle, expand=True)
            img.paste(slip.rotate(angle, expand=True, fillcolor=45), (x, y), mask)
    elif kind == "holes":  # a blank back with two punched holes, as on a dark-backed scanner
        for y in (1282, 2226):
            d.ellipse((107, y - 35, 177, y + 35), fill=15)
    if mode == "Color":
        img = img.convert("RGB")
    img.save(pattern % n)
    time.sleep(0.4)
if "--batch-count" not in values:
    print("scanimage: sane_start: Document feeder out of documents", file=sys.stderr)
