"""Scan Station: scan with SANE (tested on the Canon DR-C125), review the pages, send PDFs to Paperless.

Pages are scanned into a queue of documents. Each document has its own Paperless details and
becomes one PDF. Documents can be sent one at a time or all together.

Runs on macOS and Linux, reachable from this computer only (bound to 127.0.0.1). The Paperless
API token is read from the system's secret store on each upload and is never written to disk
or sent to the browser.
"""

import hashlib
import hmac
import datetime
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import uuid
import zlib
from pathlib import Path

import img2pdf
import requests
from flask import Flask, abort, jsonify, redirect, request, send_file, send_from_directory, session
from werkzeug.exceptions import HTTPException
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageMath, ImageOps, ImageStat

import sys

import scanners

# Inside the packaged app, bundled files are unpacked to sys._MEIPASS.
HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
VERSION = (HERE / "VERSION").read_text().strip() if (HERE / "VERSION").exists() else ""
if sys.platform == "darwin":
    _DEFAULT_DATA = Path.home() / "Library/Application Support/scan-station"
else:  # the usual place for app data on Linux
    _DEFAULT_DATA = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "scan-station"
DATA = Path(os.environ.get("SCANSTATION_DATA", _DEFAULT_DATA))
DRAFT = DATA / "draft"
OUTBOX = DATA / "outbox"      # PDFs sent to Paperless, kept until Paperless confirms them
STATE_FILE = DRAFT / "state.json"
PRESETS_FILE = DATA / "presets.json"


def merge(config, extra):
    """Settings in `extra` on top of `config`; nested settings merge key by key."""
    config = json.loads(json.dumps(config))
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(config.get(key), dict):
            config[key] = {**config[key], **value}
        else:
            config[key] = value
    return config


BUILT_IN = json.loads((HERE / "config.json").read_text())
PROFILE = {}  # the profile of the scanner in use (see scanners.py); its settings sit under the user's


def env_secret(name):
    """A value from NAME, or from the file NAME_FILE points to (Docker and Podman secrets)."""
    path = os.environ.get(f"{name}_FILE")
    if path:
        try:
            return Path(path).read_text().strip()
        except OSError as exc:
            raise RuntimeError(f"{name}_FILE points to {path}, which cannot be read "
                               f"({exc.strerror})") from None
    return os.environ.get(name, "").strip()


def base_config():
    """Built-in settings with the current scanner's profile: what Reset goes back to."""
    config = merge(BUILT_IN, PROFILE.get("settings", {}))
    if os.environ.get("SCANSTATION_PAPERLESS_URL"):
        config["paperless_url"] = os.environ["SCANSTATION_PAPERLESS_URL"].strip()
    if os.environ.get("SCANSTATION_PAPERLESS_LINK_URL"):
        config["paperless_link_url"] = os.environ["SCANSTATION_PAPERLESS_LINK_URL"].strip()
    return config


def upload_only_env():
    """SCANSTATION_UPLOAD_ONLY as True or False, or None when it isn't set."""
    value = os.environ.get("SCANSTATION_UPLOAD_ONLY", "").strip().lower()
    return value in ("1", "true", "yes", "on") if value else None


def load_config():
    """Built-in config.json, the scanner's profile, then DATA/config.json on top.

    The override file lets settings change without rebuilding the app. A nested setting
    (colour, blank_page, ...) is merged key by key, so an override can change one value.
    """
    user = DATA / "config.json"
    config = merge(base_config(), json.loads(user.read_text()) if user.exists() else {})
    if upload_only_env() is not None:
        config["upload_only"] = upload_only_env()  # the compose file wins over a saved choice
    return config


try:
    CONFIG = load_config()
except ValueError as exc:
    sys.exit(f"Scan Station can't read its settings file, {DATA / 'config.json'}: {exc}. "
             "Fix the mistake, or delete the file to go back to the built-in settings.")
config_lock = threading.Lock()
CONFIG["port"] = int(os.environ.get("SCANSTATION_PORT", CONFIG["port"]))


def find_scanimage():
    """Apps opened from Finder do not get Homebrew on their PATH, so look for it."""
    if os.environ.get("SCANSTATION_SCANIMAGE"):
        return os.environ["SCANSTATION_SCANIMAGE"]
    for path in ("/opt/homebrew/bin/scanimage", "/usr/local/bin/scanimage", "/usr/bin/scanimage"):
        if os.path.exists(path):
            return path
    return shutil.which("scanimage") or "scanimage"


SCANIMAGE = find_scanimage()


def find_zbarimg():
    """zbar's barcode reader, for splitting at barcode sheets. Optional: without it the
    option is greyed out."""
    if os.environ.get("SCANSTATION_ZBARIMG"):
        return os.environ["SCANSTATION_ZBARIMG"]
    for path in ("/opt/homebrew/bin/zbarimg", "/usr/local/bin/zbarimg", "/usr/bin/zbarimg"):
        if os.path.exists(path):
            return path
    return shutil.which("zbarimg")


ZBARIMG = find_zbarimg()


