---
name: risk-guard
description: Gate proposed trades against every limit in config/risk.yaml - competition account identity, position and gross exposure caps, per-trade risk, daily-loss entry block, drawdown halt, symbol whitelist, trading-hour windows, limit-orders-only, max orders per run, and no shorting or options. Use immediately before any order is placed. Returns APPROVED or REJECTED per action with the rule that fired and any size reductions; never places orders.
version: 0.1.0
---

# Risk guard

The mandatory gate between a `strategy-signals` proposal and an order. It is
**fail-closed**: missing or malformed account data rejects every action it cannot
vouch for, and when day P&L is unavailable or a loss limit fires, new entries are
rejected while reducing exits stay allowed.

## Inputs

1. `proposals.json` from `strategy-signals`.
2. `account.json`, freshly pulled from moomoo (sim account 5829807). Positions and
   open orders must be present; the numbers may come either at the top level or in a
   raw `moomoo.cash_info` payload copied from `sim_trade_cash_info`:

   ```json
   {
     "account_id": "5829807",
     "account_name": "Moomoo x Qoder AI Paper Trading Agent Challenge",
     "prev_close_net_assets": 99000.0,
     "prev_close_basis": "session_close",
     "positions": {"US.SPY": {"qty": 21, "market_value": 12667.2, "sleeve": "core",
                              "entry_date": "2026-10-02", "entry_price": 655.1}},
     "open_orders": [{"symbol": "US.QQQ", "side": "BUY", "qty": 5, "limit_price": 601.4}],
     "moomoo": {
       "cash_info": {"balance": 87332.8, "total_asset": 100000.0,
                     "long_mv": 12667.2, "realized_profit": null, "unrealized_profit": null}
     }
   }
   ```

   Optionally include the session calendar from `quote_trading_days` as
   `"trading_days": [{"time": "2026-11-27", "trade_date_type": "MORNING"}, ...]`
   (the tool's `data.trading_days` array, or plain `YYYY-MM-DD` strings; a raw
   `quote_trading_days` envelope under `moomoo` also works). It is used only to date a
   pending halt-flattening exit; without it the guard assumes the next weekday and says
   the date was not checked against holidays.

   **What counts as an open order.** An `open_orders` entry is a
   `sim_trade_history_order_list` row with `cum_qty < qty` and a non-terminal status,
   carrying `symbol`, `side`, `qty` and `limit_price`. Status 4 (filled) is the only
   terminal value in this account's saved records, and both live orders (3311558,
   3311719) ended there; treat an unrecognised status as still working, so the
   duplicate check fails closed rather than letting a second order through.

   `day_pnl` is **not an input**: the guard computes it itself, so every run uses the
   same formula. `peak_equity` does not have to be supplied either:

   | Field | Resolution order | If unresolved |
   |---|---|---|
   | `net_assets` | `account.net_assets` → `moomoo.cash_info.total_asset` | reject all: `account_state_invalid` |
   | `cash` | `account.cash` → `moomoo.cash_info.balance` | reject all: `account_state_invalid` |
   | `day_pnl` | the positions/deals/quotes calculation below (commissions included); cross-checked only against a previous close labelled `session_close` (or a `nav_history` row): when the two differ by more than $1 the lower figure wins and both are logged in `run.day_pnl_crosscheck` | reject BUYs: `day_pnl_unavailable` (reducing SELLs still allowed) |
   | `peak_equity` | `max(strategy.backtest.start_equity, net_assets)`, raised to the recorded peak in `<logs>/guard_state.json` when that file exists and belongs to this account | net assets missing |

   **A previous close must say what it is.** `account.prev_close_net_assets` /
   `prev_close_total_asset` is treated as a **session close** only when
   `account.prev_close_basis` is `"session_close"`; a `nav_history` row dated before
   today is a session close by construction. Any other scalar prev close is a
   **baseline** (typically the US$100,000 starting balance): the difference is
   reported as `run.loss_since_start` (mirrored in `inputs.loss_since_start`) and
   **no gate uses it**, because it measures loss since the start, not today's P&L.
   Cloud runs have no session-close source today, so the release behaviour is
   `day_pnl` from the calculation only (`run.day_pnl_basis: "today_marks_only"`),
   with `loss_since_start` informational.

   A supplied `account.day_pnl` / `day_pnl_pct` is **ignored** and noted in
   `run.warnings`: accepting a caller's figure is what let two runs on 25 Nov 2026
   report −2.77 and −4.76 for the same day. The guard's own figure includes commission
   and is cross-checked, so it does not depend on the caller's arithmetic.

   Verified against the live competition account on 2026-11-25:
   `sim_trade_cash_info` returns only `balance, hold, long_mv, max_power_long, mv,
   realized_profit, short_mv, total_asset, unrealized_profit` - there is **no day-P&L
   field and no NAV-history API** (both P&L fields come back `null`). `account_funds`
   refuses the competition sim account ("MCP authorization is required"), and the
   remote MCP now answers a headless PAT with OAuth 409. So the agent must supply
   positions, quotes and today's deals (commission is not available, so deals carry
   none and land in `commissions.missing`). A previous-close total asset helps only
   when it is labelled `prev_close_basis: "session_close"`, and no such source exists
   in cloud runs today. Without the calculation inputs the guard returns
   `day_pnl_unavailable` naming exactly what is missing and rejects every BUY
   (reducing SELLs still pass). It never guesses, and it never proceeds with a new
   entry without a daily-loss check.

   **Peak persistence is not proven.** The guard writes
   `<logs>/guard_state.json` (or `--state PATH`) after every successful check,
   but scheduled Cloud Agent runs start in a fresh session and their local files are
   not assumed to survive to the next run. Until a state store is proven to persist,
   treat the peak floor as the **starting balance (US$100,000)**: a drawdown halt
   compares today's net assets against $100,000, so it only fires below $95,000
   regardless of how high equity previously ran. Any peak beyond the starting balance
   is a bonus that exists only when the state file survives.

