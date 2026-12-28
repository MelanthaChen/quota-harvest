"""Ledger-backed daily-cap adapter for API providers.

One adapter class serves every daily-cap, per-model/per-unit counted API
provider (v0.1 set: Gemini API, Groq, OpenRouter, SambaNova, Cloudflare
Workers AI):

remaining = daily cap (config, per model) - units used today, counted from
the local ledger file. The "day" is the calendar day in the provider's
reset timezone (`reset_tz`): daily free tiers reset at midnight in that
zone. Defaults: Gemini API / Groq / SambaNova reset at midnight
America/Los_Angeles; OpenRouter free models and Cloudflare Workers AI
reset at midnight UTC. Unspecified `reset_tz` falls back to
America/Los_Angeles (the original behaviour). Confidence B (design
section 6).

This adapter makes NO network calls and reads NO API keys. It only reads
the ledger that quota-harvest itself wrote. `calls_used` in the ledger is
denominated in whatever the cap is: calls for Gemini-style caps, tokens
for Groq-style caps, requests for OpenRouter/SambaNova caps, Neurons for
Cloudflare caps.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from ..ledger import Ledger
from ..models import Window
from .base import ProviderAdapter

PACIFIC = ZoneInfo("America/Los_Angeles")
DEFAULT_RESET_TZ = "America/Los_Angeles"


def day_bounds(now: datetime, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """(start, end) of the calendar day containing `now` in zone `tz`."""
    local = now.astimezone(tz)
    start = datetime.combine(local.date(), time.min, tzinfo=tz)
    return start, start + timedelta(days=1)


def pacific_day_bounds(now: datetime) -> tuple[datetime, datetime]:
    """(start, end) of the Pacific calendar day containing `now`."""
    return day_bounds(now, PACIFIC)


class LedgerApiProvider(ProviderAdapter):
    def __init__(self, provider_id: str, caps: dict[str, int], ledger_path,
                 source: str = "local-ledger",
                 reset_tz: str | ZoneInfo = DEFAULT_RESET_TZ):
        self.id = provider_id
        self.caps = dict(caps)
        self.ledger = Ledger(Path(ledger_path))
        self.source = source
        self.reset_tz = reset_tz if isinstance(reset_tz, ZoneInfo) \
            else ZoneInfo(reset_tz)

    def detect(self) -> bool:
        return bool(self.caps)

    def snapshot(self, now: datetime | None = None) -> list[Window]:
        now = now or datetime.now().astimezone()
        start, end = day_bounds(now, self.reset_tz)
        out = []
        for model, cap in sorted(self.caps.items()):
            used = self.ledger.count_used(provider=self.id, model=model,
                                          since=start, until=end)
            remaining = max(0, int(cap - used))
            out.append(Window(provider=self.id, window_type="daily",
                              remaining_calls=remaining, daily_cap=int(cap),
                              resets_at=end, confidence="B",
                              source=self.source, model=model))
        return out
