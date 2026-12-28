"""Live serve mode: boot the real server on an ephemeral port and talk
HTTP to it. The centrepiece is the liveness proof: a ledger entry
appended between two /api/state calls must be reflected by the second
response, with no dashboard file regeneration in between."""
import json
import threading
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import pytest

from quota_harvest.cli import main
from quota_harvest.ledger import Ledger
from quota_harvest.serve import make_server

EXPECTED_PROVIDERS = {"fake", "gemini-api", "groq",
                      "openrouter", "sambanova", "cloudflare"}


@pytest.fixture()
def live(tmp_path):
    home = tmp_path / "qh"
    assert main(["--home", str(home), "init"]) == 0
    server = make_server(home, port=0)  # ephemeral port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield home, server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _url(server, path: str) -> str:
    host, port = server.server_address[:2]
    return f"http://{host}:{port}{path}"


def _get(server, path: str):
    with urllib.request.urlopen(_url(server, path), timeout=10) as resp:
        return resp.status, resp.headers.get_content_type(), resp.read()


def _state(server) -> dict:
    status, ctype, body = _get(server, "/api/state")
    assert status == 200
    assert ctype == "application/json"
    return json.loads(body)


def _window(state: dict, provider: str) -> dict:
    return next(w for w in state["windows"] if w["provider"] == provider)


def test_root_serves_live_page(live):
    _home, server = live
    status, ctype, body = _get(server, "/")
    page = body.decode("utf-8")
    assert status == 200
    assert ctype == "text/html"
    # Live-mode marker, polling script, and NO meta refresh.
    assert 'data-live="true"' in page
    assert "/api/state" in page
    assert 'http-equiv="refresh"' not in page
    # Same content as the static renderer: providers, forecast, plan.
    for name in ("Gemini API", "Groq", "OpenRouter",
                 "SambaNova", "Cloudflare", "Fake"):
        assert name in page
    assert 'id="forecast"' in page
    assert "Current plan" in page
    assert "Recent activity" in page


def test_api_state_shape(live):
    _home, server = live
    state = _state(server)
    assert {w["provider"] for w in state["windows"]} == EXPECTED_PROVIDERS
    assert state["forecast"]
    assert state["plan"]["mode"] in ("SKIP", "LIGHT", "NORMAL", "SPRINT")
    assert state["generated_at"]
    gemini = _window(state, "gemini-api")
    assert gemini["remaining_calls"] == 500  # untouched example cap
    assert gemini["daily_cap"] == 500


def test_api_state_reflects_new_ledger_entry(live):
    """THE liveness proof: usage written after the first poll must show
    up in the second poll purely because /api/state recomputes."""
    home, server = live
    before = _window(_state(server), "gemini-api")
    assert before["remaining_calls"] == 500

    ledger = Ledger(home / "state" / "ledger.jsonl")
    ledger.record_run(task="live-check", provider="gemini-api",
                      model="gemini-example-model", calls_used=120,
                      verify="pass", ts=datetime.now().astimezone())

    after_state = _state(server)
    after = _window(after_state, "gemini-api")
    assert after["remaining_calls"] == 380
    assert "380 calls left" in after_state["cards_html"]
    assert "live-check" in after_state["activity_html"]


def test_unknown_path_is_404(live):
    _home, server = live
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _get(server, "/no-such-thing")
    assert excinfo.value.code == 404
    # No file serving either: the config must not leak over HTTP.
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _get(server, "/config.toml")
    assert excinfo.value.code == 404


def test_post_is_rejected(live):
    _home, server = live
    req = urllib.request.Request(_url(server, "/api/state"),
                                 data=b"{}", method="POST")
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        urllib.request.urlopen(req, timeout=10)
    assert excinfo.value.code in (405, 501)


def test_server_binds_localhost_only(live):
    _home, server = live
    assert server.server_address[0] == "127.0.0.1"
