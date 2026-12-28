"""quota-harvest CLI: init / status / dashboard / serve / run / todo
(dry-run by default).

State lives in a state home (default ~/quota-harvest, override with
--home or $QUOTA_HARVEST_HOME). Config and tasks are TOML (stdlib tomllib)
so the package needs zero runtime dependencies.
"""
from __future__ import annotations

import argparse
import os
import sys
import tomllib
from datetime import datetime, timedelta
from pathlib import Path

from .dashboard import write_dashboard
from .executor import Executor
from .ledger import Ledger
from .models import Snapshot, Task
from .providers.fake import FakeProvider, FakeWindowSpec
from .providers.ledger_api import LedgerApiProvider
from .scheduler import decide
from .todo import TodoQueue

CONFIG_TEMPLATE = """# quota-harvest example config. Caps are per day, per model; the day
# resets at midnight in each section's reset_tz (default
# America/Los_Angeles). `calls` in the ledger are denominated in
# whatever the cap counts: API calls for Gemini-style caps, tokens for
# Groq-style caps, requests for OpenRouter/SambaNova, Neurons for
# Cloudflare. ALL caps below are EXAMPLES -- replace them with your real
# models and limits before relying on the numbers.

[providers.fake]
enabled = true
window_type = "weekly"
remaining_pct = 62.0
resets_in_hours = 48.0

[providers.gemini_api]
enabled = true
provider_id = "gemini-api"
ledger = "state/ledger.jsonl"
caps = { "gemini-example-model" = 500 }

[providers.groq]
enabled = true
provider_id = "groq"
ledger = "state/ledger.jsonl"
caps = { "example-groq-model" = 200000 }

# OpenRouter: free accounts get 50 free-model requests/day across
# `:free` models; the daily limit resets at midnight UTC.
[providers.openrouter]
enabled = true
provider_id = "openrouter"
reset_tz = "UTC"
ledger = "state/ledger.jsonl"
caps = { "example-free-model:free" = 50 }

# SambaNova: caps are requests/day PER MODEL (tokens/day per model is a
# separate cap -- track it as its own caps entry, e.g.
# "example-model-tokens" = 200000, if your ledger entries count tokens).
# Resets at midnight America/Los_Angeles.
[providers.sambanova]
enabled = true
provider_id = "sambanova"
reset_tz = "America/Los_Angeles"
ledger = "state/ledger.jsonl"
caps = { "example-model" = 20 }

# Cloudflare Workers AI: the free daily allowance is denominated in
# Neurons; resets at midnight UTC.
[providers.cloudflare]
enabled = true
provider_id = "cloudflare"
reset_tz = "UTC"
ledger = "state/ledger.jsonl"
caps = { "neurons" = 10000 }
"""

TASK_TEMPLATE = """id = "example-summary"
title = "Example: batch text summarization (placeholder, makes NO AI call)"
kind = "cli-text"
providers = ["fake", "gemini-api", "groq"]
unit_name = "document"
command = ["python3", "-c", "print('example unit done')"]
"""


def default_home() -> Path:
    env = os.environ.get("QUOTA_HARVEST_HOME")
    return Path(env) if env else Path.home() / "quota-harvest"


def load_config(home: Path) -> dict:
    path = home / "config.toml"
    if not path.exists():
        return {}
    with path.open("rb") as fh:
        return tomllib.load(fh)


def build_providers(home: Path, config: dict, now: datetime):
    providers_cfg = config.get("providers", {})
    out = []
    fake_cfg = providers_cfg.get("fake", {})
    if fake_cfg.get("enabled"):
        spec = FakeWindowSpec(
            window_type=fake_cfg.get("window_type", "weekly"),
            initial_pct=float(fake_cfg.get("remaining_pct", 62.0)),
            resets_at=now + timedelta(hours=float(fake_cfg.get("resets_in_hours", 48.0))),
        )
        out.append(FakeProvider("fake", [spec]))
    # Every other [providers.*] section with caps is a ledger-backed
    # daily provider (gemini_api, groq, openrouter, sambanova,
    # cloudflare, ...): same adapter, configured per section.
    for key in sorted(providers_cfg):
        if key == "fake":
            continue
        cfg = providers_cfg[key]
        if cfg.get("enabled") and cfg.get("caps"):
            ledger_path = home / cfg.get("ledger", "state/ledger.jsonl")
            out.append(LedgerApiProvider(
                cfg.get("provider_id", key), cfg.get("caps", {}), ledger_path,
                reset_tz=cfg.get("reset_tz", "America/Los_Angeles")))
    return out


