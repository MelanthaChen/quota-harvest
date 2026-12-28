"""Optional live dashboard server: `quota-harvest serve`.

Stdlib `http.server` only, bound to 127.0.0.1, read-only (GET only).
This is an *additional* mode: the static `dashboard.html` file remains
the default interface and is untouched by this module.

Endpoints:
- `GET /`          the dashboard page in live mode (see dashboard.py):
                   fresh data baked in, then the page polls /api/state
                   every 30 s and updates itself in place.
- `GET /api/state` the dashboard view model as JSON, recomputed on
                   EVERY request (fresh provider snapshot, scheduler
                   dry-run plan, last ledger entries), so a new ledger
                   entry shows up on the next poll with no file
                   regeneration in between.
- anything else    404. No directory listing, no file serving.
"""
from __future__ import annotations

import json
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .dashboard import build_state, fresh_snapshot, render_live_dashboard

DEFAULT_PORT = 8765


def current_state(home: Path) -> dict:
    """The live view model, rebuilt from scratch for this request."""
    home = Path(home)
    now = datetime.now().astimezone()
    snapshot = fresh_snapshot(home, now)
    return build_state(home, now, snapshot)


def make_server(home: Path, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    """Build (but do not start) the dashboard server for `home`."""
    home = Path(home)

    class DashboardHandler(BaseHTTPRequestHandler):
        server_version = "quota-harvest"

        def log_message(self, format, *args):  # keep the terminal quiet
            pass

        def _send(self, code: int, content_type: str, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/":
                page = render_live_dashboard(home)
                self._send(200, "text/html; charset=utf-8",
                           page.encode("utf-8"))
            elif path == "/api/state":
                payload = json.dumps(current_state(home)).encode("utf-8")
                self._send(200, "application/json", payload)
            else:
                self._send(404, "text/plain; charset=utf-8", b"not found\n")

    return ThreadingHTTPServer(("127.0.0.1", port), DashboardHandler)


def serve(home: Path, port: int = DEFAULT_PORT) -> int:
    server = make_server(home, port)
    print(f"quota-harvest live dashboard: http://127.0.0.1:{port}/")
    print("localhost only, read-only. Ctrl-C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped.")
    finally:
        server.server_close()
    return 0