### Day P&L calculation (single formula) and total-asset cross-check

The guard computes today's P&L from the raw moomoo inputs in `account.json`
(US/Eastern trading date):

```json
"moomoo": {
  "positions": [{"symbol": "US.SPY", "qty": 12}],
  "quotes": {"US.SPY": {"last_price": 718.0, "prev_close": 715.0}},
  "deals_today": [
    {"symbol": "US.SPY", "side": "BUY",  "qty": 2, "price": 716.5, "commission": 0.99},
    {"symbol": "US.SPY", "side": "SELL", "qty": 4, "price": 719.0,
     "cost_basis": 712.5, "commission": 0.99}
  ]
}
```

```
day_pnl = held_since_yesterday × (last_price − prev_close)
        + bought_today_still_held × (last_price − today's average fill)
        + Σ today's sells (fill_price − cost_basis) × qty
        − Σ commissions on today's deals
```

- `held_since_yesterday` defaults to `current qty − today's bought qty`; an explicit
  `moomoo.held_since_yesterday: {"US.SPY": n}` overrides it (clamped to the holding).
- Overnight and intraday unrealised parts use the quote's `last_price` (aliases
  `current_price`, `last`, `price`) and `prev_close` (aliases `last_close`,
  `prev_close_price`, `previous_close`). `cost_basis` aliases: `cost_price`,
  `avg_cost`, `cost`. Commission aliases: `commission`, `fee`, `fees`, `total_fee`,
  `commission_amount`, `total_commission`.
- **Commission is not returned by moomoo.** `sim_trade_history_order_list` has no
  commission field, so deals built from it count as zero commission and are listed in
  `detail.commissions.missing`; day P&L then excludes roughly $1 per fill. Supply a
  per-deal `commission` when you have one; a session-close cross-check also catches
  the gap, because the total-asset move includes it.
