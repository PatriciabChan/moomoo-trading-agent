---
name: decision-logger
description: Append one JSON line per trade decision - approved or rejected - to logs/decisions.jsonl and a short human-readable line to logs/decisions.md, recording timestamps, run and agent identity, skill versions, the proposed action, the risk verdict and rule, any order id and fill, and only the last four digits of the account. Also posts each decision as one compact line to Slack when SLACK_WEBHOOK_URL is set, because local files do not persist across scheduled Cloud Agent runs. Use after risk-guard on every run, and whenever a rejected proposal must be recorded. Never logs tokens, the webhook, or full account numbers; append-only.
version: 0.1.0
---

# Decision logger

The audit trail for the competition: every proposal ends up in the log, including the
ones `risk-guard` vetoed. Existing lines are never rewritten.

## Inputs

- `proposals.json` (strategy-signals)
- `verdicts.json` (risk-guard)
- `account.json` (the same state used for the verdict)
- optional `fills.json` - what the runner actually placed, if anything:

  ```json
  [{"symbol": "US.SPY", "side": "BUY", "order_id": "PAPER-0001",
    "fill_price": 602.9, "fill_qty": 21}]
  ```

Run:

```bash
python skills/decision-logger/scripts/log_decision.py \
  --proposals proposals.json --verdicts verdicts.json --account account.json \
  --fills fills.json --run-id run-20261125-01 --notes "paper session"
```

`--logs-dir` overrides the output directory (default: the workspace `logs/`, or
`./logs` if none exists). `--agent-name` / `--agent-version` stamp the run.
`--no-slack` skips the Slack post.

## Durable record: Slack

Scheduled Cloud Agent runs start in a fresh session, and files written during one run
are **not** assumed to survive to the next. A local `logs/decisions.jsonl` written in
the cloud is therefore only that run's copy and will not reach your local dashboard.
Slack is the durable record: set `SLACK_WEBHOOK_URL` in the agent environment (never
in the repo, never in a log) and this skill posts every decision, approved or rejected,
as one compact line with the same content as `decisions.md`:

```
2026-11-25 10:45 ET | run-20261125-01 | BUY US.SPY x21 @ 603.2 | APPROVED | fill 602.9 x21 (PAPER-0001) | acct ****9807
```

If `SLACK_WEBHOOK_URL` is unset the skill says so and writes local files only. If the
post fails after the local write, the skill exits non-zero and says which decisions
were left in the non-durable files, so a failed Slack post is never silent.
The webhook URL is read from the environment and is never written to any output.

## Record fields

| Field | Meaning |
|---|---|
| `timestamp_utc` | ISO-8601 UTC (`...Z`) |
| `timestamp_et` | New York time with offset (`-0500`/`-0400`) |
| `run_id` | caller-supplied or generated per run |
| `agent_name`, `agent_version` | who ran the pipeline |
| `skill_versions` | `{strategy-signals, risk-guard, decision-logger}` read from each SKILL.md |
| `symbol` | e.g. `US.SPY` |
| `proposed_action` | `{side, qty, limit_price, sleeve, reason}` as proposed |
| `risk_verdict` | `APPROVED` or `REJECTED` |
| `rule_triggered` | risk-guard rule key, or null |
| `pending_for` | next weekday session date when a halt flattening SELL was rejected `market_closed`; else null |
| `day_pnl_source` | where the guard got today's P&L, e.g. `positions_reconstruction`, `no_exposure_today`, `total_asset: moomoo.cash_info.total_asset - account.prev_close_net_assets` |
| `day_pnl_basis` | `session_close`, `today_marks_only`, or null — whether a session-close cross-check backed the figure; `loss_since_start` (when present) is informational and never gated |
| `order_id`, `fill_price`, `fill_qty` | from `fills.json`, else null |
| `account_id_last4` | last four characters of the account id - never the full number |
| `notes` | verdict detail, size reductions, halt/liquidation notes |

`logs/decisions.md` gets one compact line per decision, e.g.:

```
- 2026-11-25 10:45 ET | run-20261125-01 | BUY US.SPY x21 @ 603.2 | APPROVED | fill 602.9 x21 (PAPER-0001) | acct ****9807 | pnl positions_reconstruction
- 2026-11-25 10:45 ET | run-20261125-01 | BUY US.AAPL x10 @ 271.3 | REJECTED (symbol_not_allowed) | acct ****9807
- 2026-11-28 10:05 ET | run-20261128-01 | SELL US.SPY x1 @ 700.0 | REJECTED (market_closed) | acct ****9807 | pending 2026-11-30
```

## Guardrails

- **Append-only.** Opens files in append mode; never rewrites history.
- **No secrets.** Any `pt-...` token is replaced with `[redacted-token]`; full account
  numbers are scrubbed to `****<last4>` in every string field; the Slack webhook is
  read from the environment and never echoed.
- **Rejected decisions are logged too** - that is the point of the audit trail.
- Nothing here can place or cancel orders.
