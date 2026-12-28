from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from quota_harvest.cli import main
from quota_harvest.dashboard import build_state, render_dashboard
from quota_harvest.todo import TodoQueue

T0 = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)

SEED_FILE = Path(__file__).resolve().parents[1] / "seeds" / "todo_seed.jsonl"


def _queue(tmp_path) -> TodoQueue:
    return TodoQueue(tmp_path / "state" / "todo.jsonl")


# ---------------------------------------------------------------- queue core

def test_add_and_fold(tmp_path):
    q = _queue(tmp_path)
    item = q.add("Write the thing", task="some-task", priority=7,
                 params={"units_total": 4}, notes="a note", ts=T0)
    assert item["status"] == "pending"
    assert item["title"] == "Write the thing"
    assert item["task"] == "some-task"
    assert item["priority"] == 7
    assert item["notes"] == "a note"
    assert item["units_total"] == 4
    assert item["units_done"] == 0
    assert item["created_at"] == T0.isoformat()
    # A fresh instance folds the same state from the event log.
    assert _queue(tmp_path).get(item["id"]) == item


def test_add_duplicate_id_is_noop(tmp_path):
    q = _queue(tmp_path)
    first = q.add("One", item_id="fixed-id", ts=T0)
    again = q.add("One (duplicate)", item_id="fixed-id", ts=T0 + HOUR)
    assert again["id"] == first["id"]
    assert again["title"] == "One"
    assert len(q.items()) == 1


def test_priority_order_and_fifo_tiebreak(tmp_path):
    q = _queue(tmp_path)
    q.add("low", priority=1, item_id="a-low", ts=T0)
    q.add("high", priority=9, item_id="b-high", ts=T0 + HOUR)
    q.add("mid older", priority=5, item_id="c-mid-old", ts=T0)
    q.add("mid newer", priority=5, item_id="d-mid-new", ts=T0 + HOUR)
    order = [i["id"] for i in q.claimable(T0 + 2 * HOUR)]
    assert order == ["b-high", "c-mid-old", "d-mid-new", "a-low"]
    assert q.next_claimable(T0 + 2 * HOUR)["id"] == "b-high"


def test_next_claimable_does_not_claim(tmp_path):
    q = _queue(tmp_path)
    q.add("peekable", item_id="peek", ts=T0)
    assert q.next_claimable(T0)["id"] == "peek"
    assert q.get("peek")["status"] == "pending"
    assert q.next_claimable(T0)["id"] == "peek"  # still there


def test_claim_complete_flow(tmp_path):
    q = _queue(tmp_path)
    q.add("job", item_id="job", ts=T0)
    claimed = q.claim("job", ts=T0 + HOUR)
    assert claimed["status"] == "running"
    assert claimed["claimed_at"] == (T0 + HOUR).isoformat()
    # A running item is not claimable and not next.
    assert q.claim("job", ts=T0 + 2 * HOUR) is None
    assert q.next_claimable(T0 + 2 * HOUR) is None
    assert [i["id"] for i in q.running(T0 + 2 * HOUR)] == ["job"]
    assert q.current(T0 + 2 * HOUR)["id"] == "job"
    done = q.complete("job", ts=T0 + 3 * HOUR)
    assert done["status"] == "done"
    assert done["finished_at"] == (T0 + 3 * HOUR).isoformat()
    assert q.next_claimable(T0 + 4 * HOUR) is None


def test_fail_records_reason(tmp_path):
    q = _queue(tmp_path)
    q.add("job", item_id="job", ts=T0)
    q.claim("job", ts=T0)
    failed = q.fail("job", "unit 1 exited with code 3", ts=T0 + HOUR)
    assert failed["status"] == "failed"
    assert failed["fail_reason"] == "unit 1 exited with code 3"
    # Failed items are terminal: never claimable again.
    assert q.next_claimable(T0 + 100 * HOUR) is None


def test_unknown_ids(tmp_path):
    q = _queue(tmp_path)
    assert q.claim("nope", ts=T0) is None
    with pytest.raises(KeyError):
        q.complete("nope", ts=T0)
    with pytest.raises(KeyError):
        q.fail("nope", "reason", ts=T0)


def test_progress_accumulates_units(tmp_path):
    q = _queue(tmp_path)
    q.add("long job", item_id="long", params={"units_total": 5}, ts=T0)
    q.claim("long", ts=T0)
    q.progress("long", 3, ts=T0 + HOUR)
    item = q.progress("long", 2, ts=T0 + 2 * HOUR)
    assert item["units_done"] == 5
    assert item["units_total"] == 5
    assert item["status"] == "running"  # progress alone never completes


