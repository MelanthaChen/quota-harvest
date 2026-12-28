"""Persistent todolist: an append-only queue of small machine-runnable tasks.

The todolist is quota-harvest's work queue (see docs/TODOLIST.md). Items
live as events in ``<home>/state/todo.jsonl`` -- add / claim / progress /
complete / fail -- and the current state is derived by folding the
events in order, mirroring the ledger's append-only philosophy: the
file is never rewritten, so a crash can lose at most the last event.

Allocation rule: at most one item is *the* current item at a time --
the claimed (running) one if there is one, otherwise the
highest-priority claimable item. An item is claimable when it is
pending, or when its claim has gone stale (claimed longer than
``stale_after``, default 6 hours): a worker that died mid-task never
wedges the queue.

Only fully machine-runnable tasks belong in this queue. A task that
needs a human decision, a login, or an original sentence does not --
see docs/TODOLIST.md.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from pathlib import Path

DEFAULT_STALE_AFTER_SECONDS = 6 * 60 * 60  # a claim older than this is stale

STATUSES = ("pending", "running", "done", "failed")


def _now(ts: datetime | None) -> datetime:
    return ts or datetime.now().astimezone()


def _parse_iso(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


class TodoQueue:
    """The todolist, backed by one append-only JSONL event file."""

    def __init__(self, path, stale_after_seconds: int = DEFAULT_STALE_AFTER_SECONDS):
        self.path = Path(path)
        self.stale_after = timedelta(seconds=stale_after_seconds)

    # -- writing ---------------------------------------------------------
    def _append(self, event: dict) -> dict:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        return event

    def add(self, title: str, *, task: str | None = None,
            params: dict | None = None, priority: int = 0, notes: str = "",
            item_id: str | None = None, seed: bool = False,
            ts: datetime | None = None) -> dict:
        """Append an `add` event and return the folded item.

        Adding an id that already exists is a no-op returning the
        existing item -- this is what makes seeding idempotent.
        """
        item_id = item_id or f"todo-{uuid.uuid4().hex[:10]}"
        existing = self.get(item_id)
        if existing is not None:
            return existing
        self._append({
            "event": "add", "id": item_id, "title": title, "task": task,
            "params": dict(params or {}), "priority": int(priority),
            "notes": notes, "seed": bool(seed),
            "ts": _now(ts).isoformat(),
        })
        return self.get(item_id)

    def claim(self, item_id: str, ts: datetime | None = None) -> dict | None:
        """Claim one item; returns it, or None if it is not claimable."""
        now = _now(ts)
        item = self.get(item_id)
        if item is None or not self._claimable(item, now):
            return None
        self._append({"event": "claim", "id": item_id, "ts": now.isoformat()})
        return self.get(item_id)

    def claim_next(self, ts: datetime | None = None) -> dict | None:
        """Claim the highest-priority claimable item, if any."""
        nxt = self.next_claimable(ts)
        if nxt is None:
            return None
        return self.claim(nxt["id"], ts)

    def progress(self, item_id: str, units_done: int,
                 ts: datetime | None = None) -> dict:
        """Record units of work done against a running item."""
        self._require(item_id)
        self._append({"event": "progress", "id": item_id,
                      "units_done": int(units_done),
                      "ts": _now(ts).isoformat()})
        return self.get(item_id)

    def complete(self, item_id: str, ts: datetime | None = None,
                 note: str = "") -> dict:
        self._require(item_id)
        self._append({"event": "complete", "id": item_id,
                      "note": note, "ts": _now(ts).isoformat()})
        return self.get(item_id)

    def fail(self, item_id: str, reason: str,
             ts: datetime | None = None) -> dict:
        self._require(item_id)
        self._append({"event": "fail", "id": item_id,
                      "reason": reason, "ts": _now(ts).isoformat()})
        return self.get(item_id)

    def seed(self, seed_path, ts: datetime | None = None) -> tuple[int, int]:
        """Load seed items from a JSONL file of item specs.

        Each line is one spec: {id, title, task, params, priority,
        notes}. Specs whose id already exists in the queue are skipped,
        so seeding the same file twice never duplicates items.
        Returns (added, skipped).
        """
        added = skipped = 0
        for line in Path(seed_path).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            spec = json.loads(line)
            if self.get(spec["id"]) is not None:
                skipped += 1
                continue
            self.add(spec["title"], task=spec.get("task"),
                     params=spec.get("params"), priority=spec.get("priority", 0),
                     notes=spec.get("notes", ""), item_id=spec["id"],
                     seed=True, ts=ts)
            added += 1
        return added, skipped

    # -- reading ---------------------------------------------------------
    def _require(self, item_id: str) -> None:
        if self.get(item_id) is None:
            raise KeyError(f"no todo item with id {item_id!r}")

    def read_events(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                out.append(json.loads(line))
        return out

    def items(self) -> list[dict]:
        """All items, folded from the event log (insertion order)."""
        folded: dict[str, dict] = {}
        for event in self.read_events():
            kind = event.get("event")
            item_id = event.get("id")
            if kind == "add":
                if item_id in folded:
                    continue  # duplicate add: first one wins (idempotency)
                params = dict(event.get("params") or {})
                units_total = params.get("units_total")
                folded[item_id] = {
                    "id": item_id,
                    "title": event.get("title", ""),
                    "task": event.get("task"),
                    "params": params,
                    "priority": int(event.get("priority", 0)),
                    "notes": event.get("notes", ""),
                    "seed": bool(event.get("seed", False)),
                    "created_at": event.get("ts"),
                    "status": "pending",
                    "claimed_at": None,
                    "finished_at": None,
                    "fail_reason": None,
                    "units_done": 0,
                    "units_total": (int(units_total)
                                    if isinstance(units_total, (int, float))
                                    and not isinstance(units_total, bool)
                                    else None),
                }
                continue
            item = folded.get(item_id)
            if item is None:
                continue  # event for an unknown item: ignore
            if kind == "claim":
                item["status"] = "running"
                item["claimed_at"] = event.get("ts")
                item["finished_at"] = None
                item["fail_reason"] = None
            elif kind == "progress":
                item["units_done"] += int(event.get("units_done", 0))
            elif kind == "complete":
                item["status"] = "done"
                item["finished_at"] = event.get("ts")
            elif kind == "fail":
                item["status"] = "failed"
                item["finished_at"] = event.get("ts")
                item["fail_reason"] = event.get("reason", "")
        return list(folded.values())

    def get(self, item_id: str) -> dict | None:
        for item in self.items():
            if item["id"] == item_id:
                return item
        return None

    # -- allocation ------------------------------------------------------
    def _claimable(self, item: dict, now: datetime) -> bool:
        if item["status"] == "pending":
            return True
        if item["status"] == "running":
            claimed_at = _parse_iso(item.get("claimed_at"))
            return (claimed_at is not None
                    and now - claimed_at >= self.stale_after)
        return False

    @staticmethod
    def _priority_order(items: list[dict]) -> list[dict]:
        """Highest priority first; ties break by age, then id (stable)."""
        return sorted(items, key=lambda i: (-i["priority"],
                                            i["created_at"] or "",
                                            i["id"]))

    def claimable(self, ts: datetime | None = None) -> list[dict]:
        """Claimable items in the order they would be allocated."""
        now = _now(ts)
        return self._priority_order(
            [i for i in self.items() if self._claimable(i, now)])

    def next_claimable(self, ts: datetime | None = None) -> dict | None:
        """The next item that would be allocated, without claiming it."""
        ready = self.claimable(ts)
        return ready[0] if ready else None

    def running(self, ts: datetime | None = None) -> list[dict]:
        """Items currently claimed and not yet stale, oldest claim first."""
        now = _now(ts)
        out = []
        for item in self.items():
            if item["status"] != "running":
                continue
            claimed_at = _parse_iso(item.get("claimed_at"))
            if claimed_at is not None and now - claimed_at >= self.stale_after:
                continue  # stale: effectively claimable again, not running
            out.append(item)
        return sorted(out, key=lambda i: i["claimed_at"] or "")

    def current(self, ts: datetime | None = None) -> dict | None:
        """The item auto-allocation would work on: the running one if
        there is one, else the next claimable item."""
        active = self.running(ts)
        if active:
            return active[0]
        return self.next_claimable(ts)
