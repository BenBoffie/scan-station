#!/usr/bin/env python3
"""End-to-end check with a stand-in scanner and a stand-in Paperless. No hardware or network.

Run from the repository root with the project's Python:  python tools/smoke_test.py
Set SMOKE_KEYRING=1 to also save and read a token in the real secret store (the Linux CI job
does this inside a throwaway keyring; it uses its own service name, so it never touches a
real token, but on a Mac it writes a test item to your Keychain).
"""

import json
import os
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "smoketesttoken0123456789abcdef"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakePaperless(BaseHTTPRequestHandler):
    """Just enough of the Paperless API, answering in the newer (lowercase) task format."""
    uploads = []
    asked = []   # every path asked for
    refuse = 0   # refuse this many uploads, as a Paperless that's down would
    forbid = set()  # paths answered 403, as for a token without that permission
    perms = ["add_document", "view_paperlesstask", "view_uisettings", "view_tag",
             "view_correspondent", "view_documenttype"]

    def log_message(self, *args):
        pass

    def reply(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def authorised(self):
        if self.headers.get("Authorization") != f"Token {TOKEN}":
            self.reply({"detail": "Invalid token."}, 401)
            return False
        return True

    def do_GET(self):
        if not self.authorised():
            return
        path = self.path.split("?")[0]
        FakePaperless.asked.append(path)
        if path in FakePaperless.forbid:
            self.reply({"detail": "You do not have permission to perform this action."}, 403)
        elif path == "/api/ui_settings/":
            self.reply({"user": {"username": "smoke"}, "permissions": FakePaperless.perms})
        elif path in ("/api/tags/", "/api/correspondents/", "/api/document_types/"):
            self.reply({"count": 1, "next": None, "results": [{"id": 3, "name": "Acme"}]})
        elif path == "/api/tasks/":
            self.reply({"count": 1, "next": None, "results": [
                {"status": "success", "related_document_ids": [7], "result_data": {"document_id": 7}}]})
        else:
            self.reply({"detail": "Not found."}, 404)

    def do_POST(self):
        if not self.authorised():
            return
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if FakePaperless.refuse:
            FakePaperless.refuse -= 1
            self.reply({"detail": "Paperless is down."}, 503)
            return
        FakePaperless.uploads.append(body)
        self.reply("6a2f0c1e-0000-4000-8000-000000000001")


def check(condition, what):
    print(("ok   " if condition else "FAIL ") + what)
    if not condition:
        sys.exit(1)


def check_limited_token(app, get, post):
    """A token with only some Paperless permissions, as for upload-only use."""
    full = list(FakePaperless.perms)
    meta = get("/api/paperless/meta")
    check(meta["unavailable"] == [] and meta["tags"], "all lists load with a full token")

    FakePaperless.forbid = {"/api/tags/", "/api/document_types/"}
    meta = get("/api/paperless/meta")
    check(sorted(meta["unavailable"]) == ["document_types", "tags"] and meta["tags"] == []
          and meta["correspondents"], f"a refused list is named, the rest still load: {meta}")
    live = app.live_meta({"correspondent": 9, "document_type": 4, "tags": [12]})
    check(live == {"correspondent": None, "document_type": 4, "tags": [12]},
          f"a preset keeps the ids it can't check, drops the ones Paperless lacks: {live}")
    FakePaperless.forbid = set()

    test = lambda: post("/api/settings/test").get_json()
    FakePaperless.perms = [p for p in full if p != "view_paperlesstask"]
    r = test()
    check(r["ok"] and "PaperlessTask: View" in r["message"], f"test warns without task access: {r}")
    FakePaperless.perms = [p for p in full if p != "add_document"]
    r = test()
    check(not r["ok"] and "isn't allowed to upload" in r["message"], f"test fails without upload: {r}")
    FakePaperless.perms = full

    FakePaperless.forbid = {"/api/ui_settings/"}
    r = test()
    check(r["ok"] and "limited permissions" in r["message"]
          and "tasks" not in r["message"], f"test passes for a token that can't read UI settings: {r}")
    FakePaperless.forbid = {"/api/ui_settings/", "/api/tasks/"}
    r = test()
    check(r["ok"] and "PaperlessTask: View" in r["message"], f"and says when it can't see tasks: {r}")

    if os.environ.get("SCANSTATION_TOKEN") == TOKEN:
        FakePaperless.forbid = set()
        os.environ["SCANSTATION_TOKEN"] = "wrong"
        r = test()
        os.environ["SCANSTATION_TOKEN"] = TOKEN
        check(not r["ok"] and "refused the token" in r["message"], f"a bad token is still called bad: {r}")

    # An upload whose task the token can't see: kept, and says why, until it can.
    FakePaperless.forbid = {"/api/tasks/"}
    pdf = Path(tempfile.mkdtemp(prefix="scan-station-outbox-")) / "kept.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    doc = {"id": "limitedtoken", "status": "processing", "task_id": "t1", "pdf": str(pdf),
           "uploaded_at": time.time(), "message": "", "pages": [],
           "meta": {"title": "", "created": None, "correspondent": None, "document_type": None, "tags": []}}
    with app.lock:
        app.state["docs"].append(doc)
    app.start_worker()
    for _ in range(40):
        if "PaperlessTask: View" in doc["message"]:
            break
        time.sleep(0.25)
    check(doc["status"] == "processing" and "PaperlessTask: View" in doc["message"] and pdf.exists(),
          f"a task the token can't see keeps the PDF and says why: {doc['message']}")
    seen = next(d for d in app.public_state()["docs"] if d["id"] == "limitedtoken")
    check(seen.get("unconfirmed") and seen["pdf"] == str(pdf), "the page is told, so it can offer to remove it")
    twin = {**doc, "id": "takenoff", "pdf": str(pdf.with_name("takenoff.pdf"))}
    Path(twin["pdf"]).write_bytes(b"%PDF-1.4")
    with app.lock:
        app.state["docs"].append(twin)
    r = app.app.test_client().post("/api/docs/takenoff/discard", base_url=f"http://127.0.0.1:{app.CONFIG['port']}")
    check(r.status_code == 200 and all(d["id"] != "takenoff" for d in app.state["docs"])
          and Path(twin["pdf"]).exists(), "taken off the list, its PDF is kept")
    FakePaperless.forbid = set()
    for _ in range(40):
        if doc["status"] == "done":
            break
        time.sleep(0.25)
    check(doc["status"] == "done" and not pdf.exists(), "and finishes once the task can be seen")
    with app.lock:
        app.state["docs"].remove(doc)
        app.save_state()


