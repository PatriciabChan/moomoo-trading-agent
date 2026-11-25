---
name: risk-guard
description: Gate proposed trades against every limit in config/risk.yaml - competition account identity, position and gross exposure caps, per-trade risk, daily-loss entry block, drawdown halt, symbol whitelist, trading-hour windows, limit-orders-only, max orders per run, and no shorting or options. Use immediately before any order is placed. Returns APPROVED or REJECTED per action with the rule that fired and any size reductions; never places orders.
version: 0.1.0
---

# Risk guard

The mandatory gate between a `strategy-signals` proposal and an order. It is
**fail-closed**: missing or malformed account data rejects everything.

## Inputs

1. `proposals.json` from `strategy-signals`.
2. `account.json`, freshly pulled from moomoo (sim account 5829807). Positions and
   open orders must be present; the numbers may come either at the top level or in a
   raw `moomoo.cash_info` payload copied from `sim_trade_cash_info`:

   ```json
   {
     "account_id": "5829807",
     "account_name": "Moomoo x Qoder AI Paper Trading Agent Challenge",
     "positions": {"US.SPY": {"qty": 21, "market_value": 12667.2, "sleeve": "core",
                              "entry_date": "2026-10-02", "entry_price": 655.1}},
     "open_orders": [{"symbol": "US.QQQ", "side": "BUY", "qty": 5, "limit_price": 601.4}],
     "moomoo": {
       "cash_info": {"balance": 87332.8, "total_asset": 100000.0,
                     "long_mv": 12667.2, "realized_profit": null, "unrealized_profit": null}
     }
   }
   ```

   `day_pnl` and `peak_equity` do **not** have to be supplied. The guard resolves
   them itself, in this order:

   | Field | Resolution order | If unresolved |
   |---|---|---|
   | `net_assets` | `account.net_assets` → `moomoo.cash_info.total_asset` | reject all: `account_state_invalid` |
   | `cash` | `account.cash` → `moomoo.cash_info.balance` | reject all: `account_state_invalid` |
   | `day_pnl` | `account.day_pnl` → `account.day_pnl_pct` × net → day-P&L key in `moomoo.cash_info` (`day_pnl`, `today_pnl`, `today_pl`, `daily_pnl`, …) → `net_assets − prev_close_net_assets` → `net_assets − latest nav_history row dated before today` → positions reconstruction (below) | reject all: `day_pnl_unavailable` |
   | `peak_equity` | `max(strategy.backtest.start_equity, net_assets)`, raised to the recorded peak in `<logs>/guard_state.json` when that file exists and belongs to this account | net assets missing |

   Verified against the live competition account on 2026-11-25:
   `sim_trade_cash_info` returns only `balance, hold, long_mv, max_power_long, mv,
   realized_profit, short_mv, total_asset, unrealized_profit` - there is **no day-P&L
   field and no NAV-history API** (both P&L fields come back `null`). `account_funds`
   refuses the competition sim account ("MCP authorization is required"), and the
   remote MCP now answers a headless PAT with OAuth 409. So the agent either puts the
   day's P&L into `account.json` itself, or supplies positions, quotes and today's
   deals for the reconstruction below. If it supplies neither, the guard returns
   `day_pnl_unavailable` naming exactly what is missing and rejects everything. It
   never guesses, and it never proceeds without a daily-loss check.

   **Peak persistence is not proven.** The guard writes
   `<logs>/guard_state.json` (or `--state PATH`) after every successful check,
   but scheduled Cloud Agent runs start in a fresh session and their local files are
   not assumed to survive to the next run. Until a state store is proven to persist,
   treat the peak floor as the **starting balance (US$100,000)**: a drawdown halt
   compares today's net assets against $100,000, so it only fires below $95,000
   regardless of how high equity previously ran. Any peak beyond the starting balance
   is a bonus that exists only when the state file survives.

### Positions reconstruction (last day-P&L source)

When no balance- or history-based figure exists, the guard rebuilds today's P&L from
the raw moomoo inputs in `account.json` (US/Eastern trading date):

```json
"moomoo": {
  "positions": [{"symbol": "US.SPY", "qty": 12}],
  "quotes": {"US.SPY": {"last_price": 718.0, "prev_close": 715.0}},
  "deals_today": [
    {"symbol": "US.SPY", "side": "BUY",  "qty": 2, "price": 716.5},
    {"symbol": "US.SPY", "side": "SELL", "qty": 4, "price": 719.0, "cost_basis": 712.5}
  ]
}
```

```
day_pnl = held_since_yesterday × (last_price − prev_close)
        + bought_today_still_held × (last_price − today's average fill)
        + Σ today's sells (fill_price − cost_basis) × qty
```

- `held_since_yesterday` defaults to `current qty − today's bought qty`; an explicit
  `moomoo.held_since_yesterday: {"US.SPY": n}` overrides it (clamped to the holding).
