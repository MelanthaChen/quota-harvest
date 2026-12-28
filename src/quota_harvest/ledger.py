"""Append-only JSONL ledger + cost learning (design section 10).

One line per executed unit. The ledger is also the counting source for
ledger-backed API providers: calls_used is a generic unit (API calls for
Gemini-style providers, tokens for Groq-style providers -- whatever the
provider's daily cap is denominated in).
"""
from __future__ import annotations

import json
import statistics
from datetime import datetime
from pathlib import Path


class Ledger:
    def __init__(self, path):
        self.path = Path(path)

    # -- writing ---------------------------------------------------------
    def append(self, entry: dict) -> dict:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def record_run(self, *, task: str, provider: str, model: str | None = None,
                   calls_used: float = 0, quota_before=None, quota_after=None,
                   verify: str = "pass", units_done: int = 1,
                   ts: datetime | None = None, **extra) -> dict:
        entry = {
            "ts": (ts or datetime.now().astimezone()).isoformat(),
            "task": task, "provider": provider, "model": model,
            "calls_used": calls_used, "quota_before": quota_before,
            "quota_after": quota_after, "verify": verify,
            "units_done": units_done,
        }
        entry.update(extra)
        return self.append(entry)

    # -- reading ---------------------------------------------------------
    def read_all(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                out.append(json.loads(line))
        return out

    def count_used(self, *, provider: str, model: str | None,
                   since: datetime, until: datetime) -> float:
        """Sum calls_used for provider/model with since <= ts < until."""
        total = 0.0
        for e in self.read_all():
            if e.get("provider") != provider:
                continue
            if model is not None and e.get("model") != model:
                continue
            ts = datetime.fromisoformat(e["ts"])
            if since <= ts < until:
                total += float(e.get("calls_used", 0))
        return total

    def median_cost_per_unit(self, task: str, last_n: int = 10) -> float | None:
        """Median realised cost (calls per unit) for a task, or None."""
        costs = []
        for e in self.read_all():
            if e.get("task") != task:
                continue
            units = float(e.get("units_done") or 1)
            if units > 0:
                costs.append(float(e.get("calls_used", 0)) / units)
        if not costs:
            return None
        return float(statistics.median(costs[-last_n:]))
