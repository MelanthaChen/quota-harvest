"""Scriptable fake provider -- the test/contributor workhorse (design 6.1).

Scenario: a list of window specs. Each snapshot() call optionally depletes
each window by `deplete_per_call` percentage points; when `now` passes a
window's reset time, the window refills to `initial_pct` and its reset time
advances by `period_hours`. No network, no credentials, fully deterministic
when the caller injects `now`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..models import Window
from .base import ProviderAdapter


@dataclass
class FakeWindowSpec:
    window_type: str = "weekly"
    initial_pct: float = 62.0
    resets_at: datetime | None = None
    period_hours: float = 168.0
    deplete_per_call: float = 0.0
    confidence: str = "A"
    _remaining: float = field(default=None, repr=False)
    _resets: datetime = field(default=None, repr=False)

    def current(self, now: datetime) -> tuple[float, datetime]:
        if self._remaining is None:
            self._remaining = self.initial_pct
            self._resets = self.resets_at or (now + timedelta(hours=self.period_hours))
        while now >= self._resets:
            self._remaining = self.initial_pct
            self._resets = self._resets + timedelta(hours=self.period_hours)
        remaining, resets = self._remaining, self._resets
        self._remaining = max(0.0, self._remaining - self.deplete_per_call)
        return remaining, resets


class FakeProvider(ProviderAdapter):
    def __init__(self, provider_id: str = "fake", specs: list[FakeWindowSpec] | None = None):
        self.id = provider_id
        self.specs = specs or [FakeWindowSpec()]

    def detect(self) -> bool:
        return True

    def snapshot(self, now: datetime | None = None) -> list[Window]:
        now = now or datetime.now().astimezone()
        out = []
        for spec in self.specs:
            remaining, resets = spec.current(now)
            out.append(Window(provider=self.id, window_type=spec.window_type,
                              remaining_pct=remaining, resets_at=resets,
                              confidence=spec.confidence, source="fake"))
        return out