def collect_snapshot(home: Path, now: datetime | None = None) -> Snapshot:
    now = now or datetime.now().astimezone()
    config = load_config(home)
    windows = []
    for provider in build_providers(home, config, now):
        if provider.detect():
            windows.extend(provider.snapshot(now))
    return Snapshot(taken_at=now, windows=windows)


def load_tasks(home: Path) -> list[Task]:
    tasks = []
    pool = home / "pool"
    if pool.exists():
        for path in sorted(pool.glob("*.toml")):
            with path.open("rb") as fh:
                tasks.append(Task.from_dict(tomllib.load(fh)))
    return tasks


def cmd_init(home: Path) -> int:
    for sub in ("state", "pool", "logs", "reports", "state/locks"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    config = home / "config.toml"
    if config.exists():
        print(f"already initialised: {home} (config.toml kept)")
        return 0
    config.write_text(CONFIG_TEMPLATE, encoding="utf-8")
    (home / "pool" / "example-summary.toml").write_text(TASK_TEMPLATE, encoding="utf-8")
    print(f"initialised quota-harvest home at {home}")
    print("  config: pool/example-summary.toml + config.toml")
    print("  next:   quota-harvest status   |   quota-harvest run --dry-run")
    return 0


def cmd_status(home: Path) -> int:
    snap = collect_snapshot(home)
    if not snap.windows:
        print("no providers configured (run `quota-harvest init` first)")
        return 0
    print(f"snapshot at {snap.taken_at.isoformat(timespec='seconds')}")
    print(f"{'provider':<12} {'window':<8} {'remaining':<36} {'resets_at':<28} {'conf':<5} source")
    for w in snap.windows:
        if w.remaining_calls is not None:
            remaining = f"{w.remaining_calls} calls"
        else:
            remaining = f"{w.remaining_pct}%"
        if w.model:
            remaining += f" ({w.model})"
        print(f"{w.provider:<12} {w.window_type:<8} {remaining:<36} "
              f"{w.resets_at.isoformat(timespec='seconds'):<28} {w.confidence:<5} {w.source}")
    return 0


def cmd_dashboard(home: Path) -> int:
    path = write_dashboard(home)
    print(f"dashboard: {path}")
    return 0


def cmd_timeline(home: Path, task: str | None, out: Path | None) -> int:
    from .timeline import list_tasks, write_timeline  # deferred, like serve
    if not task:
        tasks = list_tasks(home)
        if not tasks:
            print("no ledger entries yet (state/ledger.jsonl is empty)")
            return 0
        print("tasks in the ledger:")
        for name, count in tasks:
            print(f"  {name}  ({count} entries)")
        print("usage: quota-harvest timeline --task <id>")
        return 0
    path = write_timeline(home, task, out)
    print(f"timeline: {path}")
    return 0


def cmd_serve(home: Path, port: int) -> int:
    from .serve import serve  # deferred: keeps plain CLI startup light
    return serve(home, port)


def _refresh_dashboard(home: Path) -> None:
    """Best-effort dashboard refresh; a failure must never break a run."""
    try:
        path = write_dashboard(home)
        print(f"dashboard: {path}")
    except Exception as exc:
        print(f"dashboard: skipped ({exc})")


def cmd_run(home: Path, execute: bool, from_todo: bool = False) -> int:
    try:
        if from_todo:
            return _run_todo_round(home, execute)
        return _run_round(home, execute)
    finally:
        _refresh_dashboard(home)


# ---------------------------------------------------------------- todolist

def _todo_queue(home: Path) -> TodoQueue:
    return TodoQueue(home / "state" / "todo.jsonl")


def _fmt_item(item: dict) -> str:
    task = item["task"] or "-"
    progress = ""
    if item["units_total"]:
        progress = f" [{item['units_done']}/{item['units_total']} units]"
    elif item["units_done"]:
        progress = f" [{item['units_done']} units done]"
    return (f"{item['id']:<28} p{item['priority']:<4} {item['status']:<8} "
            f"task={task}{progress}  {item['title']}")


def _parse_param_value(raw: str):
    """--param values: int / float / bool when they parse as one, else str."""
    lowered = raw.lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        return raw


def _default_seed_path() -> Path | None:
    """Locate seeds/todo_seed.jsonl: ./seeds, then the source tree root."""
    candidates = [Path.cwd() / "seeds" / "todo_seed.jsonl",
                  Path(__file__).resolve().parents[2] / "seeds" / "todo_seed.jsonl"]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def cmd_todo(home: Path, args) -> int:
    queue = _todo_queue(home)
    action = args.todo_command
    if action == "add":
        params = {}
        for pair in args.param:
            key, sep, value = pair.partition("=")
            if not sep or not key:
                print(f"bad --param {pair!r}: expected key=value")
                return 2
            params[key] = _parse_param_value(value)
        item = queue.add(args.title, task=args.task, params=params,
                         priority=args.priority, notes=args.note)
        print(f"added: {_fmt_item(item)}")
        return 0
    if action == "list":
        items = queue.items()
        if args.status:
            items = [i for i in items if i["status"] == args.status]
        if not items:
            print("todolist is empty" if not args.status
                  else f"no {args.status} items")
            return 0
        pending = TodoQueue._priority_order(
            [i for i in items if i["status"] == "pending"])
        # Grouped print: running first, then pending in allocation
        # order, then failed, then done.
        grouped = ([i for i in items if i["status"] == "running"]
                   + [i for i in pending]
                   + [i for i in items if i["status"] == "failed"]
                   + [i for i in items if i["status"] == "done"])
        for item in grouped:
            line = _fmt_item(item)
            if item["status"] == "failed" and item["fail_reason"]:
                line += f"  ({item['fail_reason']})"
            print(line)
        return 0
    if action == "next":
        item = queue.next_claimable()
        if item is None:
            print("no claimable items (queue is empty or all work is done)")
            return 0
        print(_fmt_item(item))
        if item["task"]:
            print(f"  task ref: {item['task']}")
        if item["params"]:
            print(f"  params:   {item['params']}")
        if item["notes"]:
            print(f"  notes:    {item['notes']}")
        return 0
    if action == "claim":
        item = queue.claim(args.id)
        if item is None:
            print(f"cannot claim {args.id}: unknown id or not claimable")
            return 1
        print(f"claimed: {_fmt_item(item)}")
        return 0
    if action == "done":
        try:
            item = queue.complete(args.id, note=args.note)
        except KeyError:
            print(f"no todo item with id {args.id!r}")
            return 1
        print(f"done: {_fmt_item(item)}")
        return 0
    if action == "fail":
        try:
            item = queue.fail(args.id, " ".join(args.reason))
        except KeyError:
            print(f"no todo item with id {args.id!r}")
            return 1
        print(f"failed: {_fmt_item(item)}")
        return 0
    if action == "seed":
        seed_path = args.file or _default_seed_path()
        if seed_path is None or not Path(seed_path).exists():
            print("seed file not found: pass a path, or run from the repo "
                  "root (seeds/todo_seed.jsonl)")
            return 1
        added, skipped = queue.seed(seed_path)
        print(f"seeded from {seed_path}: {added} added, {skipped} already present")
        return 0
    return 2


def _run_todo_round(home: Path, execute: bool) -> int:
    """One scheduler round driven by the todolist (see docs/TODOLIST.md).

    Works on at most one item: the running one if there is one, else
    the highest-priority claimable item whose task ref resolves to a
    pool task. Items pointing at external runners are skipped (they are
    claimed through `todo claim` by whatever runs them). Dry-run (the
    default) only reports what would be claimed and planned -- it never
    claims and never executes.
    """
    now = datetime.now().astimezone()
    snap = collect_snapshot(home, now)
    state = _write_snapshot(home, snap)
    queue = _todo_queue(home)
    tasks = {t.id: t for t in load_tasks(home)}

    active = queue.running(now)
    item = None
    already_running = False
    if active:
        item = active[0]
        already_running = True
        if item["task"] not in tasks:
            print(f"todolist: current item {item['id']} is held by an "
                  f"external runner (task ref {item['task']!r} is not a "
                  "pool task); nothing for the built-in executor to do")
            return 0
    else:
        skipped_external = []
        for candidate in queue.claimable(now):
            if candidate["task"] in tasks:
                item = candidate
                break
            skipped_external.append(candidate)
        for candidate in skipped_external:
            print(f"todolist: skipping {candidate['id']} "
                  f"(task ref {candidate['task']!r} needs an external runner)")
        if item is None:
            if queue.items():
                print("todolist: no claimable item maps to a pool task; "
                      "nothing to run")
            else:
                print("todolist is empty: add work with "
                      "`quota-harvest todo add ...` (or `todo seed`)")
            return 0

    task = tasks[item["task"]]
    print(f"todolist item: {_fmt_item(item)}")
    plan = decide(now, snap, [task], stop_exists=(home / "STOP").exists())
    print(plan.describe())
    if plan.mode == "SKIP":
        print("todolist: no quota to run it right now; the item stays "
              + ("running" if already_running else "pending"))
        return 0

    units = plan.units
    if item["units_total"]:
        units = min(units, max(0, item["units_total"] - item["units_done"]))
    executor = Executor(state, dry_run=not execute)
    if not execute:
        executor.run_unit(task, deadline=plan.window.resets_at,
                          provider=plan.window.provider,
                          model=plan.window.model,
                          unit_index=1, total_units=units)
        print(f"dry-run: would claim {item['id']} and run {units} unit(s) "
              "of its task. Nothing was claimed or executed; re-run with "
              "--execute to run for real.")
        return 0

    if not already_running:
        claimed = queue.claim(item["id"], ts=now)
        if claimed is None:
            print(f"todolist: {item['id']} was claimed by someone else first")
            return 0
        print(f"todolist: claimed {item['id']}")
    ledger = Ledger(state / "ledger.jsonl")
    executed = 0
    failure = None
    for i in range(units):
        result = executor.run_unit(task, deadline=plan.window.resets_at,
                                   provider=plan.window.provider,
                                   model=plan.window.model,
                                   unit_index=i + 1, total_units=units)
        if not result.executed:
            failure = result.reason or "not executed"
            break
        verify = "pass" if result.returncode == 0 else "fail"
        ledger.record_run(task=task.id, provider=plan.window.provider,
                          model=plan.window.model, calls_used=1,
                          quota_before=plan.window.remaining_pct,
                          quota_after=None, verify=verify, ts=now)
        if result.returncode != 0:
            failure = f"unit {i + 1} exited with code {result.returncode}"
            break
        executed += 1
    if failure is not None:
        if "lock" in failure:
            print(f"todolist: another worker is running ({failure}); "
                  f"{item['id']} stays running")
            return 0
        queue.fail(item["id"], failure)
        print(f"todolist: {item['id']} marked failed ({failure})")
        return 0
    if executed:
        queue.progress(item["id"], executed, ts=now)
    item = queue.get(item["id"])
    if item["units_total"] and item["units_done"] < item["units_total"]:
        print(f"todolist: {item['id']} progress "
              f"{item['units_done']}/{item['units_total']} units; stays running")
        return 0
    queue.complete(item["id"], ts=now)
    print(f"todolist: {item['id']} done ({executed} unit(s) this round)")
    return 0


def _write_snapshot(home: Path, snap: Snapshot) -> Path:
    # Persist the snapshot like the real 15-minute loop would (design 5).
    state = home / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "snapshot.json").write_text(snap.to_json(), encoding="utf-8")
    return state


