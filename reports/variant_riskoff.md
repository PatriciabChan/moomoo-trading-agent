# Post-freeze variant under evaluation, not the frozen strategy.

2026-11-26 01:31 SGT / 2026-11-25 12:31 ET · research only · `backtest/variant_riskoff.py` · config, skills and the live
agent are untouched, nothing was uploaded or deployed.

**This is not the frozen strategy.** It is a post-freeze variant evaluated on the same
data, printed for review and not for execution. Every number below comes from the same
frozen core rules; the only change is what happens to a core symbol's 15% allocation
while it is out of the market.

## What the variant does

- Each core symbol (SPY, QQQ) is always in one of three states: flat (no signal yet),
  **core** (the frozen 15%, vol-scaled position) or **risk-off** (its 15% allocation in
  a short-term Treasury bill ETF, BIL).
- Entry and exit signals are the frozen ones: buy with SPY above SMA200 and the symbol
  above its own SMA200; sell at the next open once the close is at or below SMA200.
  The difference is the exit destination: cash in the frozen arm, BIL in this one. The
  BIL buy is queued for the same next open as the core sell, and BIL is sold when the
  symbol re-enters.
- Risk-off buys are subject to the same entry block as core buys (a close at or below
  -1.5% day-over-day), and a 5% drawdown halt flattens
  core and BIL lots alike. Allowing the defensive buy through on a blocked day changes
  nothing here (max equity difference US$0).
- Costs, fills, sizing caps and the 20-trading-day post-halt reset are the guard-aware
  backtest's: 0.05% per side, next-day-open fills, integer shares,
  0.60 gross cap, 100,000 start.

## Data and method

- **Core symbols:** the frozen backtest's own files (`data/raw/SPY.csv`, `QQQ.csv`, moomoo
  daily bars, forward-adjusted) through 2026-11-24. No synthetic data, no re-pull.
- **BIL:** Yahoo Finance via yfinance, **split- and dividend-adjusted (total return)**,
  2015-01-02 to 2026-11-24, cached in `data/variant/BIL_yfinance_adjusted.csv`
  (pulled 2026-11-26; `--refresh-data` re-pulls). BIL's history starts in 2007 and every
  one of the core sessions is present, so **no SGOV splice was needed or used** (SGOV only
  starts 2020-06).
- Because BIL prices are total-return adjusted, the 2015 price level (~72) is lower than
  the tradeable ~91; share counts and fills are therefore return proxies, not broker
  prices. The error from integer shares is well under 0.01% of equity.
- **Self-check:** the same engine with the sleeve switched off reproduces the frozen
  guard-aware backtest exactly (max daily-equity difference 0.0e+00 over 2,992 sessions,
  116 vs 116 fills). Every difference below is the sleeve.
- Segments: in-sample 2015-01-01 → 2025-11-23, out-of-sample 2025-11-24 → 2026-11-24,
  whole period 2015-01-01 → 2026-11-24. Parameters are the frozen ones; nothing was tuned.
- Trades = closed round trips exiting inside the window; worst 10-day drawdown = the
  worst intra-window drawdown over every rolling 10-session window of that segment;
  guard-window columns = share of those windows containing at least one daily-loss block
  day or a drawdown-halt trigger.
- The guard never binds in either arm: daily-loss blocks: base 0, variant 0; halt triggers: base 0, variant 0. Guard-window percentages are
  therefore 0% by construction, not by omission.

## Results

