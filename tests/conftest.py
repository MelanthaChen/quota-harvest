import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class StubApi:
    """A local HTTP stub standing in for a provider API.

    `responder` is a callable (path, body_bytes) -> (status, headers,
    payload_dict). Every request is recorded in `requests`. Tests point
    a real client at `url` -- no external network is ever touched.
    """

    def __init__(self):
        self.requests: list[dict] = []
        self.responder = None


@pytest.fixture
def stub_api():
    api = StubApi()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            api.requests.append({"path": self.path,
                                 "headers": dict(self.headers),
                                 "body": body})
            assert api.responder is not None, "stub_api.responder not set"
            status, headers, payload = api.responder(self.path, body)
            data = payload if isinstance(payload, bytes) \
                else json.dumps(payload).encode("utf-8")
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):  # keep test output quiet
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    api.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield api
    server.shutdown()
    server.server_close()
