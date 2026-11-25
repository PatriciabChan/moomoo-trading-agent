# risk-guard

Mandatory gate between a signal and an order. Checks the competition account identity
and applies every limit in `config/risk.yaml`: whitelist, trading window, limit orders
only, no shorts or options, daily-loss block, drawdown halt, position/gross caps,
per-trade risk, cash and orders per run. Can approve, resize, or veto, and fails closed
on missing or inconsistent account data.

It is built for scheduled Cloud Agent runs, where each run is a new session with no
local files assumed:

- `net_assets` / `cash`: `account.json` top level, else the raw `moomoo.cash_info`
  payload copied from `sim_trade_cash_info`.
- `day_pnl`: `account.day_pnl` or `day_pnl_pct`, else a day-P&L key in
  `moomoo.cash_info`, else `net_assets − prev close` (from `prev_close_net_assets` or
  `nav_history`), else positions reconstruction: held-since-yesterday × (last − prev
  close) + bought-today × (last − avg fill) + today's realised sells (fill − cost
  basis), using `moomoo.quotes` and `moomoo.deals_today`. No positions and no deals
  gives `day_pnl = 0` (`no_exposure_today`). If anything needed is missing, everything
  is rejected with `day_pnl_unavailable`, naming the missing quote, prev close or cost
  basis. Live check 2026-11-25: `sim_trade_cash_info` has no day P&L and moomoo exposes
  no NAV-history API, so the day P&L must be supplied or reconstructed.
- `peak_equity`: `max(start_equity 100000, net_assets)` raised by
  `<logs>/guard_state.json` **if it survives**. Persistence is unproven, so until it
  is, the effective peak floor is the US$100,000 starting balance.

- Contract: `SKILL.md`
- Implementation: `scripts/guard.py` (reads `config/` first, then `references/`)
- Config snapshots: `references/strategy.yaml`, `references/risk.yaml`
