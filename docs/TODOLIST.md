# The todolist: quota-harvest's work queue

The todolist is a persistent queue of small tasks waiting for quota.
Instead of a human checking every day what should run next, the queue
drains itself: a scheduler round that finishes (or finds no) current
work takes the next item automatically, spends the soonest-expiring
quota on it, and moves on.

```bash
quota-harvest todo add "Classify this week's new tracker rows" \
    --task tracker-classify-incremental --priority 50
quota-harvest todo list
quota-harvest todo next            # what would run next (no claim)
quota-harvest run --from-todo      # dry-run: show the claim + plan
quota-harvest run --from-todo --execute
quota-harvest auto --execute       # keep going until the queue is drained
```

`run --from-todo` works one item per invocation; `auto` loops it --
see [AUTO.md](AUTO.md).

## The one rule

**Only fully machine-runnable tasks belong in this queue.** A queued
item must be able to run start-to-finish with nobody watching: no
human decision, no login or 2FA, no original sentence a person has to
write, no "check with me first" step. If a task needs any of those, it
does not go in the auto queue — keep it on a human list instead. A
queue that silently stalls on a human step is worse than no queue.

## The model

Items live as **append-only events** in `<home>/state/todo.jsonl` —
`add`, `claim`, `progress`, `complete`, `fail` — and the current state
is derived by folding the events in order, exactly like the ledger.
The file is never rewritten, so a crash loses at most the last event.

An item has: `id`, `title`, `task` (a pool task id, or a reference for
an external runner), `params` (free-form), `priority` (higher runs
first; ties break by age), `notes`, and a status:
`pending → running → done | failed`.

**Allocation.** At most one item is *current* at a time: the running
one if there is one, otherwise the highest-priority claimable item. An
item is claimable when it is pending, or when its claim has gone
**stale** — claimed more than 6 hours ago (configurable in
`TodoQueue`). A worker that dies mid-task therefore never wedges the
queue: its item simply becomes claimable again.

**External runners.** The built-in executor can only run items whose
`task` names a pool task (`<home>/pool/*.toml`). Items whose task ref
names something else — a separate pipeline, a script, another tool —
are *runner references*: `run --from-todo` skips them (and says so),
and whatever owns that pipeline claims and finishes them itself:

```bash
quota-harvest todo claim <id>      # take an item
quota-harvest todo done  <id>      # mark it done
quota-harvest todo fail  <id> <reason...>
```

## `run --from-todo`

One round works on at most one item, through the normal scheduler
path (`decide()` over a snapshot, the executor, the ledger):

- **Dry-run (default)** prints the item that *would* be claimed and
  the plan for its task. It never claims and never executes.
- **`--execute`** claims the item (unless it is already running),
  runs the planned units, and records each unit in the ledger like
  any other run. A unit that fails marks the item `failed` with the
  reason. A round that finds no usable quota (SKIP) changes nothing:
  the item stays pending/running and a later round retries — quota
  shortage is not the task's fault. If another worker holds the
  executor lock, the item likewise stays running.

### When is an item "done"? (the units approximation)

Pool tasks have no built-in notion of total work — a task command is
one unit per invocation, and the scheduler decides how many units a
round may spend. The queue therefore uses an explicit convention:

- If the item's params declare **`units_total=N`**, each executed
  round adds a `progress` event; rounds are capped at the remaining
  units, and the item completes when the cumulative count reaches N.
  It stays `running` across invocations until then.
- If no `units_total` is declared, **one fully successful round
  completes the item** — one round is the whole job.

Task authors who need finer completion semantics should declare
`units_total`, or make the task command itself idempotent and let an
external runner drive it via `todo claim/done`.

## Seeding

`seeds/todo_seed.jsonl` (repo root) holds the starter list. Load it
into a home with:

```bash
quota-harvest todo seed seeds/todo_seed.jsonl
```

Seeding is **idempotent**: seed items carry stable ids
(`seed-tracker-incremental`, …) and specs whose id already exists in
the queue are skipped, so running it twice never duplicates work.

## Dashboard

The dashboard's **Todolist** section shows the currently running
item, the pending items in allocation order, and the most recent
completions/failures — read from the same event log, in both the
static file and the live server. An empty queue says so, because an
idle queue is exactly how expiring quota ends up with nowhere useful
to go.