- **Where the raw inputs come from.** `sim_trade_cash_info` → `moomoo.cash_info`;
  `sim_trade_position_list` → `moomoo.positions` (keep `cost_price`; a zero-qty
  residue row is allowed and carries no usable cost); `quote_stock_quote` →
  `moomoo.quotes` `last_price` + `prev_close`; today's deals from
  `sim_trade_history_order_list` → `moomoo.deals_today`: every row with `cum_qty > 0`
  whose `create_time` (epoch microseconds, converted to America/New_York) falls on
  today's US trading date, **any status** - a filled order is `status 4`, a partial
  fill still has `cum_qty < qty`; there is no status filter and no hard-coded 4.
  Fields: `symbol`, `side`, `qty` = `cum_qty`, `price` = `avg_fill_price`,
  `create_time`.
- **A SELL's `cost_basis`, in order.** (1) Today's buy-weighted `avg_fill_price` for
  the same symbol and matched quantity, when the symbol was bought today; (2) else the
  position's `cost_price`, when above 0 - this includes a zero-qty residue row if it
  still carries a cost; (3) else omit `cost_basis`, and the guard fails closed:
  `day_pnl_unavailable`, every BUY rejected, reducing SELLs still allowed. Never
  substitute 0: a zero basis turns the whole fill into profit. 25 Nov is the reference
  case - buy 1 @ 702.075, sell 1 @ 699.31, and the position row afterwards is
  `qty 0 / cost_price 0`, so only the same-day buy provides a basis.
- **Cross-check.** When a previous close is labelled `session_close` (or comes from a
  `nav_history` row dated before today), the guard also computes
  `net_assets − previous close total assets`. If
  the two differ by more than **$1**, the **lower** figure is used and both are
  recorded in `run.day_pnl_crosscheck` (and a warning names the difference); within
  $1 the calculation is kept. The asset move includes commissions even when the deals
  do not report them, so a missing commission field cannot make the loss look smaller.
- A deal without a commission field counts as zero and is listed in
  `day_pnl_detail.commissions.missing`; a session-close cross-check corrects it when
  one exists, and otherwise it is the only signal that commission is missing.
- **No positions and no deals today** → `day_pnl = 0`, source `no_exposure_today`.
- **Any quote, prev close, fill price or cost basis missing, and no session-close
  cross-check figure** → `day_pnl_unavailable`, with the detail naming each missing
  piece (e.g. `quote for US.SPY (last_price and prev_close)`); every BUY is rejected,
  reducing SELLs still pass.
- The source is recorded as `day_pnl_source` (e.g. `positions_reconstruction`,
  `no_exposure_today`, or `total_asset: moomoo.cash_info.total_asset - account.prev_close_net_assets`) in the
  verdict and in every decision-logger line, with `run.day_pnl_basis` /
  `run.loss_since_start` alongside it (the logger copies the basis into each jsonl
  record), the per-symbol breakdown in `run.day_pnl_detail` / `inputs.day_pnl_detail`
  and the two compared figures in `run.day_pnl_crosscheck`.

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
| 0 | `day_pnl_unavailable` | day P&L resolved (calculation, or a session-close cross-check); else reject every BUY, naming the missing input - reducing SELLs still pass |
| 0 | `drawdown_halt` | net assets ≤ −`max_drawdown_pct` below peak: `halt: true`, reject every BUY; reducing SELLs are approved inside the regular session so positions can be flattened (see `market_closed`) |
| 1 | `limit_only` | `order_type` LIMIT and a positive `limit_price` on every action |
| 2 | `symbol_not_allowed` | symbol ∈ `allowed_symbols` |
| 3 | `options_not_allowed` | option-style symbols refused (`allow_options: false`) |
| 4 | `no_short` | a SELL larger than the held quantity is rejected, never resized; shorting refused |
| 5 | `time_window` | not in the first `no_trade_first_minutes` or last `no_trade_last_minutes` of the 09:30–16:00 ET session, weekdays only (no holiday calendar); a halt flattening SELL may waive these session-edge buffers only |
| 5 | `market_closed` | a halt flattening SELL outside 09:30–16:00 ET (weekend, pre-market or after-hours) is rejected and marked pending for the next regular session: the next date in `trading_days` when the agent supplied the `quote_trading_days` calendar, otherwise the next weekday labelled "not checked against holidays" |
| 6 | `duplicate_open_order` | no existing open order on the same symbol and side |
| 7 | `daily_loss_block` | day P&L ≤ −`max_daily_loss_pct` of net assets blocks BUYs only |
| 8 | `max_positions` | held + pending + newly approved symbols ≤ `max_positions` |
| 9 | `max_position_pct` | per-symbol value ≤ `max_position_pct` (core) or the stricter `tactical.max_position_weight` (tactical), open orders included |
| 10 | `max_gross_exposure_pct` | projected gross (positions + open buys + approvals) ≤ `max_gross_exposure_pct` (capped further by `portfolio.max_gross_exposure` in strategy.yaml) |
| 11 | `risk_per_trade_pct` | qty × (limit − stop) ≤ `risk_per_trade_pct` × net assets when a stop is proposed |
| 12 | `insufficient_cash` | cumulative approved notional ≤ cash minus open-order reservations |
| 13 | `max_orders_per_run` | at most `max_orders_per_run` approved orders |

