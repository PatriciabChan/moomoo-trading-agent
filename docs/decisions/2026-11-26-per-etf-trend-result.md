# Decision: per-ETF trend variant rejected

- **Date:** 2026-11-26 (SGT)
- **Status:** decided — rejected under the pre-registered rule
- **Scope:** research only. `config/`, the skills and the Cloud deployment are unchanged;
  the Friday 27 Nov 22:45 SGT run and later schedules execute the frozen core-only strategy.
- **Pre-registration:** [2026-11-26-per-etf-trend-prereg.md](2026-11-26-per-etf-trend-prereg.md)
  (commit `1be9324`)
- **Test:** [reports/variant_per_etf_trend.md](../../reports/variant_per_etf_trend.md)
  (commit `23e5c67`), engine [backtest/variant_per_etf_trend.py](../../backtest/variant_per_etf_trend.py)

## Result

REJECTED — 2 of 5 pre-registered marks fail. The variant held any of the six allowed
symbols while its own close was above its SMA200 (15% × min(1, 12% / 20-day vol), 60%
gross cap with pro-rata entry scaling and trims on drift, no market-wide regime gate),
with the same costs, next-day-open fills and guard rules as the frozen strategy.

## Pass marks

| # | Check | Threshold | Result | Verdict |
|---|---|---|---|---|
| 1 | Out-of-sample Sharpe | > 0.70 | 0.54 | Fail |
| 2 | Whole-period max drawdown | < 15% | −13.0% | Pass |
| 3 | Robustness grid min in-sample Sharpe | ≥ 0.30 | 0.44 | Pass |
| 4 | Rolling 10-day windows with drawdown halt | < 1% | 3.02% | Fail |
| 5 | Closed round-trips, whole period | ≥ 100 | 259 | Pass |

## Key comparison

| Metric | Per-ETF trend | Frozen core-only |
|---|---|---|
| Out-of-sample Sharpe | 0.54 (needs > 0.70) | 0.32 |
| Rolling 10-day windows with the 5% halt | 3.02% (needs < 1%) | 0.0% |
| Whole-period max drawdown | −13.0% | −4.0% |

Supporting figures: in-sample Sharpe 0.44 vs 0.77; whole-period CAGR 2.6% vs 2.1%;
average gross exposure 37.4% vs 16.6%; closed round-trips 259 vs 58; robustness-grid
minimum in-sample Sharpe 0.44 vs the 0.30 floor.

## Why it failed

Spreading the trend filter across six ETFs lifted average gross exposure from 16.6% to
37.4% and max drawdown from −4.0% to −13.0%, and pushed the 5% halt into 3.0% of rolling
10-day windows, without lifting out-of-sample risk-adjusted return (0.54, still under the
0.70 gate). The diversification was not free.

## Process note

The engine first reproduced the frozen guarded core-only backtest bit for bit (max
equity difference 0.0 over 2,992 sessions, identical fills, all published figures
reproduced), then applied the pre-registered rules mechanically. The two clarifications
(pro-rata scaling and trims; trades = closed round-trips) were answered before the run
but committed with the results; the addendum in the pre-registration records that.

## What happens now

- The frozen core-only strategy stays; no parameter was changed after seeing the results.
- This is recorded as the second tested-and-rejected variant, after the risk-off T-bill
  sleeve ([2026-11-26-riskoff-variant.md](2026-11-26-riskoff-variant.md)).
- Any re-test of this idea would need a new pre-registration.
