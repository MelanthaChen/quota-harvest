"""Single-worker executor with budget/deadline limits (design section 9).

Dry-run is the default everywhere: in dry-run mode the executor only
prints what it *would* run and executes nothing.

While a unit actually executes, the executor maintains
`<state_dir>/running.json` (written before the subprocess starts,
refreshed as each subsequent unit starts, removed when the run ends —
success, failure or timeout). The dashboard reads that file to show a
"Running now" card; a crashed worker may leave a stale one behind,
which readers ignore based on its deadline (see dashboard.load_running).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .models import Task


@dataclass
class RunResult:
    executed: bool
    returncode: int | None = None
    stdout: str = ""
    reason: str = ""


class Executor:
    def __init__(self, state_dir, dry_run: bool = True):
        self.state_dir = Path(state_dir)
        self.dry_run = dry_run
        self.lock_path = self.state_dir / "locks" / "worker.lock"
        self.running_path = self.state_dir / "running.json"

    def _write_running(self, task: Task, *, provider: str | None,
                       model: str | None, unit_index: int | None,
                       total_units: int | None, started_at: datetime,
                       timeout_seconds: float) -> None:
        payload = {
            "task": task.id,
            "title": task.title,
            "provider": provider,
            "model": model,
            "unit_index": unit_index,
            "total_units": total_units,
            "started_at": started_at.isoformat(),
            "deadline_at": (started_at
                            + timedelta(seconds=timeout_seconds)).isoformat(),
            "pid": os.getpid(),
        }
        tmp = self.running_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self.running_path)  # atomic: readers never see a torn file

    def run_unit(self, task: Task, *, budget_calls: float | None = None,
                 deadline: datetime | None = None,
                 timeout_seconds: float = 30 * 60,
                 provider: str | None = None, model: str | None = None,
                 unit_index: int | None = None,
                 total_units: int | None = None) -> RunResult:
        cmd = list(task.command)
        if deadline is not None:
            left = (deadline - datetime.now().astimezone()).total_seconds()
            timeout_seconds = min(timeout_seconds, max(0.0, left))
        label = " ".join(cmd)
        if self.dry_run:
            print(f"[dry-run] would run: {label} "
                  f"(budget={budget_calls}, timeout={int(timeout_seconds)}s)")
            return RunResult(executed=False, reason="dry-run")
        if timeout_seconds <= 0:
            return RunResult(executed=False, reason="deadline already passed")

        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = self.lock_path.open("x")  # atomic single-worker lock
        except FileExistsError:
            return RunResult(executed=False, reason="another worker holds the lock")
        try:
            with fd:
                fd.write(str(datetime.now().astimezone().isoformat()))
            self._write_running(task, provider=provider, model=model,
                                unit_index=unit_index,
                                total_units=total_units,
                                started_at=datetime.now().astimezone(),
                                timeout_seconds=timeout_seconds)
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=timeout_seconds)
            return RunResult(executed=True, returncode=proc.returncode,
                             stdout=proc.stdout)
        except subprocess.TimeoutExpired:
            return RunResult(executed=True, returncode=None,
                             reason=f"timed out after {int(timeout_seconds)}s")
        finally:
            self.running_path.unlink(missing_ok=True)
            self.lock_path.unlink(missing_ok=True)
