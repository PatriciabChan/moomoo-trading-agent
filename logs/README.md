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

Both log files currently hold local test records (run ids prefixed `test-`, mocked
account state, no orders placed). Once real sessions are logged, decide whether to keep
these files tracked or gitignore them.
