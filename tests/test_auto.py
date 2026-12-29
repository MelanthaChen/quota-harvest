"""The unattended `auto` loop, driven on the fake provider.

Bounded by construction: the fake provider's quota and the queue's
contents decide when the loop stops, and every test asserts that it
did stop (the test itself returning is the proof).
"""
from datetime import datetime, timedelta, timezone

from quota_harvest import cli
from quota_harvest.cli import in_quiet_window, run_auto
from quota_harvest.todo import TodoQueue

TZ = timezone(timedelta(hours=-5))  # fixed offset: hour arithmetic is exact


def _fake_home(tmp_path, *, remaining_pct=62.0, resets_in_hours=48.0):
    home = tmp_path / "qh"
    assert cli.main(["--home", str(home), "init"]) == 0
    (home / "config.toml").write_text(
        "[providers.fake]\nenabled = true\nwindow_type = \"weekly\"\n"
        f"remaining_pct = {remaining_pct}\n"
        f"resets_in_hours = {resets_in_hours}\n", encoding="utf-8")
    marker = tmp_path / "marker.txt"
    (home / "pool" / "example-summary.toml").write_text(
        'id = "marker-task"\ntitle = "marker task"\n'
        'providers = ["fake"]\n'
        f'command = ["python3", "-c", '
        f'"open({str(marker)!r}, \'a\').write(\'x\')"]\n',
        encoding="utf-8")
    return home, marker


def _add(home, title, **kwargs):
    return TodoQueue(home / "state" / "todo.jsonl").add(
        title, task="marker-task", **kwargs)


def _status(home, item_id):
    return TodoQueue(home / "state" / "todo.jsonl").get(item_id)["status"]


def test_auto_dry_run_reports_and_claims_nothing(tmp_path, capsys):
    home, marker = _fake_home(tmp_path)
    a = _add(home, "first")
    b = _add(home, "second")
    assert run_auto(home, execute=False) == 0
    out = capsys.readouterr().out
    assert "2 item(s) would be worked" in out
    assert _status(home, a["id"]) == "pending"
    assert _status(home, b["id"]) == "pending"
    assert not marker.exists()  # nothing executed
    events = TodoQueue(home / "state" / "todo.jsonl").read_events()
    assert all(e["event"] == "add" for e in events)  # no claims at all


def test_auto_execute_drains_the_queue(tmp_path, capsys):
    home, marker = _fake_home(tmp_path)
    a = _add(home, "first", params={"units_total": 1})
    b = _add(home, "second", params={"units_total": 1})
    assert run_auto(home, execute=True) == 0
    out = capsys.readouterr().out
    assert "2 item(s) done, 0 failed" in out
    assert _status(home, a["id"]) == "done"
    assert _status(home, b["id"]) == "done"
    # units_total=1 per item: exactly one execution each.
    assert marker.read_text(encoding="utf-8") == "xx"


def test_auto_stops_when_quota_is_below_reserve(tmp_path):
    home, marker = _fake_home(tmp_path, remaining_pct=10.0)
    item = _add(home, "starved", params={"units_total": 1})
    assert run_auto(home, execute=True) == 0
    assert _status(home, item["id"]) == "pending"
    assert not marker.exists()


def test_auto_stops_on_stop_file(tmp_path):
    home, marker = _fake_home(tmp_path)
    item = _add(home, "blocked", params={"units_total": 1})
    (home / "STOP").write_text("", encoding="utf-8")
    assert run_auto(home, execute=True) == 0
    assert _status(home, item["id"]) == "pending"
    assert not marker.exists()


def test_auto_stops_on_interrupt_flag(tmp_path):
    home, marker = _fake_home(tmp_path)
    item = _add(home, "interrupted", params={"units_total": 1})
    assert run_auto(home, execute=True, should_stop=lambda: True) == 0
    assert _status(home, item["id"]) == "pending"
    assert not marker.exists()


def test_auto_quiet_window_blocks_non_sprint_work(tmp_path):
    home, marker = _fake_home(tmp_path)  # 62% weekly, resets in 48h: NORMAL
    item = _add(home, "night owl", params={"units_total": 1})
    night = datetime(2026, 12, 29, 1, 30, tzinfo=TZ)
    assert run_auto(home, execute=True, now_fn=lambda: night) == 0
    assert _status(home, item["id"]) == "pending"
    assert not marker.exists()


def _next_quiet_now():
    """The next real 01:30 local: inside the quiet window, but not in
    the past -- the executor checks deadlines against the real clock,
    so a fixed historical timestamp would read as already expired."""
    now = datetime.now().astimezone()
    candidate = now.replace(hour=1, minute=30, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def test_auto_quiet_window_lets_sprint_through(tmp_path):
    # 80% left and the window resets in 30 minutes: SPRINT even at night.
    home, marker = _fake_home(tmp_path, remaining_pct=80.0,
                              resets_in_hours=0.5)
    item = _add(home, "sprint at night", params={"units_total": 1})
    night = _next_quiet_now()
    assert run_auto(home, execute=True, now_fn=lambda: night) == 0
    assert _status(home, item["id"]) == "done"
    assert marker.read_text(encoding="utf-8") == "x"


def test_in_quiet_window_bounds():
    assert in_quiet_window(datetime(2026, 1, 1, 0, 0, tzinfo=TZ))
    assert in_quiet_window(datetime(2026, 1, 1, 2, 59, tzinfo=TZ))
    assert not in_quiet_window(datetime(2026, 1, 1, 3, 0, tzinfo=TZ))
    assert not in_quiet_window(datetime(2026, 1, 1, 23, 30, tzinfo=TZ))


def test_auto_via_cli_main(tmp_path, capsys):
    home, _marker = _fake_home(tmp_path)
    assert cli.main(["--home", str(home), "auto"]) == 0  # empty queue
    out = capsys.readouterr().out
    assert "dry-run" in out
    item = _add(home, "cli item", params={"units_total": 1})
    assert cli.main(["--home", str(home), "auto", "--execute"]) == 0
    assert _status(home, item["id"]) == "done"