def check_upload_only(app, get, post):
    """Upload only: the Paperless lists are never asked for, and saved choices never sent."""
    lists = {"/api/tags/", "/api/correspondents/", "/api/document_types/"}
    meta = {"title": "Only this", "created": "2026-12-23", "correspondent": 3, "document_type": 3, "tags": [3]}
    page = next(p for d in app.state["docs"] for p in d["pages"] if (app.page_dir(p["id"]) / "original.png").exists())

    def send():
        before = len(FakePaperless.uploads)
        app.upload({"id": "uploadonly", "pages": [{**page, "excluded": False}], "meta": dict(meta)})
        app.forget_sent("uploadonly")
        check(len(FakePaperless.uploads) == before + 1, "one upload sent")
        return FakePaperless.uploads[-1]

    body = send()
    check(all(b'name="%s"' % k in body for k in (b"correspondent", b"document_type", b"tags")),
          "with it off, the choices are sent")
    check(post("/api/settings", {"values": {"upload_only": True}}).get_json()["values"]["upload_only"],
          "upload only turned on")
    FakePaperless.asked.clear()
    r = get("/api/paperless/meta")
    check(r["upload_only"] and not (r["tags"] or r["correspondents"] or r["document_types"]), "no lists in upload only")
    saved = {k: meta[k] for k in ("correspondent", "document_type", "tags")}
    check(app.live_meta(saved) == saved, "a preset's choices are kept")
    body = send()
    check(not any(b'name="%s"' % k in body for k in (b"correspondent", b"document_type", b"tags"))
          and b"Only this" in body and b"2026-12-23" in body, "only title and date are sent")
    check(not lists & set(FakePaperless.asked), "Paperless wasn't asked for its lists")

    os.environ["SCANSTATION_UPLOAD_ONLY"] = "false"
    app.reload_config()
    r = post("/api/settings", {"values": {"upload_only": True}}).get_json()
    check(r["upload_only_from_env"] and not r["values"]["upload_only"], "the environment variable wins over Settings")
    os.environ["SCANSTATION_UPLOAD_ONLY"] = "true"
    app.reload_config()
    check(get("/api/settings")["values"]["upload_only"], "SCANSTATION_UPLOAD_ONLY=true turns it on")
    del os.environ["SCANSTATION_UPLOAD_ONLY"]
    post("/api/settings", {"values": {"upload_only": False}})
    check(not get("/api/paperless/meta")["upload_only"], "and off again")


