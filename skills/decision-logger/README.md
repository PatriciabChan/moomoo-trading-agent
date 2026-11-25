# decision-logger

Writes one JSON object per line to `logs/decisions.jsonl` for every signal, including
rejected ones: timestamps, run and agent identity, skill versions, proposed action,
risk verdict and rule, order/fill, and only the last four digits of the account. Also
appends a short line to `logs/decisions.md`. Append-only; never logs tokens or full
account numbers.

**Slack is the durable record.** Scheduled Cloud Agent runs start in a fresh session
and their local files are not assumed to persist to the next run, so the local
`logs/` written in the cloud is per-run only and will not reach the local dashboard.
With `SLACK_WEBHOOK_URL` set in the agent environment (never in the repo or in a log),
each decision is also posted to Slack as one compact line, identical to the
`decisions.md` line. If the post fails the script exits non-zero after writing the
local files, so a missing durable record is never silent.

- Contract: `SKILL.md`
- Implementation: `scripts/log_decision.py`
- Config snapshots: `references/strategy.yaml`, `references/risk.yaml` (used for account
  masking when `config/` is absent)
