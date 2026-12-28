"""Per-task timeline: who did what, on which model, when.

One task in quota-harvest is usually executed by several providers /
models over hours or days (whoever's quota expires first, whoever is
still under their daily cap). The ledger already records every executed
unit with a timestamp, provider, model, call count and verify result --
this module turns those rows into ONE self-contained HTML page:

- one swimlane per (provider, model), in first-appearance order;
- one block per execution moment (entries sharing a lane + timestamp
  are aggregated: units and calls summed, a single fail marks the
  block failed);
- blocks positioned on a shared time axis, so quota waits (overnight
  gaps, reset pauses) show up as empty stretches;
- a detail table under the lanes lists every block in time order.

Same rules as the dashboard: stdlib only, no external assets, fully
informative with JavaScript disabled, read-only (rendering never
executes tasks and never writes the ledger). `calls` are denominated
in each provider's own cap unit (calls / tokens / requests / Neurons),
exactly as recorded in the ledger.
"""
from __future__ import annotations

import html
from collections import OrderedDict
from datetime import datetime, timedelta
from pathlib import Path

from .dashboard import display_name, fmt_amount
from .ledger import Ledger

PROVIDER_COLORS = {
    "gemini-api": "#3b82c4",
    "groq": "#e07b39",
    "cloudflare": "#d9a514",
    "openrouter": "#8b5cf6",
    "sambanova": "#2aa198",
    "fake": "#9aa0a6",
}
DEFAULT_COLOR = "#6b7c8d"


def _parse_ts(raw: str) -> datetime:
    return datetime.fromisoformat(raw)


def build_timeline(entries: list[dict], task: str) -> dict:
    """Group one task's ledger entries into lanes of aggregated blocks."""
    rows = []
    for e in entries:
        if e.get("task") != task:
            continue
        try:
            ts = _parse_ts(e["ts"])
        except (KeyError, ValueError):
            continue
        rows.append((ts, e))
    rows.sort(key=lambda pair: pair[0])

    lanes: "OrderedDict[tuple[str, str | None], list[dict]]" = OrderedDict()
    for ts, e in rows:
        key = (e.get("provider", "?"), e.get("model"))
        blocks = lanes.setdefault(key, [])
        if blocks and blocks[-1]["ts"] == ts:
            block = blocks[-1]
            block["units"] += int(e.get("units_done") or 1)
            block["calls"] += float(e.get("calls_used", 0))
            block["entries"] += 1
            if e.get("verify") == "fail":
                block["verify"] = "fail"
        else:
            blocks.append({
                "ts": ts,
                "units": int(e.get("units_done") or 1),
                "calls": float(e.get("calls_used", 0)),
                "verify": e.get("verify", "pass"),
                "entries": 1,
            })

    all_ts = [b["ts"] for blocks in lanes.values() for b in blocks]
    t0 = min(all_ts) if all_ts else None
    t1 = max(all_ts) if all_ts else None
    if t0 is not None and t1 == t0:
        t0 -= timedelta(minutes=30)
        t1 += timedelta(minutes=30)
    span = (t1 - t0).total_seconds() if t0 else 1.0

    lane_list = []
    for (provider, model), blocks in lanes.items():
        # Assign sub-rows so near-simultaneous blocks never overlap.
        subrow_last_x: list[float] = []
        for b in blocks:
            x = (b["ts"] - t0).total_seconds() / span * 100.0 if t0 else 0.0
            b["x"] = x
            for i, last in enumerate(subrow_last_x):
                if x - last >= 2.0:
                    b["row"] = i
                    subrow_last_x[i] = x
                    break
            else:
                b["row"] = len(subrow_last_x)
                subrow_last_x.append(x)
        lane_list.append({
            "provider": provider,
            "model": model,
            "color": PROVIDER_COLORS.get(provider, DEFAULT_COLOR),
            "blocks": blocks,
            "rows": max((b["row"] for b in blocks), default=0) + 1,
            "units": sum(b["units"] for b in blocks),
            "calls": sum(b["calls"] for b in blocks),
        })

    return {
        "task": task,
        "lanes": lane_list,
        "t0": t0,
        "t1": t1,
        "span": span,
        "entries": len(rows),
        "units": sum(l["units"] for l in lane_list),
        "calls": sum(l["calls"] for l in lane_list),
        "fails": sum(1 for l in lane_list for b in l["blocks"] if b["verify"] == "fail"),
    }


def _fmt_ts(ts: datetime) -> str:
    return ts.strftime("%m-%d %H:%M")


def _axis_ticks(t0: datetime, span: float, n: int = 5) -> list[tuple[float, str]]:
    ticks = []
    for i in range(n):
        frac = i / (n - 1)
        ticks.append((frac * 100.0, _fmt_ts(t0 + timedelta(seconds=span * frac))))
    return ticks