def check_review_fixes(app, get, post, paperless_port):
    """Bugs found reading through the whole app, December 2026."""
    page = next(p for d in app.state["docs"] for p in d["pages"] if (app.page_dir(p["id"]) / "original.png").exists())
    doc = lambda n: {"id": f"same{n}", "number": n, "pages": [{**page, "excluded": False}], "meta": dict(app.EMPTY_META)}

    # Two uploads in one second must not share a file: the PDF is kept until Paperless has it.
    clock, app.time.strftime = app.time.strftime, lambda *a: "2026-12-23 100000"
    try:
        kept = [app.upload(doc(n))[1] for n in (1, 2)]
    finally:
        app.time.strftime = clock
    check(kept[0] != kept[1] and all(p.exists() for p in kept), "two PDFs in one second are both kept")
    for n, p in enumerate(kept, 1):
        p.unlink()
        app.forget_sent(f"same{n}")

    r = post(f"/api/pages/{page['id']}/crop", {"box": [0, 0, 0.01, 0.01]})
    check(r.status_code == 400 and r.get_json()["error"] == "The crop is too small", "a refused crop says why")
    r = post("/api/docs/nothere/select")
    check(r.status_code == 404 and "no longer here" in r.get_json()["error"], "a missing document says so")

    draft = next(d for d in app.state["docs"] if d["pages"] and d["status"] in ("draft", "failed"))
    r = post("/api/docs/bulk-meta", {"ids": ["gone", draft["id"]], "clear_title": True})
    check(r.status_code == 200, "bulk changes go ahead when a ticked document has gone")

    url = app.CONFIG["paperless_url"]
    app.CONFIG["paperless_url"] = f"http://127.0.0.1:{free_port()}"
    r = post("/api/settings/test").get_json()
    app.CONFIG["paperless_url"] = url
    check(not r["ok"] and "can't reach Paperless" in r["message"] and "HTTPConnection" not in r["message"],
          f"an unreachable Paperless is explained: {r['message']}")

    check("jammed" in app.scanner_problem("sane_start: Document feeder jammed"), "a jam is explained")

    # A page that can't be processed: the ones before it are kept, and an upload that failed is a
    # draft again once pages are added.
    draft["status"] = "failed"
    post(f"/api/docs/{draft['id']}/select")
    before, real, calls = len(draft["pages"]), app.ingest, []

    def ingest(*args):
        calls.append(1)
        if len(calls) == 3:
            raise OSError("No space left on device")
        return real(*args)
    app.ingest = ingest
    kinds = os.environ.get("FAKE_KINDS")
    os.environ["FAKE_KINDS"] = "text,text,text,text"
    try:
        r = post("/api/scan", {"source": "ADF Duplex", "mode": "Gray", "resolution": 150, "paper": "A4",
                               "split": 0, "into": "current"})
        check(r.status_code == 200, "scan started")
        for _ in range(240):
            if not app.scan_status["running"]:
                break
            time.sleep(0.25)
    finally:
        app.ingest = real
        os.environ["FAKE_KINDS"] = kinds
    check(len(draft["pages"]) == before + 2 and "Page 3" in app.scan_status["error"],
          f"pages before a failure are kept: {len(calls)} read, {app.scan_status}")
    check(draft["status"] == "draft", "a failed document with new pages is a draft again")

    def scan_failing_at(page_number, path, body):
        """Run a scan where one page fails half made, as a full disk would do it."""
        real, calls = app.make_derivatives, []

        def failing(*args):
            calls.append(1)
            if len(calls) == page_number:
                raise OSError("No space left on device")
            return real(*args)
        app.make_derivatives = failing
        folders = set(app.DRAFT.iterdir())
        os.environ["FAKE_KINDS"] = "text,text"
        try:
            r = post(path, body)
            check(r.status_code == 200, "scan started")
            for _ in range(240):
                if not app.scan_status["running"]:
                    break
                time.sleep(0.25)
        finally:
            app.make_derivatives = real
            os.environ["FAKE_KINDS"] = kinds
        check(set(app.DRAFT.iterdir()) == folders, "no half-made page left behind")
        return app.scan_status["error"]

    scan = {"source": "ADF Duplex", "mode": "Gray", "resolution": 150, "paper": "A4", "split": 0}
    count = len(app.state["docs"])
    for _ in range(2):  # a new scan opens an empty document first, and the next scan uses it
        error = scan_failing_at(1, "/api/scan", {**scan, "into": "new"})
    check("Page 1" in error and len(app.state["docs"]) == count + 1 and not app.current_doc()["pages"],
          f"when page 1 fails, one empty document is left and used again: {error}")
    back = next(p for p in draft["pages"] if p["side"] == "back")
    for n in (1, 2):
        pages = [dict(p) for p in draft["pages"]]
        error = scan_failing_at(n, f"/api/pages/{back['id']}/rescan", scan)
        check(draft["pages"] == pages and (app.page_dir(back["id"]) / "original.png").exists() and error,
              f"a rescan that fails at side {n} leaves the old page: {error}")

    # Details: only what is sent changes, so two devices don't undo each other.
    post(f"/api/docs/{draft['id']}/meta", {"title": "One", "created": "2026-12-01", "tags": [2]})
    post(f"/api/docs/{draft['id']}/meta", {"title": "Two"})
    check(draft["meta"]["title"] == "Two" and draft["meta"]["created"] == "2026-12-01"
          and draft["meta"]["tags"] == [2], "changing the title leaves the date and tags alone")

    # A slow Paperless may have the document, so "Not uploaded" would be wrong.
    real = app.requests.request

    def slow(*args, **kwargs):
        raise app.requests.ReadTimeout()
    app.requests.request = slow
    try:
        app.paperless("POST", "/api/documents/post_document/")
        check(False, "a slow upload raises")
    except app.NoAnswer as exc:
        check("may have the document already" in str(exc), f"a slow upload says so: {exc}")
    finally:
        app.requests.request = real

    # A scanner with source names this app doesn't know: one page, and never a feeder scan.
    odd = {"source": {"values": ["Tray X"], "bool": False, "active": True}}
    args, _ = app.scanners.build_args("scanimage", "d", odd, {**scan, "source": "Flatbed"}, 210, 297, "p%d", {})
    check(args and "--batch-count=1" in args and "--source" not in args, "unknown source names: one page only")
    args, why = app.scanners.build_args("scanimage", "d", odd, scan, 210, 297, "p%d", {})
    check(args is None and "can't scan both sides" in why, "and a feeder scan is refused")


