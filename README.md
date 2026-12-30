# quota-harvest

**Spend perishable AI quota before it resets.**

Every AI subscription and free API tier is *perishable inventory*: a Claude
or Codex 5-hour window, a weekly cap, a Gemini/Groq daily free allowance --
whatever you don't use by the reset timestamp vanishes. Meanwhile you have a
backlog of small, interruptible, verifiable jobs (batch summaries, test
generation, corpus building) that nobody has time to run.

quota-harvest is a local-first scheduler that connects the two: it watches
your remaining quota and reset times, and -- only when you aren't using the
account yourself, and only down to a reserve line that shrinks as the reset
approaches -- feeds pool tasks to whichever provider expires first.

> Status: **v0.2.0**. The scheduler core, provider interface, fake
> provider, ledger-backed API adapters, visual dashboard and CLI work and
> are tested. Five ledger adapters ship -- Gemini API, Groq,
> OpenRouter, SambaNova and Cloudflare Workers AI -- and v0.2 adds a
> built-in HTTP client for each of the five, so recipe tasks (below)
> can spend quota with no external runner. Of the five, Gemini API,
> Groq and Cloudflare Workers AI have been exercised with real
> executions (the v0.1 dogfood below); the OpenRouter and SambaNova
> clients are covered by stub-server tests but were not part of the
> dogfood runs. Real subscription adapters (Claude/Codex) land in
> v0.5. Dry-run is the default everywhere.
>
> Remaining-quota figures are estimates computed from the local ledger,
> except where a recent live reading exists: when a built-in client
> call returns rate-limit headers, that reading is preferred for 60
> minutes and the dashboard/status label it "live · Nm ago" -- see
> "Live readings vs ledger estimates" below.
>
> Dogfood (December 2026): over 7 days (2026-12-21 → 2026-12-28), free
> quota from 3 providers powered 2,410 real classification units through
> the ledger -- Gemini 1,269 / Groq 481 / Cloudflare 660 -- with zero
> parse failures and $0 spent.
>
> v0.2 smoke test (2026-12-30): the built-in Groq client ran the
> `summarize` recipe end-to-end against the live API -- 2 units, 1,125
> tokens, and live rate-limit headers captured (the 100 requests/day
> limit confirmed from Groq's own headers). The other four built-in
> clients remain stub-tested until their first live run.

![quota-harvest dashboard after the dogfood week](docs/assets/dashboard.png)

*The dashboard after the December 2026 dogfood week. Figures are ledger
estimates, not live provider readings.*

## Install (from source, for now)

```bash
pipx install .
# or, in a venv:
pip install .
```

Zero required runtime dependencies: the package is stdlib-only (config and
task files are TOML, parsed with `tomllib` -- that is why there is no YAML
dependency).

## Quickstart

```bash
quota-harvest --home /tmp/qh init       # example config + one example task
quota-harvest --home /tmp/qh status     # snapshot table (fake + ledger APIs)
quota-harvest --home /tmp/qh run        # dry-run: prints the plan, runs nothing
quota-harvest --home /tmp/qh run --execute   # actually run the (no-op) example
quota-harvest --home /tmp/qh dashboard  # static dashboard.html in the state home
quota-harvest --home /tmp/qh serve      # live dashboard at http://127.0.0.1:8765 (localhost only, read-only)
quota-harvest --home /tmp/qh timeline   # per-task swimlane timeline: who did what, when
quota-harvest --home /tmp/qh todo list  # the task queue: finish one, the next is allocated
quota-harvest --home /tmp/qh auto       # unattended loop over the queue (dry-run; add --execute to run)
```

`init` creates a state home:

```
config.toml          # provider caps and settings
pool/*.toml          # one task per file
state/ledger.jsonl   # append-only execution ledger
state/snapshot.json  # latest quota snapshot
STOP                 # kill switch: if this file exists, nothing runs
```

## Built-in recipes: real work out of the box

A pool task either names an external `command` (the v0.1 way) or a
built-in `recipe`. Recipe tasks are run by quota-harvest itself through
the built-in provider clients -- no runner script of your own to write.
Three recipes ship in v0.2, all file-based, one unit per invocation,
progress tracked through output files (a unit is done when its output
exists, so interrupted runs resume where they stopped):

- `summarize` -- each `.txt`/`.md` in `input_dir` -> `<stem>.summary.md`
  in `output_dir`
- `translate` -- same shape -> `<stem>.<lang>.md`; target language from
  the `target_lang` param (default `zh`)
- `testgen` -- each `.py` module -> a **draft** `test_<stem>.py` pytest
  file (marked as a draft in its header; review before use)

```toml
# pool/summarize-notes.toml
id = "summarize-notes"
title = "Summarize the notes folder"
recipe = "summarize"
providers = ["groq", "gemini-api"]

[params]
input_dir = "/Users/you/notes"
# output_dir = "/Users/you/notes-summaries"   # default: sibling "<name>-summaries"
```

```bash
export GROQ_API_KEY=...          # keys come from the environment only
quota-harvest run --execute      # or: todo add + `quota-harvest auto --execute`
```

| Provider    | Env var(s)                                  | Client endpoint            |
|-------------|---------------------------------------------|----------------------------|
| Gemini API  | `GEMINI_API_KEY` (or `GOOGLE_API_KEY`)      | generateContent            |
| Groq        | `GROQ_API_KEY`                              | chat completions           |
| OpenRouter  | `OPENROUTER_API_KEY`                        | chat completions           |
| SambaNova   | `SAMBANOVA_API_KEY`                         | chat completions           |
| Cloudflare  | `CLOUDFLARE_API_TOKEN` + `CLOUDFLARE_ACCOUNT_ID` | Workers AI run endpoint |

Keys are read from the environment only -- never from config files,
never logged, never written to the ledger or anywhere else. A missing
key stops the run with a one-line error naming the variable to set.
Each completed unit is recorded in the ledger, including token usage
when the provider reports it.

## Live readings vs ledger estimates

Ledger-backed windows are *estimates*: cap minus what the local ledger
says you used today. They drift if you spend the same account outside
quota-harvest. Since v0.2, whenever a built-in client call returns
rate-limit headers (Groq and OpenRouter send them), the reading is
stored per provider/model. For the next 60 minutes the snapshot
prefers the live figure -- matched to a window only when the header's
limit equals the configured cap, so no unit denomination is guessed --
and `status` and the dashboard label it **live · Nm ago** with
confidence A. Older than 60 minutes, the ledger estimate takes over
again. There is no background polling: readings only piggyback on real
calls quota-harvest itself makes.

## Unattended mode

`quota-harvest auto` drains the todolist queue round after round --
claim, plan, execute, complete, next -- until the queue is empty, no
provider has spendable quota above its reserve line, the STOP kill
switch appears, or you interrupt it (SIGINT finishes the current unit,
then stops). Between 00:00 and 03:00 local only SPRINT work proceeds.
Dry-run by default: `auto` without `--execute` walks the queue and
reports what it would do, claiming nothing. See
[docs/AUTO.md](docs/AUTO.md) for the full stop-condition list and
launchd/systemd timer examples.

## How it decides (design section 8 in one paragraph)

Every round: if the STOP file exists, or the snapshot is older than 60
minutes, or only C-confidence (log-inferred) data is available -- **SKIP**.
Otherwise each window gets a *reserve line*: weekly windows keep
`max(15%, 50% x hours-to-reset / 168)`; 5-hour windows keep 25% (10% in the
final hour); daily API windows keep 0% but never start a unit within 20
minutes of reset. A window resetting within 90 minutes with >=50% left
triggers **SPRINT**; a little headroom is **LIGHT** (1 unit), comfortable
headroom is **NORMAL** (up to 3 units). Among usable windows, the one that
expires first wins. Reset credits are never spent automatically -- the tool
only ever reminds you they exist.

## Architecture

```
providers/   one adapter per service: detect() + snapshot() -> [Window]
             fake (scriptable, for tests) - ledger_api (daily caps for
             Gemini API / Groq / OpenRouter / SambaNova / Cloudflare,
             one class, per-provider reset timezone)
models.py    Window / Snapshot / Task dataclasses, JSON round-trip
scheduler.py pure decision logic -- every time input is injectable
executor.py  single-worker lock, subprocess with budget/deadline timeout;
             recipe tasks branch to the built-in runners instead
clients.py   built-in HTTP clients for the five API providers
             (stdlib urllib; keys from environment variables only)
recipes.py   built-in task runners: summarize / translate / testgen --
             one unit per call, progress via output files
live_limits.py latest rate-limit reading per provider/model, from
             headers on calls the tool itself made (no polling)
ledger.py    append-only JSONL ledger + median cost-per-unit learning
dashboard.py self-contained HTML dashboard: provider cards, waste
             forecast, current plan, recent ledger activity
serve.py     localhost-only live dashboard (stdlib http.server, GET only)
timeline.py  per-task swimlane timeline rendered from the ledger
todo.py      append-only task queue: finish one, the next is allocated
cli.py       init / status / run / auto / dashboard / serve /
             timeline / todo
```

Adding a provider = adding one adapter module against
`providers/base.py`. No core code changes, no paid account needed to
contribute: the fake provider scripts any quota scenario in tests.

## Safety

Local first. No telemetry. Network calls happen only when you execute
a recipe task, and only to the provider the scheduler picked; API keys
are read from environment variables, sent as request headers, and
never stored, logged or written to the ledger. Planning, status and
the dashboard make no network calls at all. Automatic runs never
merge, push, publish or send anything -- they produce artefacts for
you to review.

## License

MIT -- see [LICENSE](LICENSE).