def render_timeline(model: dict) -> str:
    task = html.escape(model["task"])
    if not model["lanes"]:
        body = f"<p class='empty'>No ledger entries for task <b>{task}</b> yet.</p>"
        lanes_html = body
        table_html = ""
        meta = "0 entries"
    else:
        meta = (f"{_fmt_ts(model['t0'])} → {_fmt_ts(model['t1'])} · "
                f"{model['entries']} ledger entries · {model['units']} units · "
                f"{fmt_amount(model['calls'])} calls total"
                + (f" · {model['fails']} failed block(s)" if model["fails"] else ""))
        ticks = _axis_ticks(model["t0"], model["span"])
        axis = "".join(
            f"<span class='tick' style='left:{x:.1f}%'>{html.escape(label)}</span>"
            for x, label in ticks)
        lane_parts = []
        for lane in model["lanes"]:
            height = lane["rows"] * 30 + 10
            blocks = []
            for b in lane["blocks"]:
                cls = "block fail" if b["verify"] == "fail" else "block"
                top = 5 + b["row"] * 30
                mark = "✗" if b["verify"] == "fail" else "✓"
                label = f"{b['units']}u · {fmt_amount(b['calls'])}"
                title = (f"{_fmt_ts(b['ts'])} — {b['units']} unit(s), "
                         f"{fmt_amount(b['calls'])} calls, verify {b['verify']}")
                blocks.append(
                    f"<div class='{cls}' style='left:{b['x']:.2f}%;top:{top}px;"
                    f"background:{lane['color']}' title='{html.escape(title)}'>"
                    f"{mark} {html.escape(label)}</div>")
            lane_parts.append(
                f"<div class='lane'><div class='lane-label'>"
                f"<b>{html.escape(display_name(lane['provider']))}</b><br>"
                f"<span class='model'>{html.escape(lane['model'] or '—')}</span><br>"
                f"<span class='lane-total'>{lane['units']} units · {fmt_amount(lane['calls'])}</span>"
                f"</div><div class='track' style='height:{height}px'>{''.join(blocks)}</div></div>")
        lanes_html = (f"<div class='axis'>{axis}</div>"
                      + "".join(lane_parts))
        rows = []
        flat = sorted(
            (b["ts"], lane, b) for lane in model["lanes"] for b in lane["blocks"])
        for ts, lane, b in flat:
            rows.append(
                f"<tr><td>{_fmt_ts(ts)}</td>"
                f"<td>{html.escape(display_name(lane['provider']))} / "
                f"{html.escape(lane['model'] or '—')}</td>"
                f"<td>{b['units']}</td><td>{fmt_amount(b['calls'])}</td>"
                f"<td>{html.escape(b['verify'])}</td></tr>")
        table_html = ("<h2>Detail</h2><table><tr><th>time</th><th>lane</th>"
                      "<th>units</th><th>calls</th><th>verify</th></tr>"
                      + "".join(rows) + "</table>")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>quota-harvest timeline — {task}</title>
<style>
body {{ font-family: -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  margin: 24px auto; max-width: 1080px; padding: 0 16px; color: #1c2530; }}
h1 {{ font-size: 22px; margin: 0 0 4px; }} h2 {{ font-size: 16px; margin: 28px 0 8px; }}
.meta {{ color: #5a6a7a; font-size: 13px; margin-bottom: 18px; }}
.axis {{ position: relative; height: 18px; margin-left: 210px; border-bottom: 1px solid #d5dce3; }}
.tick {{ position: absolute; transform: translateX(-50%); font-size: 11px; color: #5a6a7a; white-space: nowrap; }}
.lane {{ display: flex; align-items: stretch; margin-top: 10px; }}
.lane-label {{ width: 200px; flex: none; font-size: 13px; padding-right: 10px; text-align: right; }}
.lane-label .model {{ color: #5a6a7a; font-size: 12px; word-break: break-all; }}
.lane-label .lane-total {{ color: #5a6a7a; font-size: 12px; }}
.track {{ position: relative; flex: 1; background: #f4f6f8; border-radius: 6px; }}
.block {{ position: absolute; height: 24px; line-height: 24px; padding: 0 8px; border-radius: 5px;
  color: #fff; font-size: 12px; white-space: nowrap; transform: translateX(-2px); }}
.block.fail {{ outline: 2px solid #c0392b; outline-offset: -2px; }}
table {{ border-collapse: collapse; width: 100%; font-size: 13px; }}
th, td {{ border-bottom: 1px solid #e2e7ec; padding: 5px 8px; text-align: left; }}
.empty {{ color: #5a6a7a; }}
footer {{ margin-top: 26px; color: #5a6a7a; font-size: 12px; }}
</style></head><body>
<h1>Task timeline — {task}</h1>
<div class="meta">{html.escape(meta)}</div>
{lanes_html}
{table_html}
<footer>Source: the local ledger (state/ledger.jsonl). One block per execution
moment on that lane; empty stretches are waits (e.g. daily-quota resets).
Calls are in each provider's own cap unit, as recorded.</footer>
</body></html>"""


def write_timeline(home: Path, task: str, out: Path | None = None) -> Path:
    ledger = Ledger(home / "state" / "ledger.jsonl")
    model = build_timeline(ledger.read_all(), task)
    out = out or (home / f"timeline-{task}.html")
    out.write_text(render_timeline(model), encoding="utf-8")
    return out


def list_tasks(home: Path) -> list[tuple[str, int]]:
    ledger = Ledger(home / "state" / "ledger.jsonl")
    counts: "OrderedDict[str, int]" = OrderedDict()
    for e in ledger.read_all():
        t = e.get("task")
        if t:
            counts[t] = counts.get(t, 0) + 1
    return list(counts.items())
