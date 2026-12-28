from datetime import datetime, timezone, timedelta

from quota_harvest.timeline import build_timeline, render_timeline

T0 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)


def entry(minutes, provider, model, calls=10, verify="pass", units=1, task="t1"):
    return {
        "ts": (T0 + timedelta(minutes=minutes)).isoformat(),
        "task": task, "provider": provider, "model": model,
        "calls_used": calls, "verify": verify, "units_done": units,
    }


def test_lanes_in_first_appearance_order():
    m = build_timeline([
        entry(30, "groq", "gpt-oss"),
        entry(0, "gemini-api", "flash"),
        entry(60, "groq", "gpt-oss"),
    ], "t1")
    assert [(l["provider"], l["model"]) for l in m["lanes"]] == [
        ("gemini-api", "flash"), ("groq", "gpt-oss")]
    assert m["units"] == 3 and m["entries"] == 3


def test_same_lane_same_ts_aggregates_and_fail_dominates():
    m = build_timeline([
        entry(0, "groq", "gpt-oss", calls=5),
        entry(0, "groq", "gpt-oss", calls=7, verify="fail"),
    ], "t1")
    blocks = m["lanes"][0]["blocks"]
    assert len(blocks) == 1
    assert blocks[0]["calls"] == 12 and blocks[0]["units"] == 2
    assert blocks[0]["verify"] == "fail" and m["fails"] == 1


def test_other_tasks_ignored_and_positions_monotonic():
    m = build_timeline([
        entry(0, "groq", "gpt-oss"),
        entry(50, "groq", "gpt-oss", task="other"),
        entry(100, "groq", "gpt-oss"),
    ], "t1")
    xs = [b["x"] for b in m["lanes"][0]["blocks"]]
    assert xs == sorted(xs) and xs[0] == 0.0 and xs[-1] == 100.0
    assert m["entries"] == 2


def test_render_contains_lanes_and_totals():
    m = build_timeline([entry(0, "gemini-api", "flash"),
                        entry(90, "groq", "gpt-oss")], "t1")
    page = render_timeline(m)
    assert "Task timeline — t1" in page
    assert "Gemini API" in page and "gpt-oss" in page
    assert "Detail" in page


def test_empty_task_renders_without_crash():
    m = build_timeline([], "nope")
    assert m["lanes"] == []
    assert "No ledger entries" in render_timeline(m)
