#!/usr/bin/env python3
"""Checks for bugs found in the 0.4.1 code review, so they stay fixed.

Run from the repository root with the project's Python:  python tools/review_test.py
Uses the stand-in scanner; no hardware, Paperless or network.
"""

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.update(SCANSTATION_DATA=tempfile.mkdtemp(prefix="scan-review-"),
                  SCANSTATION_SCANIMAGE=str(ROOT / "tools" / "fake_scanimage.py"),
                  SCANSTATION_TOKEN="0123456789abcdef0123456789abcdef",
                  FAKE_KINDS="text,text,text,text,text,text",
                  PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
os.environ.pop("SCANSTATION_HOST", None)
sys.path.insert(0, str(ROOT))
import app  # noqa: E402
import scanners  # noqa: E402

PORT = app.CONFIG["port"]
client = app.app.test_client()
BASE = f"http://127.0.0.1:{PORT}"
failures = []


def check(ok, what):
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        failures.append(what)


def get(path):
    return client.get(path, base_url=BASE).get_json()


def post(path, body=None):
    return client.post(path, json=body or {}, base_url=BASE)


def scan(into, wait=True, during=None):
    r = post("/api/scan", {"source": "ADF Duplex", "mode": "Gray", "resolution": 150, "paper": "A4",
                           "split": 0, "into": into})
    assert r.status_code == 200, r.get_json()
    if during:
        time.sleep(0.6)
        during()
    while wait and get("/api/state")["scan"]["running"]:
        time.sleep(0.3)
    return get("/api/state")


def doc_by_number(state, number):
    return next(d for d in state["docs"] if d["number"] == number)


# 1. A load goes to the document the scan started for, whatever is selected meanwhile.
s = scan("new")
first = s["current"]
first_number = doc_by_number(s, 1)["number"]
check(len(doc_by_number(s, 1)["pages"]) == 6, "first scan made document 1 with 6 pages")


def pick_another():
    post("/api/docs")  # a new, empty document becomes the selected one


s = scan("current", during=pick_another)
check(len(doc_by_number(s, 1)["pages"]) == 12, "Scan more went into document 1 though document 2 was selected meanwhile")
check(len(doc_by_number(s, 2)["pages"]) == 0, "nothing landed in document 2")

# The document being scanned into is protected even when it is not the one selected.
post(f"/api/docs/{first}/select")
holder = {}


def discard_target():
    post("/api/docs/" + s["docs"][1]["id"] + "/select")  # select document 2
    holder["r"] = post(f"/api/docs/{first}/discard")


s = scan("current", during=discard_target)
check(holder["r"].status_code == 409, "the document being scanned into cannot be discarded mid-scan")
check(any(d["id"] == first for d in s["docs"]), "document 1 still exists")

# 2. Saving Settings during a scan never leaves the scan reading a half-empty config.
seen = []
stop = threading.Event()


def reader():
    while not stop.is_set():
        try:
            app.CONFIG["blank_page"]["max_dark_percent"]
        except KeyError:
            seen.append(1)


t = threading.Thread(target=reader)
t.start()
for _ in range(300):
    app.reload_config()
stop.set()
t.join()
check(not seen, "config reload never shows a half-empty config to another thread")

# 3. A failed option read is not remembered.
real_run = scanners.subprocess.run


class Failed:
    returncode, stdout, stderr = 1, "", "scanimage: open of device failed: Device busy"


scanners._cache.clear()
scanners.subprocess.run = lambda *a, **k: Failed()
os.environ["FAKE_DEVICES"] = "fujitsu"
check(scanners.device_options("fake", "fujitsu:fi-6130dj:12345") == {} and "fujitsu:fi-6130dj:12345" not in scanners._cache,
      "the failure is not cached")
scanners.subprocess.run = real_run
check("source" in scanners.device_options(str(ROOT / "tools" / "fake_scanimage.py"), "fujitsu:fi-6130dj:12345"),
      "the next read asks the scanner again rather than reusing the failure")
os.environ.pop("FAKE_DEVICES")

# 4. A missing secret file gives a clear message, not a crash.
os.environ["SCANSTATION_TOKEN_FILE"] = "/nonexistent/token"
try:
    app.env_secret("SCANSTATION_TOKEN")
    check(False, "missing secret file reported")
except RuntimeError as exc:
    check("SCANSTATION_TOKEN_FILE" in str(exc), f"missing secret file reported clearly: {exc}")
os.environ.pop("SCANSTATION_TOKEN_FILE")

print("FAIL" if failures else "PASS")
sys.exit(1 if failures else 0)