def main():
    data = Path(tempfile.mkdtemp(prefix="scan-station-smoke-"))
    paperless_port = free_port()
    server = ThreadingHTTPServer(("127.0.0.1", paperless_port), FakePaperless)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (data / "config.json").write_text(json.dumps({
        "paperless_url": f"http://127.0.0.1:{paperless_port}",
        "keychain_service": "scan-station-smoke-test"}))

    port = free_port()
    os.environ.update(SCANSTATION_DATA=str(data), SCANSTATION_PORT=str(port),
                      SCANSTATION_SCANIMAGE=str(ROOT / "tools" / "fake_scanimage.py"),
                      SCANSTATION_ZBARIMG=str(ROOT / "tools" / "fake_zbarimg.py"),
                      FAKE_KINDS="text,oneline,blank,blank,text,holes")
    keyring = os.environ.get("SMOKE_KEYRING") == "1"
    if not keyring:
        os.environ["SCANSTATION_TOKEN"] = TOKEN
    # The stand-in scanner runs with whichever python3 is first on PATH: make it this one.
    os.environ["PATH"] = str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]
    sys.path.insert(0, str(ROOT))
    import app

    client = app.app.test_client()
    base = f"http://127.0.0.1:{port}"  # the app only answers requests addressed to itself
    get = lambda path: client.get(path, base_url=base).get_json()
    post = lambda path, body=None: client.post(path, json=body or {}, base_url=base)

    print(f"platform {sys.platform}, secret store: {app.TOKEN_STORE}")
    check(get("/api/scanner")["found"], "stand-in scanner found")

    if keyring:
        check(not app.token_saved(), "no token before saving")
        r = post("/api/settings/token", {"token": TOKEN})
        check(r.status_code == 200 and r.get_json()["token_saved"], "token saved in the secret store")
        check(app.token() == TOKEN, "token read back from the secret store")
    else:
        check(get("/api/settings")["token_from_env"], "token from SCANSTATION_TOKEN")
    check(post("/api/settings/test").get_json()["ok"], "connection test passes")

    r = post("/api/settings", {"values": {"colour.saturation": 0.9}})
    check(r.status_code == 200 and json.loads((data / "config.json").read_text())["colour"]["saturation"] == 0.9,
          "setting saved to the settings file")

    d = app.CONFIG["defaults"]
    r = post("/api/scan", {"source": d["source"], "mode": d["mode"], "resolution": d["resolution"],
                           "paper": d["paper"], "split": -1, "into": "new"})
    check(r.status_code == 200, "scan started")
    for _ in range(240):
        state = get("/api/state")
        if not state["scan"]["running"]:
            break
        time.sleep(0.5)
    check(not state["scan"]["error"], f"scan finished: {state['scan']['message']}")
    docs = state["docs"]
    check(len(docs) == 2, "pile split at the blank sheet into 2 documents")
    check("separator" in state["scan"]["message"], "blank separator sheet removed")
    back = docs[1]["pages"][-1]
    check(back["holes"] == 2 and back["blank"] and back["excluded"],
          f"blank back with punch holes counts as blank (holes {back['holes']}, score {back['blank_score']})")

    page = docs[0]["pages"][0]
    w = page["size"][0]
    check(post(f"/api/pages/{page['id']}/crop", {"box": [0.1, 0.1, 0.6, 0.6]}).status_code == 200, "crop")
    page = get("/api/state")["docs"][0]["pages"][0]
    check(abs(page["size"][0] - round(w * 0.5)) <= 1, "cropped to half the width")
    check(post(f"/api/pages/{page['id']}/rotate", {"degrees": 90}).status_code == 200, "rotate cropped page")
    check(post(f"/api/pages/{page['id']}/crop", {"box": None}).status_code == 200, "undo crop")

    first = get("/api/state")["docs"][0]
    check(post(f"/api/docs/{first['id']}/meta", {"title": "x", "created": "30/11/2026"}).status_code == 400,
          "a date that isn't a date refused")
    check(post(f"/api/docs/{first['id']}/meta", {"title": "x", "created": "20261130"}).status_code == 200
          and get("/api/state")["docs"][0]["meta"]["created"] == "2026-11-30", "a compact date stored as 2026-11-30")
    check(post(f"/api/docs/{first['id']}/meta", {"title": "Rates notice", "created": "2026-11-30"}).status_code == 200,
          "title and date set")
    check(post("/api/send-all").status_code == 200, "upload all")
    for _ in range(120):
        docs = get("/api/state")["docs"]
        if all(doc["status"] in ("done", "rejected", "failed") for doc in docs):
            break
        time.sleep(0.5)
    check(all(doc["status"] == "done" for doc in docs), f"both documents filed: {[d['message'] for d in docs]}")
    check(all(doc["document_url"].endswith("/documents/7/details") for doc in docs), "links to the new documents")
    check(len(FakePaperless.uploads) == 2 and all(b"%PDF" in u for u in FakePaperless.uploads), "two PDFs uploaded")
    check(not any((data / "outbox").iterdir()), "outbox emptied after success")
    sent_first, sent_second = FakePaperless.uploads
    check(b'name="created"\r\n\r\n2026-11-30' in sent_first and b'name="title"\r\n\r\nRates notice' in sent_first,
          "the date and title set are sent")
    check(b'name="created"' not in sent_second and b'name="title"' not in sent_second,
          "with no date or title set, none is sent, so Paperless decides")

    # ---- other scanners: found, marked untested, and sent only options they accept
    def scan(source):
        r = post("/api/scan", {"source": source, "mode": "Gray", "resolution": 300, "paper": "A4",
                               "split": 0, "into": "new"})
        check(r.status_code == 200, f"{source} scan started")
        for _ in range(240):
            s = get("/api/state")["scan"]
            if not s["running"]:
                return s
            time.sleep(0.5)

    os.environ["FAKE_DEVICES"] = "fujitsu,canon_dr"
    s = get("/api/scanner")
    check(len(s["devices"]) == 2 and s["tested"] and "DR-C125" in s["detail"],
          "two scanners listed; automatic picks the tested DR-C125")
    check(app.CONFIG["rotate_degrees"] == 180, "DR-C125 profile applied (pages turned 180)")
    fujitsu = next(d["key"] for d in s["devices"] if d["backend"] == "fujitsu")
    check(post("/api/settings", {"values": {"scanner": fujitsu}}).status_code == 200, "Fujitsu chosen in Settings")
    s = get("/api/scanner")
    check(not s["tested"] and "FUJITSU" in s["detail"], "Fujitsu in use, marked untested")
    check(s["sources"] == ["ADF Duplex", "ADF Front"], "Fujitsu offers both sides and front only")
    check(app.CONFIG["rotate_degrees"] == 0, "no DR-C125 tuning on the Fujitsu")
    s = scan("ADF Duplex")
    check(not s["error"] and "Added" in s["message"], f"Fujitsu duplex scan (no Canon-only options): {s['error'] or s['message']}")

    os.environ["FAKE_DEVICES"] = "epson_flatbed"
    s = get("/api/scanner")
    check(not s["tested"] and s["sources"] == ["Flatbed"], "Epson flatbed found, untested, offers Flatbed only")
    s = scan("ADF Duplex")
    check("can't scan both sides" in s["error"], "feeder scan on a flatbed explained, not attempted")
    before = sum(len(d["pages"]) for d in get("/api/state")["docs"])
    s = scan("Flatbed")
    after = sum(len(d["pages"]) for d in get("/api/state")["docs"])
    check(not s["error"] and after == before + 1, f"flatbed scan gives one page: {s['error'] or s['message']}")

    # ---- no scanner: the scan is refused before any document is made
    os.environ["FAKE_DEVICES"] = ""
    before = len(get("/api/state")["docs"])
    r = post("/api/scan", {"source": "ADF Duplex", "mode": "Gray", "resolution": 300, "paper": "A4",
                           "split": 0, "into": "new"})
    check(r.status_code == 409 and "not found" in r.get_json()["error"], "scan refused with no scanner")
    check(len(get("/api/state")["docs"]) == before, "no empty document left behind")
    check(not get("/api/scanner")["found"], "scanner check reports none")

    # ---- photos: a picture of a page instead of a scan, with no scanner at all
    import io
    from PIL import Image, ImageFilter
    sys.path.insert(0, str(ROOT / "tools"))
    import fake_photo

    def photo(into, data):
        return client.post("/api/photo", base_url=base, content_type="multipart/form-data",
                           data={"photo": (io.BytesIO(data), "photo.jpg"), "into": into, "mode": "Color"})

    before = len(get("/api/state")["docs"])
    r = photo("new", fake_photo.photo_jpeg())
    check(r.status_code == 200, f"photo accepted with no scanner {r.get_json().get('error', '')}")
    state = r.get_json()
    doc = next(d for d in state["docs"] if d["id"] == state["current"])
    check(len(state["docs"]) == before + 1 and len(doc["pages"]) == 1, "photo made a new document")
    check("edges" not in state["scan"]["message"], f"the sheet's edges found: {state['scan']['message']}")
    page = doc["pages"][0]
    w, h = page["size"]
    check(page["photo"] and 1.3 < h / w < 1.5, f"sheet flattened to an upright A4 shape ({w}x{h})")
    with Image.open(data / "draft" / page["id"] / "original.png") as img:
        rgb = img.convert("RGB")
        top = rgb.crop((0, 0, w, h // 8)).resize((1, 1), Image.BOX).getpixel((0, 0))
        paper = rgb.crop((w // 20, h * 9 // 10, w // 6, h * 19 // 20)).resize((1, 1), Image.BOX).getpixel((0, 0))
    check(top[2] - top[0] > 25, f"right way up: the blue heading is at the top {top}")
    check(min(paper) > 225 and max(paper) - min(paper) < 15, f"paper evened out to white, not warm or shadowed {paper}")

    r = photo("current", fake_photo.photo_jpeg(flat=True))
    state = r.get_json()
    doc = next(d for d in state["docs"] if d["id"] == state["current"])
    check(r.status_code == 200 and len(doc["pages"]) == 2, "second photo added to the same document")
    check("whole photo is kept" in state["scan"]["message"], "page filling the photo kept whole, and said so")
    r = photo("new", b"not a picture")
    check(r.status_code == 400 and "picture" in r.get_json()["error"], "a file that isn't a picture refused clearly")
    check(post(f"/api/pages/{page['id']}/rotate", {"degrees": 90}).status_code == 200, "photo page rotates")
    check(post(f"/api/docs/{doc['id']}/send").status_code == 200, "photo document sent")
    for _ in range(120):
        sent = next(d for d in get("/api/state")["docs"] if d["id"] == doc["id"])
        if sent["status"] in ("done", "rejected", "failed"):
            break
        time.sleep(0.5)
    check(sent["status"] == "done", f"photo document filed: {sent['message']}")
    pdf = FakePaperless.uploads[-1]
    check(b"%PDF" in pdf and pdf.count(b"/Type /Page") - pdf.count(b"/Type /Pages") == 2,
          "PDF of the two photo pages uploaded")

    # ---- presets: saved in DATA, and their Paperless details go on every new document
    os.environ["FAKE_DEVICES"] = "canon_dr"
    receipts = {"name": "Receipts", "source": "ADF Duplex", "mode": "Gray", "resolution": 200,
                "paper": "A4", "split": 1, "meta": {"correspondent": 3, "document_type": None, "tags": [3]}}
    check(post("/api/presets", dict(receipts, name=" ")).status_code == 400, "a preset needs a name")
    check(post("/api/presets", dict(receipts, mode="Sepia")).status_code == 400, "a preset with an unknown setting refused")
    r = post("/api/presets", receipts)
    check(r.status_code == 200 and [p["name"] for p in r.get_json()["presets"]] == ["Default", "Receipts"],
          "preset saved, after the Default preset")
    r = post("/api/presets", dict(receipts, name="receipts", resolution=300))
    saved = json.loads((data / "presets.json").read_text())
    check(len(saved) == 2 and saved[1]["resolution"] == 300, "saving under the same name replaces it, in the presets file")
    saved = saved[1:]  # the Receipts preset
    before = {d["id"] for d in get("/api/state")["docs"]}
    r = post("/api/scan", {**{k: saved[0][k] for k in ("source", "mode", "resolution", "paper", "split")},
                           "into": "new", "meta": saved[0]["meta"]})
    check(r.status_code == 200, "preset scan started")
    for _ in range(240):
        state = get("/api/state")
        if not state["scan"]["running"]:
            break
        time.sleep(0.5)
    made = [d for d in state["docs"] if d["id"] not in before]
    check(len(made) >= 2 and all(d["meta"]["correspondent"] == 3 and d["meta"]["tags"] == [3]
                                 and not d["meta"]["title"] for d in made),
          f"each of the {len(made)} new documents has the preset's correspondent and tags, and no title")
    r = post(f"/api/presets/{saved[0]['id']}/delete")
    check(r.status_code == 200 and [p["id"] for p in r.get_json()["presets"]] == ["default"], "preset deleted")
    check(post("/api/presets/default/delete").status_code == 400, "the Default preset can't be deleted")
    default = next(p for p in app.presets if p["id"] == "default")
    check(default["split"] == 0 and app.button_settings()[0]["split"] == 0
          and app.CONFIG["scanner_button"]["preset"] == "default",
          "the scanner button uses the Default preset to start with: whole load as one document")

    # ---- rescanning one page: one sheet, the same side kept, in the same place
    def wait_scan():
        for _ in range(240):
            st = get("/api/state")
            if not st["scan"]["running"]:
                return st
            time.sleep(0.5)

    doc = made[0]
    old = doc["pages"][-1]
    settings = {"source": "ADF Duplex", "mode": "Gray", "resolution": 200, "paper": "A4", "split": 0}
    check(post(f"/api/pages/{old['id']}/rescan", settings).status_code == 200, "rescan started")
    st = wait_scan()
    again = next(d for d in st["docs"] if d["id"] == doc["id"])
    new = again["pages"][-1]
    check(not st["scan"]["error"] and "rescanned" in st["scan"]["message"], f"page rescanned: {st['scan']['error'] or st['scan']['message']}")
    check(len(again["pages"]) == len(doc["pages"]) and new["id"] != old["id"] and new["side"] == old["side"]
          and not new["excluded"], "same number of pages, the old one replaced by the same side, kept")
    check(not (data / "draft" / old["id"]).exists(), "old page's files removed")
    check(sum(len(d["pages"]) for d in st["docs"]) == sum(len(d["pages"]) for d in state["docs"]),
          "the other side of the rescanned sheet isn't added anywhere")
    r = client.post("/api/photo", base_url=base, data={"replace": new["id"], "mode": "Gray",
                    "photo": (io.BytesIO(fake_photo.photo_jpeg()), "p.jpg")})
    after = next(d for d in r.get_json()["docs"] if d["id"] == doc["id"])
    check(r.status_code == 200 and after["pages"][-1]["photo"] and len(after["pages"]) == len(doc["pages"]),
          "page replaced with a photo")

    # ---- colour scans with no colour stored as grey; show-through faded
    def scan_kinds(kinds, mode):
        os.environ["FAKE_KINDS"] = kinds
        r = post("/api/scan", {"source": "ADF Front", "mode": mode, "resolution": 300, "paper": "A4",
                               "split": 0, "into": "new"})
        check(r.status_code == 200, f"{kinds} scan started")
        st = wait_scan()
        return next(d for d in st["docs"] if d["id"] == st["current"])["pages"]

    plain, coloured = scan_kinds("text,invoice", "Color")
    check(plain["mode"] == "Gray" and coloured["mode"] == "Color",
          f"colour scan: plain page kept as grey, coloured page as colour ({plain['mode']}, {coloured['mode']})")
    with Image.open(data / "draft" / plain["id"] / "original.png") as im:
        check(im.mode == "L", "the plain page is stored as greyscale")
    check(post("/api/settings", {"values": {"show_through.remove": True}}).status_code == 200, "show-through removal on")
    bleed, = scan_kinds("bleed", "Gray")
    post("/api/settings", {"values": {"show_through.remove": False}})
    with Image.open(data / "draft" / bleed["id"] / "original.png") as im:
        # The stand-in scanner's dust specks stay (they are darker); a median filter drops them.
        darkest = im.crop((250, 450, 2000, 3000)).filter(ImageFilter.MedianFilter(5)).getextrema()[0]
        check(darkest >= 245, f"show-through faded to white (darkest left {darkest}, was 215)")
    os.environ["FAKE_KINDS"] = "text,oneline,blank,blank,text,holes"

    # ---- a PDF to download, and a copy of each upload in a folder
    doc = next(d for d in made[1:] if any(not pg["excluded"] for pg in d["pages"]))
    r = client.get(f"/api/docs/{doc['id']}/pdf", base_url=base)
    check(r.status_code == 200 and r.data.startswith(b"%PDF") and "attachment" in r.headers["Content-Disposition"]
          and ".pdf" in r.headers["Content-Disposition"], f"Download PDF gives the PDF as a file ({r.status_code})")
    check(post("/api/settings", {"values": {"copy_folder": "relative/folder"}}).status_code == 400,
          "a copy folder that isn't a full path refused")
    copies = data / "copies"
    check(post("/api/settings", {"values": {"copy_folder": str(copies)}}).status_code == 200, "copy folder set")
    check(post(f"/api/docs/{doc['id']}/send").status_code == 200, "document with a copy sent")
    for _ in range(120):
        sent = next(d for d in get("/api/state")["docs"] if d["id"] == doc["id"])
        if sent["status"] in ("done", "rejected", "failed"):
            break
        time.sleep(0.5)
    saved = list(copies.glob("*.pdf")) if copies.exists() else []
    check(sent["status"] == "done" and len(saved) == 1 and saved[0].read_bytes() in FakePaperless.uploads[-1],
          f"a copy of the uploaded PDF saved in the folder ({[f.name for f in saved]})")
    check(doc["meta"]["correspondent"] and saved[0].name.endswith(" Scan.pdf")
          and b'filename="Scan.pdf"' in FakePaperless.uploads[-1],
          "no title: the file is plain Scan.pdf, not named after the correspondent, so Paperless decides")
    other = next(d for d in get("/api/state")["docs"]
                 if d["status"] == "draft" and any(not pg["excluded"] for pg in d["pages"]))
    FakePaperless.refuse = 1
    check(post(f"/api/docs/{other['id']}/send").status_code == 200, "a document sent while Paperless is down")
    for _ in range(120):
        failed = next(d for d in get("/api/state")["docs"] if d["id"] == other["id"])
        if failed["status"] in ("done", "failed", "rejected"):
            break
        time.sleep(0.5)
    check(failed["status"] == "failed" and len(list(copies.glob("*.pdf"))) == 1,
          "a failed upload leaves no copy in the folder")
    FakePaperless.refuse = 0
    check(post("/api/settings", {"values": {"copy_folder": ""}}).status_code == 200, "copy folder cleared")
    live = app.live_meta({"correspondent": 3, "document_type": 9, "tags": [3, 12]})
    check(live == {"correspondent": 3, "document_type": None, "tags": [3]},
          f"a preset's ids Paperless no longer has are dropped for the button: {live}")

    # ---- Open in Paperless links use the address the browser opens Paperless at
    done_doc = next(d for d in get("/api/state")["docs"] if d.get("document_url"))
    check(post("/api/settings", {"values": {"paperless_link_url": "https://vault.example.ts.net/"}}).status_code == 200,
          "link address set")
    linked = next(d for d in get("/api/state")["docs"] if d["id"] == done_doc["id"])
    check(linked["document_url"] == "https://vault.example.ts.net/documents/7/details",
          f"Open in Paperless uses the link address, even for a document already sent ({linked['document_url']})")
    check(post("/api/settings", {"values": {"paperless_link_url": "paperless"}}).status_code == 400,
          "a link address that isn't one refused")
    check(post("/api/settings", {"values": {"paperless_link_url": ""}}).status_code == 200
          and next(d for d in get("/api/state")["docs"] if d["id"] == done_doc["id"])["document_url"]
          .startswith(get("/api/settings")["values"]["paperless_url"]), "blank link address: links use the API address")

    # ---- In the container (on the network), a token typed into Settings is kept in the data folder
    env_token = os.environ.pop("SCANSTATION_TOKEN", None)
    app.SERVER = True
    try:
        r = post("/api/settings/token", {"token": TOKEN})
        kept = app.token_file()
        check(r.status_code == 200 and r.get_json()["token_saved"] and kept.exists()
              and kept.stat().st_mode & 0o777 == 0o600 and app.token() == TOKEN,
              "container: token saved in the data folder, readable only by Scan Station")
        check(post("/api/settings/test").get_json()["ok"], "container: connection test passes with the saved token")
        address = get("/api/settings")["values"]["paperless_url"]
        r = post("/api/settings", {"values": {"paperless_url": "http://elsewhere.example:8000"}})
        check(r.status_code == 200 and r.get_json().get("token_forgotten") and not kept.exists(),
              "container: changing the address forgets the saved token")
        post("/api/settings", {"values": {"paperless_url": address}})
        post("/api/settings/token", {"token": TOKEN})
        os.environ["SCANSTATION_TOKEN"] = TOKEN
        r = post("/api/settings", {"values": {"paperless_url": "http://elsewhere.example:8000"}})
        check(r.status_code == 400 and "SCANSTATION_PAPERLESS_URL" in r.get_json()["error"],
              "container: with the token in the compose file, the address can't be changed here")
        check(post("/api/settings/token", {"token": TOKEN}).status_code == 400,
              "container: a token set in the compose file can't be replaced from Settings")
    finally:
        app.SERVER = False
        kept.unlink(missing_ok=True)
        if env_token:
            os.environ["SCANSTATION_TOKEN"] = env_token
        else:
            os.environ.pop("SCANSTATION_TOKEN", None)
    import requests
    bad = requests.models.Response()
    bad.status_code, bad.headers["Content-Type"] = 400, "text/html; charset=utf-8"
    bad._content = (b'<!doctype html>\n<html lang="en">\n<head>\n  <title>Bad Request (400)</title>\n'
                    b'</head>\n<body>\n  <h1>Bad Request (400)</h1><p></p>\n</body>\n</html>\n')
    said = app.paperless_error(bad)
    check("PAPERLESS_ALLOWED_HOSTS" in said and "127.0.0.1" in said and "<" not in said,
          f"Paperless's HTML 400 (a host it doesn't accept) explained: {said}")
    bad.status_code, bad._content = 502, b"<html><body><h1>Bad Gateway</h1></body></html>"
    check(app.paperless_error(bad) == "Paperless replied 502: Bad Gateway", "other HTML replies shown as words")

    # ---- duplicate warning: a page scanned again looks like the upload; a new one doesn't
    sent = json.loads((data / "sent" / "index.json").read_text())
    check(len(sent) >= 3 and all((data / "sent" / f"{e['id']}.png").exists() for e in sent),
          f"first pages of {len(sent)} uploads remembered")
    again, = scan_kinds("text", "Gray")
    again_doc = get("/api/state")["current"]
    fresh = scan_kinds("water", "Color")
    fresh_doc = get("/api/state")["current"]
    started = time.time()
    found = post("/api/duplicates", {"ids": [again_doc, fresh_doc]}).get_json()["duplicates"]
    check([d["id"] for d in found] == [again_doc] and found[0]["like"]["at"],
          f"the page scanned again is flagged, the new one isn't ({len(found)} found, {time.time() - started:.1f} s)")
    check(post("/api/duplicates", {"ids": []}).get_json()["duplicates"] == [], "nothing to check, nothing found")
    app.DUP_SECONDS, limit = 0, app.DUP_SECONDS
    r = post("/api/duplicates", {"ids": [again_doc, fresh_doc]}).get_json()
    check(r["duplicates"] == [] and len(r["unchecked"]) == 2, "out of time: says which weren't checked")
    app.DUP_SECONDS = limit
    check(post("/api/settings", {"values": {"duplicate_warning": False}}).status_code == 200
          and post("/api/duplicates", {"ids": [again_doc]}).get_json() == {"duplicates": [], "unchecked": []},
          "duplicate warning switched off: nothing flagged")
    post("/api/settings", {"values": {"duplicate_warning": True}})

    # ---- blank pages can be kept in
    post("/api/settings", {"values": {"blank_page.leave_out": False}})
    kept, = scan_kinds("blank", "Gray")
    check(kept["blank"] and not kept["excluded"], "leave out blank pages switched off: a blank page is marked, not left out")
    post("/api/settings", {"values": {"blank_page.leave_out": True}})
    left, = scan_kinds("blank", "Gray")
    check(left["blank"] and left["excluded"], "switched back on: a blank page is left out")
    check(post("/api/settings", {"values": {"punch_holes.remove": False}}).status_code == 200
          and app.CONFIG["punch_holes"]["remove"] is False, "punched holes switch saved")
    post("/api/settings", {"values": {"punch_holes.remove": True}})

    # ---- split at barcode sheets: the PATCHT sheet starts a new document and is dropped
    os.environ["FAKE_KINDS"] = "text,blank,patcht,blank,text,blank,text,oneline"
    before = {d["id"] for d in get("/api/state")["docs"]}
    r = post("/api/scan", {"source": "ADF Duplex", "mode": "Gray", "resolution": 300, "paper": "A4",
                           "split": -2, "into": "new"})
    check(r.status_code == 200, "barcode split scan started")
    st = wait_scan()
    made = [d for d in st["docs"] if d["id"] not in before]
    check([len(d["pages"]) for d in made] == [2, 4] and "1 barcode separator sheet removed" in st["scan"]["message"],
          f"split at the barcode sheet into 2 documents: {st['scan']['message']} {[len(d['pages']) for d in made]}")
    zbar, app.ZBARIMG = app.ZBARIMG, None
    r = post("/api/scan", {"source": "ADF Duplex", "mode": "Gray", "resolution": 300, "paper": "A4",
                           "split": -2, "into": "new"})
    check(r.status_code == 400 and "zbar" in r.get_json()["error"], "without zbar, barcode splitting is refused clearly")
    check(not get("/api/state")["options"]["barcodes"], "and the option is reported unavailable")
    app.ZBARIMG = zbar
    os.environ["FAKE_KINDS"] = "text,oneline,blank,blank,text,holes"

    # ---- several receipts on one page: each becomes a document of its own
    sheet, = scan_kinds("receipts", "Gray")
    holder = get("/api/state")["current"]
    before = len(get("/api/state")["docs"])
    r = post(f"/api/pages/{sheet['id']}/items")
    st = r.get_json()
    check(r.status_code == 200 and len(st["docs"]) == before - 1 + 3 and "Separated 3 items" in st["scan"]["message"],
          f"three receipts separated into three documents: {st.get('scan', st)}")
    check(not any(d["id"] == holder for d in st["docs"]) and not (data / "draft" / sheet["id"]).exists(),
          "the page they were on is gone")
    one = next(d for d in st["docs"] if d["id"] == st["current"])["pages"][0]
    check(700 <= one["size"][0] <= 900 and 1300 <= one["size"][1] <= 1500, f"a receipt cut out squared up {one['size']}")
    r = post(f"/api/pages/{one['id']}/items")
    check(r.status_code == 400 and "separate items" in r.get_json()["error"], "a page with one item says so")

    # ---- the scanner's own button starts a scan with the chosen preset
    os.environ["FAKE_KINDS"] = "text,blank"
    r = post("/api/presets", {"name": "Button", "source": "ADF Front", "mode": "Gray", "resolution": 150,
                              "paper": "A4", "split": 0, "meta": {"correspondent": 3, "tags": [3]}})
    button = next(p for p in r.get_json()["presets"] if p["name"] == "Button")
    check(post("/api/settings", {"values": {"scanner_button.preset": "nope"}}).status_code == 400,
          "a button preset that doesn't exist refused")
    check(post("/api/settings", {"values": {"scanner_button.enabled": True,
                                            "scanner_button.preset": button["id"]}}).status_code == 200,
          "scanner button switched on, with the Button preset")
    press = data / "button-pressed"
    os.environ["FAKE_BUTTON"] = str(press)
    app.BUTTON_EVERY = 0.2
    app.start_button_watch()
    before = {d["id"] for d in get("/api/state")["docs"]}
    time.sleep(1)
    check(not get("/api/state")["scan"]["running"], "nothing happens until the button is pressed")
    seen = get("/api/changes")
    check(seen["changes"] == get("/api/state")["changes"] and not seen["running"], "the page's change check matches the state")
    lookups, real_find = [], app.find_device
    app.find_device = lambda: lookups.append(1) or real_find()
    press.touch()
    for _ in range(50):
        if get("/api/state")["scan"]["running"]:
            break
        time.sleep(0.2)
    press.unlink()
    st = wait_scan()
    made = [d for d in st["docs"] if d["id"] not in before]
    check(len(made) == 1 and made[0]["meta"]["correspondent"] == 3 and made[0]["pages"][0]["resolution"] == 150,
          f"the button scanned a new document with the preset: {st['scan']['message']}")
    app.find_device = real_find
    check(not lookups, "the button's scan uses the scanner the button check found, without looking it up again")
    check(get("/api/changes")["changes"] > seen["changes"], "a button scan shows up in the page's change check")
    time.sleep(1)
    check(len(get("/api/state")["docs"]) == len(st["docs"]), "one press, one scan")
    check(post("/api/settings", {"values": {"scanner_button.enabled": False}}).status_code == 200,
          "scanner button switched off")

    check_limited_token(app, get, post)
    check_upload_only(app, get, post)
    check_review_fixes(app, get, post, paperless_port)
    server.shutdown()
    print("PASS")


if __name__ == "__main__":
    main()
