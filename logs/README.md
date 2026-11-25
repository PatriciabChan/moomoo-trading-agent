# logs/

Runtime logs.

- `decisions.jsonl` — the append-only audit trail written by `skills/decision-logger`:
  one JSON object per decision, approved or rejected. Never edited or rotated in place.
- `decisions.md` — the same decisions as one short human-readable line each.
- `guard_state.json` — best-effort drawdown-peak store written by `skills/risk-guard`
  after each check. Optional: its absence just lowers the peak to the starting balance.

These local files are **not the durable record**. A scheduled Cloud Agent run is a new
session, and files written during it are not assumed to survive to the next run, so a
local dashboard cannot rely on `decisions.jsonl` from the cloud. Slack
(`SLACK_WEBHOOK_URL`) receives one compact line per decision and is the durable record;
`decisions.jsonl` / `decisions.md` are the local copy.

Both log files also receive lines reconstructed by `scripts/pull_runs.py` from the
saved run records in `logs/runs/`: one line per `sim_trade_input_order` /
`sim_trade_cancel_order` / `sim_trade_modify_order` call that the run's own final
message did not log (marked `reconstructed from run record`, with order id and fill
when the record shows them), and a `MONITOR_OK` heartbeat for each risk-monitor run
that placed no orders, carrying the held-position count and any day P&L the run
reported. Reconstruction is append-only and deduped by order id plus action (and by
run id for heartbeats), so re-running it adds nothing twice.

Both log files currently hold the 2026-11-25 session records: rejected and no-action
runs, the declared SPY order-path test (BUY 1 @ 702.075, SELL 1 @ 699.31), and
MONITOR_OK heartbeats. The three heartbeats written before 2026-11-26 use the older
flat text and carry no position count or day-P&L field. Once real sessions are
logged, decide whether to keep these files tracked or gitignore them.
