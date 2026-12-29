# Unattended mode: `quota-harvest auto`

`run` executes a single scheduler round. `auto` is the loop around it:
it drains the [todolist](TODOLIST.md) queue round after round --
claim the next claimable item, plan via the scheduler, execute the
round, complete or fail the item, move to the next -- until a stop
condition fires. It is built to be pointed at a timer (launchd,
systemd, cron) or left running in a terminal.

```bash
quota-harvest auto            # dry-run: walk the queue, report, claim nothing
quota-harvest auto --execute  # run for real
```

## Stop conditions

The loop stops at the first of:

- **Queue drained** -- no claimable item maps to a pool task.
- **External item in front** -- the running item belongs to an external
  runner (its task ref is not a pool task); auto does not touch it.
- **No spendable quota** -- the scheduler says SKIP for the current
  item: every window is at or below its reserve line (or the snapshot
  is stale, or only C-confidence data exists).
- **Quiet window** -- between 00:00 and 03:00 local time only SPRINT
  work (a window resetting within 90 minutes with >=50% left)
  proceeds; anything else waits for a later invocation.
- **Another worker** -- the executor's single-worker lock is held.
- **STOP file** -- if `<home>/STOP` exists, nothing runs. This is the
  kill switch: `touch ~/quota-harvest/STOP` stops every mode, not
  just auto.
- **SIGINT** -- Ctrl-C (or `kill -INT`) finishes the current unit,
  then stops gracefully. Work already recorded stays recorded; the
  in-flight item stays claimed and goes stale after 6 hours if never
  resumed, so a dead loop never wedges the queue.

A failed item does not stop the loop: it is marked failed (with the
reason) and the loop moves to the next item.

## Dry-run shape

Without `--execute`, auto walks the queue once, in allocation order,
printing each item and the plan the scheduler makes for it. It claims
nothing and executes nothing -- use it to see exactly what a real run
would do tonight.

## Running it on a timer

auto exits when it stops, so a timer only needs to invoke it
periodically; each invocation picks up wherever the last one left
off. Dry-run is the default, so every example below passes
`--execute` explicitly -- leave it off until you trust the setup.

### launchd (macOS)

`~/Library/LaunchAgents/com.quota-harvest.auto.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.quota-harvest.auto</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/you/.local/bin/quota-harvest</string>
    <string>auto</string>
    <string>--execute</string>
  </array>
  <key>StartInterval</key>
  <integer>900</integer>
  <key>StandardOutPath</key>
  <string>/Users/you/quota-harvest/logs/auto.log</string>
  <key>StandardErrorPath</key>
  <string>/Users/you/quota-harvest/logs/auto.log</string>
</dict>
</plist>
```

Load it with `launchctl load ~/Library/LaunchAgents/com.quota-harvest.auto.plist`.
API keys for recipe tasks must be in the job's environment (launchd:
the `EnvironmentVariables` dict in the plist) -- quota-harvest reads
keys from the environment only, never from files.

### systemd (Linux)

`~/.config/systemd/user/quota-harvest.service`:

```ini
[Unit]
Description=quota-harvest unattended queue drain

[Service]
Type=oneshot
ExecStart=%h/.local/bin/quota-harvest auto --execute
# Environment=GROQ_API_KEY=...  (or use an EnvironmentFile you control)
```

`~/.config/systemd/user/quota-harvest.timer`:

```ini
[Unit]
Description=Run quota-harvest every 15 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=15min

[Install]
WantedBy=timers.target
```

Enable with `systemctl --user enable --now quota-harvest.timer`.

## Notes

- One worker at a time: the executor lock is shared with `run`, so a
  manual round and an auto loop never execute simultaneously.
- The dashboard refreshes after every auto run, so the page always
  shows the queue state the loop left behind.
- auto never merges, pushes, publishes or sends anything. Recipe
  outputs and ledger entries are artefacts for you to review.
