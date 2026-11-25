# strategy-signals

Turns the last 250 daily bars into candidate trade signals using the same rules as
`backtest/backtest.py`. Reads parameters from `config/strategy.yaml` and the whitelist
from `config/risk.yaml`; when those are not in the workspace it uses the copies in
`references/` (Cloud Agents). Emits signals only — it never places orders and never
enforces portfolio caps, which belong to `risk-guard`.

No credentials: the agent fetches bars with its own moomoo tools and passes them to
`--bars` as JSON. Symbols with no bars produce no signals and are reported under
`data_unavailable` (stderr and output); if SPY is missing, no actions are emitted.

- Contract: `SKILL.md`
- Engine: `scripts/signals.py` (reads the agent-supplied `--bars` JSON; no network calls)
- Config snapshots: `references/strategy.yaml`, `references/risk.yaml`
