"""Core data models: Window, Snapshot, Task. Stdlib only."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime

CONFIDENCE_LEVELS = ("A", "B", "C")


def _parse_dt(value):
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)


@dataclass
class Window:
    """One quota window of one provider (design section 6.1)."""

    provider: str
    window_type: str  # "5h" | "weekly" | "monthly" | "daily"
    resets_at: datetime
    remaining_pct: float | None = None
    remaining_calls: int | None = None
    confidence: str = "B"
    source: str = "unknown"
    model: str | None = None
    daily_cap: int | None = None
    # When source == "live": when the provider reading was taken. Lets
    # status/dashboard label figures as "live · Nm ago" instead of
    # presenting them next to ledger estimates without distinction.
    reading_at: datetime | None = None

    def __post_init__(self):
        if self.confidence not in CONFIDENCE_LEVELS:
            raise ValueError(f"confidence must be one of {CONFIDENCE_LEVELS}")
        if self.remaining_pct is None and self.remaining_calls is not None and self.daily_cap:
            self.remaining_pct = round(100.0 * self.remaining_calls / self.daily_cap, 2)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["resets_at"] = self.resets_at.isoformat() if self.resets_at else None
        d["reading_at"] = self.reading_at.isoformat() if self.reading_at else None
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Window":
        d = dict(d)
        d["resets_at"] = _parse_dt(d.get("resets_at"))
        d["reading_at"] = _parse_dt(d.get("reading_at"))
        return cls(**d)


@dataclass
class Snapshot:
    taken_at: datetime
    windows: list[Window] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"taken_at": self.taken_at.isoformat(),
                "windows": [w.to_dict() for w in self.windows]}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    @classmethod
    def from_dict(cls, d: dict) -> "Snapshot":
        return cls(taken_at=_parse_dt(d["taken_at"]),
                   windows=[Window.from_dict(w) for w in d.get("windows", [])])

    @classmethod
    def from_json(cls, text: str) -> "Snapshot":
        return cls.from_dict(json.loads(text))


@dataclass
class Task:
    """One pool task (design section 7). Loaded from a TOML file.

    Two flavours:

    - command tasks (v0.1): `command` is an argv list the executor runs
      once per unit.
    - recipe tasks (v0.2): `recipe` names a built-in task type
      (see recipes.py) and `params` carries its settings (a [params]
      table in the TOML file). Recipe tasks need no command; the
      executor runs the built-in runner instead.
    """

    id: str
    title: str
    command: list[str] = field(default_factory=list)
    providers: list[str] = field(default_factory=list)
    kind: str = "cli-text"
    unit_name: str = "unit"
    est_cost_per_unit: float | None = None
    max_units_per_night: int = 20
    recipe: str | None = None
    params: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict) -> "Task":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in known})
