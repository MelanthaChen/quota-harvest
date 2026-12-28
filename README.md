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

> Status: **v0.1.0**. The scheduler core, provider interface, fake
> provider, ledger-backed API adapters, visual dashboard and CLI work and
> are tested. v0.1 ships five ledger adapters -- Gemini API, Groq,
> OpenRouter, SambaNova and Cloudflare Workers AI. Of these, Gemini API,
> Groq and Cloudflare Workers AI have been exercised with real
> executions; OpenRouter is observe-only for now (an upstream platform
> auth issue), and the SambaNova adapter is included but has not yet been
> tested against a real account. Real subscription adapters
> (Claude/Codex) land in v0.5. Dry-run is the default everywhere.
>
> Remaining-quota figures are estimates computed from the local ledger,
> not live provider readings -- the dashboard labels them as such.
>
> Dogfood (December 2026): over 7 days (2026-12-21 → 2026-12-28), free
> quota from 3 providers powered 2,410 real classification units through
> the ledger -- Gemini 1,269 / Groq 481 / Cloudflare 660 -- with zero
> parse failures and $0 spent.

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
```

`init` creates a state home:

```
config.toml          # provider caps and settings
pool/*.toml          # one task per file
state/ledger.jsonl   # append-only execution ledger
state/snapshot.json  # latest quota snapshot
STOP                 # kill switch: if this file exists, nothing runs
```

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
executor.py  single-worker lock, subprocess with budget/deadline timeout
ledger.py    append-only JSONL ledger + median cost-per-unit learning
dashboard.py self-contained HTML dashboard: provider cards, waste
             forecast, current plan, recent ledger activity
serve.py     localhost-only live dashboard (stdlib http.server, GET only)
timeline.py  per-task swimlane timeline rendered from the ledger
todo.py      append-only task queue: finish one, the next is allocated
cli.py       init / status / run / dashboard / serve / timeline / todo
```

Adding a provider = adding one adapter module against
`providers/base.py`. No core code changes, no paid account needed to
contribute: the fake provider scripts any quota scenario in tests.

## Safety

Local only. No network calls in this skeleton, no API keys read or stored,
no telemetry. Automatic runs never merge, push, publish or send anything --
they produce artefacts for you to review.

## License

MIT -- see [LICENSE](LICENSE).
