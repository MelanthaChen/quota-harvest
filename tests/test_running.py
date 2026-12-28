"""Currently-running state: the executor maintains state/running.json
while a unit executes (never in dry-run), and the dashboard — static
and live — shows a "Running now" card only while that file is fresh.
Stale or malformed files are ignored and left in place."""
import json
import threading
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from quota_harvest.cli import main
from quota_harvest.dashboard import build_state, render_dashboard
from quota_harvest.executor import Executor
from quota_harvest.models import Task
from quota_harvest.serve import make_server


def _sleep_task(seconds) -> Task:
    return Task(id="sleepy", title="Sleepy task",
                command=["python3", "-c",
                         f"import time; time.sleep({seconds})"])


def _home(tmp_path) -> Path:
    home = tmp_path / "qh"
    assert main(["--home", str(home), "init"]) == 0
    return home


def _plant_running(home: Path, *, started: datetime,
                   deadline: datetime | None) -> Path:
    payload = {
        "task": "example-summary",
        "title": "Example: batch text summarization",
        "provider": "groq",
        "model": "example-groq-model",
        "unit_index": 1,
        "total_units": 3,
        "started_at": started.isoformat(),
        "deadline_at": deadline.isoformat() if deadline else None,
        "pid": 4242,
    }
    path = home / "state" / "running.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


# ---------------------------------------------------------------- executor

def test_executor_writes_running_json_during_run(tmp_path):
    state = tmp_path / "state"
    ex = Executor(state, dry_run=False)
    outcome = {}

    def work():
        outcome["result"] = ex.run_unit(
            _sleep_task(3), provider="groq", model="example-groq-model",
            unit_index=2, total_units=3)

    thread = threading.Thread(target=work)
    thread.start()
    running = state / "running.json"
    give_up = time.monotonic() + 10
    while time.monotonic() < give_up and not running.exists():
        time.sleep(0.05)
    assert running.exists(), "running.json never appeared during execution"
    data = json.loads(running.read_text(encoding="utf-8"))
    assert data["task"] == "sleepy"
    assert data["title"] == "Sleepy task"
    assert data["provider"] == "groq"
    assert data["model"] == "example-groq-model"
    assert data["unit_index"] == 2
    assert data["total_units"] == 3
    assert data["pid"] > 0
    started = datetime.fromisoformat(data["started_at"])
    deadline_at = datetime.fromisoformat(data["deadline_at"])
    assert started.tzinfo is not None
    assert deadline_at > started

    thread.join(timeout=15)
    assert outcome["result"].executed is True
    assert outcome["result"].returncode == 0
    assert not running.exists(), "running.json must be removed when the run ends"


def test_running_json_removed_after_timeout(tmp_path):
    state = tmp_path / "state"
    ex = Executor(state, dry_run=False)
    result = ex.run_unit(_sleep_task(30), timeout_seconds=1)
    assert "timed out" in result.reason
    assert not (state / "running.json").exists()


def test_running_json_removed_after_failure(tmp_path):
    state = tmp_path / "state"
    ex = Executor(state, dry_run=False)
    task = Task(id="boom", title="Boom",
                command=["python3", "-c", "raise SystemExit(3)"])
    result = ex.run_unit(task)
    assert result.executed is True and result.returncode == 3
    assert not (state / "running.json").exists()


def test_dry_run_writes_no_running_json(tmp_path):
    state = tmp_path / "state"
    ex = Executor(state, dry_run=True)
    result = ex.run_unit(_sleep_task(0), provider="groq",
                         model="example-groq-model")
    assert result.executed is False
    assert not (state / "running.json").exists()


# ---------------------------------------------------------------- dashboard

def test_dashboard_shows_running_card_when_fresh(tmp_path):
    home = _home(tmp_path)
    now = datetime.now().astimezone()
    _plant_running(home, started=now - timedelta(minutes=2),
                   deadline=now + timedelta(minutes=20))
    state = build_state(home, now)
    assert state["running"] is not None
    assert state["running"]["task"] == "example-summary"
    assert state["running"]["provider"] == "groq"
    page = render_dashboard(home, now)
    assert "Running now" in page
    assert 'id="running-card"' in page
    assert "pulse-dot" in page
    assert "Example: batch text summarization" in page
    assert "Groq" in page
    assert "example-groq-model" in page


def test_dashboard_hides_stale_running_card(tmp_path):
    home = _home(tmp_path)
    now = datetime.now().astimezone()
    planted = _plant_running(home, started=now - timedelta(hours=2),
                             deadline=now - timedelta(hours=1))
    state = build_state(home, now)
    assert state["running"] is None
    assert state["running_html"] == ""
    page = render_dashboard(home, now)
    assert "Running now" not in page
    assert 'id="running-card"' not in page
    # Readers never delete user state: the stale file is left in place.
    assert planted.exists()


def test_deadline_less_running_file_uses_started_at_fallback(tmp_path):
    home = _home(tmp_path)
    now = datetime.now().astimezone()
    _plant_running(home, started=now - timedelta(minutes=10), deadline=None)
    assert build_state(home, now)["running"] is not None
    _plant_running(home, started=now - timedelta(hours=2), deadline=None)
    assert build_state(home, now)["running"] is None


def test_malformed_running_json_is_ignored(tmp_path):
    home = _home(tmp_path)
    (home / "state" / "running.json").write_text("{not json",
                                                 encoding="utf-8")
    state = build_state(home, datetime.now().astimezone())
    assert state["running"] is None
    assert "Running now" not in render_dashboard(home)


# ---------------------------------------------------------------- serve

def test_api_state_includes_running(tmp_path):
    home = _home(tmp_path)
    now = datetime.now().astimezone()
    _plant_running(home, started=now - timedelta(minutes=1),
                   deadline=now + timedelta(minutes=20))
    server = make_server(home, port=0)  # ephemeral port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        with urllib.request.urlopen(f"http://{host}:{port}/api/state",
                                    timeout=10) as resp:
            state = json.loads(resp.read())
        with urllib.request.urlopen(f"http://{host}:{port}/",
                                    timeout=10) as resp:
            page = resp.read().decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert state["running"] is not None
    assert state["running"]["task"] == "example-summary"
    assert state["running"]["provider"] == "groq"
    assert "Running now" in state["running_html"]
    # The baked-in first paint already shows the card...
    assert "Running now" in page
    # ...and the slot exists so later polls can swap the card in or out.
    assert 'id="running-slot"' in page


def test_live_page_has_running_slot_when_idle(tmp_path):
    home = _home(tmp_path)
    server = make_server(home, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        with urllib.request.urlopen(f"http://{host}:{port}/",
                                    timeout=10) as resp:
            page = resp.read().decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert 'id="running-slot"' in page
    assert "Running now" not in page
