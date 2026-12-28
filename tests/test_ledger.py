from datetime import datetime, timezone

from quota_harvest.ledger import Ledger

TS = datetime(2026, 12, 19, 18, 0, tzinfo=timezone.utc)


def test_append_and_read(tmp_path):
    led = Ledger(tmp_path / "ledger.jsonl")
    led.record_run(task="t", provider="gemini-api", model="m", calls_used=10, ts=TS)
    led.record_run(task="t", provider="gemini-api", model="m", calls_used=5, ts=TS)
    rows = led.read_all()
    assert len(rows) == 2 and rows[0]["calls_used"] == 10


def test_count_used_window(tmp_path):
    led = Ledger(tmp_path / "ledger.jsonl")
    led.record_run(task="t", provider="p", model="m", calls_used=7, ts=TS)
    led.record_run(task="t", provider="other", model="m", calls_used=100, ts=TS)
    from datetime import timedelta
    total = led.count_used(provider="p", model="m",
                           since=TS - timedelta(hours=1), until=TS + timedelta(hours=1))
    assert total == 7


def test_median_cost_learning(tmp_path):
    led = Ledger(tmp_path / "ledger.jsonl")
    for calls in (10, 20, 30):
        led.record_run(task="t", provider="p", calls_used=calls, ts=TS)
    led.record_run(task="t", provider="p", calls_used=40, units_done=2, ts=TS)  # cost 20
    led.record_run(task="other", provider="p", calls_used=999, ts=TS)
    assert led.median_cost_per_unit("t") == 20
    assert led.median_cost_per_unit("missing") is None