def barcodes(path):
    """The text of every barcode zbar finds on a page image (QR, Code 128, Code 39 and the rest)."""
    if not ZBARIMG:
        return []
    try:
        found = subprocess.run([ZBARIMG, "--quiet", "--raw", str(path)], capture_output=True,
                               text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [line.strip() for line in found.stdout.splitlines() if line.strip()] if found.returncode == 0 else []

# Paper presets in millimetres (width, length). Scans always run the scanner's full length;
# the preset's width centres the page and the app trims the length.
PAPER = {
    "A4": (210.0, 297.0),
    "A5": (148.0, 210.0),
    "Letter": (215.9, 279.4),
    "Legal": (215.9, 355.6),
    "Long / receipt": (215.87, 355.6),
}
MAX_LENGTH = 355.6
SOURCES = ["ADF Duplex", "ADF Front", "Flatbed"]
MODES = ["Color", "Gray", "Lineart"]
RESOLUTIONS = [150, 200, 300, 400, 600]
SPLITS = [0, -1, -2, 1, 2, 3, 4]  # 0: whole load as one; -1: at blank sheets; -2: at barcode sheets; N: sheets each

THUMB_WIDTH = 260
PREVIEW_LONG_SIDE = 1600
TASK_TIMEOUT = 15 * 60

app = Flask(__name__, static_folder=str(HERE / "static"), static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 40 * 1024 * 1024  # a phone photo, with plenty to spare
lock = threading.RLock()
device_lock = threading.Lock()  # one scanimage at the scanner at a time: a scan or a button check

# ---------------------------------------------------------------- queue state
#
# state = {"docs": [doc, ...], "current": doc id, "batches": n, "next_number": n}
# doc   = {"id", "number", "pages": [page, ...], "meta": {...}, "status", "message",
#          "task_id", "document_url", "pdf", "uploaded_at"}
# status: draft -> queued -> uploading -> processing -> done | failed
# Only drafts (and failed ones, which go back to draft) can be edited.

# A blank title or date is left to Paperless: it reads the date from the document's text.
EMPTY_META = {"title": "", "created": "", "correspondent": None, "document_type": None, "tags": []}


def new_doc():
    state["next_number"] += 1
    return {"id": uuid.uuid4().hex, "number": state["next_number"], "pages": [],
            "meta": dict(EMPTY_META, tags=[]), "status": "draft", "message": "",
            "task_id": None, "document_url": None, "pdf": None}


def load_state():
    if not STATE_FILE.exists():
        return {"docs": [], "current": None, "batches": 0, "next_number": 0}
    data = json.loads(STATE_FILE.read_text())
    if "docs" not in data:  # first version kept one list of pages
        doc = {"id": uuid.uuid4().hex, "number": 1, "pages": data.get("pages", []),
               "meta": dict(EMPTY_META, tags=[]), "status": "draft", "message": "",
               "task_id": None, "document_url": None, "pdf": None}
        data = {"docs": [doc] if doc["pages"] else [], "current": doc["id"] if doc["pages"] else None,
                "batches": data.get("batches", 0), "next_number": 1 if doc["pages"] else 0}
    for doc in data["docs"]:  # an upload cut off by a restart goes back to draft
        if doc["status"] in ("queued", "uploading"):
            doc["status"], doc["message"] = "draft", "The upload was interrupted. Upload it again."
    return data


changes = 0  # counts saves, so a page can tell cheaply that something changed elsewhere


def save_state():
    global changes
    changes += 1
    DRAFT.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(STATE_FILE)


state = load_state()


# Presets: scan settings plus the Paperless details to put on the documents they make, kept in
# a file in DATA so every browser and the Mac app see the same ones.
def load_presets():
    try:
        return json.loads(PRESETS_FILE.read_text())
    except (OSError, ValueError):
        return []


def save_presets():
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = PRESETS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(presets, indent=1))
    tmp.replace(PRESETS_FILE)


DEFAULT_PRESET = "default"  # always there, first, and the scanner button's preset to start with


def ensure_default_preset():
    """The Default preset: the built-in scan options, whole load as one document. It can't be
    deleted; saving a preset named Default changes it."""
    if not any(p["id"] == DEFAULT_PRESET for p in presets):
        defaults = CONFIG.get("defaults") or BUILT_IN["defaults"]
        presets.insert(0, {"id": DEFAULT_PRESET, "name": "Default", **{k: defaults[k] for k in
                           ("source", "mode", "resolution", "paper")}, "split": 0,
                           "meta": {"correspondent": None, "document_type": None, "tags": []}})
        try:
            save_presets()
        except OSError:
            pass  # kept in memory; saved with the next preset change


presets = load_presets()
ensure_default_preset()
# "target" is the document a running scan fills, fixed when it starts (not whatever is
# selected when it ends).
scan_status = {"running": False, "pages": 0, "message": "", "error": "", "target": None}


def scanning_into(doc):
    return scan_status["running"] and doc["id"] == scan_status["target"]


def page_dir(page_id):
    if not re.fullmatch(r"[0-9a-f]{32}", page_id):
        abort(404)
    return DRAFT / page_id


def find_doc(doc_id):
    for doc in state["docs"]:
        if doc["id"] == doc_id:
            return doc
    abort(404)


def find_page(page_id):
    for doc in state["docs"]:
        for page in doc["pages"]:
            if page["id"] == page_id:
                return doc, page
    abort(404)


def editable(doc):
    if doc["status"] not in ("draft", "failed"):
        abort(409, "This document is being uploaded")
    if doc["status"] == "failed":
        doc["status"] = "draft"


def current_doc(create=True):
    """The document new scans go into: the selected draft, else a new one."""
    doc = next((d for d in state["docs"] if d["id"] == state["current"]), None)
    if doc and doc["status"] in ("draft", "failed"):
        return doc
    if not create:
        return None
    doc = new_doc()
    state["docs"].append(doc)
    state["current"] = doc["id"]
    return doc


def remove_page_files(doc):
    for page in doc["pages"]:
        shutil.rmtree(DRAFT / page["id"], ignore_errors=True)


def replace_page(old_id, page):
    """Put a fresh scan or photo in place of a page. Under the lock. Returns the document, or
    None if the page has gone or its document is being sent (the caller drops the new page)."""
    for doc in state["docs"]:
        for i, old in enumerate(doc["pages"]):
            if old["id"] == old_id:
                if doc["status"] not in ("draft", "failed"):
                    return None
                doc["status"] = "draft"
                doc["pages"][i] = dict(page, excluded=False)  # rescanned to be kept
                shutil.rmtree(DRAFT / old_id, ignore_errors=True)
                state["current"] = doc["id"]
                return doc
    return None


# ---------------------------------------------------------------- images

def blank_score(img):
    """Percentage of dark pixels, ignoring the margins and isolated specks."""
    cfg = CONFIG["blank_page"]
    grey = ImageOps.grayscale(img)
    grey = grey.reduce(4) if min(grey.size) > 800 else grey
    w, h = grey.size
    m = cfg["ignore_margin_percent"] / 100
    grey = grey.crop((int(w * m), int(h * m), int(w * (1 - m)), int(h * (1 - m))))
    grey = grey.filter(ImageFilter.MedianFilter(3))
    hist = grey.histogram()
    dark = sum(hist[: cfg["dark_threshold"]])
    total = grey.size[0] * grey.size[1]
    return 100.0 * dark / total if total else 0.0


# Punched holes show as dark round spots near an edge on scanners with a dark background, and
# they stop a blank back from counting as blank. Holes are found on a copy scaled down to about
# 50 dpi: dark blobs of hole size, roughly round, not touching the edge, with their centres
# HOLE_BAND_MM in from an edge, and at least two of them in line along the same edge (a punch
# never makes one hole, and a lone dot near the edge is more likely print). Each is painted over
# in the colour of the paper around it. "punch_holes": {"remove": false} in the settings turns this off.

HOLE_MM = (4.0, 9.0)    # the hole sizes looked for; ISO 838 holes are 5.5 to 6 mm across
HOLE_BAND_MM = (5, 18)  # how far in from an edge a hole's centre is; ISO 838 says 12 mm


def find_holes(img, resolution):
    """Punched holes in a page as (centre x, centre y, radius) in pixels."""
    if not CONFIG.get("punch_holes", {}).get("remove", True) or not resolution:
        return []
    step = max(1, round(resolution / 50))
    grey = ImageOps.grayscale(img)
    small = grey.reduce(step) if step > 1 else grey
    w, h = small.size
    per_mm = resolution / step / 25.4
    band = int(HOLE_BAND_MM[1] * per_mm) + 1
    smallest, largest = HOLE_MM[0] * per_mm, HOLE_MM[1] * per_mm
    if w <= 2 * band or h <= 2 * band:
        return []
    threshold = CONFIG["blank_page"]["dark_threshold"]
    dark = bytearray(small.point(lambda v: 1 if v < threshold else 0).tobytes())
    found = {}     # edge: [(distance in from the edge, centre x, centre y, radius)]
    for y in range(1, h - 1):
        xs = range(1, w - 1) if y < band or y >= h - band else [*range(1, band), *range(w - band, w - 1)]
        for x in xs:
            if not dark[y * w + x]:
                continue
            # Flood the whole blob, clearing it so it is only looked at once.
            dark[y * w + x] = 0
            todo, count = [(x, y)], 0
            x0 = x1 = x
            y0 = y1 = y
            while todo:
                cx, cy = todo.pop()
                count += 1
                x0, x1, y0, y1 = min(x0, cx), max(x1, cx), min(y0, cy), max(y1, cy)
                for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                    if 0 <= nx < w and 0 <= ny < h and dark[ny * w + nx]:
                        dark[ny * w + nx] = 0
                        todo.append((nx, ny))
            bw, bh = x1 - x0 + 1, y1 - y0 + 1
            if x0 == 0 or y0 == 0 or x1 == w - 1 or y1 == h - 1:
                continue        # runs off the page: an edge shadow or a dark border, not a hole
            if not (smallest <= bw <= largest and smallest <= bh <= largest):
                continue
            if not (0.7 <= bw / bh <= 1.4 and 0.6 <= count / (bw * bh) <= 0.95):
                continue        # not round and solid (a circle fills about 0.79 of its box)
            mx, my = (x0 + x1 + 1) / 2, (y0 + y1 + 1) / 2
            distance, edge = min((mx, "left"), (my, "top"), (w - mx, "right"), (h - my, "bottom"))
            if not HOLE_BAND_MM[0] * per_mm <= distance <= HOLE_BAND_MM[1] * per_mm:
                continue
            radius = max(bw, bh) / 2 * step + 0.6 * resolution / 25.4
            found.setdefault(edge, []).append((distance, mx * step, my * step, radius))
    holes = []
    for spots in found.values():
        middle = sorted(d for d, *_ in spots)[len(spots) // 2]
        in_line = [spot[1:] for spot in spots if abs(spot[0] - middle) <= 2 * per_mm]
        if len(in_line) >= 2:
            holes += in_line
    return holes


def remove_holes(img, resolution):
    """Paint punched holes in the paper's colour. Returns the image and how many were removed."""
    holes = find_holes(img, resolution)
    if not holes:
        return img, 0
    img = img.copy()
    draw = ImageDraw.Draw(img)
    for x, y, r in holes:
        box = (int(x - r), int(y - r), int(x + r) + 1, int(y + r) + 1)
        if img.mode == "1":
            fill = 1
        else:
            # Most of a square twice the hole's width is paper, so its median is the paper.
            around = img.crop((int(x - 2 * r), int(y - 2 * r), int(x + 2 * r), int(y + 2 * r)))
            median = ImageStat.Stat(around).median
            fill = median[0] if len(median) == 1 else tuple(median)
        draw.ellipse(box, fill=fill)
    return img, len(holes)


def lift_show_through(img):
    """Fade print showing through from the other side of thin paper.

    Tones a little darker than the page's own paper are pushed up to white along a ramp,
    leaving everything darker than the ramp alone, so text and pictures keep their tone while
    faint show-through goes. Only for pages that are mostly paper (not photos), and not line
    art, which the scanner has already made black and white. Off by default: by tone alone,
    faded print (an old thermal receipt) looks the same as show-through, and goes too.
    """
    cfg = CONFIG.get("show_through", {})
    if not cfg.get("remove", False) or img.mode not in ("RGB", "L"):
        return img
    grey = ImageOps.grayscale(img)
    grey = grey.reduce(4) if min(grey.size) > 800 else grey
    hist = grey.histogram()
    paper = max(range(160, 256), key=lambda v: hist[v])
    if sum(hist[paper - 6:paper + 7]) < 0.3 * sum(hist):
        return img                      # no clear paper level: a photo or a dark page
    white = paper - cfg.get("strength", 30)   # this and lighter become white
    knee = white - 50                         # below this, nothing changes
    lut = [v if v <= knee else 255 if v >= white else round(knee + (v - knee) * (255 - knee) / (white - knee))
           for v in range(256)]
    return img.point(lut * len(img.getbands()))


def has_colour(img):
    """True if a colour page has any real colour (a stamp, a blue pen, a logo), not just
    paper tint or the colour fringes a scanner leaves on black text."""
    # Blurring cancels fringes (red on one side of a letter, cyan on the other) but keeps
    # most of a pen line's colour. Getting it wrong towards colour only costs file size.
    small = img.filter(ImageFilter.BoxBlur(4)).reduce(8) if min(img.size) > 1600 else img
    r, g, b = small.split()
    chroma = ImageChops.subtract(ImageChops.lighter(ImageChops.lighter(r, g), b),
                                 ImageChops.darker(ImageChops.darker(r, g), b))
    return sum(chroma.histogram()[30:]) >= 4


def starts_with_background(grey):
    """True if the top rows are the scanner's flat grey background, not paper.

    The DR-C125's background measures about 240 of 255 with almost no variation; white
    paper is brighter and has specks. Without this check a page longer than the scan (or a
    test image) would lose its blank top margin to the trim.
    """
    cfg = CONFIG.get("background", {"grey": 240, "tolerance": 6})
    top = grey.crop((0, 0, grey.width, 4)).resize((max(1, grey.width // 4), 1), Image.BOX)
    vals = list(top.getdata())
    mean = sum(vals) / len(vals)
    std = (sum((v - mean) ** 2 for v in vals) / len(vals)) ** 0.5
    return abs(mean - cfg["grey"]) <= cfg["tolerance"] and std < 4


def trim_background(img, resolution):
    """Cut the scanner background strip from the top of a page (after rotation).

    The scan runs the scanner's full length, so past the paper the top of the page (after
    rotation) is a flat grey strip of the scanner's background, ending at the paper's
    shadowed edge. Rows are cut while they stay flat and match the colour of the first rows;
    at least 50 mm of page is always kept.
    """
    grey = ImageOps.grayscale(img)
    w, h = grey.size
    rows = grey.resize((max(1, w // 4), h)).load()
    small_w = max(1, w // 4)
    limit = h - int(50 / 25.4 * resolution)

    def stats(y):
        vals = [rows[x, y] for x in range(small_w)]
        mean = sum(vals) / len(vals)
        return mean, (sum((v - mean) ** 2 for v in vals) / len(vals)) ** 0.5

    if not starts_with_background(grey):
        return img  # no scanner background at the top
    bg_mean, bg_std = stats(0)
    cut = 0
    for y in range(min(limit, h - 1)):
        mean, std = stats(y)
        if std > 6 or abs(mean - bg_mean) > 6:
            break
        cut = y + 1
    if cut:
        # The paper's edge casts a dark shadow line about 1 mm deep. Cut it too, but only
        # when brighter paper follows within 2 mm, so print reaching the edge is kept.
        rows = grey.crop((0, cut, w, min(h, cut + int(2.5 / 25.4 * resolution)))).resize((1, min(h - cut, int(2.5 / 25.4 * resolution))), Image.BOX)
        means = list(rows.get_flattened_data()) if hasattr(rows, "get_flattened_data") else list(rows.getdata())
        dark_end = max((i for i, m in enumerate(means[:int(2 / 25.4 * resolution)]) if m < 160), default=None)
        if dark_end is not None and any(m > means[dark_end] + 40 for m in means[dark_end + 1:]):
            cut += dark_end + 1
    return img.crop((0, cut, w, h)) if cut else img


def edge_angle(img):
    """Tilt of the paper from its top edge against the scanner background, or None.

    Run before the background is trimmed: the scan runs past the paper, so the top of the
    page is flat grey down to the paper's edge. Each column in the middle 70% (curled
    corners skipped) gives the row where the grey ends; a line through them, refitted
    without outliers, gives the angle. Returns 0 for under 0.1 degrees.
    """
    import math
    grey = ImageOps.grayscale(img)
    w, h = grey.size
    px = grey.load()
    if not starts_with_background(grey):
        return None  # no scanner background at the top, so no edge to measure
    bg = sum(px[x, 2] for x in range(w // 4, 3 * w // 4, 8)) / len(range(w // 4, 3 * w // 4, 8))
    pts = []
    for x in range(int(w * .15), int(w * .85), 16):
        for y in range(0, min(h, int(h * .3))):
            if abs(sum(px[x + k, y] for k in (-2, -1, 0, 1, 2)) / 5 - bg) > 14:
                pts.append((x, y))
                break
    if len(pts) < 40:
        return None
    for _ in range(2):
        n = len(pts)
        mx = sum(p[0] for p in pts) / n
        my = sum(p[1] for p in pts) / n
        slope = sum((x - mx) * (y - my) for x, y in pts) / sum((x - mx) ** 2 for x, _ in pts)
        res = [abs(y - (my + slope * (x - mx))) for x, y in pts]
        cut = sorted(res)[int(len(res) * .8)] + 2
        pts = [p for p, r in zip(pts, res) if r <= cut]
    angle = math.degrees(math.atan(slope))
    if abs(angle) > 5 or len(pts) < 30:
        return None
    return round(angle, 2) if abs(angle) >= 0.1 else 0.0


def skew_angle(img, reach=3):
    """Angle in degrees that makes the lines of text level, or 0 if unsure.

    Rotates a small grey copy through -reach to reach degrees and keeps the angle where the
    rows are most uneven (text lines and gaps line up with the rows).
    """
    grey = ImageOps.grayscale(img)
    grey.thumbnail((700, 700))
    ink = grey.point(lambda v: 255 if v < 160 else 0)
    if sum(ink.histogram()[255:]) < 0.002 * ink.size[0] * ink.size[1]:
        return 0.0  # too little on the page to judge

    def score(angle):
        rows = ink.rotate(angle, resample=Image.BILINEAR).resize((1, ink.size[1]), Image.BOX)
        vals = list(rows.getdata())
        return sum((a - b) ** 2 for a, b in zip(vals, vals[1:]))

    coarse = max((a / 2 for a in range(-2 * reach, 2 * reach + 1)), key=score)
    best = max((coarse + a / 10 for a in range(-5, 6)), key=score)
    base = score(0)
    if abs(best) < 0.15 or score(best) < base * 1.05:
        return 0.0  # straight already, or no clear improvement
    return best


def correct(img, resolution=300):
    """Turn pages the right way up, trim the background and tone down the colour."""
    degrees = CONFIG.get("rotate_degrees", 0) % 360
    if degrees:
        img = img.rotate(-degrees, expand=True)
    filled = None
    if CONFIG.get("deskew", True):
        angle = edge_angle(img)
        if angle is None:
            angle = skew_angle(img)
        if angle:
            # Fill with the background grey so the trim below still finds a flat strip,
            # then whiten whatever fill is left on the page.
            bg = img.getpixel((img.width // 2, 2))
            img = img.rotate(angle, resample=Image.BICUBIC, fillcolor=bg)
            filled = Image.new("L", img.size, 255).rotate(angle, fillcolor=0)
    if CONFIG.get("trim_background", True):
        before = img.height
        img = trim_background(img, resolution)
        if filled is not None:
            filled = filled.crop((0, before - img.height, img.width, before))
    if filled is not None:
        white = Image.new(img.mode, img.size, (255,) * len(img.getbands()) if img.mode != "1" else 1)
        img = Image.composite(img, white, filled.point(lambda v: 255 if v > 128 else 0))
    colour = CONFIG.get("colour", {})
    gammas, gains = colour.get("gamma", [1, 1, 1]), colour.get("gain", [1, 1, 1])
    if img.mode == "RGB" and colour.get("correction", True) and (gammas != [1, 1, 1] or gains != [1, 1, 1]):
        # The DR-C125 reads green low in the mid-tones, so greys come out magenta and
        # yellows orange. A curve per channel (fitted to photos of real pages) fixes the
        # balance and keeps white white.
        lut = []
        for gamma, gain in zip(gammas, gains):
            lut += [min(255, round(255 * (v / 255) ** gamma * gain)) for v in range(256)]
        img = img.point(lut)
    if img.mode == "RGB" and colour.get("saturation", 1) != 1:
        img = ImageEnhance.Color(img).enhance(colour["saturation"])
    if img.mode in ("RGB", "L") and colour.get("brightness", 1) != 1:
        img = ImageEnhance.Brightness(img).enhance(colour["brightness"])
    return img


def make_derivatives(page_id):
    """Thumbnail and preview JPEGs from the original PNG."""
    folder = page_dir(page_id)
    with Image.open(folder / "original.png") as img:
        img.load()
        view = img.convert("L") if img.mode in ("1", "L") else img.convert("RGB")
        thumb = view.copy()
        thumb.thumbnail((THUMB_WIDTH, THUMB_WIDTH * 2))
        thumb.save(folder / "thumb.jpg", quality=80)
        preview = view.copy()
        preview.thumbnail((PREVIEW_LONG_SIDE, PREVIEW_LONG_SIDE))
        preview.save(folder / "preview.jpg", quality=85)
        return img.size


def ingest(png_path, batch, settings, side):
    page_id = uuid.uuid4().hex
    folder = DRAFT / page_id
    folder.mkdir(parents=True)
    try:
        with Image.open(png_path) as img:
            img.load()
            fixed = correct(img, settings["resolution"])
            fixed, holes = remove_holes(fixed, settings["resolution"])
            fixed = lift_show_through(fixed)
            mode = settings["mode"]
            if mode == "Color" and CONFIG.get("grey_when_colourless", True) and not has_colour(fixed):
                # Looks the same. Smaller in the PDF, though JPEG already keeps colour cheaply: a clean
                # test page came out only 3% smaller; colour noise in a real scan costs more.
                fixed, mode = fixed.convert("L"), "Gray"
            score = blank_score(fixed)
        fixed.save(folder / "original.png")
        png_path.unlink(missing_ok=True)
        size = make_derivatives(page_id)
        blank = score < CONFIG["blank_page"]["max_dark_percent"]
        return {
            "id": page_id,
            "batch": batch,
            "side": side,
            "mode": mode,
            "resolution": settings["resolution"],
            "size": size,
            "blank_score": round(score, 3),
            "blank": blank,
            "holes": holes,
            "excluded": blank and CONFIG["blank_page"].get("leave_out", True),
            "rev": 0,
        }
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)  # no half-made page left behind
        raise


# ---------------------------------------------------------------- duplicates
#
# Paperless only refuses a file identical to one it has, which a rescan never is. So the first
# page of everything uploaded is kept as a small ink mask (150 dpi, black and white, about 30 KB),
# and a document about to be uploaded is compared with them: a quick rough look first, then the
# two pages are lined up (shift and a slight turn) and patches of ink found in one but not the
# other are counted. A rescan of the same paper leaves almost none; next month's bill from the
# same company leaves one for every changed figure.

SENT_DIR = DATA / "sent"
SENT_KEEP = 500           # documents remembered
DUP_DPI = 150
DUP_PATCHES = 8           # fewer changed patches than this looks like the same paper
DUP_SECONDS = 20          # how long the check may hold an upload up before it lets it go


def ink_mask(page):
    """The page's ink at DUP_DPI, margins dropped, as an L image (255 ink, 0 paper)."""
    with Image.open(page_dir(page["id"]) / "original.png") as img:
        return mask_of(img, page.get("resolution") or 300)


def mask_of(img, resolution):
    grey = ImageOps.grayscale(img)
    w, h = grey.size
    grey = grey.crop((int(w * .04), int(h * .04), int(w * .96), int(h * .96)))
    scale = DUP_DPI / resolution
    grey = grey.resize((max(1, round(grey.width * scale)), max(1, round(grey.height * scale))), Image.BOX)
    return grey.point(lambda v: 255 if v < 150 else 0)


def rough_print(mask):
    """24 by 34 average ink, scaled to mean 0 and spread 1: the quick first look."""
    small = list(mask.resize((24, 34), Image.BOX).getdata())
    mean = sum(small) / len(small)
    spread = (sum((v - mean) ** 2 for v in small) / len(small)) ** 0.5 or 1
    return [round((v - mean) / spread, 3) for v in small]


_rough_images = {}


def rough_image(values):
    """A rough print as a small image (40 grey levels to 1), so comparing is done by Pillow."""
    key = id(values)
    cached = _rough_images.get(key)
    if cached is None or cached[0] is not values:
        img = Image.new("L", (24, 34))
        img.putdata([max(0, min(255, round(v * 40 + 128))) for v in values])
        cached = _rough_images[key] = (values, img)
    return cached[1]


def rough_distance(a, b):
    """How different two rough prints are, allowing a shift of one cell either way."""
    a, b = rough_image(a), rough_image(b)
    inner = (1, 1, 23, 33)                 # the edge the shift wraps round is left out
    best = 255.0
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            diff = ImageChops.difference(a, ImageChops.offset(b, dx, dy)).crop(inner)
            best = min(best, ImageStat.Stat(diff).mean[0])
    return best / 40


def _difference(a, b):
    return sum(i * n for i, n in enumerate(ImageChops.difference(a, b).histogram()))


def _best_shift(a, b, reach, start=(0, 0)):
    return min(((dx, dy) for dy in range(start[1] - reach, start[1] + reach + 1)
                for dx in range(start[0] - reach, start[0] + reach + 1)),
               key=lambda s: _difference(a, ImageChops.offset(b, *s)))


def changed_patches(a, b):
    """How many 2 mm patches of ink are in one mask and not near the same ink in the other,
    once b is lined up with a."""
    if abs(a.width - b.width) > a.width * .1 or abs(a.height - b.height) > a.height * .1:
        return 10 ** 6                    # a different size of paper
    b = b.resize(a.size, Image.BOX)
    a25, b25 = (m.resize((m.width // 6, m.height // 6), Image.BOX) for m in (a, b))
    dx, dy = _best_shift(a25, b25, 4)
    a50 = a.resize((a.width // 3, a.height // 3), Image.BOX)
    best = None
    for tenth in range(-6, 7):            # up to 0.6 degrees either way
        turned = b.resize(a50.size, Image.BOX).rotate(tenth / 10, resample=Image.BILINEAR)
        shift = _best_shift(a50, turned, 1, (dx * 2, dy * 2))
        score = _difference(a50, ImageChops.offset(turned, *shift))
        if best is None or score < best[0]:
            best = (score, tenth / 10, shift)
    _, angle, (dx, dy) = best
    b = b.rotate(angle, resample=Image.BILINEAR).point(lambda v: 255 if v > 127 else 0)
    b = ImageChops.offset(b, *_best_shift(a, b, 2, (dx * 3, dy * 3)))
    diff = ImageChops.lighter(ImageChops.subtract(a, b.filter(ImageFilter.MaxFilter(5))),
                              ImageChops.subtract(b, a.filter(ImageFilter.MaxFilter(5))))
    edge = DUP_DPI // 6                   # the band the shift wrapped round
    diff = diff.crop((edge, edge, diff.width - edge, diff.height - edge))
    patches = diff.resize((max(1, diff.width // 12), max(1, diff.height // 12)), Image.BOX)
    return sum(patches.histogram()[26:])


def load_sent():
    try:
        return json.loads((SENT_DIR / "index.json").read_text())
    except (OSError, ValueError):
        return []


def remember_sent(doc, page):
    """Keep the first page's ink and a rough print of an uploaded document. Never fails an upload."""
    try:
        mask = ink_mask(page)
        SENT_DIR.mkdir(parents=True, exist_ok=True)
        mask.convert("1").save(SENT_DIR / f"{doc['id']}.png", optimize=True)
        sent = [e for e in load_sent() if e["id"] != doc["id"]]
        sent.append({"id": doc["id"], "number": doc["number"], "name": pdf_name(doc["meta"]),
                     "at": time.time(), "print": rough_print(mask), "url": None})
        for old in sent[:-SENT_KEEP]:
            (SENT_DIR / f"{old['id']}.png").unlink(missing_ok=True)
        tmp = SENT_DIR / "index.tmp"
        tmp.write_text(json.dumps(sent[-SENT_KEEP:]))
        tmp.replace(SENT_DIR / "index.json")
    except Exception:
        pass


def note_sent_url(doc_id, url):
    try:
        sent = load_sent()
        for entry in sent:
            if entry["id"] == doc_id:
                entry["url"] = url
        tmp = SENT_DIR / "index.tmp"
        tmp.write_text(json.dumps(sent))
        tmp.replace(SENT_DIR / "index.json")
    except Exception:
        pass


def forget_sent(doc_id):
    try:
        sent = load_sent()
        if any(e["id"] == doc_id for e in sent):
            tmp = SENT_DIR / "index.tmp"
            tmp.write_text(json.dumps([e for e in sent if e["id"] != doc_id]))
            tmp.replace(SENT_DIR / "index.json")
        (SENT_DIR / f"{doc_id}.png").unlink(missing_ok=True)
    except Exception:
        pass


def looks_sent(mask, sent, skip=()):
    """The earlier upload this page looks like, or None."""
    _rough_images.clear()
    rough = rough_print(mask)
    close = sorted(((rough_distance(rough, e["print"]), e) for e in sent if e["id"] not in skip),
                   key=lambda pair: pair[0])
    for distance, entry in close[:3]:
        if distance > 0.2:  # rescans measure under 0.1
            break
        try:
            with Image.open(SENT_DIR / f"{entry['id']}.png") as old:
                earlier = old.convert("L")
        except OSError:
            continue
        if changed_patches(mask, earlier) < DUP_PATCHES:
            return entry
    return None


# ---------------------------------------------------------------- photos

# A phone photo of a page stands in for a scan: find the sheet, flatten it square, and even out
# the light. None of the scanner's own corrections (its turn, colour curves, background trim)
# apply. Pillow only, so nothing new to install; when the sheet can't be found the whole photo
# is kept, and the crop tool does the rest.

PHOTO_MAX_SIDE = 4000      # photos are scaled down to this before anything else
PHOTO_PAGE_INCHES = 11.69  # the long side is taken as A4's, to give the PDF page a sensible size


def otsu(hist):
    """The grey level that best separates a histogram's dark and light halves."""
    total = sum(hist)
    weighted = sum(i * n for i, n in enumerate(hist))
    below = below_sum = 0
    best, level = -1.0, 128
    for t, n in enumerate(hist):
        below += n
        if not below:
            continue
        above = total - below
        if not above:
            break
        below_sum += t * n
        spread = below * above * (below_sum / below - (weighted - below_sum) / above) ** 2
        if spread > best:
            best, level = spread, t
    return level


def quad_area(pts):
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]))) / 2


def find_paper(img):
    """The sheet's corners in a photo (top left, top right, bottom right, bottom left), or None.

    Works when the paper is lighter than what it sits on: the light area around the middle of
    the photo is taken as the sheet, and its corners are the points furthest out diagonally.
    """
    small = img.convert("L")
    small.thumbnail((480, 480))
    small = small.filter(ImageFilter.GaussianBlur(2))
    level = otsu(small.histogram())
    mask = small.point(lambda v: 255 if v > level else 0)
    # Close (fill the text and small marks on the page), then open (cut thin light joins to the
    # background, such as a reflection along the table).
    mask = mask.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.MinFilter(5))
    mask = mask.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(5))
    w, h = mask.size
    seeds = [(w * fx // 8, h * fy // 8) for fy in (4, 3, 5) for fx in (4, 3, 5)]
    seed = next((p for p in seeds if mask.getpixel(p) == 255), None)
    if seed is None:
        return None
    ImageDraw.floodfill(mask, seed, 128)
    pixels = mask.get_flattened_data() if hasattr(mask, "get_flattened_data") else mask.getdata()
    tl = tr = br = bl = None
    area = 0
    for i, v in enumerate(pixels):
        if v != 128:
            continue
        area += 1
        x, y = i % w, i // w
        s, d = x + y, x - y
        if tl is None or s < tl[0]:
            tl = (s, x, y)
        if br is None or s > br[0]:
            br = (s, x, y)
        if tr is None or d > tr[0]:
            tr = (d, x, y)
        if bl is None or d < bl[0]:
            bl = (d, x, y)
    if not area or not 0.12 < area / (w * h) < 0.97:
        return None  # nothing sheet-sized, or the sheet already fills the photo
    corners = [(p[1], p[2]) for p in (tl, tr, br, bl)]
    margin = max(w, h) // 50
    if any(x < margin or y < margin or x >= w - margin or y >= h - margin for x, y in corners):
        return None  # the sheet runs off the photo: keep it all rather than cut a guess
    if area / max(quad_area(corners), 1) < 0.85:
        return None  # not a four-sided shape: a hand, a fold, or the sheet runs off the photo
    scale = img.width / w
    return [((x + 0.5) * scale, (y + 0.5) * scale) for x, y in corners]


def solve(matrix, values):
    """Gaussian elimination, for the eight unknowns of a perspective transform."""
    n = len(values)
    rows = [row[:] + [v] for row, v in zip(matrix, values)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(rows[r][col]))
        rows[col], rows[pivot] = rows[pivot], rows[col]
        for r in range(n):
            if r != col and rows[col][col]:
                f = rows[r][col] / rows[col][col]
                rows[r] = [a - f * b for a, b in zip(rows[r], rows[col])]
    return [rows[i][n] / rows[i][i] for i in range(n)]


def unwarp(img, corners):
    """Flatten the sheet inside the four corners into an upright rectangle."""
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = corners
    dist = lambda ax, ay, bx, by: ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
    width = round(max(dist(x0, y0, x1, y1), dist(x3, y3, x2, y2)))
    height = round(max(dist(x0, y0, x3, y3), dist(x1, y1, x2, y2)))
    target = [(0, 0), (width, 0), (width, height), (0, height)]
    matrix, values = [], []
    for (u, v), (x, y) in zip(target, corners):  # from the output rectangle back into the photo
        matrix.append([u, v, 1, 0, 0, 0, -u * x, -v * x])
        values.append(x)
        matrix.append([0, 0, 0, u, v, 1, -u * y, -v * y])
        values.append(y)
    return img.transform((width, height), Image.PERSPECTIVE, solve(matrix, values), Image.BICUBIC)



# Several receipts or cards on one flatbed scan: find each, and cut it out. The scan is looked
# at about 25 dpi. It needs a dark background (the lid open, or a dark sheet over them): on a
# white lid the receipts' paper doesn't show, and sections of one ordinary page look just like
# separate receipts. Not photos yet: evening out a photo's light turns a dark table white. Anything lighter than the
# background (taken from the scan's outer edge) is marked, nearby marks are joined up, and
# each separate patch big enough to be a receipt is squared up and cut out.

ITEM_JOIN_MM = 7        # print closer than this belongs to the same item
ITEM_MIN_MM = 20        # items smaller than this either way are specks, not receipts


def find_items(img, resolution):
    """The separate items on a page, as images, in reading order. One or none means the page
    holds a single item (or the items touch)."""
    grey = ImageOps.grayscale(img)
    step = max(1, round(resolution / 25))
    small = grey.reduce(step) if step > 1 else grey
    w, h = small.size
    per_mm = resolution / step / 25.4
    ring = [v for y in range(h) for v in (small.getpixel((0, y)), small.getpixel((w - 1, y)))]
    ring += [v for x in range(w) for v in (small.getpixel((x, 0)), small.getpixel((x, h - 1)))]
    background = sorted(ring)[len(ring) // 2]
    if background >= 160:
        return []                         # not a dark background: see above
    marked = small.point(lambda v: 255 if abs(v - background) > 18 else 0)
    join = int(ITEM_JOIN_MM * per_mm) | 1
    marked = marked.filter(ImageFilter.MaxFilter(join)).filter(ImageFilter.MinFilter(join))
    on = bytearray(marked.tobytes())
    items = []
    for start in range(w * h):
        if not on[start]:
            continue
        on[start] = 0
        todo, points = [start], []
        while todo:
            i = todo.pop()
            points.append(i)
            x, y = i % w, i // w
            for j, ok in ((i - 1, x > 0), (i + 1, x < w - 1), (i - w, y > 0), (i + w, y < h - 1)):
                if ok and on[j]:
                    on[j] = 0
                    todo.append(j)
        xs, ys = [i % w for i in points], [i // w for i in points]
        bw, bh = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
        if bw < ITEM_MIN_MM * per_mm or bh < ITEM_MIN_MM * per_mm:
            continue
        sums = [x + y for x, y in zip(xs, ys)]
        diffs = [x - y for x, y in zip(xs, ys)]
        corners = [(xs[sums.index(min(sums))], ys[sums.index(min(sums))]),
                   (xs[diffs.index(max(diffs))], ys[diffs.index(max(diffs))]),
                   (xs[sums.index(max(sums))], ys[sums.index(max(sums))]),
                   (xs[diffs.index(min(diffs))], ys[diffs.index(min(diffs))])]
        items.append((min(ys), min(xs), max(xs) + 1, max(ys) + 1, len(points), corners))
    if len(items) < 2:
        return []
    out = []
    pad = round(2 * resolution / 25.4)
    for top, left, right, bottom, count, corners in sorted(items, key=lambda it: (round(it[0] / (h / 6)), it[1])):
        quad = [((x + .5) * step, (y + .5) * step) for x, y in corners]
        area = quad_area(quad)
        if area and count * step * step / area > 0.85 \
                and area / ((right - left) * (bottom - top) * step * step) < 0.97:
            out.append(unwarp(img, quad))     # a turned receipt, standing out whole: square it up
        else:
            item = img.crop((max(0, left * step - pad), max(0, top * step - pad),
                             min(img.width, right * step + pad), min(img.height, bottom * step + pad)))
            angle = skew_angle(item, reach=12)   # torn or curled, so not a clean shape
            if angle:
                fill = background if item.mode == "L" else (background,) * len(item.getbands())
                item = item.rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor=fill)
            out.append(item)
    return out


def even_light(img):
    """Divide out the paper's own brightness, so shadows and a warm light turn white."""
    out = []
    for band in img.split():
        small = band.resize((max(1, band.width // 8), max(1, band.height // 8)), Image.BOX)
        # The largest nearby value is the paper between the text; blur it into smooth light.
        reach = max(7, max(small.size) // 40) | 1  # wider than any heading or picture's edge
        light = small.filter(ImageFilter.MaxFilter(reach)).filter(ImageFilter.GaussianBlur(6))
        light = light.resize(band.size, Image.BILINEAR)
        even = ImageMath.lambda_eval(lambda a: a["float"](a["x"]) * 255 / (a["float"](a["l"]) + 1),
                                     x=band, l=light)
        # Lift the near-white paper to white and keep the text dark.
        out.append(even.point(lambda v: v * 1.12 - 20).convert("L"))
    return Image.merge(img.mode, out)


def ingest_photo(stream, mode, batch):
    """Make a page from a photo. Returns the page, and whether the sheet's edges were found."""
    with Image.open(stream) as img:
        img = ImageOps.exif_transpose(img).convert("RGB")
    img.thumbnail((PHOTO_MAX_SIDE, PHOTO_MAX_SIDE))
    corners = find_paper(img)
    if corners:
        img = unwarp(img, corners)
    if mode == "Color":
        img = even_light(img)
    else:
        img = even_light(img.convert("L"))
        if mode == "Lineart":
            img = img.point(lambda v: 255 if v > 150 else 0).convert("1", dither=Image.Dither.NONE)
    if corners:
        img, _ = remove_holes(img, max(img.size) / PHOTO_PAGE_INCHES)
    page_id = uuid.uuid4().hex
    folder = DRAFT / page_id
    folder.mkdir(parents=True)
    img.save(folder / "original.png")
    size = make_derivatives(page_id)
    resolution = max(72, round(max(size) / PHOTO_PAGE_INCHES))
    return {
        "id": page_id, "batch": batch, "side": "front", "mode": mode, "resolution": resolution,
        "size": size, "blank_score": None, "blank": False, "excluded": False, "rev": 0,
        "photo": True,
    }, corners is not None


# ---------------------------------------------------------------- scanner

def reload_config():
    """Reload settings in place without a moment where CONFIG is empty: the scan thread reads
    it without the lock. Keys are replaced first; any that went away are dropped after."""
    fresh = load_config()
    fresh["port"] = CONFIG["port"]
    with config_lock:
        CONFIG.update(fresh)
        for key in [k for k in CONFIG if k not in fresh]:
            del CONFIG[key]


def find_device():
    """The scanner to use, as (device, description, profile), or (None, problem, {}).

    SCANSTATION_DEVICE forces a device. Otherwise the one picked in Settings, else a tested
    one, else the first SANE lists. The USB address changes on replug, so look each time.
    """
    global PROFILE
    profiles = CONFIG.get("scanner_profiles", [])
    if os.environ.get("SCANSTATION_DEVICE"):
        name = os.environ["SCANSTATION_DEVICE"]
        device, desc = name, name
    else:
        try:
            devices = scanners.list_devices(SCANIMAGE)
        except (OSError, subprocess.TimeoutExpired) as exc:
            if isinstance(exc, subprocess.TimeoutExpired):
                return None, "The scanner took too long to answer. Switch it off and on, then try again.", {}
            if isinstance(exc, FileNotFoundError):
                return None, "SANE, the software that runs the scanner, isn't installed. The README has the steps.", {}
            return None, f"The scanner software (SANE) wouldn't start: {exc}", {}
        if not devices:
            return None, "Scanner not found. Check it's plugged in and switched on.", {}
        device, desc = scanners.choose(devices, CONFIG.get("scanner", ""), profiles)
    profile = scanners.profile_for(device, desc, profiles)
    if profile != PROFILE:
        PROFILE = profile
        reload_config()  # this scanner's tuning, with the user's own settings on top
    return device, desc, profile


def scan_args(device, settings, pattern):
    """The scanimage command, from the options this scanner accepts. (args, problem)"""
    width, length = PAPER[settings["paper"]]
    if PROFILE.get("full_length"):
        # Scan the full length and trim the background after: with a shorter length the
        # DR-C125 starts the image about 12 mm into the page (measured 2026-12-09).
        length = MAX_LENGTH
    options = scanners.device_options(SCANIMAGE, device)
    extras = {
        # The driver's deskew cut about 12 mm off the DR-C125's pages; this app straightens.
        "swdeskew": "no",
        "swcrop": "yes" if CONFIG.get("auto_crop") else "no",
        "df-thickness": "yes" if CONFIG.get("double_feed_detection") else "no",
    }
    if not options and device.startswith("canon_dr:"):
        # Could not read the options: use the ones known to work on the DR-C125.
        options = scanners.parse_options(CANON_DR_OPTIONS)
    args, problem = scanners.build_args(SCANIMAGE, device, options, settings, width, length, pattern, extras)
    if scanners.usable(options, "resolution"):
        # The nearest the scanner can do. The page's size in the PDF is worked out from it.
        settings["resolution"] = scanners.pick_resolution(options, settings["resolution"])
    if args and settings.get("replace"):
        # Rescanning one page: one sheet only. scanimage counts sides, so both sides is two.
        args = [a for a in args if not a.startswith("--batch-count")]
        args.append(f"--batch-count={2 if settings['source'] == 'ADF Duplex' else 1}")
    return args, problem


# The DR-C125's options as scanimage -A reports them, in case reading them ever fails.
CANON_DR_OPTIONS = """
    --source ADF Front|ADF Back|ADF Duplex [ADF Front]
    --mode Lineart|Halftone|Gray|Color [Lineart]
    --resolution 100..600dpi [600]
    -t 0..355.6mm [0]
    -l 0..215.9mm [0]
    -x 0..215.9mm [215.9]
    -y 0..355.6mm [279.4]
    --page-width 2.54..218.44mm [215.9]
    --page-height 2.54..355.6mm [279.4]
    --df-thickness[=(yes|no)] [no]
    --swdeskew[=(yes|no)] [no]
    --swcrop[=(yes|no)] [no]
"""


def place_pages(pages, into, split, pages_per_sheet, meta=None):
    """Put a load's pages into the current document, or into new documents.

    into "current": the whole load is added to the current document.
    into "new": split 0 makes one new document; split N makes one per N sheets; split -1
    starts a new document at every blank sheet (all its sides blank), and drops it; split -2
    does the same at every sheet with the separator barcode on either side.
    Returns the numbers of the documents that got pages. The first new document becomes
    the current one, so its details are on screen. A preset's correspondent, type and tags
    (meta) go on each new document.
    """
    if not pages:
        return []
    target = next((d for d in state["docs"] if d["id"] == scan_status["target"]
                   and d["status"] in ("draft", "failed")), None)
    if into == "current":
        doc = target or current_doc()
        doc["status"] = "draft"  # it may have failed to upload; it has changed now
        doc["pages"] += pages
        return [doc["number"]]
    sheets = [pages[i:i + pages_per_sheet] for i in range(0, len(pages), pages_per_sheet)]
    if split in (-1, -2):
        chunks, chunk = [], []
        for sheet in sheets:
            if (all(p["blank"] for p in sheet) if split == -1 else any(p.get("separator") for p in sheet)):
                for p in sheet:
                    shutil.rmtree(DRAFT / p["id"], ignore_errors=True)
                if chunk:
                    chunks.append(chunk)
                chunk = []
            else:
                chunk += sheet
        if chunk:
            chunks.append(chunk)
    elif split == 0:
        chunks = [pages]
    else:
        size = split * pages_per_sheet
        chunks = [pages[i:i + size] for i in range(0, len(pages), size)]
    if not chunks:
        return []
    first = target
    docs = []
    for chunk in chunks:
        if first is not None and not first["pages"] and not docs:
            doc = first  # use the empty document already on screen
        else:
            doc = new_doc()
            state["docs"].append(doc)
        doc["pages"] = chunk
        if meta:
            doc["meta"].update(correspondent=meta["correspondent"], document_type=meta["document_type"],
                               tags=list(meta["tags"]))
        docs.append(doc)
    state["current"] = docs[0]["id"]
    return [d["number"] for d in docs]


# What scanimage says when a scan stops, and what to tell the user.
SCANNER_PROBLEMS = (
    (("jam",), "The paper has jammed, or two sheets fed together. Clear the feeder, then scan the rest."),
    (("cover is open", "cover open"), "The scanner's cover is open. Close it and try again."),
    (("device busy",), "The scanner is busy. Close any other app that's using it, then try again."),
    (("access to resource", "permission denied"), "Scan Station isn't allowed to use the scanner. "
                                                  "The README's section on USB scanners has the fix."),
    (("i/o", "open of device", "invalid argument"), "Lost contact with the scanner. Check its cable, "
                                                    "switch it off and on, then try again."),
)


def scanner_problem(text):
    for words, plain in SCANNER_PROBLEMS:
        if any(word in text.lower() for word in words):
            return f"{plain} (The scanner said: {text})"
    return f"The scan stopped. The scanner said: {text}"


def run_scan(settings, found=None):
    """found: the (device, description) begin_scan has just looked up, so it isn't looked up
    again (`scanimage -L` asks every SANE backend, network ones too, which takes seconds)."""
    tmp = Path(tempfile.mkdtemp(prefix="scan-", dir=DATA))
    try:
        with device_lock:  # finding, asking and scanning, with no button check in between
            device, detail = found or find_device()[:2]
            if not device:
                scan_status.update(error=detail, message="")
                return
            args, problem = scan_args(device, settings, str(tmp / "p%04d.png"))
            if problem:
                scan_status.update(error=problem, message="")
                return
            scan_status.update(message="Rescanning this page" if settings.get("replace") else f"Scanning on {detail}")
            proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            while proc.poll() is None:
                # scanimage writes each page as .part and renames it when the page is complete.
                scan_status["pages"] = len(list(tmp.glob("p*.png")))
                time.sleep(0.5)
            stderr = proc.stderr.read()
        good = []
        for f in sorted(tmp.glob("p*.png")):
            try:
                with Image.open(f) as im:
                    im.load()
                good.append(f)
            except Exception:
                f.unlink(missing_ok=True)

        problem = ""
        if "out of documents" in stderr.lower() and not good:
            problem = "The feeder is empty. Load the pages and try again."
        elif "out of documents" not in stderr.lower():
            lines = [l for l in stderr.splitlines() if l.startswith("scanimage:") and "rounded" not in l]
            if lines or proc.returncode not in (0, 7):
                problem = (scanner_problem(lines[-1].replace("scanimage: ", "")) if lines
                           else f"The scan stopped early, and the scanner didn't say why (code {proc.returncode}).")

        with lock:
            state["batches"] += 1
            batch = state["batches"]
        duplex = settings["source"] == "ADF Duplex"
        pages, cut_short = [], False
        for i, f in enumerate(good):  # slow part, outside the lock so the page stays live
            scan_status["message"] = f"Processing page {i + 1} of {len(good)}"
            side = ("front" if i % 2 == 0 else "back") if duplex else "front"
            try:
                page = ingest(f, batch, settings, side)
            except Exception as exc:  # a full disk, say: keep the pages already done
                problem = (f"Page {i + 1} of {len(good)} couldn't be processed ({exc}), so it and any "
                           "pages after it are missing. Scan them again.")
                cut_short = True
                break
            if settings["split"] == -2 and settings["into"] == "new" and not settings.get("replace"):
                scan_status["message"] = f"Looking for barcodes on page {i + 1} of {len(good)}"
                wanted = CONFIG.get("barcode_split", {}).get("string", "PATCHT")
                page["separator"] = wanted in barcodes(DRAFT / page["id"] / "original.png")
            pages.append(page)

        if settings.get("replace") and pages:
            # Duplex gives both sides of the sheet: keep the side that is being replaced.
            old_side = settings.get("replace_side", "front")
            use = next((p for p in pages if p["side"] == old_side), None)
            if use is None and cut_short:  # only the other side made it: keep the page as it was
                for p in pages:
                    shutil.rmtree(DRAFT / p["id"], ignore_errors=True)
                scan_status.update(error=f"{problem} The old page is still here.", message="")
                return
            use = use or pages[0]
            with lock:
                doc = replace_page(settings["replace"], use)
                save_state()
            for p in pages:
                if p is not use or doc is None:
                    shutil.rmtree(DRAFT / p["id"], ignore_errors=True)
            if doc is None:
                scan_status.update(error="That page was removed, or its document was uploaded, while the scan was running.",
                                   message="")
            elif problem:
                scan_status.update(error=problem, message="")
            else:
                scan_status.update(message=f"Page rescanned in document {doc['number']}.", error="")
            return
        meta = settings.get("meta")
        if meta and settings.get("check_meta"):  # the scanner button's preset: after the scan, not before
            meta = live_meta(meta)
        with lock:
            numbers = place_pages(pages, settings["into"], settings["split"], 2 if duplex else 1, meta)
            save_state()

        kept = sum(1 for p in pages if (DRAFT / p["id"]).exists())
        dropped = (len(pages) - kept) // (2 if duplex else 1)
        if numbers:
            where = (f"document {numbers[0]}" if len(numbers) == 1
                     else f"documents {numbers[0]} to {numbers[-1]}")
            done = f"Added {kept} page{'s' if kept != 1 else ''} to {where}."
            if dropped:
                kind = "barcode" if settings["split"] == -2 else "blank"
                done += f" {dropped} {kind} separator sheet{'s' if dropped != 1 else ''} removed."
        else:
            done = "Only blank sheets came through." if pages else "No pages came through."
        if problem:
            scan_status.update(error=(done + " " if good else "") + problem, message="")
        else:
            scan_status.update(message=done, error="")
    except Exception as exc:  # report, never leave the UI spinning
        scan_status.update(error=f"The scan stopped because something went wrong: {exc}", message="")
    finally:
        scan_status["running"] = False
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- Paperless

# The token lives in the system's secret store: the macOS Keychain through /usr/bin/security,
# or on Linux the Secret Service (GNOME Keyring, KWallet) through secret-tool. It reaches each
# tool on standard input, so it never shows in the process list, and is never written to a file.
# SCANSTATION_TOKEN (or SCANSTATION_TOKEN_FILE) overrides both, for containers and machines
# with no secret store, and for tests. On the network (the container) there is no secret store,
# so a token typed into Settings is kept in the data folder, readable only by Scan Station.

MAC = sys.platform == "darwin"
TOKEN_STORE = "macOS Keychain" if MAC else "system keyring"


def _secret_tool(*args, **kwargs):
    try:
        return subprocess.run(["secret-tool", *args], capture_output=True, text=True, **kwargs)
    except FileNotFoundError:
        raise RuntimeError("secret-tool is not installed. Install libsecret-tools (Debian, Ubuntu) "
                           "or libsecret (Fedora, Arch), or set SCANSTATION_TOKEN.")


def _secret_keys():
    return ["service", CONFIG["keychain_service"], "account", CONFIG["keychain_account"]]


def token_problem():
    """Why the token from the environment cannot be read, or ""."""
    try:
        env_secret("SCANSTATION_TOKEN")
        return ""
    except RuntimeError as exc:
        return str(exc)


def token_file():
    return DATA / ".paperless_token"


def token_saved():
    """True if a token is saved (on the Mac, reads the item's attributes, not the secret)."""
    if token_problem():
        return False
    if env_secret("SCANSTATION_TOKEN"):
        return True
    if SERVER:
        return token_file().exists() and bool(token_file().read_text().strip())
    if MAC:
        out = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", CONFIG["keychain_service"],
             "-a", CONFIG["keychain_account"]], capture_output=True)
        return out.returncode == 0
    try:
        out = _secret_tool("lookup", *_secret_keys())
    except RuntimeError:
        return False
    return out.returncode == 0 and bool(out.stdout.strip())


def save_token(value):
    """Store the token in the system's secret store.

    On the Mac, saving through the security tool (not the app) keeps it the item's trusted
    reader, so reading the token for an upload never asks for permission, even after a rebuild.
    """
    if not re.fullmatch(r"[A-Za-z0-9]{20,200}", value):
        raise ValueError("That doesn't look like a Paperless token. It should be one long run of letters and numbers.")
    if SERVER and env_secret("SCANSTATION_TOKEN"):
        raise ValueError("The token is set in the compose file (SCANSTATION_TOKEN), so change it there.")
    if SERVER:
        DATA.mkdir(parents=True, exist_ok=True)
        tmp = DATA / ".paperless_token.tmp"
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(value)
        tmp.replace(token_file())
        return
    if MAC:
        command = (f"add-generic-password -U -s {CONFIG['keychain_service']} "
                   f"-a {CONFIG['keychain_account']} -l 'Paperless token (Scan Station)' -w {value}\n")
        out = subprocess.run(["/usr/bin/security", "-i"], input=command, capture_output=True, text=True)
    else:
        out = _secret_tool("store", "--label=Paperless token (Scan Station)", *_secret_keys(),
                           input=value)
    if out.returncode != 0 or not token_saved():
        raise RuntimeError(f"The token couldn't be saved in the {TOKEN_STORE}"
                           + (f": {out.stderr.strip()}" if out.stderr.strip() else ""))


def token():
    if env_secret("SCANSTATION_TOKEN"):
        return env_secret("SCANSTATION_TOKEN")
    if SERVER:
        saved = token_file().read_text().strip() if token_file().exists() else ""
        if not saved:
            raise RuntimeError("No Paperless token saved. Add one in Settings.")
        return saved
    if MAC:
        out = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", CONFIG["keychain_service"],
             "-a", CONFIG["keychain_account"], "-w"],
            capture_output=True, text=True)
    else:
        out = _secret_tool("lookup", *_secret_keys())
    if out.returncode != 0 or not out.stdout.strip():
        raise RuntimeError("No Paperless token saved. Add one in Settings.")
    return out.stdout.strip()


class NoAnswer(RuntimeError):
    """Paperless took too long, so an upload may or may not have arrived."""


class PaperlessError(RuntimeError):
    """Paperless answered with an error. status is its HTTP status: 401 is a bad token, 403 a
    good token without the permission."""
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def refused(exc):
    return isinstance(exc, PaperlessError) and exc.status == 403


# What a token needs, as Paperless names the permissions in the ui_settings reply.
NEED_UPLOAD = "add_document"
NEED_TASKS = "view_paperlesstask"
NO_TASKS = ("This token isn't allowed to see Paperless's tasks, so Scan Station can't tell when a "
            "document has arrived. To fix that, give the user PaperlessTask: View in Paperless.")


def paperless(method, path, timeout=120, **kwargs):
    if not CONFIG.get("paperless_url"):
        raise RuntimeError("No Paperless address set. Add it in Settings.")
    url = CONFIG["paperless_url"].rstrip("/") + path
    headers = {"Authorization": f"Token {token()}", "Accept": "application/json"}
    where = CONFIG["paperless_url"]
    try:
        resp = requests.request(method, url, headers=headers, timeout=timeout, **kwargs)
    except requests.exceptions.SSLError:
        raise RuntimeError(f"There's a problem with the security certificate at {where}") from None
    except requests.ReadTimeout:
        raise NoAnswer("Paperless took too long to answer" + (
            ", so it may have the document already. Check Paperless before you upload it again"
            if method == "POST" else "")) from None
    except requests.RequestException:
        raise RuntimeError(f"Scan Station can't reach Paperless at {where}. Check the address, and "
                           "that Paperless is running") from None
    if resp.status_code >= 400:
        # Paperless answers a bad token with 401, or 403 if it takes logins from a reverse proxy.
        if resp.status_code == 403 and "invalid token" in (resp.text or "").lower():
            resp.status_code = 401
        raise PaperlessError(paperless_error(resp), resp.status_code)
    try:
        return resp.json()
    except ValueError:
        raise RuntimeError(f"Something answered at {where}, but it wasn't Paperless. Check the address, "
                           "and that no other login page is in the way") from None


def paperless_error(resp):
    """Paperless's refusal in words. Its web server answers some refusals with an HTML page."""
    text = resp.text or ""
    if resp.status_code == 401:
        return "Paperless refused the token. Copy it again from My Profile in Paperless"
    if resp.status_code == 403:
        return ("Paperless didn't allow that. The token's user is missing a permission: see "
                "Paperless permissions in Scan Station's README")
    try:  # Paperless's own words, without the JSON round them
        text = str(resp.json()["detail"])
    except (ValueError, KeyError, TypeError):
        pass
    if "html" not in resp.headers.get("Content-Type", "") and not text.lstrip().startswith("<"):
        return f"Paperless replied {resp.status_code}: {text[:300]}"
    if resp.status_code == 400:
        # Django's bare "Bad Request (400)" page: almost always ALLOWED_HOSTS. With PAPERLESS_URL
        # set, Paperless only answers to that host name (and localhost).
        host = urllib.parse.urlsplit(CONFIG["paperless_url"]).hostname or "this address"
        return (f"Paperless refused the address {CONFIG['paperless_url']} (400 Bad Request). "
                f"With PAPERLESS_URL set, Paperless only accepts its own address: add {host} to "
                f"PAPERLESS_ALLOWED_HOSTS in Paperless's settings, then restart Paperless")
    words = " ".join(re.sub(r"<(script|style)\b.*?</\1>|<[^>]+>", " ", text, flags=re.S | re.I).split())
    return f"Paperless replied {resp.status_code}: {words[:200]}"


def list_all(path, timeout=120):
    items, url = [], f"{path}?page_size=500&ordering=name"
    while url:
        data = paperless("GET", url, timeout=timeout)
        items += [{"id": x["id"], "name": x["name"]} for x in data["results"]]
        nxt = data.get("next")
        url = nxt[nxt.index("/api/"):] if nxt else None
    return items


def build_pdf(pages):
    quality = CONFIG["jpeg_quality"]
    images = []
    for page in pages:
        with Image.open(page_dir(page["id"]) / "original.png") as img:
            img.load()
            buf = io.BytesIO()
            dpi = (page["resolution"], page["resolution"])
            if img.mode == "1":
                img.save(buf, format="PNG", dpi=dpi)  # line art stays lossless and small
            else:
                img = img.convert("L") if img.mode in ("L", "LA", "I;16") else img.convert("RGB")
                img.save(buf, format="JPEG", quality=quality, dpi=dpi, optimize=True)
            images.append(buf.getvalue())
    return img2pdf.convert(images)


def pdf_name(meta):
    """The PDF's file name, without .pdf: the title, or just "Scan". With no title, Paperless
    (or the user's own workflows) decides the title, so the file name suggests nothing."""
    title = (meta.get("title") or "").strip()
    return re.sub(r"[^\w\- ]+", "", title)[:80].strip() or "Scan"


def copy_folder():
    """Where to keep a copy of every PDF uploaded, if anywhere. In the container (server mode)
    only SCANSTATION_COPY_DIR can set it, so nobody can make the app write elsewhere."""
    folder = os.environ.get("SCANSTATION_COPY_DIR") or ("" if SERVER else CONFIG.get("copy_folder") or "")
    return Path(folder).expanduser() if folder else None


def copy_folder_ready():
    """Before uploading: the copy folder (if any) exists and can be written. Raises if not."""
    folder = copy_folder()
    if folder:
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RuntimeError(f"Scan Station couldn't make the copy folder {folder} ({exc.strerror})") from exc
        if not os.access(folder, os.W_OK):
            raise RuntimeError(f"Scan Station isn't allowed to save in the copy folder {folder}")


def free_path(folder, safe):
    """A dated name for a PDF that no other file in the folder has."""
    stem = f"{time.strftime('%Y-%m-%d %H%M%S')} {safe}"
    path, n = folder / f"{stem}.pdf", 1
    while path.exists():
        n += 1
        path = folder / f"{stem} {n}.pdf"
    return path


def save_copy(pdf, safe):
    folder = copy_folder()
    if not folder:
        return
    folder.mkdir(parents=True, exist_ok=True)
    free_path(folder, safe).write_bytes(pdf)


def upload(doc):
    """Build and upload one document. Called by the upload worker, outside the lock."""
    pages = [p for p in doc["pages"] if not p["excluded"]]
    pdf = build_pdf(pages)
    OUTBOX.mkdir(parents=True, exist_ok=True)
    meta = doc["meta"]
    title = (meta.get("title") or "").strip()
    safe = pdf_name(meta)
    pdf_path = free_path(OUTBOX, safe)
    copy_folder_ready()  # before sending, so a copy problem stops the upload cleanly
    pdf_path.write_bytes(pdf)

    data = []
    if title:
        data.append(("title", title))
    if meta.get("created"):  # a date only, so no time zone can move it to another day
        data.append(("created", meta["created"]))
    if not CONFIG.get("upload_only"):  # their fields are hidden, so nothing unseen is sent
        for key in ("correspondent", "document_type"):
            if meta.get(key):
                data.append((key, str(int(meta[key]))))
        for tag in meta.get("tags") or []:
            data.append(("tags", str(int(tag))))
    try:
        task_id = paperless(
            "POST", "/api/documents/post_document/", data=data,
            files={"document": (f"{safe}.pdf", pdf, "application/pdf")})
    except Exception:
        pdf_path.unlink(missing_ok=True)  # the pages are still in the draft
        raise
    remember_sent(doc, pages[0])  # for the duplicate warning; the pages are still here
    # The copy only once Paperless has it, so a failed upload (and each retry) leaves none.
    note = ""
    try:
        save_copy(pdf, safe)
    except OSError as exc:
        note = f"The copy couldn't be saved in {copy_folder()} ({exc.strerror})."
    return task_id, pdf_path, note


def task_info(task_id):
    results = paperless("GET", f"/api/tasks/?task_id={task_id}")
    if isinstance(results, dict):  # newer Paperless pages the task list
        results = results.get("results", [])
    return results[0] if results else {"status": "PENDING"}


def task_document(info):
    """The new document's id. Older Paperless says related_document; newer says
    related_document_ids or result_data.document_id."""
    ids = info.get("related_document_ids") or []
    return (info.get("related_document") or (ids[0] if ids else None)
            or (info.get("result_data") or {}).get("document_id"))


def task_reason(info):
    data = info.get("result_data")
    return info.get("result") or (data.get("error") if isinstance(data, dict) else None) \
        or "it didn't say why"


STALLED = "Paperless hasn't finished with it after 15 minutes"


worker_running = threading.Event()


def worker():
    """Upload queued documents one at a time, then follow them until Paperless is done."""
    try:
        while True:
            with lock:
                doc = next((d for d in state["docs"] if d["status"] == "queued"), None)
                if doc:
                    doc["status"], doc["message"] = "uploading", "Uploading"
                    save_state()
            if doc:
                try:
                    task_id, pdf_path, note = upload(doc)
                    with lock:
                        remove_page_files(doc)
                        doc.update(status="processing", task_id=task_id, pdf=str(pdf_path),
                                   uploaded_at=time.time(), message="Paperless is processing it" + (f". {note}" if note else ""))
                        save_state()
                except Exception as exc:
                    with lock:
                        doc.update(status="failed", message=("" if isinstance(exc, NoAnswer) else "Not uploaded. ")
                                                            + f"{str(exc).rstrip('.')}. "
                                                            "The pages are still here.")
                        save_state()
                continue

            with lock:
                waiting = [d for d in state["docs"] if d["status"] == "processing"]
                if not waiting and not any(d["status"] == "queued" for d in state["docs"]):
                    worker_running.clear()  # under the lock, so a new send starts a new worker
                    return
            for doc in waiting:
                before = dict(doc)
                try:
                    info = task_info(doc["task_id"])
                except Exception as exc:
                    with lock:
                        why = NO_TASKS if refused(exc) else f"{str(exc).rstrip('.')}."
                        doc.update(unconfirmed=True, message=f"{why} The PDF is kept at {doc['pdf']}.")
                        if doc != before:  # only when there's news, or every open page reloads
                            save_state()
                    continue
                with lock:
                    if doc.pop("unconfirmed", None):
                        doc["message"] = "Paperless is processing it"
                    # Older Paperless reports SUCCESS, newer success.
                    status = str(info.get("status") or "").upper()
                    if status == "SUCCESS":
                        Path(doc["pdf"]).unlink(missing_ok=True)
                        related = task_document(info)
                        doc.update(status="done", message="In Paperless", pdf=None,
                                   document_url=document_link(related) if related else None)
                        if doc["document_url"]:
                            note_sent_url(doc["id"], doc["document_url"])
                    elif status in ("FAILURE", "REVOKED"):
                        forget_sent(doc["id"])  # not in Paperless, so nothing to warn about later
                        doc.update(status="rejected",
                                   message=f"Paperless couldn't add it: {str(task_reason(info)).rstrip('.')}. "
                                           f"The PDF is kept at {doc['pdf']}.")
                    elif time.time() - doc.get("uploaded_at", 0) > TASK_TIMEOUT:
                        # Keep checking: a slow Paperless is not a failed one.
                        doc.update(unconfirmed=True, message=f"{STALLED}. Scan Station is still checking. "
                                   f"Paperless's task list may say what's wrong. The PDF is kept at {doc['pdf']}.")
                    if doc != before:
                        save_state()
            time.sleep(3)
    except BaseException:
        worker_running.clear()  # so the next upload starts a new one
        raise


def recheck_stalled():
    with lock:
        for doc in state["docs"]:
            if (doc["status"] == "rejected" and doc.get("task_id")
                    and "after 15 minutes" in (doc.get("message") or "")):
                doc.update(status="processing", message="Paperless is processing it")


def start_worker():
    if not worker_running.is_set():
        worker_running.set()
        threading.Thread(target=worker, daemon=True).start()


# ---------------------------------------------------------------- routes

def link_base():
    """Where the user's browser opens Paperless: the API's address unless a link address is set
    (in a container the API address is often an internal one, like http://paperless:8000)."""
    return (CONFIG.get("paperless_link_url") or CONFIG["paperless_url"]).rstrip("/")


def document_link(number):
    return f"{link_base()}/documents/{number}/details"


def with_links(docs):
    """Documents with their Open in Paperless links built from the current link address, so
    changing it fixes links already made."""
    out = []
    for doc in docs:
        found = re.search(r"/documents/(\d+)/details$", doc.get("document_url") or "")
        out.append({**doc, "document_url": document_link(found.group(1))} if found else doc)
    return out


def public_state():
    return {
        "docs": with_links(state["docs"]),
        "current": state["current"],
        "scan": scan_status,
        "options": {"sources": SOURCES, "modes": MODES, "resolutions": RESOLUTIONS,
                    "papers": list(PAPER), "splits": SPLITS, "barcodes": bool(ZBARIMG),
                    "barcode_string": CONFIG.get("barcode_split", {}).get("string", "PATCHT")},
        "defaults": CONFIG["defaults"],
        "paperless_url": CONFIG["paperless_url"],
        "presets": presets,
        "changes": changes,
    }


def ok():
    save_state()
    return jsonify(public_state())


ALLOWED_HOSTS = {f"127.0.0.1:{CONFIG['port']}", f"localhost:{CONFIG['port']}"}

# Server mode (the container): SCANSTATION_HOST makes the app listen on the network, so any
# device can use it, behind a password. Without SCANSTATION_HOST it only answers this computer.
SERVER = bool(os.environ.get("SCANSTATION_HOST"))
try:
    PASSWORD, PASSWORD_PROBLEM = (env_secret("SCANSTATION_PASSWORD") if SERVER else ""), ""
except RuntimeError as exc:
    PASSWORD, PASSWORD_PROBLEM = "", str(exc)
# For a reverse proxy that already asks for a login (Authelia, Authentik and the like).
LOGIN = SERVER and os.environ.get("SCANSTATION_NO_LOGIN") != "1"
OPEN_PATHS = {"/login", "/api/health", "/manifest.webmanifest", "/sw.js", "/static/style.css"}
_failures = []  # times of recent wrong passwords, for slowing down guessing
MAX_FAILURES, FAILURE_WINDOW = 10, 600


def session_key():
    """A random key for signing login cookies, made once and kept in the data folder."""
    path = DATA / ".session_key"
    DATA.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(os.urandom(32))
    return path.read_bytes()


def password_mark():
    """Ties a login to the current password, so changing the password signs everyone out."""
    return hmac.new(app.secret_key, PASSWORD.encode(), hashlib.sha256).hexdigest()[:16]


if SERVER:
    TOKEN_STORE = "data folder"
    app.secret_key = session_key()
    app.config.update(SESSION_COOKIE_NAME="scanstation", SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=os.environ.get("SCANSTATION_HTTPS") == "1",
                      PERMANENT_SESSION_LIFETIME=30 * 24 * 3600)


def public_host():
    """The host name the browser used, as a reverse proxy passes it on."""
    return request.headers.get("X-Forwarded-Host", request.host).split(",")[0].strip()


@app.before_request
def guard():
    origin = request.headers.get("Origin")
    if not SERVER:
        # Refuse requests addressed to any other host name (DNS rebinding), and cross-site
        # POSTs from other web pages, which browsers send without asking first.
        if request.host not in ALLOWED_HOSTS:
            abort(403)
        if request.method != "GET" and origin and origin.split("//", 1)[-1] not in ALLOWED_HOSTS:
            abort(403)
        return None
    # Server mode: changes only from this app's own pages, and only once logged in.
    if request.method not in ("GET", "HEAD") and origin and origin.split("//", 1)[-1] != public_host():
        abort(403)
    if not LOGIN or request.path in OPEN_PATHS or request.path.startswith("/static/icons/"):
        return None
    if session.get("ok") == password_mark():
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "Please log in again"}), 401
    return redirect("/login")


@app.get("/api/health")
def health():
    # https_only lets the login page say why a plain http:// address can't keep a login.
    return jsonify({"ok": True, "https_only": SERVER and app.config.get("SESSION_COOKIE_SECURE", False)})


@app.get("/login")
def login_page():
    if not LOGIN:
        return redirect("/")
    return send_from_directory(HERE / "static", "login.html")


@app.post("/login")
def login():
    if not LOGIN:
        return redirect("/")
    now = time.time()
    _failures[:] = [f for f in _failures if now - f < FAILURE_WINDOW]
    if len(_failures) >= MAX_FAILURES:
        return redirect("/login?wait=1")
    given = request.form.get("password", "")
    if not hmac.compare_digest(given.encode(), PASSWORD.encode()):
        _failures.append(now)
        time.sleep(1)
        return redirect("/login?wrong=1")
    session.clear()
    session.permanent = True
    session["ok"] = password_mark()
    return redirect("/")


@app.post("/logout")
def logout():
    session.clear()
    return redirect("/login" if LOGIN else "/")


@app.get("/manifest.webmanifest")
def manifest():
    return send_from_directory(HERE / "static", "manifest.webmanifest",
                               mimetype="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    resp = send_from_directory(HERE / "static", "sw.js", mimetype="text/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


ERRORS = {
    400: "Scan Station didn't understand that. Reload the page and try again.",
    403: "Scan Station refused that. Open it at the address you logged in at, then try again.",
    404: "That's no longer here. It may have been changed or removed in another window.",
}


@app.errorhandler(HTTPException)
def in_words(err):
    """The page shows "error", so each refusal says something useful. Ours come with a
    description; the rest have Flask's, which means little to most people."""
    code = err.code or 500
    if code < 400:
        return err  # a redirect
    ours = err.description if err.description != type(err).description else None
    text = ours or ERRORS.get(code) or "Something went wrong in Scan Station. Its log has the details."
    if request.path.startswith("/api/"):
        return jsonify({"error": text}), code
    return text, code, {"Content-Type": "text/plain; charset=utf-8"}


@app.errorhandler(413)
def too_large(err):
    return jsonify({"error": "That picture is too large (the limit is 40 MB)."}), 413


@app.get("/")
def index():
    return send_from_directory(HERE / "static", "index.html")


@app.get("/api/state")
def get_state():
    with lock:
        return jsonify(public_state())


_usb = {"at": 0.0, "sig": ""}


def usb_signature():
    """A short fingerprint of the USB devices plugged in, which changes when one is plugged in,
    unplugged or switched off and on. Read from the system, never from the scanner (asking a
    scanner can wake or upset it), and at most every 2 seconds. "" where it can't be read."""
    if time.time() - _usb["at"] < 2:
        return _usb["sig"]
    text = ""
    try:
        if Path("/dev/bus/usb").is_dir():  # Linux and the container
            text = ",".join(sorted(str(p) for p in Path("/dev/bus/usb").glob("*/*")))
        elif MAC:  # each device's name, place and id (a new id after a replug)
            out = subprocess.run(["/usr/sbin/ioreg", "-p", "IOUSB", "-w0"], capture_output=True,
                                 text=True, timeout=5).stdout
            text = ",".join(" ".join(m) for m in re.findall(r"\+-o (.+?)\s+<class \w+, (id 0x[0-9a-f]+)", out))
    except (OSError, subprocess.TimeoutExpired):
        pass
    _usb.update(at=time.time(), sig=format(zlib.crc32(text.encode()), "x") if text else "")
    return _usb["sig"]


@app.get("/api/changes")
def get_changes():
    """Cheap enough to ask every few seconds: has anything changed, and is a scan running?
    A scan from the scanner's button, or from another device, starts without the page.
    usb changes when a USB device comes or goes, so the page looks for the scanner again."""
    return jsonify({"changes": changes, "running": scan_status["running"], "usb": usb_signature()})


@app.get("/api/scanner")
def get_scanner():
    """The scanner in use, whether it is tested, what it can do, and every scanner SANE sees."""
    # Wait for the button check (it opens the scanner every second): a scanner that's open
    # elsewhere is left out of the list, so without this the page said no scanner was found.
    # A scan holds the lock throughout, so don't wait for one to finish.
    locked = device_lock.acquire(timeout=20)
    try:
        try:
            devices = scanners.list_devices(SCANIMAGE)
        except (OSError, subprocess.TimeoutExpired):
            devices = []
        profiles = CONFIG.get("scanner_profiles", [])
        listed = [{"key": scanners.scanner_key(n, d), "description": d, "backend": n.split(":", 1)[0],
                   "tested": bool(scanners.profile_for(n, d, profiles).get("tested"))} for n, d in devices]
        device, detail, profile = find_device()
        sources = list(SOURCES)
        if device:
            try:
                options = scanners.device_options(SCANIMAGE, device)
                sources = scanners.sources_offered(options) if options else sources
            except (OSError, subprocess.TimeoutExpired):
                pass
    finally:
        if locked:
            device_lock.release()
    return jsonify({"found": bool(device), "device": device, "detail": detail,
                    "tested": bool(profile.get("tested")), "profile": profile.get("name", ""),
                    "sources": sources, "devices": listed})


def scan_settings(body):
    """The scan settings in a request (or a preset), and a problem if any are unknown."""
    try:
        settings = {
            "source": body.get("source"), "mode": body.get("mode"),
            "resolution": int(body.get("resolution") or 0), "paper": body.get("paper"),
            "split": int(body.get("split") or 0),
            "into": body.get("into") if body.get("into") in ("current", "new") else "new",
        }
    except (TypeError, ValueError):
        return None, "Scan Station doesn't know one of those scan options. Reload the page and try again."
    if settings["split"] not in SPLITS:
        return None, "Scan Station doesn't know that way of splitting. Reload the page and try again."
    if (settings["source"] not in SOURCES or settings["mode"] not in MODES
            or settings["resolution"] not in RESOLUTIONS or settings["paper"] not in PAPER):
        return None, "Scan Station doesn't know one of those scan options. Reload the page and try again."
    return settings, ""


def clean_meta(meta):
    """A preset's Paperless details: ids only, nothing else."""
    meta = meta if isinstance(meta, dict) else {}
    try:
        return {"correspondent": int(meta["correspondent"]) if meta.get("correspondent") else None,
                "document_type": int(meta["document_type"]) if meta.get("document_type") else None,
                "tags": [int(t) for t in meta.get("tags") or []]}
    except (TypeError, ValueError):
        return {"correspondent": None, "document_type": None, "tags": []}


@app.post("/api/scan")
def start_scan():
    body = request.get_json()
    settings, problem = scan_settings(body)
    if problem:
        return jsonify({"error": problem}), 400
    if body.get("meta") and settings["into"] == "new":
        settings["meta"] = clean_meta(body["meta"])
    if settings["split"] == -2 and not ZBARIMG:
        return jsonify({"error": "Splitting at barcode sheets needs a program called zbar, which isn't installed"}), 400
    problem = begin_scan(settings)
    if problem:
        return jsonify({"error": problem}), 409
    return jsonify(public_state())


def begin_scan(settings, found=None):
    """Start a scan in the background. Returns a problem, or "" once it has started.
    found: (device, description) when the caller has just found the scanner (the button)."""
    if scan_status["running"]:
        return "Already scanning"
    if found:
        device, detail = found
    else:
        with device_lock:  # not while a button check has the scanner open
            device, detail, _ = find_device()  # before making a document, so a failed scan leaves none
    if not device:
        return detail
    with lock:
        if scan_status["running"]:
            return "Already scanning"
        DATA.mkdir(parents=True, exist_ok=True)
        if settings["into"] == "current":
            doc = current_doc()  # make sure there is a draft to scan into
        else:  # a fresh document, unless the one on screen is still empty
            doc = current_doc(create=False)
            if doc is None or doc["pages"]:
                doc = new_doc()
                state["docs"].append(doc)
                state["current"] = doc["id"]
        save_state()
        scan_status.update(running=True, pages=0, message="Starting", error="", target=doc["id"])
    threading.Thread(target=run_scan, args=(settings, (device, detail)), daemon=True).start()
    return ""


# The scanner's own button. Every second or so, while nothing is scanning, `scanimage -A` reads
# the button sensor; a press starts a scan with the chosen preset (or the default settings) as
# new documents. Off unless switched on in Settings, because each check opens the scanner.

BUTTON_EVERY = 1.0


def button_settings():
    cfg = CONFIG.get("scanner_button", {})
    preset = (next((p for p in presets if p["id"] == cfg.get("preset")), None)
              or next((p for p in presets if p["id"] == DEFAULT_PRESET), None))
    settings, problem = scan_settings({**(preset or {**CONFIG["defaults"], "split": 0}), "into": "new"})
    if settings and preset:
        settings["meta"] = clean_meta(preset.get("meta"))
        settings["check_meta"] = True  # checked against Paperless once scanned (see live_meta)
    return settings, problem


def live_meta(meta):
    """A preset's ids, less any Paperless no longer has (a deleted tag would fail the upload).
    As saved if Paperless can't be asked: the upload then says what's wrong."""
    if CONFIG.get("upload_only"):
        return meta  # kept with the document but not sent, so there's nothing to check
    have = {}
    for kind in ("correspondents", "document_types", "tags"):
        try:
            have[kind] = {x["id"] for x in list_all(f"/api/{kind}/", timeout=10)}
        except Exception as exc:
            if not refused(exc):
                return meta
            have[kind] = None  # this token can't see the list: keep the preset's ids for it
    keep = lambda kind, value: value if have[kind] is None or value in have[kind] else None
    return {"correspondent": keep("correspondents", meta["correspondent"]),
            "document_type": keep("document_types", meta["document_type"]),
            "tags": [t for t in meta["tags"] if keep("tags", t) is not None]}


def watch_button():
    device, detail, found_at, was_down = None, "", 0.0, False
    while True:
        time.sleep(BUTTON_EVERY)
        if not CONFIG.get("scanner_button", {}).get("enabled"):
            was_down = False
            continue
        if scan_status["running"]:
            continue            # a button still held when the scan ends doesn't start another
        try:
            with device_lock:
                if not device or time.time() - found_at > 60:
                    device, detail, _ = find_device()
                    found_at = time.time()
                    if not device:
                        continue
                run = subprocess.run([SCANIMAGE, "-d", device, "-A"], capture_output=True,
                                     text=True, timeout=15)
            if run.returncode != 0:
                # Replugged (a new USB address), switched off, or busy in another app: look it up
                # again in 10 seconds, not every second (a lookup asks every SANE backend).
                found_at = min(found_at, time.time() - 50)
                continue
            out = run.stdout
        except (OSError, subprocess.TimeoutExpired):
            device = None
            continue
        down = scanners.pressed(out)
        if down and not was_down:
            settings, problem = button_settings()
            if not problem and settings["split"] == -2 and not ZBARIMG:
                problem = "its preset splits at barcode sheets, which needs a program called zbar"
            problem = problem or begin_scan(settings, (device, detail))  # just read, so no lookup
            if problem:
                scan_status.update(error=f"Scanner button: {problem}", message="")
        was_down = down


_button_thread = []


def start_button_watch():
    if not _button_thread:
        _button_thread.append(threading.Thread(target=watch_button, daemon=True))
        _button_thread[0].start()


@app.post("/api/pages/<page_id>/items")
def separate_items(page_id):
    """Several receipts or cards on one page: each becomes a document of its own, with the
    page's correspondent, type and tags. The page itself goes."""
    with lock:
        doc, page = find_page(page_id)
        editable(doc)
        if scanning_into(doc):
            return jsonify({"error": "Wait for the scan to finish"}), 409
        page = dict(page)
    with Image.open(page_dir(page_id) / "original.png") as img:
        img.load()
    items = find_items(img, page.get("resolution") or 300)
    if len(items) < 2:
        return jsonify({"error": "Scan Station couldn't find separate items on this page. Scan them with the lid "
                        "open or a dark sheet over them, with "
                        "at least 1 cm between them."}), 400
    made = []
    for item in items:
        new_id = uuid.uuid4().hex
        (DRAFT / new_id).mkdir(parents=True)
        item.save(DRAFT / new_id / "original.png")
        size = make_derivatives(new_id)
        made.append(dict(page, id=new_id, size=size, rev=0, crop=None, blank=False, excluded=False,
                         blank_score=None, holes=0))
    with lock:
        doc, still = next(((d, p) for d in state["docs"] for p in d["pages"] if p["id"] == page_id),
                          (None, None))
        if doc is None or doc["status"] not in ("draft", "failed"):
            for p in made:
                shutil.rmtree(DRAFT / p["id"], ignore_errors=True)
            return jsonify({"error": "That page has been removed, or its document is being uploaded"}), 409
        doc["pages"].remove(still)
        shutil.rmtree(DRAFT / page_id, ignore_errors=True)
        at = state["docs"].index(doc) + 1
        new = []
        for p in made:
            d = new_doc()
            d["meta"].update(correspondent=doc["meta"]["correspondent"],
                             document_type=doc["meta"]["document_type"], tags=list(doc["meta"]["tags"]))
            d["pages"] = [p]
            new.append(d)
        state["docs"][at:at] = new
        if not doc["pages"]:
            state["docs"].remove(doc)
        state["current"] = new[0]["id"]
        if not scan_status["running"]:
            scan_status.update(error="", message=f"Separated {len(new)} items into documents "
                               f"{new[0]['number']} to {new[-1]['number']}.")
        return ok()


@app.post("/api/pages/<page_id>/rescan")
def rescan(page_id):
    """Scan one sheet to replace a page, with the scan settings sent."""
    settings, problem = scan_settings(request.get_json())
    if problem:
        return jsonify({"error": problem}), 400
    if scan_status["running"]:
        return jsonify({"error": "Already scanning"}), 409
    with device_lock:  # not while a button check has the scanner open
        device, detail, _ = find_device()
    if not device:
        return jsonify({"error": detail}), 409
    with lock:
        if scan_status["running"]:
            return jsonify({"error": "Already scanning"}), 409
        doc, page = find_page(page_id)
        editable(doc)
        settings.update(replace=page_id, replace_side=page.get("side", "front"))
        DATA.mkdir(parents=True, exist_ok=True)
        scan_status.update(running=True, pages=0, message="Getting the scanner ready to rescan this page", error="", target=doc["id"])
    threading.Thread(target=run_scan, args=(settings, (device, detail)), daemon=True).start()
    return jsonify(public_state())


@app.post("/api/presets")
def add_preset():
    body = request.get_json()
    name = str(body.get("name") or "").strip()[:60]
    if not name:
        return jsonify({"error": "Give the preset a name"}), 400
    settings, problem = scan_settings(body)
    if problem:
        return jsonify({"error": problem}), 400
    preset = {"id": uuid.uuid4().hex, "name": name, **{k: settings[k] for k in
              ("source", "mode", "resolution", "paper", "split")}, "meta": clean_meta(body.get("meta"))}
    with lock:
        same = next((p for p in presets if p["name"].lower() == name.lower()), None)
        if same:  # saving under an existing name replaces it
            preset["id"] = same["id"]
            presets[presets.index(same)] = preset
        else:
            presets.append(preset)
        save_presets()
        return ok()


@app.post("/api/presets/<preset_id>/delete")
def delete_preset(preset_id):
    if preset_id == DEFAULT_PRESET:
        return jsonify({"error": "The Default preset can't be deleted. To change it, save a preset named Default"}), 400
    with lock:
        presets[:] = [p for p in presets if p["id"] != preset_id]
        save_presets()
        return ok()


@app.post("/api/photo")
def add_photo():
    """A photo of a page, as a new document or added to the one on screen. No scanner needed."""
    into = "current" if request.form.get("into") == "current" else "new"
    mode = request.form.get("mode") if request.form.get("mode") in MODES else "Color"
    photo = request.files.get("photo")
    replace = request.form.get("replace") or None
    if photo is None:
        return jsonify({"error": "No photo was sent"}), 400
    with lock:
        if replace:
            doc, _ = find_page(replace)
            editable(doc)
            if scanning_into(doc):
                return jsonify({"error": "Wait for the scan to finish"}), 409
        target = current_doc(create=False) if into == "current" else None
        if target and scanning_into(target):
            return jsonify({"error": "Wait for the scan to finish"}), 409
        target_id = target["id"] if target else None
        state["batches"] += 1
        batch = state["batches"]
    DATA.mkdir(parents=True, exist_ok=True)
    try:  # the slow part, outside the lock
        page, found = ingest_photo(photo.stream, mode, batch)
    except (OSError, ValueError, Image.DecompressionBombError):
        return jsonify({"error": "Scan Station can't read that file as a picture."}), 400
    with lock:
        if replace:
            doc = replace_page(replace, page)
            if doc is None:
                shutil.rmtree(DRAFT / page["id"], ignore_errors=True)
                return jsonify({"error": "That page has been removed, or its document is being uploaded"}), 409
            if not scan_status["running"]:
                scan_status.update(error="", message=f"Page replaced with a photo in document {doc['number']}.")
            return ok()
        doc = next((d for d in state["docs"] if d["id"] == target_id
                    and d["status"] in ("draft", "failed") and not scanning_into(d)), None)
        if doc is None:  # a new document, unless the one on screen is still empty
            doc = current_doc(create=False)
            if doc is None or doc["pages"] or scanning_into(doc):
                doc = new_doc()
                state["docs"].append(doc)
        doc["status"] = "draft"
        doc["pages"].append(page)
        state["current"] = doc["id"]
        if not scan_status["running"]:
            scan_status.update(error="", message=f"Added a photo to document {doc['number']}."
                               + ("" if found else " Couldn't find the page's edges, so the whole"
                                  " photo is kept: crop it if needed."))
        return ok()


@app.post("/api/docs")
def create_doc():
    with lock:
        doc = current_doc(create=False)
        if doc and not doc["pages"]:  # reuse an empty draft rather than pile up empties
            return ok()
        doc = new_doc()
        state["docs"].append(doc)
        state["current"] = doc["id"]
        return ok()


@app.post("/api/docs/<doc_id>/select")
def select_doc(doc_id):
    with lock:
        find_doc(doc_id)
        state["current"] = doc_id
        return ok()


@app.post("/api/docs/<doc_id>/meta")
def set_meta(doc_id):
    body = request.get_json()
    created = str(body.get("created") or "").strip()
    # Only what was sent is changed, so two devices can fill in different details at once.
    if created:
        try:
            created = datetime.date.fromisoformat(created).isoformat()  # 20261210 -> 2026-12-10
        except ValueError:
            return jsonify({"error": "The date should look like 2026-12-10"}), 400
    with lock:
        doc = find_doc(doc_id)
        editable(doc)
        sent = {
            "title": str(body.get("title") or "")[:200],
            "created": created,
            "correspondent": int(body["correspondent"]) if body.get("correspondent") else None,
            "document_type": int(body["document_type"]) if body.get("document_type") else None,
            "tags": [int(t) for t in body.get("tags") or []],
        }
        doc["meta"] = {**EMPTY_META, **doc["meta"], **{k: v for k, v in sent.items() if k in body}}
        return ok()


@app.post("/api/duplicates")
def duplicates():
    """Which of these documents look like something already uploaded, or like an earlier one
    in the same list. A warning only: the upload is the user's call."""
    ids = request.get_json().get("ids") or []
    if not CONFIG.get("duplicate_warning", True):
        return jsonify({"duplicates": [], "unchecked": []})
    give_up = time.time() + DUP_SECONDS
    with lock:
        docs = [(d["id"], d["number"], next((dict(p) for p in d["pages"] if not p["excluded"]), None))
                for d in state["docs"] if d["id"] in ids and d["status"] in ("draft", "failed")]
    docs.sort(key=lambda d: ids.index(d[0]))
    sent, earlier, found, unchecked = load_sent(), [], [], []
    for doc_id, number, page in docs:
        if page is None:
            continue
        if time.time() > give_up:
            unchecked.append(number)
            continue
        try:
            mask = ink_mask(page)
        except OSError:
            continue
        like = looks_sent(mask, sent, skip={doc_id})
        if like:
            found.append({"id": doc_id, "number": number, "like": {
                "number": like["number"], "name": like["name"], "url": like.get("url"),
                "at": time.strftime("%-d %b %Y", time.localtime(like["at"]))}})
        else:
            rough = rough_print(mask)
            twin = next((n for n, m, r in earlier if rough_distance(rough, r) <= 0.2
                         and changed_patches(mask, m) < DUP_PATCHES), None)
            if twin:
                found.append({"id": doc_id, "number": number, "twin": twin})
        earlier.append((number, mask, rough_print(mask)))
    return jsonify({"duplicates": found, "unchecked": unchecked})


@app.get("/api/docs/<doc_id>/pdf")
def download_pdf(doc_id):
    """The document as a PDF, as it would be uploaded, to save or share."""
    with lock:
        doc = find_doc(doc_id)
        pages = [dict(p) for p in doc["pages"] if not p["excluded"]]
        name = pdf_name(doc["meta"])
    if not pages or not all((DRAFT / p["id"]).exists() for p in pages):
        return jsonify({"error": "This document has no pages"}), 404
    try:
        pdf = build_pdf(pages)
    except FileNotFoundError:
        return jsonify({"error": "A page changed while the PDF was being made. Try again."}), 409
    return send_file(io.BytesIO(pdf), mimetype="application/pdf", as_attachment=True,
                     download_name=f"{name}.pdf")


@app.post("/api/docs/<doc_id>/order")
def reorder(doc_id):
    ids = request.get_json().get("ids", [])
    with lock:
        doc = find_doc(doc_id)
        editable(doc)
        by_id = {p["id"]: p for p in doc["pages"]}
        if sorted(ids) != sorted(by_id):
            return jsonify({"error": "The pages were changed in another window. Try again."}), 409
        doc["pages"] = [by_id[i] for i in ids]
        return ok()


@app.post("/api/docs/<doc_id>/discard")
def discard(doc_id):
    with lock:
        doc = find_doc(doc_id)
        if doc["status"] in ("queued", "uploading"):
            abort(409, "This document is being uploaded")
        if scanning_into(doc):
            abort(409, "Wait for the scan to finish")
        remove_page_files(doc)
        state["docs"].remove(doc)
        if state["current"] == doc_id:
            drafts = [d for d in state["docs"] if d["status"] in ("draft", "failed")]
            state["current"] = drafts[-1]["id"] if drafts else None
        return ok()


@app.post("/api/docs/bulk-discard")
def bulk_discard():
    """Discard every selected document that is not being sent."""
    with lock:
        docs = selected_drafts(request.get_json().get("ids") or [])
        if scan_status["running"]:  # leave the document being scanned into
            docs = [d for d in docs if not scanning_into(d)]
        if not docs:
            return jsonify({"error": "None of the selected documents can be discarded right now"}), 400
        for doc in docs:
            remove_page_files(doc)
            state["docs"].remove(doc)
        if not any(d["id"] == state["current"] for d in state["docs"]):
            drafts = [d for d in state["docs"] if d["status"] in ("draft", "failed")]
            state["current"] = drafts[-1]["id"] if drafts else None
        return ok()


@app.post("/api/docs/clear-finished")
def clear_finished():
    with lock:
        state["docs"] = [d for d in state["docs"] if d["status"] != "done"]
        if not any(d["id"] == state["current"] for d in state["docs"]):
            state["current"] = None
        return ok()


@app.post("/api/docs/<doc_id>/send")
def send_one(doc_id):
    with lock:
        doc = find_doc(doc_id)
        queue(doc)
        start_worker()
        return ok()


@app.post("/api/send-all")
def send_all():
    with lock:
        drafts = [d for d in state["docs"] if d["status"] in ("draft", "failed")
                  and any(not p["excluded"] for p in d["pages"])]
        if scan_status["running"]:  # leave the document being scanned into
            drafts = [d for d in drafts if not scanning_into(d)]
        if not drafts:
            return jsonify({"error": "There's nothing ready to upload"}), 400
        for doc in drafts:
            queue(doc)
        start_worker()
        return ok()


def queue(doc):
    editable(doc)
    if not any(not p["excluded"] for p in doc["pages"]):
        abort(409, "This document has no pages to upload")
    if scanning_into(doc):
        abort(409, "Wait for the scan to finish")
    doc.update(status="queued", message="Waiting to upload")
    if state["current"] == doc["id"]:
        state["current"] = None


def selected_drafts(ids):
    """The ticked documents that can be changed; any removed in another window are left out."""
    return [d for d in state["docs"] if d["id"] in ids and d["status"] in ("draft", "failed")]


@app.post("/api/docs/bulk-meta")
def bulk_meta():
    """Set correspondent and document type, add tags, or clear titles on several documents."""
    body = request.get_json()
    with lock:
        docs = selected_drafts(body.get("ids") or [])
        if not docs:
            return jsonify({"error": "None of the selected documents can be changed right now"}), 400
        for doc in docs:
            editable(doc)
            meta = doc["meta"]
            if body.get("correspondent"):
                meta["correspondent"] = int(body["correspondent"])
            if body.get("document_type"):
                meta["document_type"] = int(body["document_type"])
            for tag in body.get("add_tags") or []:
                if int(tag) not in meta["tags"]:
                    meta["tags"].append(int(tag))
            if body.get("clear_title"):
                meta["title"] = ""
        return ok()


@app.post("/api/send-selected")
def send_selected():
    with lock:
        docs = [d for d in selected_drafts(request.get_json().get("ids") or [])
                if any(not p["excluded"] for p in d["pages"])]
        if scan_status["running"]:
            docs = [d for d in docs if not scanning_into(d)]
        if not docs:
            return jsonify({"error": "None of the selected documents are ready to upload"}), 400
        for doc in docs:
            queue(doc)
        start_worker()
        return ok()


@app.post("/api/pages/<page_id>/rotate")
def rotate(page_id):
    degrees = int(request.get_json().get("degrees", 90))
    if degrees not in (90, 180, 270):
        abort(400)
    with lock:
        doc, page = find_page(page_id)
        editable(doc)
        folder = page_dir(page_id)
        cropped = (folder / "base.png").exists()
        path = folder / ("base.png" if cropped else "original.png")
        with Image.open(path) as img:
            img.load()
            # PIL rotates anticlockwise; the UI's 90 means clockwise.
            rotated = img.rotate(-degrees, expand=True)
        rotated.save(path)
        if cropped:
            if page.get("crop"):
                page["crop"] = rotate_box(page["crop"], degrees)
            make_full_preview(page_id)
            apply_crop(page)
        else:
            page["size"] = make_derivatives(page_id)
            page["rev"] += 1
        return ok()


def rotate_box(box, degrees):
    """A crop box in fractions (left, top, right, bottom), turned clockwise with the page."""
    for _ in range(degrees // 90):
        left, top, right, bottom = box
        box = [1 - bottom, left, 1 - top, right]
    return box


def apply_crop(page):
    """Write original.png (and the JPEGs) from base.png and the page's crop box."""
    folder = page_dir(page["id"])
    with Image.open(folder / "base.png") as img:
        img.load()
        w, h = img.size
        if page.get("crop"):
            left, top, right, bottom = page["crop"]
            img = img.crop((round(left * w), round(top * h), round(right * w), round(bottom * h)))
        img.save(folder / "original.png")
    page["size"] = make_derivatives(page["id"])
    page["rev"] += 1


def make_full_preview(page_id):
    """Preview of the uncropped page, shown while cropping."""
    folder = page_dir(page_id)
    with Image.open(folder / "base.png") as img:
        img.load()
        view = img.convert("L") if img.mode in ("1", "L") else img.convert("RGB")
        view.thumbnail((PREVIEW_LONG_SIDE, PREVIEW_LONG_SIDE))
        view.save(folder / "full.jpg", quality=85)


@app.post("/api/pages/<page_id>/crop")
def crop(page_id):
    """Crop a page to a box given in fractions of the uncropped page, or undo the crop (box null).

    The uncropped page is kept as base.png, so a crop can always be changed or undone.
    """
    box = request.get_json().get("box")
    if box is not None:
        try:
            box = [min(1.0, max(0.0, float(v))) for v in box]
        except (TypeError, ValueError):
            abort(400)
        if len(box) != 4 or box[2] - box[0] < 0.05 or box[3] - box[1] < 0.05:
            abort(400, "The crop is too small")
        if box[0] <= 0.001 and box[1] <= 0.001 and box[2] >= 0.999 and box[3] >= 0.999:
            box = None  # the whole page: same as no crop
    with lock:
        doc, page = find_page(page_id)
        editable(doc)
        folder = page_dir(page_id)
        if not (folder / "base.png").exists():
            if box is None:
                return ok()
            shutil.copyfile(folder / "original.png", folder / "base.png")
            make_full_preview(page_id)
        page["crop"] = box
        apply_crop(page)
        return ok()


@app.post("/api/pages/<page_id>/exclude")
def exclude(page_id):
    excluded = bool(request.get_json().get("excluded"))
    with lock:
        doc, page = find_page(page_id)
        editable(doc)
        page["excluded"] = excluded
        return ok()


@app.post("/api/pages/<page_id>/split")
def split(page_id):
    """Move this page and every page after it into a new document, placed just after."""
    with lock:
        doc, page = find_page(page_id)
        editable(doc)
        if scanning_into(doc):
            abort(409, "Wait for the scan to finish")
        i = doc["pages"].index(page)
        if i == 0:
            abort(409, "This is already the first page")
        new = new_doc()
        new["pages"], doc["pages"] = doc["pages"][i:], doc["pages"][:i]
        state["docs"].insert(state["docs"].index(doc) + 1, new)
        state["current"] = new["id"]
        return ok()


@app.get("/pages/<page_id>/<kind>.jpg")
def page_image(page_id, kind):
    if kind not in ("thumb", "preview", "full"):
        abort(404)
    path = page_dir(page_id) / f"{kind}.jpg"
    if kind == "full" and not path.exists():
        path = page_dir(page_id) / "preview.jpg"  # never cropped: the preview is the full page
    if not path.exists():
        abort(404)
    resp = send_file(path, mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


# ---------------------------------------------------------------- settings
# Each setting the page can change: (path in CONFIG, kind, limits). Everything else stays
# in config.json for whoever builds the app.

SETTINGS = {
    "paperless_url": ("url", None),
    "paperless_link_url": ("linkurl", None),
    "scanner": ("scanner", None),
    "rotate_degrees": ("choice", [0, 90, 180, 270]),
    "deskew": ("bool", None),
    "double_feed_detection": ("bool", None),
    "colour.correction": ("bool", None),
    "colour.saturation": ("number", (0.3, 1.5)),
    "colour.brightness": ("number", (0.7, 1.3)),
    "grey_when_colourless": ("bool", None),
    "show_through.remove": ("bool", None),
    "punch_holes.remove": ("bool", None),
    "blank_page.leave_out": ("bool", None),
    "duplicate_warning": ("bool", None),
    "upload_only": ("bool", None),
    "blank_page.max_dark_percent": ("number", (0.0, 1.0)),
    "jpeg_quality": ("number", (40, 95)),
    "copy_folder": ("folder", None),
    "scanner_button.enabled": ("bool", None),
    "scanner_button.preset": ("preset", None),
}


def get_path(config, path):
    for key in path.split("."):
        config = config.get(key, {}) if isinstance(config, dict) else {}
    return config


def settings_values(config):
    values = {}
    for path in SETTINGS:
        value = get_path(config, path)
        if path == "colour.correction" and value == {}:
            value = True
        values[path] = value
    return values


def write_overrides(overrides):
    """Save overrides to DATA/config.json, then reload CONFIG in place."""
    user = DATA / "config.json"
    DATA.mkdir(parents=True, exist_ok=True)
    if overrides:
        tmp = user.with_suffix(".tmp")
        tmp.write_text(json.dumps(overrides, indent=2))
        tmp.replace(user)
    else:
        user.unlink(missing_ok=True)
    reload_config()


@app.get("/api/settings")
def get_settings():
    return jsonify({"values": settings_values(CONFIG), "defaults": settings_values(base_config()),
                    "token_saved": token_saved(), "token_store": TOKEN_STORE,
                    "token_from_env": not token_problem() and bool(env_secret("SCANSTATION_TOKEN")),
                    "token_problem": token_problem(),
                    "paperless_url_from_env": bool(os.environ.get("SCANSTATION_PAPERLESS_URL")),
                    "link_url_from_env": bool(os.environ.get("SCANSTATION_PAPERLESS_LINK_URL")),
                    "upload_only_from_env": upload_only_env() is not None,
                    "copy_dir_from_env": os.environ.get("SCANSTATION_COPY_DIR", ""),
                    "server": SERVER, "login": LOGIN, "version": VERSION})


@app.post("/api/settings")
def set_settings():
    body = request.get_json().get("values") or {}
    forget_token = False
    user = DATA / "config.json"
    overrides = json.loads(user.read_text()) if user.exists() else {}
    for path, value in body.items():
        if path not in SETTINGS:
            abort(400, f"Scan Station has no setting called {path}. If it was just updated, restart it.")
        kind, limits = SETTINGS[path]
        if path == "upload_only" and upload_only_env() is not None:
            continue  # set by the compose file
        if kind == "url":
            value = str(value).strip().rstrip("/")
            if os.environ.get("SCANSTATION_PAPERLESS_URL"):
                # Set by whoever runs the container: a login must not be able to point the
                # token at another server.
                if value != os.environ["SCANSTATION_PAPERLESS_URL"].strip().rstrip("/"):
                    return jsonify({"error": "The Paperless address is set in the compose file (SCANSTATION_PAPERLESS_URL), so change it there"}), 400
                continue
            if not re.fullmatch(r"https?://[^\s/]+(/[^\s]*)?", value):
                return jsonify({"error": "The Paperless address should start with https:// (or http://)"}), 400
            if SERVER and value != CONFIG["paperless_url"].rstrip("/"):
                if env_secret("SCANSTATION_TOKEN"):
                    # The compose file's token must not be sent to an address someone typed here.
                    return jsonify({"error": "The token is set in the compose file, so set the address "
                                             "there too (SCANSTATION_PAPERLESS_URL)"}), 400
                # A saved token goes no further than the address it was saved for.
                forget_token = True
        elif kind == "linkurl":
            value = str(value or "").strip().rstrip("/")
            if os.environ.get("SCANSTATION_PAPERLESS_LINK_URL"):
                continue  # set by the compose file
            if value and not re.fullmatch(r"https?://[^\s/]+(/[^\s]*)?", value):
                return jsonify({"error": "The address for links should start with https:// (or http://)"}), 400
        elif kind == "bool":
            value = bool(value)
        elif kind == "preset":
            value = str(value or "")
            if value and not any(p["id"] == value for p in presets):
                return jsonify({"error": "That preset no longer exists"}), 400
        elif kind == "folder":
            value = str(value or "").strip()
            if SERVER:
                # The page sends back what it was shown, SCANSTATION_COPY_DIR's value: that's fine.
                if value and value != os.environ.get("SCANSTATION_COPY_DIR", ""):
                    return jsonify({"error": "The copy folder is set in the compose file (SCANSTATION_COPY_DIR), so change it there"}), 400
                continue
            if value and not Path(value).expanduser().is_absolute():
                return jsonify({"error": "The copy folder needs a full path, like /Users/you/Documents/Scans"}), 400
        elif kind == "scanner":
            value = str(value or "")  # "" is automatic; otherwise "backend|model" from the list
        elif kind == "choice":
            value = int(value)
            if value not in limits:
                abort(400)
        else:
            value = float(value)
            if not limits[0] <= value <= limits[1]:
                return jsonify({"error": f"That's out of range: {path} goes from {limits[0]} to {limits[1]}"}), 400
            if path == "jpeg_quality":
                value = int(value)
        # Store only what differs from the built-in setting.
        keys = path.split(".")
        target = overrides
        for key in keys[:-1]:
            target = target.setdefault(key, {})
        if value == settings_values(base_config())[path]:
            target.pop(keys[-1], None)
        else:
            target[keys[-1]] = value
    overrides = {k: v for k, v in overrides.items() if v != {}}
    with lock:
        write_overrides(overrides)
    if forget_token and token_file().exists():
        token_file().unlink()
        reply = get_settings().get_json()
        reply["token_forgotten"] = True
        return jsonify(reply)
    return get_settings()


@app.post("/api/settings/reset")
def reset_settings():
    """Put the page's settings back; keep the Paperless address and anything set by hand."""
    user = DATA / "config.json"
    overrides = json.loads(user.read_text()) if user.exists() else {}
    for path in SETTINGS:
        if path in ("paperless_url", "paperless_link_url", "scanner"):
            continue
        keys = path.split(".")
        target = overrides
        for key in keys[:-1]:
            target = target.get(key, {})
        if isinstance(target, dict):
            target.pop(keys[-1], None)
    overrides = {k: v for k, v in overrides.items() if v != {}}
    with lock:
        write_overrides(overrides)
    return get_settings()


@app.post("/api/settings/token")
def set_token():
    try:
        save_token(str(request.get_json().get("token") or "").strip())
    except (ValueError, RuntimeError) as exc:
        return jsonify({"error": str(exc)}), 400
    return get_settings()


@app.post("/api/settings/test")
def test_connection():
    """Check the saved address and token by asking Paperless who we are."""
    try:
        try:
            me = paperless("GET", "/api/ui_settings/")
        except PaperlessError as exc:
            if exc.status != 403:
                raise
            return jsonify(limited_token_test())
        user = (me.get("user") or {}).get("username") or "your account"
        perms = me.get("permissions")
        if perms is None:  # an older Paperless that doesn't list them
            return jsonify({"ok": True, "message": f"Connected to Paperless as {user}."})
        if NEED_UPLOAD not in perms:
            return jsonify({"ok": False, "message": f"Connected to Paperless as {user}, but this "
                            "token isn't allowed to upload. Give the user Document: Add in Paperless."})
        if NEED_TASKS not in perms:
            return jsonify({"ok": True, "message": f"Connected to Paperless as {user}. Uploads will "
                            f"work, but Scan Station will keep every PDF. {NO_TASKS}"})
        return jsonify({"ok": True, "message": f"Connected to Paperless as {user}."})
    except RuntimeError as exc:
        return jsonify({"ok": False, "message": f"{str(exc).rstrip('.')}."})


def limited_token_test():
    """The token works but can't read UI settings, so Paperless won't list its permissions.
    Nothing else names the user either, so just try the task list."""
    message = ("Connected to Paperless. This token has limited permissions, so Scan Station can't "
               "check that it's allowed to upload. Upload a test page to find out.")
    try:
        paperless("GET", "/api/tasks/?task_id=scan-station-test")
    except Exception as exc:
        if refused(exc):
            message += f" {NO_TASKS}"
    return {"ok": True, "message": message}


@app.get("/api/paperless/meta")
def paperless_meta():
    """The pick lists. A list this token may not see comes back empty and named in unavailable,
    so a limited token still works. Upload only doesn't ask Paperless for them at all."""
    if CONFIG.get("upload_only"):
        return jsonify({"upload_only": True, "unavailable": [],
                        "tags": [], "correspondents": [], "document_types": []})
    out = {"upload_only": False, "unavailable": []}
    try:
        for kind in ("tags", "correspondents", "document_types"):
            try:
                out[kind] = list_all(f"/api/{kind}/")
            except PaperlessError as exc:
                if exc.status != 403:
                    raise
                out[kind] = []
                out["unavailable"].append(kind)
    except Exception as exc:
        return jsonify({"error": f"{str(exc).rstrip('.')}."}), 502
    return jsonify(out)


if __name__ == "__main__":
    import fcntl
    DATA.mkdir(parents=True, exist_ok=True)
    _lock = open(DATA / ".app.lock", "w")  # shared with the Mac app: one copy at a time
    try:
        fcntl.flock(_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("Scan Station is already running (the Mac app or another browser copy).")
    if PASSWORD_PROBLEM:
        sys.exit(PASSWORD_PROBLEM)
    if token_problem():
        sys.exit(token_problem())
    if SERVER and LOGIN and not PASSWORD:
        sys.exit("Set SCANSTATION_PASSWORD (or SCANSTATION_PASSWORD_FILE) for the login, or "
                 "SCANSTATION_NO_LOGIN=1 if a reverse proxy already asks for one.")
    recheck_stalled()
    if any(d["status"] == "processing" for d in state["docs"]):
        start_worker()
    start_button_watch()
    host = os.environ.get("SCANSTATION_HOST", "127.0.0.1") if SERVER else "127.0.0.1"
    if SERVER:
        print(f"Scan Station listening on {host}:{CONFIG['port']}"
              + ("" if LOGIN else " with no login (SCANSTATION_NO_LOGIN=1)"), flush=True)
    app.run(host=host, port=CONFIG["port"], threaded=True)