| Arm | Period | CAGR | Ann. vol | Sharpe | Max DD | Trades (core / BIL) | % time invested | % of that in T-bills | Worst 10-day DD | Windows w/ daily-loss block | Windows w/ 5% halt |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Frozen core-only | In-sample 2015-01-01 → 2025-11-23 | 2.2% | 2.8% | 0.77 | -4.0% | 53 / 0 | 77.2% | 0.0% | -3.2% | 0.0% | 0.0% |
| Frozen core-only | Out-of-sample 2025-11-24 → 2026-11-24 | 0.9% | 2.8% | 0.32 | -2.1% | 5 / 0 | 94.0% | 0.0% | -1.4% | 0.0% | 0.0% |
| Frozen core-only | Whole period 2015-01-01 → 2026-11-24 | 2.1% | 2.8% | 0.75 | -4.0% | 58 / 0 | 78.6% | 0.0% | -3.2% | 0.0% | 0.0% |
| Core + risk-off | In-sample 2015-01-01 → 2025-11-23 | 2.2% | 2.8% | 0.78 | -3.9% | 53 / 54 | 92.7% | 20.7% | -3.2% | 0.0% | 0.0% |
| Core + risk-off | Out-of-sample 2025-11-24 → 2026-11-24 | 0.9% | 2.8% | 0.32 | -2.1% | 5 / 3 | 100.0% | 9.1% | -1.4% | 0.0% | 0.0% |
| Core + risk-off | Whole period 2015-01-01 → 2026-11-24 | 2.1% | 2.8% | 0.75 | -3.9% | 58 / 57 | 93.3% | 19.7% | -3.2% | 0.0% | 0.0% |

Notes:

- **In-sample**, the sleeve is close to neutral: CAGR 2.2% → 2.2%
  (+0.0 pp), Sharpe 0.77 → 0.78,
  max drawdown -4.0% → -3.9%, worst 10-day window
  -3.2% → -3.2%. The carry was thin by construction:
  2022: 233 of 251 sessions in T-bills, BIL +1.4%; 2016: 74 of 252 sessions in T-bills, BIL +0.1%; 2020: 59 of 253 sessions in T-bills, BIL +0.4% — the strategy's risk-off years are the near-zero-rate years. Material
  yields only arrived later (2023 +4.9%, 2024 +5.2%, 2025 +4.1%, 2026 +3.2%) and the sleeve held only 93 risk-off sessions
  across 2023-2026 combined.
- **Out-of-sample** is one year of a rising market; both arms are mostly invested and the
  sleeve ran only in the November risk-off week (3 BIL round trips closed), so the arms are
  close: CAGR 0.9% vs 0.9%, Sharpe 0.32 vs 0.32,
  max drawdown -2.1% vs -2.1%. One year is not evidence either way.
- **Whole period** end equity: frozen US$127,850 vs variant US$128,022
  (+172 US$, +0.13%). The sleeve's direct P&L is
  US$180 over 59 risk-off rotations, after its 116 BIL fills
  cost US$953 at 0.05% a side. BIL's annualised volatility of
  daily adjusted returns is 0.26%; the sleeve does not vol-scale it (each lot is a flat 15%).
- Time in T-bills: 18.4% of all sessions, i.e. 19.7% of the
  variant's invested time; the frozen arm is invested 78.6% of the time.

## Last risk-off rotations in the variant

| Date | Side | Symbol | Shares | Price | Reason | Lot for |
|---|---|---|---|---|---|---|
| 2026-11-06 | BUY | BIL | 210 | 91.516 | riskoff_switch | QQQ |
| 2026-11-12 | SELL | BIL | 210 | 91.454 | riskoff_exit | QQQ |
| 2026-11-16 | BUY | BIL | 210 | 91.586 | riskoff_switch | QQQ |
| 2026-11-20 | BUY | BIL | 209 | 91.636 | riskoff_switch | SPY |

## 25 November 2026 (today's session)

Signals come from the 2026-11-24 close; the backtest convention fills at the
2026-11-25 open (Yahoo Finance). The last two columns are today's open and
the latest price (12:31 ET, session still open).

| Symbol | 2026-11-24 close | SMA200 | State after 2026-11-24 | 2026-11-25 open | 2026-11-25 last |
|---|---|---|---|---|---|
| SPY | 718.78 | 730.62 | risk-off | 703.20 | 707.88 |
| QQQ | 638.10 | 682.42 | risk-off | 617.10 | 620.74 |
| BIL | — | — | held for both lots | 91.630 | 91.638 |

**Virtual backtest book:** none — both core symbols were already in their risk-off lots; SPY and QQQ closed below SMA200 on 2026-11-24. Its BIL lots were worth US$38,396 at
the latest price (12:31 ET, session still open); equity was US$128,034. No orders.

