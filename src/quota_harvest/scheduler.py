"""Pure scheduler decision logic (design section 8).

All time inputs are injectable: decide() takes `now` explicitly and never
reads the clock itself, so every rule is unit-testable on the fake provider.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .models import Snapshot, Task, Window

STALE_AFTER_SECONDS = 60 * 60          # section 8.1: snapshot older than 60 min is unusable
SPRINT_WINDOW_MINUTES = 90             # section 8.3
SPRINT_MIN_REMAINING_PCT = 50.0
NO_NEW_UNIT_BEFORE_RESET_MINUTES = 20  # sections 8.2 / 8.3
LIGHT_MAX_EXCESS_PCT = 15.0
NORMAL_UNITS = 3
LIGHT_UNITS = 1
SPRINT_UNITS = 10                      # executor re-checks the snapshot after every unit


@dataclass
class Plan:
    mode: str = "SKIP"                 # SKIP | LIGHT | NORMAL | SPRINT
    reason: str = ""
    window: Window | None = None
    task: Task | None = None
    units: int = 0
    reserve_pct: float | None = None

    def describe(self) -> str:
        if self.mode == "SKIP":
            return f"SKIP: {self.reason}"
        w = self.window
        return (f"{self.mode}: provider={w.provider} window={w.window_type} "
                f"remaining={w.remaining_pct}% reserve={self.reserve_pct:.1f}% "
                f"task={self.task.id if self.task else '-'} units={self.units} "
                f"({self.reason})")


def reserve_pct(window: Window, now: datetime) -> float:
    """Reserve line for a window, in percent (design section 8.2)."""
    hours = max(0.0, (window.resets_at - now).total_seconds() / 3600.0)
    wt = window.window_type
    if wt == "weekly":
        # Design 8.2 formula, clamped to [15, 50]: a real weekly window is
        # never more than 168h from reset, so >50 would mean bad input data.
        return min(50.0, max(15.0, 50.0 * hours / 168.0))
    if wt in ("5h", "session"):
        return 10.0 if hours <= 1.0 else 25.0
    if wt == "daily":
        return 0.0
    return 15.0  # monthly and anything else: conservative floor


def _minutes_to_reset(window: Window, now: datetime) -> float:
    return (window.resets_at - now).total_seconds() / 60.0


def _pick_task(tasks: list[Task], provider: str) -> Task | None:
    for t in tasks:
        if not t.providers or provider in t.providers:
            return t
    return None


def decide(now: datetime, snapshot: Snapshot | None, tasks: list[Task],
           stop_exists: bool = False) -> Plan:
    if stop_exists:
        return Plan(reason="STOP file present (kill switch)")
    if snapshot is None:
        return Plan(reason="no snapshot")
    age = (now - snapshot.taken_at).total_seconds()
    if age > STALE_AFTER_SECONDS:
        return Plan(reason=f"snapshot is stale ({int(age // 60)} min old, limit 60)")

    # C-confidence (log-inferred) data must never trigger a run on its own.
    eligible = [w for w in snapshot.windows if w.confidence in ("A", "B")]
    if not eligible:
        if snapshot.windows:
            return Plan(reason="only C-confidence data available; never sufficient to run")
        return Plan(reason="snapshot has no windows")

    usable: list[tuple[Window, float, float]] = []  # (window, reserve, excess)
    for w in eligible:
        if w.remaining_pct is None:
            continue
        if _minutes_to_reset(w, now) < NO_NEW_UNIT_BEFORE_RESET_MINUTES:
            continue  # too close to reset to start a new unit
        reserve = reserve_pct(w, now)
        excess = w.remaining_pct - reserve
        if excess > 0:
            usable.append((w, reserve, excess))
    if not usable:
        return Plan(reason="all windows at or below their reserve line")

    # Earliest expiry first (perishable first). A window whose provider
    # has no matching task in the pool must not block the others: walk
    # the candidates in expiry order and take the first that has a task.
    usable.sort(key=lambda x: x[0].resets_at)
    matched = [(w, r, e, _pick_task(tasks, w.provider)) for (w, r, e) in usable]
    matched = [m for m in matched if m[3] is not None]
    if not matched:
        return Plan(reason="no task in pool matches any usable provider")

    # SPRINT first: a window about to reset with plenty left (section 8.3).
    for w, reserve, _excess, task in matched:
        if _minutes_to_reset(w, now) <= SPRINT_WINDOW_MINUTES \
                and w.remaining_pct >= SPRINT_MIN_REMAINING_PCT:
            return Plan(mode="SPRINT",
                        reason=f"window resets in {int(_minutes_to_reset(w, now))} min "
                               f"with {w.remaining_pct}% unused",
                        window=w, task=task, units=SPRINT_UNITS,
                        reserve_pct=reserve)

    w, reserve, excess, task = matched[0]
    if excess < LIGHT_MAX_EXCESS_PCT:
        return Plan(mode="LIGHT", reason=f"only {excess:.1f} pts above reserve",
                    window=w, task=task, units=LIGHT_UNITS, reserve_pct=reserve)
    return Plan(mode="NORMAL", reason=f"{excess:.1f} pts above reserve",
                window=w, task=task, units=NORMAL_UNITS, reserve_pct=reserve)
