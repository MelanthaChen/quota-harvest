"""Live rate-limit readings, piggybacked on real provider calls.

When a built-in client call (see clients.py) returns rate-limit headers
(`x-ratelimit-limit-*` / `x-ratelimit-remaining-*`), the latest reading
per (provider, model) is persisted here, in
``<home>/state/live_limits.json``. Snapshot collection prefers a live
reading younger than LIVE_FRESH_SECONDS over the ledger estimate for
the same window; older readings are ignored and the estimate stands.

There is deliberately NO background polling: readings only ever come
from calls quota-harvest itself made while executing real work. A
provider the tool never calls never gets a "live" figure.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

LIVE_FRESH_SECONDS = 60 * 60  # readings older than 60 min lose to the estimate


def _parse_iso(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def age_label(reading_at: datetime, now: datetime) -> str:
    """'just now' / '5m ago' / '2h ago' for status and dashboard labels."""
    secs = max(0.0, (now - reading_at).total_seconds())
    if secs < 60:
        return "just now"
    if secs < 3600:
        return f"{int(secs // 60)}m ago"
    return f"{int(secs // 3600)}h ago"


class LiveLimits:
    """Latest rate-limit reading per (provider, model), JSON-backed."""

    def __init__(self, path):
        self.path = Path(path)

    # -- writing ---------------------------------------------------------
    def _load(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {}  # a torn/corrupt file must never break a run
        return data if isinstance(data, dict) else {}

    def record(self, provider: str, model: str | None, limits: dict,
               ts: datetime | None = None) -> None:
        """Store `limits` as the latest reading for (provider, model).

        `limits` is the parsed header shape from
        clients.parse_rate_limit_headers: {metric: {"limit": n,
        "remaining": n, "reset": "..."}}. Empty readings are ignored.
        """
        if not limits:
            return
        ts = ts or datetime.now().astimezone()
        data = self._load()
        data[f"{provider}\n{model or ''}"] = {
            "provider": provider, "model": model,
            "recorded_at": ts.isoformat(), "limits": limits,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(self.path)  # atomic: readers never see a torn file

    # -- reading ---------------------------------------------------------
    def get(self, provider: str, model: str | None,
            now: datetime | None = None) -> dict | None:
        """The fresh reading for (provider, model), or None.

        Returns {"recorded_at": datetime, "limits": {...}} when a
        reading exists and is younger than LIVE_FRESH_SECONDS;
        stale or missing readings return None (caller falls back to
        the ledger estimate).
        """
        now = now or datetime.now().astimezone()
        entry = self._load().get(f"{provider}\n{model or ''}")
        if not entry:
            return None
        recorded_at = _parse_iso(entry.get("recorded_at"))
        if recorded_at is None:
            return None
        if (now - recorded_at).total_seconds() > LIVE_FRESH_SECONDS:
            return None
        limits = entry.get("limits")
        if not isinstance(limits, dict) or not limits:
            return None
        return {"recorded_at": recorded_at, "limits": limits}