def test_stale_claim_becomes_claimable_again(tmp_path):
    q = _queue(tmp_path)  # default stale_after = 6h
    q.add("abandoned", item_id="stale", ts=T0)
    q.add("other", item_id="other", priority=99, ts=T0)
    q.claim("stale", ts=T0)
    # One hour in: the claim is fresh; only "other" is claimable.
    assert [i["id"] for i in q.claimable(T0 + HOUR)] == ["other"]
    assert [i["id"] for i in q.running(T0 + HOUR)] == ["stale"]
    # Seven hours in: the claim is stale, the item is claimable again
    # and no longer counts as running.
    assert q.running(T0 + 7 * HOUR) == []
    assert {i["id"] for i in q.claimable(T0 + 7 * HOUR)} == {"stale", "other"}
    reclaimed = q.claim("stale", ts=T0 + 7 * HOUR)
    assert reclaimed["status"] == "running"
    assert reclaimed["claimed_at"] == (T0 + 7 * HOUR).isoformat()


def test_seed_idempotent(tmp_path):
    q = _queue(tmp_path)
    added, skipped = q.seed(SEED_FILE, ts=T0)
    assert (added, skipped) == (5, 0)
    added, skipped = q.seed(SEED_FILE, ts=T0 + HOUR)
    assert (added, skipped) == (0, 5)
    items = q.items()
    assert len(items) == 5
    by_id = {i["id"]: i for i in items}
    assert by_id["seed-tracker-incremental"]["priority"] == 50
    assert by_id["seed-jd-skill-stats"]["priority"] == 40
    assert by_id["seed-repo-walkthrough"]["params"] == {
        "repos": "geo-engine,algo-coach"}
    assert by_id["seed-test-generation"]["priority"] == 20
    assert by_id["seed-doc-translation"]["priority"] == 10
    assert all(i["seed"] for i in items)
    # Highest priority seed is allocated first.
    assert q.next_claimable(T0)["id"] == "seed-tracker-incremental"


# ---------------------------------------------------------------------- CLI

def test_todo_cli_add_list_next(tmp_path, capsys):
    home = str(tmp_path / "qh")
    assert main(["--home", home, "init"]) == 0
    capsys.readouterr()
    assert main(["--home", home, "todo", "add", "First job",
                 "--task", "example-summary", "--priority", "5",
                 "--param", "units_total=2", "--note", "hi"]) == 0
    assert main(["--home", home, "todo", "add", "Second job",
                 "--priority", "9"]) == 0
    out = capsys.readouterr().out
    assert "added:" in out
    assert main(["--home", home, "todo", "list"]) == 0
    out = capsys.readouterr().out
    assert "First job" in out and "Second job" in out
    # List shows pending items in allocation order (priority 9 first).
    assert out.index("Second job") < out.index("First job")
    assert main(["--home", home, "todo", "next"]) == 0
    out = capsys.readouterr().out
    assert "Second job" in out
    # Nothing was claimed by listing/next.
    queue = TodoQueue(tmp_path / "qh" / "state" / "todo.jsonl")
    assert all(i["status"] == "pending" for i in queue.items())


def test_todo_cli_seed_twice(tmp_path, capsys):
    home = str(tmp_path / "qh")
    assert main(["--home", home, "init"]) == 0
    capsys.readouterr()
    assert main(["--home", home, "todo", "seed", str(SEED_FILE)]) == 0
    out = capsys.readouterr().out
    assert "5 added, 0 already present" in out
    assert main(["--home", home, "todo", "seed", str(SEED_FILE)]) == 0
    out = capsys.readouterr().out
    assert "0 added, 5 already present" in out


def test_run_from_todo_dry_run_never_claims(tmp_path, capsys):
    home = tmp_path / "qh"
    assert main(["--home", str(home), "init"]) == 0
    assert main(["--home", str(home), "todo", "add", "Dry job",
                 "--task", "example-summary", "--priority", "3"]) == 0
    capsys.readouterr()
    assert main(["--home", str(home), "run", "--from-todo"]) == 0
    out = capsys.readouterr().out
    assert "Dry job" in out
    assert "dry-run" in out
    events = (home / "state" / "todo.jsonl").read_text(encoding="utf-8")
    assert '"claim"' not in events
    queue = TodoQueue(home / "state" / "todo.jsonl")
    assert queue.items()[0]["status"] == "pending"


def test_run_from_todo_execute_completes_item(tmp_path, capsys):
    home = tmp_path / "qh"
    assert main(["--home", str(home), "init"]) == 0
    assert main(["--home", str(home), "todo", "add", "Real job",
                 "--task", "example-summary", "--priority", "3"]) == 0
    capsys.readouterr()
    assert main(["--home", str(home), "run", "--from-todo", "--execute"]) == 0
    out = capsys.readouterr().out
    assert "claimed" in out and "done" in out
    queue = TodoQueue(home / "state" / "todo.jsonl")
    item = queue.items()[0]
    assert item["status"] == "done"
    assert item["units_done"] >= 1
    # The executed units landed in the ledger, like a normal run.
    ledger_lines = (home / "state" / "ledger.jsonl").read_text(
        encoding="utf-8").strip().splitlines()
    assert len(ledger_lines) == item["units_done"]