def _run_round(home: Path, execute: bool) -> int:
    now = datetime.now().astimezone()
    snap = collect_snapshot(home, now)
    state = _write_snapshot(home, snap)
    tasks = load_tasks(home)
    plan = decide(now, snap, tasks, stop_exists=(home / "STOP").exists())
    print(plan.describe())
    if plan.mode == "SKIP":
        return 0
    executor = Executor(state, dry_run=not execute)
    ledger = Ledger(state / "ledger.jsonl")
    for i in range(plan.units):
        result = executor.run_unit(plan.task, deadline=plan.window.resets_at,
                                   provider=plan.window.provider,
                                   model=plan.window.model,
                                   unit_index=i + 1, total_units=plan.units)
        if not execute:
            break  # dry-run shows a single would-run line
        verify = "pass" if result.returncode == 0 else "fail"
        ledger.record_run(task=plan.task.id, provider=plan.window.provider,
                          model=plan.window.model, calls_used=1,
                          quota_before=plan.window.remaining_pct,
                          quota_after=None, verify=verify, ts=now)
        if not result.executed or result.returncode != 0:
            print(f"unit {i + 1}: stopped ({result.reason or result.returncode})")
            break
    if not execute:
        print("dry-run: nothing was executed. Re-run with --execute to run for real.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quota-harvest",
                                     description="Spend perishable AI quota before it resets.")
    parser.add_argument("--home", type=Path, default=None,
                        help="state home (default ~/quota-harvest or $QUOTA_HARVEST_HOME)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create a state home with example config + task")
    sub.add_parser("status", help="print the current quota snapshot")
    sub.add_parser("dashboard", help="write a self-contained dashboard.html into the state home")
    serve_p = sub.add_parser("serve", help="serve the live dashboard at "
                                           "http://127.0.0.1:8765 (localhost only, read-only)")
    serve_p.add_argument("--port", type=int, default=8765,
                         help="port to bind on 127.0.0.1 (default 8765)")
    timeline_p = sub.add_parser("timeline", help="write a per-task timeline page: "
                                                 "which model did what, when")
    timeline_p.add_argument("--task", type=str, default=None,
                            help="task id (omit to list the tasks in the ledger)")
    timeline_p.add_argument("--out", type=Path, default=None,
                            help="output HTML path (default <home>/timeline-<task>.html)")
    run_p = sub.add_parser("run", help="plan (and optionally execute) one scheduler round")
    run_p.add_argument("--dry-run", action="store_true",
                       help="only print the plan (this is the default)")
    run_p.add_argument("--execute", action="store_true",
                       help="actually execute the planned units")
    run_p.add_argument("--from-todo", action="store_true",
                       help="take the work from the todolist queue instead of "
                            "the whole pool (claims the item with --execute)")
    todo_p = sub.add_parser("todo", help="manage the todolist work queue "
                                         "(see docs/TODOLIST.md)")
    todo_sub = todo_p.add_subparsers(dest="todo_command", required=True)
    todo_list_p = todo_sub.add_parser("list", help="show items, grouped by status")
    todo_list_p.add_argument("--status", choices=("pending", "running",
                                                  "done", "failed"),
                             default=None, help="only show this status")
    todo_add_p = todo_sub.add_parser("add", help="add an item to the queue")
    todo_add_p.add_argument("title", help="what the task is, in one line")
    todo_add_p.add_argument("--task", default=None,
                            help="pool task id, or a runner reference for "
                                 "external runners")
    todo_add_p.add_argument("--priority", type=int, default=0,
                            help="higher runs first (default 0)")
    todo_add_p.add_argument("--note", default="", help="free-form note")
    todo_add_p.add_argument("--param", action="append", default=[],
                            metavar="KEY=VALUE",
                            help="task parameter (repeatable); values parse "
                                 "as int/float/bool when they look like one. "
                                 "units_total=N declares how many units "
                                 "finish the item")
    todo_sub.add_parser("next", help="print the next claimable item "
                                     "(without claiming it)")
    todo_claim_p = todo_sub.add_parser("claim", help="claim one item by id "
                                                     "(for external runners)")
    todo_claim_p.add_argument("id")
    todo_done_p = todo_sub.add_parser("done", help="mark an item done")
    todo_done_p.add_argument("id")
    todo_done_p.add_argument("--note", default="")
    todo_fail_p = todo_sub.add_parser("fail", help="mark an item failed")
    todo_fail_p.add_argument("id")
    todo_fail_p.add_argument("reason", nargs="*", help="why it failed")
    todo_seed_p = todo_sub.add_parser("seed", help="load seed items from a "
                                                   "JSONL file (idempotent)")
    todo_seed_p.add_argument("file", type=Path, default=None, nargs="?",
                             help="seed file (default: seeds/todo_seed.jsonl)")
    args = parser.parse_args(argv)
    home = args.home or default_home()
    if args.command == "init":
        return cmd_init(home)
    if args.command == "status":
        return cmd_status(home)
    if args.command == "dashboard":
        return cmd_dashboard(home)
    if args.command == "serve":
        return cmd_serve(home, args.port)
    if args.command == "timeline":
        return cmd_timeline(home, args.task, args.out)
    if args.command == "run":
        return cmd_run(home, execute=bool(args.execute),
                       from_todo=bool(args.from_todo))
    if args.command == "todo":
        return cmd_todo(home, args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
