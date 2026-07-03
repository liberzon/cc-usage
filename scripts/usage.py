#!/usr/bin/env python3
"""Analyze Claude Code token usage and pay-as-you-go dollar cost across all
local projects (~/.claude/projects/*/*.jsonl).

Reads every transcript record that carries a `usage` block, dedupes by the
record `uuid` (the canonical per-record key — subagent/sidechain sessions live
in separate files but each message has its own uuid, so they're additive and
counted once), and aggregates tokens + cost by day or ISO week.

Cost is computed at the ACTUAL per-message model mix by default, or repriced
onto a single model with --model.

Examples:
  usage.py                      # totals + all-time summary
  usage.py --by day --top 10    # top 10 days by total tokens
  usage.py --by week            # per-ISO-week tokens + $ (actual model mix)
  usage.py --by week --full-weeks-only --stats   # drop partial weeks, show min/max/median/mean
  usage.py --by week --model fable --full-weeks-only --stats  # reprice everything at Fable 5
  usage.py --rank cost --by day --top 10          # rank days by $ instead of tokens
"""
import argparse
import glob
import json
import os
import statistics
from collections import defaultdict
from datetime import date

# Per-1M-token base rates: (input $, output $). Cache derives from input rate.
RATES = {
    "opus":   (5.0, 25.0),    # Opus 4.7 / 4.8
    "sonnet": (3.0, 15.0),    # Sonnet 5
    "haiku":  (1.0,  5.0),    # Haiku 4.5
    "fable":  (10.0, 50.0),   # Fable 5
}
DEFAULT_RATE = RATES["opus"]  # unknown model -> assume Opus tier

# Cache multipliers relative to base input rate.
CACHE_READ_MULT = 0.1
CACHE_WRITE_5M_MULT = 1.25
CACHE_WRITE_1H_MULT = 2.0


def rate_for(model: str):
    m = (model or "").lower()
    for key, r in RATES.items():
        if key in m:
            return r
    return DEFAULT_RATE


def msg_cost(u: dict, rate) -> float:
    """Dollar cost of one assistant message's usage at the given (in, out) rate."""
    IN, OUT = rate
    cc = u.get("cache_creation", {}) or {}
    w1 = cc.get("ephemeral_1h_input_tokens", 0)
    w5 = cc.get("ephemeral_5m_input_tokens", 0)
    tcw = u.get("cache_creation_input_tokens", 0)
    if not (w1 or w5) and tcw:   # unsplit writes -> treat as 5m TTL
        w5 = tcw
    return (
        u.get("input_tokens", 0) / 1e6 * IN
        + u.get("output_tokens", 0) / 1e6 * OUT
        + u.get("cache_read_input_tokens", 0) / 1e6 * IN * CACHE_READ_MULT
        + w5 / 1e6 * IN * CACHE_WRITE_5M_MULT
        + w1 / 1e6 * IN * CACHE_WRITE_1H_MULT
    )


def iso_week(day: str) -> str:
    y, m, d = (int(x) for x in day.split("-"))
    iy, iw, _ = date(y, m, d).isocalendar()
    return f"{iy}-W{iw:02d}"


def _new_bucket():
    return dict(tot=0, inp=0, out=0, cr=0, cw=0, cost=0.0)


