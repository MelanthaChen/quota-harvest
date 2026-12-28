from datetime import datetime
from zoneinfo import ZoneInfo

from quota_harvest.ledger import Ledger
from quota_harvest.providers.ledger_api import (
    LedgerApiProvider,
    day_bounds,
    pacific_day_bounds,
)

PT = ZoneInfo("America/Los_Angeles")
ET = ZoneInfo("America/New_York")
UTC = ZoneInfo("UTC")


def _provider(tmp_path):
    return LedgerApiProvider("gemini-api", {"m1": 500}, tmp_path / "ledger.jsonl")


def test_remaining_counts_pacific_day(tmp_path):
    prov = _provider(tmp_path)
    led = Ledger(tmp_path / "ledger.jsonl")
    # 2026-12-19 12:00 Pacific -- inside the Pacific day.
    led.record_run(task="t", provider="gemini-api", model="m1", calls_used=120,
                   ts=datetime(2026, 12, 19, 12, 0, tzinfo=PT))
    # 2026-12-19 01:00 Eastern = 2026-12-18 22:00 Pacific -- previous Pacific day.
    led.record_run(task="t", provider="gemini-api", model="m1", calls_used=50,
                   ts=datetime(2026, 12, 19, 1, 0, tzinfo=ET))
    # Now: 2026-12-20 02:00 Eastern = still 2026-12-19 in Pacific.
    now = datetime(2026, 12, 20, 2, 0, tzinfo=ET)
    [w] = prov.snapshot(now)
    assert w.remaining_calls == 380
    assert w.remaining_pct == 76.0
    assert w.confidence == "B" and w.window_type == "daily"


def test_remaining_refills_after_pacific_midnight(tmp_path):
    prov = _provider(tmp_path)
    led = Ledger(tmp_path / "ledger.jsonl")
    led.record_run(task="t", provider="gemini-api", model="m1", calls_used=120,
                   ts=datetime(2026, 12, 19, 12, 0, tzinfo=PT))
    # 2026-12-20 04:00 Eastern = 2026-12-20 01:00 Pacific: a new Pacific day.
    now = datetime(2026, 12, 20, 4, 0, tzinfo=ET)
    [w] = prov.snapshot(now)
    assert w.remaining_calls == 500
    assert w.resets_at == datetime(2026, 12, 21, 0, 0, tzinfo=PT)


def test_pacific_day_bounds():
    start, end = pacific_day_bounds(datetime(2026, 12, 20, 2, 0, tzinfo=ET))
    assert start == datetime(2026, 12, 19, 0, 0, tzinfo=PT)
    assert end == datetime(2026, 12, 20, 0, 0, tzinfo=PT)


def _utc_provider(tmp_path):
    return LedgerApiProvider("openrouter", {"m-free:free": 50},
                             tmp_path / "ledger.jsonl", reset_tz="UTC")


def test_utc_reset_boundary(tmp_path):
    prov = _utc_provider(tmp_path)
    led = Ledger(tmp_path / "ledger.jsonl")
    # 30 used late on Dec 19 UTC (still Dec 19 afternoon in Pacific).
    led.record_run(task="t", provider="openrouter", model="m-free:free",
                   calls_used=30,
                   ts=datetime(2026, 12, 19, 23, 30, tzinfo=UTC))
    # Just before UTC midnight the Dec-19 usage still counts...
    [w] = prov.snapshot(datetime(2026, 12, 19, 23, 45, tzinfo=UTC))
    assert w.remaining_calls == 20
    assert w.resets_at == datetime(2026, 12, 20, 0, 0, tzinfo=UTC)
    # ...and just after UTC midnight -- while Pacific is still on Dec 19,
    # so a Pacific-day provider would NOT have reset -- it refills.
    led.record_run(task="t", provider="openrouter", model="m-free:free",
                   calls_used=10,
                   ts=datetime(2026, 12, 20, 0, 30, tzinfo=UTC))
    [w] = prov.snapshot(datetime(2026, 12, 20, 2, 0, tzinfo=UTC))
    assert w.remaining_calls == 40
    assert w.resets_at == datetime(2026, 12, 21, 0, 0, tzinfo=UTC)


def test_day_bounds_utc():
    start, end = day_bounds(datetime(2026, 12, 20, 2, 0, tzinfo=ET), UTC)
    assert start == datetime(2026, 12, 20, 0, 0, tzinfo=UTC)
    assert end == datetime(2026, 12, 21, 0, 0, tzinfo=UTC)
