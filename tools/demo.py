#!/usr/bin/env python3
"""Run Scan Station with made-up documents and a stand-in Paperless, for screenshots and demos.

    python tools/demo.py              # browser version
    python tools/demo.py --app        # the Mac app window (needs requirements.txt)

Nothing real is touched: documents go to a temporary folder, scans come from the stand-in
scanner (made-up bills from fictional companies), and uploads go to a stand-in Paperless.
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "demotoken0123456789abcdefabcdef"
LISTS = {
    "correspondents": ["Acme Energy", "Example Water Co", "Sample Insurance", "Sampleton Council"],
    "document_types": ["Bill", "Invoice", "Receipt", "Renewal notice", "Statement"],
    "tags": ["Bills", "Car", "Home", "Insurance", "Medical", "Tax 2026-27", "To pay", "Utilities"],
}


class Paperless(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0].strip("/").split("/")
        if path[-1] in LISTS:
            self.reply({"count": len(LISTS[path[-1]]), "next": None, "results": [
                {"id": i, "name": n} for i, n in enumerate(LISTS[path[-1]], 1)]})
        elif path[-1] == "ui_settings":
            self.reply({"user": {"username": "demo"}})
        elif path[-1] == "tasks":
            self.reply({"count": 1, "next": None, "results": [{"status": "success", "related_document_ids": [42]}]})
        else:
            self.reply({})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.reply("00000000-0000-4000-8000-000000000042")


def main():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = ThreadingHTTPServer(("127.0.0.1", port), Paperless)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    data = Path(tempfile.mkdtemp(prefix="scan-station-demo-"))
    (data / "config.json").write_text(json.dumps({"paperless_url": f"http://127.0.0.1:{port}"}))
    env = dict(os.environ, SCANSTATION_DATA=str(data), SCANSTATION_TOKEN=TOKEN,
               SCANSTATION_SCANIMAGE=str(ROOT / "tools" / "fake_scanimage.py"),
               SCANSTATION_ZBARIMG=str(ROOT / "tools" / "fake_zbarimg.py"),
               SCANSTATION_PORT=os.environ.get("SCANSTATION_PORT", "8767"),
               FAKE_KINDS=os.environ.get("FAKE_KINDS", "invoice,blank,water,blank,policy,blank"),
               PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
    print(f"Demo data in {data}; stand-in Paperless on port {port}. Ctrl-C to stop.")
    target = ["desktop.py"] if "--app" in sys.argv else ["app.py"]
    if "--bundle" in sys.argv:  # the built Mac app
        command = [str(ROOT / "dist" / "Scan Station.app" / "Contents" / "MacOS" / "Scan Station")]
    else:
        command = [sys.executable, *target]
        if target == ["app.py"]:
            print(f"Open http://127.0.0.1:{env['SCANSTATION_PORT']}/")
    try:
        subprocess.run(command, cwd=ROOT, env=env)
    except KeyboardInterrupt:
        pass
    server.shutdown()


if __name__ == "__main__":
    main()
