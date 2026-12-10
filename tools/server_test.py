#!/usr/bin/env python3
"""Test server mode (the container): the login, cross-site protection, a scan, and logging out.

    python tools/server_test.py                       # starts app.py in server mode itself
    python tools/server_test.py --url http://127.0.0.1:8765 --password test-password
                                                      # tests a running container instead

Uses the stand-in scanner. Prints PASS, or stops at the first failure.
"""

import argparse
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent


def check(ok, what):
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        sys.exit(1)


def wait_up(url, proc=None):
    for _ in range(120):
        if proc and proc.poll() is not None:
            print(proc.stdout.read())
            sys.exit("app.py stopped")
        try:
            if requests.get(url + "/api/health", timeout=2).ok:
                return
        except requests.RequestException:
            pass
        time.sleep(0.5)
    sys.exit(f"{url} did not answer")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url")
    parser.add_argument("--password", default="test-password-123")
    args = parser.parse_args()
    proc = None
    url = args.url
    if not url:
        # Refuses to start without a password.
        env = dict(os.environ, SCANSTATION_HOST="127.0.0.1", SCANSTATION_PORT="8791",
                   SCANSTATION_DATA=tempfile.mkdtemp(prefix="scan-server-"))
        env.pop("SCANSTATION_PASSWORD", None)
        out = subprocess.run([sys.executable, "app.py"], cwd=ROOT, env=env, capture_output=True,
                             text=True, timeout=60)
        check(out.returncode != 0 and "SCANSTATION_PASSWORD" in out.stderr + out.stdout,
              "refuses to start on the network with no password")

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        secret = Path(tempfile.mkdtemp()) / "password"
        secret.write_text(args.password + "\n")
        env.update(SCANSTATION_PORT=str(port), SCANSTATION_PASSWORD_FILE=str(secret),
                   SCANSTATION_TOKEN="0123456789abcdef0123456789abcdef",
                   SCANSTATION_PAPERLESS_URL="http://127.0.0.1:9",
                   SCANSTATION_COPY_DIR=tempfile.mkdtemp(prefix="scan-copies-"),
                   SCANSTATION_SCANIMAGE=str(ROOT / "tools" / "fake_scanimage.py"),
                   FAKE_KINDS="text,blank,text,blank",
                   PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
        proc = subprocess.Popen([sys.executable, "app.py"], cwd=ROOT, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        url = f"http://127.0.0.1:{port}"
    try:
        wait_up(url, proc)
        anon = requests.Session()
        health = anon.get(url + "/api/health").json()
        check(health["ok"] is True and health["https_only"] is False, "health check needs no login")
        r = anon.get(url + "/api/state")
        check(r.status_code == 401, "API refused before logging in")
        r = anon.get(url + "/", allow_redirects=False)
        check(r.status_code in (302, 303) and r.headers["Location"].endswith("/login"),
              "page sends you to the login")
        check(anon.get(url + "/login").ok and "password" in anon.get(url + "/login").text,
              "login page shows")
        check(anon.get(url + "/manifest.webmanifest").headers["Content-Type"].startswith(
            "application/manifest+json"), "install manifest served without a login")
        check(anon.get(url + "/static/icons/icon-192.png").ok, "app icon served without a login")

        r = anon.post(url + "/login", data={"password": "wrong"}, allow_redirects=False)
        check("wrong" in r.headers.get("Location", ""), "wrong password refused")
        check(anon.get(url + "/api/state").status_code == 401, "still locked out after it")

        user = requests.Session()
        r = user.post(url + "/login", data={"password": args.password}, allow_redirects=False)
        check(r.status_code in (302, 303) and "scanstation" in user.cookies, "right password logs in")
        cookie = r.headers.get("Set-Cookie", "")
        check("HttpOnly" in cookie and "SameSite=Lax" in cookie, "login cookie is HttpOnly and SameSite")
        check(user.get(url + "/api/state").ok, "API answers once logged in")
        check(user.get(url + "/").ok and "Scan Station" in user.get(url + "/").text, "app page loads")

        r = user.post(url + "/api/docs", json={}, headers={"Origin": "https://evil.example"})
        check(r.status_code == 403, "change from another web site refused, even when logged in")

        r = user.post(url + "/api/scan", json={"source": "ADF Duplex", "mode": "Gray", "resolution": 300,
                                               "paper": "A4", "split": 0, "into": "new"},
                      headers={"Origin": url})
        check(r.ok, "scan started from the app's own page")
        for _ in range(240):
            s = user.get(url + "/api/state").json()["scan"]
            if not s["running"]:
                break
            time.sleep(0.5)
        check(not s["error"] and "Added" in s["message"], f"scan finished: {s['error'] or s['message']}")
        try:
            sys.path.insert(0, str(ROOT / "tools"))
            import fake_photo
            files = {"photo": ("photo.jpg", fake_photo.photo_jpeg(), "image/jpeg")}
            r = anon.post(url + "/api/photo", files=files, data={"into": "new"}, headers={"Origin": url})
            check(r.status_code == 401, "photo refused before logging in")
            r = user.post(url + "/api/photo", files=files, data={"into": "new", "mode": "Gray"},
                          headers={"Origin": url})
            check(r.ok and "Added a photo" in r.json()["scan"]["message"], f"photo added once logged in {r.status_code}")
        except ImportError:
            print("skip  photo (needs Pillow to make the test photo)")
        settings = user.get(url + "/api/settings").json()
        check(settings["server"] and settings["login"] and settings["token_from_env"],
              "settings report server mode, login and the token from the environment")

        r = user.post(url + "/api/settings", json={"values": {"paperless_url": "https://elsewhere.example"}},
                      headers={"Origin": url})
        check(r.status_code == 400 and settings["paperless_url_from_env"],
              "the Paperless address set by the container cannot be changed from Settings")
        r = user.post(url + "/api/settings", json={"values": {"copy_folder": "/etc"}}, headers={"Origin": url})
        check(r.status_code == 400 and "SCANSTATION_COPY_DIR" in r.json()["error"],
              "the copy folder can't be set from Settings in the container")
        if os.environ.get("SCANSTATION_COPY_DIR") or not args.url:
            shown = settings["values"]["copy_folder"] or settings["copy_dir_from_env"]
            r = user.post(url + "/api/settings", json={"values": {"copy_folder": shown, "deskew": True}},
                          headers={"Origin": url})
            check(r.status_code == 200, f"Settings save with the copy folder SCANSTATION_COPY_DIR set ({r.status_code})")

        user.post(url + "/logout", headers={"Origin": url})
        check(user.get(url + "/api/state").status_code == 401, "logging out locks the API again")
    finally:
        if proc:
            proc.terminate()
            proc.wait(10)
    print("PASS")


if __name__ == "__main__":
    main()