- Overnight and intraday unrealised parts use the quote's `last_price` (aliases
  `current_price`, `last`, `price`) and `prev_close` (aliases `last_close`,
  `prev_close_price`, `previous_close`). `cost_basis` aliases: `cost_price`,
  `avg_cost`, `cost`.
- **No positions and no deals today** → `day_pnl = 0`, source `no_exposure_today`.
- **Any quote, prev close, fill price or cost basis missing** → `day_pnl_unavailable`,
  with the detail naming each missing piece (e.g. `quote for US.SPY (last_price and
  prev_close)`); everything is rejected.
- The source is recorded as `day_pnl_source: "positions_reconstruction"` (or
  `no_exposure_today`) in the verdict and in every decision-logger line, with the
  per-symbol breakdown in `run.day_pnl_detail` / `inputs.day_pnl_detail`.

3. Run:

   ```bash
   python skills/risk-guard/scripts/guard.py \
     --proposals proposals.json --account account.json \
     --out verdicts.json --pretty
   ```

   `--now-et 2026-11-25T10:45:00` overrides the session clock for replay/tests;
   `--state PATH` points the peak store somewhere other than `<logs>/guard_state.json`.

   Every run's output includes a `run` block recording where each number came from
   (`net_assets_source`, `cash_source`, `day_pnl_source`, `peak_source`, `state_file`)
   plus `warnings`, so a scheduled run is auditable without the local files.

## Check order (first failure wins per action)

| # | Rule key | What it enforces |
|---|---|---|
| 0 | `account_identity` | account id **and** name equal `competition_account_id/_name`; else reject all |
| 0 | `account_state_invalid` | net assets > 0, cash ≥ 0, positions parseable |
| 0 | `day_pnl_unavailable` | a day P&L figure was resolvable; else reject all, naming the missing field |
| 0 | `drawdown_halt` | net assets ≤ −`max_drawdown_pct` below peak: reject all, flatten and halt |
| 1 | `limit_only` | `order_type` LIMIT and a positive `limit_price` on every action |
| 2 | `symbol_not_allowed` | symbol ∈ `allowed_symbols` |
| 3 | `options_not_allowed` | option-style symbols refused (`allow_options: false`) |
| 4 | `no_short` | SELL capped to the held quantity; shorting refused |
| 5 | `time_window` | not in the first `no_trade_first_minutes` or last `no_trade_last_minutes` of the 09:30–16:00 ET session, weekdays only (no holiday calendar) |
| 6 | `duplicate_open_order` | no existing open order on the same symbol and side |
| 7 | `daily_loss_block` | day P&L ≤ −`max_daily_loss_pct` of net assets blocks BUYs only |
| 8 | `max_positions` | held + pending + newly approved symbols ≤ `max_positions` |
| 9 | `max_position_pct` | per-symbol value ≤ `max_position_pct` (core) or the stricter `tactical.max_position_weight` (tactical), open orders included |
| 10 | `max_gross_exposure_pct` | projected gross (positions + open buys + approvals) ≤ `max_gross_exposure_pct` (capped further by `portfolio.max_gross_exposure` in strategy.yaml) |
| 11 | `risk_per_trade_pct` | qty × (limit − stop) ≤ `risk_per_trade_pct` × net assets when a stop is proposed |
| 12 | `insufficient_cash` | cumulative approved notional ≤ cash minus open-order reservations |
| 13 | `max_orders_per_run` | at most `max_orders_per_run` approved orders |

Sizing: every BUY is capped by all applicable limits; the smallest cap wins and each
cap that lowered the quantity is listed under `reductions`.

## Output

```json
{
  "account_check": {"ok": true, "rule": null, "account_id_last4": "9807"},
  "halt": false,
  "summary": {"proposed": 2, "approved": 1, "rejected": 1, "resized": 1},
  "actions": [
    {"symbol": "US.SPY", "side": "BUY", "qty_proposed": 25, "qty_approved": 21,
     "verdict": "APPROVED", "rule": null, "detail": "resized from 25 to 21",
     "limit_price": 603.2, "sleeve": "core", "reason": "core_trend",
     "notional_approved": 12667.2,
     "reductions": [{"rule": "max_gross_exposure_pct", "from": 25, "to": 21}]},
    {"symbol": "US.AAPL", "side": "BUY", "qty_proposed": 10, "qty_approved": 0,
     "verdict": "REJECTED", "rule": "symbol_not_allowed", "detail": "...",
     "reductions": []}
  ]
}
```

`verdict` is `APPROVED` or `REJECTED`; `rule` is null when approved. When
`halt` is true the runner must liquidate every position outside this skill.

## Guardrails

- **Never places orders** - it only returns verdicts.
- **Identity first**: a wrong account id or name rejects the entire run.
- **Fail closed**: unknown symbols, missing fields, unresolvable day P&L, stale or
  inconsistent account data all reject rather than pass.
- **No state assumption**: the guard works from the moomoo payload alone; the state
  file is best-effort and its absence only lowers the peak to the starting balance.
- Thresholds are read from `config/risk.yaml` and `config/strategy.yaml` (or the
  `references/` copies) - nothing is hard-coded here.