def test_run_from_todo_units_total_spans_rounds(tmp_path, capsys):
    home = tmp_path / "qh"
    assert main(["--home", str(home), "init"]) == 0
    assert main(["--home", str(home), "todo", "add", "Long job",
                 "--task", "example-summary",
                 "--param", "units_total=5"]) == 0
    capsys.readouterr()
    # Round 1: a NORMAL plan runs 3 units; the item stays running at 3/5.
    assert main(["--home", str(home), "run", "--from-todo", "--execute"]) == 0
    out = capsys.readouterr().out
    assert "stays running" in out
    queue = TodoQueue(home / "state" / "todo.jsonl")
    item = queue.items()[0]
    assert item["status"] == "running"
    assert item["units_done"] == 3
    # Round 2: only the remaining 2 units run, then the item completes.
    assert main(["--home", str(home), "run", "--from-todo", "--execute"]) == 0
    item = TodoQueue(home / "state" / "todo.jsonl").items()[0]
    assert item["status"] == "done"
    assert item["units_done"] == 5


def test_run_from_todo_failing_task_marks_item_failed(tmp_path, capsys):
    home = tmp_path / "qh"
    assert main(["--home", str(home), "init"]) == 0
    (home / "pool" / "fail-task.toml").write_text(
        'id = "fail-task"\n'
        'title = "Always fails"\n'
        'providers = ["fake"]\n'
        'command = ["python3", "-c", "import sys; sys.exit(3)"]\n',
        encoding="utf-8")
    assert main(["--home", str(home), "todo", "add", "Doomed job",
                 "--task", "fail-task"]) == 0
    capsys.readouterr()
    assert main(["--home", str(home), "run", "--from-todo", "--execute"]) == 0
    out = capsys.readouterr().out
    assert "marked failed" in out
    item = TodoQueue(home / "state" / "todo.jsonl").items()[0]
    assert item["status"] == "failed"
    assert "code 3" in item["fail_reason"]


def test_run_from_todo_empty_queue(tmp_path, capsys):
    home = str(tmp_path / "qh")
    assert main(["--home", home, "init"]) == 0
    capsys.readouterr()
    assert main(["--home", home, "run", "--from-todo", "--execute"]) == 0
    out = capsys.readouterr().out
    assert "todolist is empty" in out


def test_run_without_from_todo_unchanged(tmp_path, capsys):
    # The plain run path must not touch the todolist at all.
    home = tmp_path / "qh"
    assert main(["--home", str(home), "init"]) == 0
    assert main(["--home", str(home), "todo", "add", "Untouched",
                 "--task", "example-summary"]) == 0
    capsys.readouterr()
    assert main(["--home", str(home), "run", "--dry-run"]) == 0
    queue = TodoQueue(home / "state" / "todo.jsonl")
    assert queue.items()[0]["status"] == "pending"
    events = (home / "state" / "todo.jsonl").read_text(encoding="utf-8")
    assert '"claim"' not in events


# ---------------------------------------------------------------- dashboard

def test_dashboard_todolist_section(tmp_path):
    home = tmp_path / "qh"
    assert main(["--home", str(home), "init"]) == 0
    queue = TodoQueue(home / "state" / "todo.jsonl")
    queue.add("Pending high", task="example-summary", priority=50,
              item_id="t-pending", ts=T0)
    queue.add("Running job", task="example-summary", priority=40,
              item_id="t-running", ts=T0)
    queue.claim("t-running", ts=T0 + HOUR)
    queue.add("Finished job", item_id="t-done", ts=T0)
    queue.complete("t-done", ts=T0 + 2 * HOUR)
    queue.add("Broken job", item_id="t-failed", ts=T0)
    queue.fail("t-failed", "it broke", ts=T0 + 2 * HOUR)

    state = build_state(home, datetime.now().astimezone())
    todo = state["todo"]
    assert todo["counts"] == {"pending": 1, "running": 1,
                              "done": 1, "failed": 1}
    assert [i["id"] for i in todo["pending"]] == ["t-pending"]
    assert [i["id"] for i in todo["running"]] == ["t-running"]
    assert {i["id"] for i in todo["recent"]} == {"t-done", "t-failed"}

    page = render_dashboard(home, datetime.now().astimezone())
    assert "Todolist" in page
    assert "Up next" in page
    assert "Running" in page
    assert "Recently finished" in page
    for title in ("Pending high", "Running job", "Finished job", "Broken job"):
        assert title in page
    assert "it broke" in page
    # Still fully self-contained.
    assert "http://" not in page
    assert "https://" not in page


def test_dashboard_todolist_empty_state(tmp_path):
    home = tmp_path / "qh"
    assert main(["--home", str(home), "init"]) == 0
    page = render_dashboard(home, datetime.now().astimezone())
    assert "Todolist" in page
    assert "queue is empty" in page
