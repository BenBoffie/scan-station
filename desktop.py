"""Scan Station as a Mac app: the same server, shown in a native window instead of a browser.

The server runs inside the app on a free local port that only this Mac can reach. Closing the
window quits the app; if an upload is still running it asks first.
"""

import fcntl
import os
import socket
import threading
from pathlib import Path


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    data = Path(os.environ.get(
        "SCANSTATION_DATA", Path.home() / "Library/Application Support/scan-station"))
    data.mkdir(parents=True, exist_ok=True)

    import webview
    webview.settings["ALLOW_DOWNLOADS"] = True  # Download PDF opens a Save dialog

    # Only one copy at a time: two would edit the same drafts and queue.
    lock = open(data / ".app.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        webview.create_window(
            "Scan Station", html="<p style='font:15px -apple-system;padding:2rem'>Scan Station "
            "is already open, or the browser version is running. Close it, then try again.</p>",
            width=460, height=160)
        webview.start()
        return

    port = free_port()
    os.environ["SCANSTATION_PORT"] = str(port)
    import app  # reads SCANSTATION_PORT when it loads
    from werkzeug.serving import make_server

    server = make_server("127.0.0.1", port, app.app, threaded=True)
    app.recheck_stalled()
    app.start_button_watch()
    if any(d["status"] == "processing" for d in app.state["docs"]):
        app.start_worker()
    threading.Thread(target=server.serve_forever, daemon=True).start()

    class Api:
        """What the page can ask of the Mac app (window.pywebview.api)."""

        def choose_folder(self, current=""):
            """A Finder window to pick the folder for copies: the path, or "" if cancelled."""
            chosen = window.create_file_dialog(webview.FileDialog.FOLDER, directory=current or "")
            return chosen[0] if chosen else ""

    window = webview.create_window(
        "Scan Station", f"http://127.0.0.1:{port}/", width=1400, height=900,
        min_size=(900, 600), text_select=True, js_api=Api())

    def closing():
        with app.lock:
            busy = app.scan_status["running"] or any(
                d["status"] in ("queued", "uploading") for d in app.state["docs"])
        if busy:
            return window.create_confirmation_dialog(
                "Quit Scan Station?",
                "A scan or upload is still running, and quitting stops it. If an upload is "
                "stopped, the document stays in the list so you can upload it again.")
        return True

    window.events.closing += closing
    webview.start(private_mode=False, storage_path=str(data / "webview"))
    server.shutdown()


if __name__ == "__main__":
    main()
