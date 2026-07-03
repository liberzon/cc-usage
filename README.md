# cc-usage

A [Claude Code](https://claude.com/claude-code) **skill** that analyzes your local
token usage and the equivalent **pay-as-you-go (API dollar) cost** across *all* your
projects — no subscription-dashboard access needed. It reads the JSONL transcripts
Claude Code already writes to `~/.claude/projects/` and reports totals, per-day and
per-week breakdowns, per-model cost, top days/weeks, and statistics.

Everything is derived from files already on your disk, so the numbers are
**independently reproducible** — anyone can run the same read-only pass and get the
same figures.

## Install as a Claude Code skill

```bash
git clone https://github.com/liberzon/cc-usage.git ~/.claude/skills/cc-usage
```

Then just ask Claude Code things like *"what's my max daily token consumption?"* or
*"how much would I have paid without a subscription?"* and it will invoke the skill.

## Or run the script directly

No dependencies — Python 3.8+ standard library only:

```bash
python3 ~/.claude/skills/cc-usage/scripts/usage.py            # all-time summary
python3 scripts/usage.py --by day --top 10                    # top 10 days by tokens
python3 scripts/usage.py --by day --top 10 --rank cost        # ...ranked by $ instead
python3 scripts/usage.py --by week --full-weeks-only --stats  # weekly min/max/median/mean
python3 scripts/usage.py --by week --model fable --stats      # reprice everything on one model
```

### Flags

| Flag | Effect |
|---|---|
| `--by day\|week` | bucket the breakdown by day or ISO week |
| `--model fable\|opus\|sonnet\|haiku` | reprice **all** usage onto one model (default: actual per-message mix) |
| `--rank tokens\|cost` | ranking metric for `--top` (default: tokens) |
| `--top N` | show only the top N buckets |
| `--full-weeks-only` | drop the first/last (partial) ISO week of the span |
| `--stats` | print min / max / median / mean over the buckets |

### Example output

```
== All-time (actual model mix) ==
  span:          2026-04-22 → 2026-07-03 (57 active days)
  total tokens:  27,601,308,901
    input:       79,451,275
    output:      297,667,038
    cache read:  25,288,705,119
    cache write: 1,935,485,469
  pay-as-you-go: $22,278.81
```

## How it works (accounting method)

- **Dedup by record `uuid`.** Every transcript record that carries a `usage` block
  is counted once, keyed by its `uuid`. Do **not** dedupe by `(message.id, requestId)`
  — many records share a null/repeated `message.id`, and that key collapses
  genuinely-distinct messages, undercounting by roughly 2×. Subagent/sidechain
  sessions live in separate files but each message has its own `uuid`, so they are
  additive and counted once.
- **"Total tokens"** = `input + output + cache_read + cache_creation`. This is
  dominated by **cache reads** — Claude Code re-sends the cached context every turn,
  so the total dwarfs the raw input+output. The honest "work" figure is the
  **output** token count; the honest cost figure is the pay-as-you-go dollar total.
- **Per-model pricing** (per 1M tokens): Opus $5/$25, Sonnet $3/$15, Haiku $1/$5,
  Fable $10/$50. Cache multipliers off the base input rate: read ×0.1, 5-min write
  ×1.25, 1-hour write ×2.0. Edit `RATES` in `scripts/usage.py` if list prices change.
- On a Pro/Max subscription the dollar figures are a **reference** — what the same
  tokens would have cost on the metered API — not what you actually paid.

## Reproduce the headline number yourself

Skeptical of a big total? This one-liner recomputes total + output tokens from your
own transcripts, using the same `uuid` dedup:

```bash
python3 - <<'PY'
import json,glob,os
seen=set(); tot=out=0
for f in glob.glob(os.path.expanduser('~/.claude/projects/**/*.jsonl'),recursive=True):
    for line in open(f,encoding='utf-8',errors='replace'):
        try: r=json.loads(line)
        except: continue
        u=(r.get('message') or {}).get('usage')
        if not isinstance(u,dict): continue
        uid=r.get('uuid')
        if uid is not None:
            if uid in seen: continue
            seen.add(uid)
        out+=u.get('output_tokens',0)
        tot+=(u.get('input_tokens',0)+u.get('output_tokens',0)
              +u.get('cache_read_input_tokens',0)+u.get('cache_creation_input_tokens',0))
print(f"total {tot:,}  output {out:,}")
PY
```

## Privacy

The script is **read-only** and fully local. It reads token *counts* and model names
from your transcripts — never message content — and prints an aggregate. Nothing is
uploaded anywhere.

## License

MIT — see [LICENSE](LICENSE).
