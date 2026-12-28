from datetime import datetime, timedelta, timezone

from quota_harvest.models import Snapshot, Task, Window
from quota_harvest.scheduler import decide, reserve_pct

NOW = datetime(2026, 12, 19, 18, 0, tzinfo=timezone.utc)
TASK = Task(id="t1", title="t", command=["python3", "-c", "pass"], providers=["fake"])


def win(window_type="weekly", remaining=62.0, hours=48.0, confidence="A", provider="fake"):
    return Window(provider=provider, window_type=window_type, remaining_pct=remaining,
                  resets_at=NOW + timedelta(hours=hours), confidence=confidence,
                  source="test")


def snap(*windows, age_minutes=0):
    return Snapshot(taken_at=NOW - timedelta(minutes=age_minutes), windows=list(windows))


# -- reserve math (design 8.2) -------------------------------------------
def test_reserve_weekly_full_week():
    assert reserve_pct(win(hours=168), NOW) == 50.0


def test_reserve_weekly_half_week():
    assert reserve_pct(win(hours=84), NOW) == 25.0


def test_reserve_weekly_floor_15():
    assert reserve_pct(win(hours=6), NOW) == 15.0


def test_reserve_weekly_beyond_week_clamps_at_50():
    assert reserve_pct(win(hours=336), NOW) == 50.0


def test_reserve_5h_normal_and_final_hour():
    assert reserve_pct(win(window_type="5h", hours=3), NOW) == 25.0
    assert reserve_pct(win(window_type="5h", hours=0.5), NOW) == 10.0


def test_reserve_daily_is_zero():
    assert reserve_pct(win(window_type="daily", hours=5), NOW) == 0.0


# -- modes (design 8.3) ----------------------------------------------------
def test_skip_on_stop():
    plan = decide(NOW, snap(win()), [TASK], stop_exists=True)
    assert plan.mode == "SKIP" and "STOP" in plan.reason


def test_skip_on_stale_snapshot():
    plan = decide(NOW, snap(win(), age_minutes=61), [TASK])
    assert plan.mode == "SKIP" and "stale" in plan.reason


def test_skip_when_only_c_confidence():
    plan = decide(NOW, snap(win(confidence="C", remaining=95.0)), [TASK])
    assert plan.mode == "SKIP"


def test_skip_below_reserve():
    plan = decide(NOW, snap(win(remaining=10.0)), [TASK])  # reserve is 15 at 48h
    assert plan.mode == "SKIP"


def test_light_mode():
    plan = decide(NOW, snap(win(remaining=20.0)), [TASK])  # 5 pts above reserve
    assert plan.mode == "LIGHT" and plan.units == 1


def test_normal_mode():
    plan = decide(NOW, snap(win(remaining=62.0)), [TASK])
    assert plan.mode == "NORMAL" and plan.units == 3


def test_sprint_mode():
    plan = decide(NOW, snap(win(remaining=60.0, hours=1.0)), [TASK])
    assert plan.mode == "SPRINT"


def test_no_new_unit_within_20min_of_reset():
    # 80% left but only 10 minutes to reset: must not start (and not sprint).
    plan = decide(NOW, snap(win(remaining=80.0, hours=10 / 60)), [TASK])
    assert plan.mode == "SKIP"


def test_earliest_expiry_wins():
    later = win(remaining=90.0, hours=100.0)
    sooner = win(remaining=90.0, hours=30.0)
    plan = decide(NOW, snap(later, sooner), [TASK])
    assert plan.window is sooner


def test_no_matching_task_skips():
    other = Task(id="t2", title="t", command=["x"], providers=["someone-else"])
    plan = decide(NOW, snap(win()), [other])
    assert plan.mode == "SKIP"


def test_unmatched_earliest_window_does_not_block_later_window():
    # Earliest-expiring window belongs to a provider with no task in the
    # pool; the scheduler must fall through to the next usable window.
    early = win(window_type="daily", remaining=100.0, hours=5.0,
                provider="cloudflare")
    later = win(remaining=62.0, hours=48.0)  # fake weekly, TASK matches it
    plan = decide(NOW, snap(early, later), [TASK])
    assert plan.mode == "NORMAL"
    assert plan.window is later and plan.task is TASK
