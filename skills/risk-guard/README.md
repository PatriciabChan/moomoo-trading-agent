# risk-guard

Mandatory gate between a signal and an order. Checks the competition account identity
and applies every limit in `config/risk.yaml`: whitelist, trading window, limit orders
only, no shorts or options, daily-loss block, drawdown halt, position/gross caps,
per-trade risk, cash and orders per run. Can approve, resize, or veto; fails closed on
missing or inconsistent account data, and when day P&L or a loss limit blocks entries
it still approves reducing exits.

It is built for scheduled Cloud Agent runs, where each run is a new session with no
local files assumed:

- `net_assets` / `cash`: `account.json` top level, else the raw `moomoo.cash_info`
  payload copied from `sim_trade_cash_info`.
- `day_pnl`: computed, never supplied. One formula from `moomoo.positions`,
  `moomoo.quotes` and `moomoo.deals_today`: held-since-yesterday × (last − prev close)
  + bought-today × (last − avg fill) + today's realised sells (fill − cost basis)
  − commissions on today's deals. The cross-check against a previous close runs only
  when that close is labelled `prev_close_basis: "session_close"` (or comes from a
  `nav_history` row): a gap over $1 selects the lower figure and logs both. Any other
  prev close is a baseline and is reported as `run.loss_since_start`, never gated;
  cloud runs have no session close today, so live `day_pnl` is the calculation alone
  (`run.day_pnl_basis: "today_marks_only"`). No positions and no deals gives
  `day_pnl = 0` (`no_exposure_today`). If nothing resolves, every BUY is rejected with
  `day_pnl_unavailable`, naming the missing quote, prev close or cost basis, while
  reducing SELLs still pass. `sim_trade_history_order_list` returns no commission, so
  deals built from it are listed in `commissions.missing` and day P&L then excludes
  about $1 per fill. A caller-supplied `account.day_pnl` is ignored. Live check
  2026-11-25: `sim_trade_cash_info` has no day-P&L field, moomoo exposes no
  NAV-history API and `sim_trade_history_order_list` returns no commission, so the
  agent must pass raw positions, quotes and deals.
- Exits: a drawdown halt, the daily-loss block and an unavailable day P&L reject BUYs
  only. A SELL passes only if it reduces a held position (qty ≤ held) and satisfies
  the other checks (identity, whitelist, LIMIT, duplicate order, max orders). During a
  halt a flattening SELL may waive only the session-edge buffers; when the market is
  closed, pre-market or after-hours it is rejected `market_closed` and marked
  `pending` / `pending_for` the next weekday session. An oversized SELL is rejected,
  never resized.
- `peak_equity`: `max(start_equity 100000, net_assets)` raised by
  `<logs>/guard_state.json` **if it survives**. Persistence is unproven, so until it
  is, the effective peak floor is the US$100,000 starting balance.

- Contract: `SKILL.md`
- Implementation: `scripts/guard.py` (reads `config/` first, then `references/`)
- Config snapshots: `references/strategy.yaml`, `references/risk.yaml`