**A fresh US$100,000 account running the variant** would instead open two risk-off lots
at the 2026-11-25 open, because both symbols were below SMA200:

BUY BIL 163 sh, limit US$91.72 (~US$14,951), reason `riskoff_entry` for SPY<br>BUY BIL 163 sh, limit US$91.72 (~US$14,951), reason `riskoff_entry` for QQQ — about US$29,901 in total,
a single BIL symbol at 30.0% of equity.

For comparison, the frozen strategy on 25 Nov held no positions — the same signals had
already closed both core lots (QQQ on 2026-11-16, SPY on 2026-11-20) — so the frozen arm placed no strategy order
that day either; the only orders were the declared 1-share SPY order-path tests.

## Friday 27 November 2026, 22:45 SGT (09:45 ET open-execution run)

Prices below are the latest price (12:31 ET, session still open). By Friday, 25 Nov will be the most recent US session
(26 Nov is Thanksgiving) and Friday itself is a half day. The run will use the live price
at 09:45 ET; the table is what that price must beat to change anything.

| Symbol | 2026-11-25 last | SMA200 | Position vs SMA200 | Distance to flip |
|---|---|---|---|---|
| SPY | 707.88 | 730.73 | -3.13% | 3.23% up |
| QQQ | 620.74 | 682.48 | -9.05% | 9.95% up |
| BIL | 91.638 | — | — | — |

Regime (SPY vs SMA200): **off**. With these prices:

- **Virtual book:** none — both symbols are still below SMA200 (SPY +3.23%, QQQ +9.95% needed to flip), so both BIL lots stay put.
- **Live paper account (flat, net assets US$99,995 at 12:00 ET):** BUY BIL 163 sh, limit US$91.73 (~US$14,952), reason `riskoff_entry`<br>BUY BIL 163 sh, limit US$91.73 (~US$14,952), reason `riskoff_entry` —
  the variant's first risk-off allocation, two 15% BIL lots (hypothetical: the live account
  runs the frozen strategy, not this variant).

If either symbol gapped above its SMA200 *and* SPY were above its own SMA200, the variant
would instead sell that BIL lot and buy the core ETF at 15% of equity (vol-scaled), in the
same next-open batch.

## What deployment would require (not done)

- `config/risk.yaml` `allowed_symbols` has no BIL; the guard would reject every BIL order
  with `symbol_not_allowed`.
- `max_position_pct: 0.15` caps a single symbol at 15%; two 15% lots in one BIL position
  would sit at ~30% and be resized/rejected, and a second same-symbol BUY in one run trips
  `duplicate_open_order`.
- The frozen acceptance gates (OOS Sharpe) were measured on the frozen strategy; this
  variant has not passed any pre-registered gate and its OOS window is one year.

No config, skill or Cloud change was made for this report.

## Limitations

- BIL is modelled with total-return adjusted prices; its adjusted history will shift on
  future distributions, like the frozen moomoo QFQ data. Only one T-bill fund and one
  splice-free history were available, so no robustness check across cash proxies.
- Both arms assume 0% interest on the unallocated ~70% of cash. The sleeve collects T-bill
  yield only on the strategy's own 15% allocations; a real account could sweep all idle
  cash instead, which would capture the same carry without the variant.
- The extra rotations cost 0.05% per side; in choppy years (2015-16,
  2018, 2022) the sleeve's benefit is the T-bill yield minus those costs.
- One-year OOS and a single market regime for the forward projections; the 25 Nov and
  Friday figures use Yahoo Finance prices for illustration and are not live quotes. Their
  SMA200s are computed on that Yahoo series, so they differ by a few cents from the
  frozen moomoo-based values (SPY 730.73 vs 730.62 on 2026-11-24), without changing any
  state.

## Files

- `backtest/variant_riskoff.py` — this analysis (imports `backtest.py`, does not modify it).
- `data/variant/BIL_yfinance_adjusted.csv` — BIL cache, adjusted, aligned to the core
  calendar (pull date noted above).
- `reports/variant_riskoff.md` / `reports/variant_riskoff.png` — this report and the chart.
