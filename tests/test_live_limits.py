"""Live rate-limit readings: storage, freshness, snapshot overlay, and
the source labels in status/dashboard."""
from datetime import datetime, timedelta, timezone

from quota_harvest import cli
from quota_harvest.dashboard import build_state
from quota_harvest.live_limits import LiveLimits

T0 = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
LIMITS = {"tokens": {"limit": 200000, "remaining": 123456},
          "requests": {"limit": 100, "remaining": 42}}


def _limits(tmp_path) -> LiveLimits:
    return LiveLimits(tmp_path / "state" / "live_limits.json")


def test_record_and_get_fresh(tmp_path):
    live = _limits(tmp_path)
    live.record("groq", "gpt-oss-120b", LIMITS, ts=T0)
    reading = live.get("groq", "gpt-oss-120b", T0 + timedelta(minutes=30))
    assert reading is not None
    assert reading["recorded_at"] == T0
    assert reading["limits"]["tokens"]["remaining"] == 123456


def test_stale_reading_falls_back(tmp_path):
    live = _limits(tmp_path)
    live.record("groq", "gpt-oss-120b", LIMITS, ts=T0)
    # 60 minutes is the freshness bound: at 61 the estimate wins again.
    assert live.get("groq", "gpt-oss-120b",
                    T0 + timedelta(minutes=59)) is not None
    assert live.get("groq", "gpt-oss-120b",
                    T0 + timedelta(minutes=61)) is None


def test_unknown_and_empty_readings(tmp_path):
    live = _limits(tmp_path)
    assert live.get("groq", "nope", T0) is None
    live.record("groq", "gpt-oss-120b", {}, ts=T0)  # empty: not stored
    assert live.get("groq", "gpt-oss-120b", T0) is None


def test_newer_reading_replaces_older(tmp_path):
    live = _limits(tmp_path)
    live.record("groq", "m", {"requests": {"limit": 100, "remaining": 90}},
                ts=T0)
    live.record("groq", "m", {"requests": {"limit": 100, "remaining": 80}},
                ts=T0 + timedelta(minutes=5))
    reading = live.get("groq", "m", T0 + timedelta(minutes=6))
    assert reading["limits"]["requests"]["remaining"] == 80


# ------------------------------------------------------------- overlay

def _groq_home(tmp_path):
    home = tmp_path / "qh"
    assert cli.main(["--home", str(home), "init"]) == 0
    (home / "config.toml").write_text(
        '[providers.groq]\nenabled = true\nprovider_id = "groq"\n'
        'ledger = "state/ledger.jsonl"\n'
        'caps = { "gpt-oss-120b" = 200000 }\n', encoding="utf-8")
    return home


def _groq_window(home, now):
    snap = cli.collect_snapshot(home, now)
    return next(w for w in snap.windows if w.provider == "groq")


def test_overlay_prefers_fresh_live_reading(tmp_path):
    home = _groq_home(tmp_path)
    now = datetime.now().astimezone()
    LiveLimits(home / "state" / "live_limits.json").record(
        "groq", "gpt-oss-120b", LIMITS, ts=now)
    w = _groq_window(home, now)
    # The tokens metric's limit (200000) matches the configured cap, so
    # its remaining wins over the ledger estimate (200000, untouched).
    assert w.remaining_calls == 123456
    assert w.source == "live" and w.confidence == "A"
    assert w.reading_at is not None
    assert w.remaining_pct == 61.73


def test_overlay_ignores_stale_reading(tmp_path):
    home = _groq_home(tmp_path)
    now = datetime.now().astimezone()
    LiveLimits(home / "state" / "live_limits.json").record(
        "groq", "gpt-oss-120b", LIMITS, ts=now - timedelta(minutes=61))
    w = _groq_window(home, now)
    assert w.source == "local-ledger" and w.remaining_calls == 200000


def test_overlay_requires_limit_match(tmp_path):
    home = _groq_home(tmp_path)
    now = datetime.now().astimezone()
    LiveLimits(home / "state" / "live_limits.json").record(
        "groq", "gpt-oss-120b",
        {"requests": {"limit": 100, "remaining": 3}}, ts=now)
    w = _groq_window(home, now)
    # No metric limit equals the 200000 cap: the estimate stands.
    assert w.source == "local-ledger" and w.remaining_calls == 200000


# --------------------------------------------------------------- labels

def test_status_labels_live_vs_ledger(tmp_path, capsys):
    home = _groq_home(tmp_path)
    now = datetime.now().astimezone()
    assert cli.main(["--home", str(home), "status"]) == 0
    assert "ledger estimate" in capsys.readouterr().out
    LiveLimits(home / "state" / "live_limits.json").record(
        "groq", "gpt-oss-120b", LIMITS, ts=now)
    assert cli.main(["--home", str(home), "status"]) == 0
    out = capsys.readouterr().out
    assert "live ·" in out and "ledger estimate" not in out


def test_dashboard_labels_live_source(tmp_path):
    home = _groq_home(tmp_path)
    now = datetime.now().astimezone()
    LiveLimits(home / "state" / "live_limits.json").record(
        "groq", "gpt-oss-120b", LIMITS, ts=now)
    state = build_state(home, now)
    groq = next(w for w in state["windows"] if w["provider"] == "groq")
    assert groq["source_label"].startswith("live ·")
    assert groq["remaining_calls"] == 123456
    assert "live ·" in state["cards_html"]