def collect(force_model=None):
    """Scan every transcript and bucket usage by day.

    Returns (days, undated): `days` maps YYYY-MM-DD -> bucket; `undated` is a
    single bucket holding records that carry usage but no parseable timestamp.
    Undated records still count toward all-time totals (matching cc_tokens.py)
    but cannot be placed in a day/week. Recurses the whole projects tree so
    nested session dirs are not missed.
    """
    seen = set()
    days = {}  # day -> bucket
    undated = _new_bucket()
    root = os.path.expanduser("~/.claude/projects/**/*.jsonl")
    for f in glob.glob(root, recursive=True):
        try:
            fh = open(f, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                m = r.get("message", {}) or {}
                u = m.get("usage")
                if not isinstance(u, dict):
                    continue  # only records that report token usage
                uid = r.get("uuid")
                if uid is not None:
                    if uid in seen:
                        continue
                    seen.add(uid)   # None uuid: can't dedupe, count once
                day = r.get("timestamp", "")[:10]
                b = days.setdefault(day, _new_bucket()) if day else undated
                rate = rate_for(force_model) if force_model else rate_for(m.get("model", ""))
                i = u.get("input_tokens", 0)
                o = u.get("output_tokens", 0)
                cr = u.get("cache_read_input_tokens", 0)
                cw = u.get("cache_creation_input_tokens", 0)
                b["tot"] += i + o + cr + cw
                b["inp"] += i
                b["out"] += o
                b["cr"] += cr
                b["cw"] += cw
                b["cost"] += msg_cost(u, rate)
    return days, undated


def bucketize(days, by):
    if by == "day":
        return dict(sorted(days.items()))
    weeks = defaultdict(lambda: dict(tot=0, inp=0, out=0, cr=0, cw=0, cost=0.0))
    daycount = defaultdict(set)
    for day, b in days.items():
        w = iso_week(day)
        daycount[w].add(day)
        for k in ("tot", "inp", "out", "cr", "cw", "cost"):
            weeks[w][k] += b[k]
    for w in weeks:
        weeks[w]["days"] = len(daycount[w])
    return dict(sorted(weeks.items()))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--by", choices=["day", "week"], default=None, help="bucket by day or ISO week")
    ap.add_argument("--model", choices=list(RATES), default=None,
                    help="reprice ALL usage onto this single model (default: actual per-message mix)")
    ap.add_argument("--rank", choices=["tokens", "cost"], default="tokens", help="ranking metric for --top")
    ap.add_argument("--top", type=int, default=0, help="show only the top N buckets by --rank")
    ap.add_argument("--full-weeks-only", action="store_true", help="drop partial ISO weeks (<7 days) [week mode]")
    ap.add_argument("--stats", action="store_true", help="print min/max/median/mean over the buckets")
    args = ap.parse_args()

    days, undated = collect(force_model=args.model)
    if not days and undated["tot"] == 0:
        print("No usage data found under ~/.claude/projects/")
        return

    label = f"repriced @ {args.model.title()} 5" if args.model else "actual model mix"

    # All-time summary (always) — includes undated records so totals match the
    # canonical count.
    allb = list(days.values()) + [undated]
    tot = sum(b["tot"] for b in allb)
    inp = sum(b["inp"] for b in allb)
    out = sum(b["out"] for b in allb)
    cr = sum(b["cr"] for b in allb)
    cw = sum(b["cw"] for b in allb)
    cost = sum(b["cost"] for b in allb)
    span = f"{min(days)} → {max(days)} ({len(days)} active days)" if days else "n/a"
    print(f"== All-time ({label}) ==")
    print(f"  span:          {span}")
    print(f"  total tokens:  {tot:,}")
    print(f"    input:       {inp:,}")
    print(f"    output:      {out:,}")
    print(f"    cache read:  {cr:,}")
    print(f"    cache write: {cw:,}")
    print(f"  pay-as-you-go: ${cost:,.2f}")
    if undated["tot"]:
        print(f"  note: {undated['tot']:,} tokens (${undated['cost']:,.2f}) had no "
              f"timestamp — counted in totals, excluded from day/week breakdowns")

    if not args.by:
        return

    buckets = bucketize(days, args.by)
    if args.by == "week" and args.full_weeks_only and len(buckets) > 2:
        # "Partial" = the boundary weeks whose coverage is clipped by the data
        # span's start/end. A low-usage middle week is NOT partial. Drop only the
        # first and last ISO week of the covered range.
        ordered = list(buckets)
        for w in (ordered[0], ordered[-1]):
            buckets.pop(w, None)

    rank_key = (lambda kv: kv[1]["cost"]) if args.rank == "cost" else (lambda kv: kv[1]["tot"])
    items = sorted(buckets.items(), key=rank_key, reverse=True)
    if args.top:
        items = items[: args.top]
    else:
        items = sorted(items)  # chronological

    unit = "week" if args.by == "week" else "day"
    print(f"\n== By {unit} ({label}), ranked by {args.rank} ==")
    for k, b in items:
        extra = f"  [{b['days']}d]" if args.by == "week" else ""
        print(f"  {k}: {b['tot']:>15,} tok  in {b['inp']:>10,}  out {b['out']:>10,}  ${b['cost']:>12,.2f}{extra}")

    if args.stats:
        costs = [b["cost"] for _, b in buckets.items()]
        toks = [b["tot"] for _, b in buckets.items()]
        print(f"\n== Stats over {len(costs)} {unit}s ({label}) ==")
        print(f"  $  min {min(costs):,.2f}  max {max(costs):,.2f}  median {statistics.median(costs):,.2f}  mean {statistics.mean(costs):,.2f}")
        print(f"  tok min {min(toks):,}  max {max(toks):,}  median {int(statistics.median(toks)):,}  mean {int(statistics.mean(toks)):,}")


if __name__ == "__main__":
    main()