**Exits are never locked out.** When day P&L is unavailable, the daily-loss block is
active, or a drawdown halt has fired, only BUYs are rejected. A SELL is approved only
if it reduces an existing position (qty ≤ held, same account) and passes the checks it
can still satisfy: account identity, whitelist, LIMIT, duplicate open order and max
orders per run. During a halt only the session-edge buffers are waived, so a flattening
SELL is allowed at 09:35 or 15:55 but not before 09:30, after 16:00 or at the weekend:
there it is rejected `market_closed` with `pending: true`, `pending_for: <date>` and
`pending_for_basis` for the runner to place then. The date comes from the supplied
`trading_days` calendar (`pending_for_basis: "quote_trading_days"`) when the agent passes
one; without it the guard uses the next weekday and says so
(`"next weekday (not checked against holidays)"`). The verdict `detail` records
the rule that applied, e.g. `reducing exit allowed while day P&L is unavailable` or
`flattening exit allowed during drawdown halt; no-trade window waived for halt
flattening`. An oversized SELL is rejected with `no_short`, never resized.

Sizing: every BUY is capped by all applicable limits; the smallest cap wins and each
cap that lowered the quantity is listed under `reductions`.

## Output

```json
{
  "account_check": {"ok": true, "rule": null, "day_pnl_available": true,
                    "halting": false, "account_id_last4": "9807"},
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

`verdict` is `APPROVED` or `REJECTED`; `rule` is null when approved. Every run also
carries `run.day_pnl_basis` (`session_close`, `today_marks_only`, or null) and
`run.loss_since_start` (a baseline delta, never gated), mirrored under `inputs`. When
`halt` is true, flatten at once: reducing SELLs are approved inside the regular session
(session-edge buffers waived); outside it the rejection carries `rule: "market_closed"`,
`pending: true`, `pending_for` and `pending_for_basis` (calendar-checked or next weekday),
and the runner places those flattening SELLs when that session opens. Any position the guard cannot approve
must be liquidated by the runner.

## Guardrails

- **Never places orders** - it only returns verdicts.
- **Identity first**: a wrong account id or name rejects the entire run.
- **Fail closed**: unknown symbols, missing account fields and stale or inconsistent
  account data reject; an unresolvable day P&L rejects every BUY and allows only
  reducing exits. A baseline figure never passes for day P&L.
- **No state assumption**: the guard works from the moomoo payload alone; the state
  file is best-effort and its absence only lowers the peak to the starting balance.
- Thresholds are read from `config/risk.yaml` and `config/strategy.yaml` (or the
  `references/` copies) - nothing is hard-coded here.
