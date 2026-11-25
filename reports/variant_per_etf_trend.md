# Pre-registered variant: test results

**Outcome: REJECT** — 2 of 5 pre-registered marks fail (Out-of-sample Sharpe 0.54 vs > 0.70; Rolling 10-day windows with drawdown halt 3.02% vs < 1%).

Pre-registration: `docs/decisions/2026-11-26-per-etf-trend-prereg.md (commit 1be9324)`. This test applies that document mechanically; no
parameter was changed before or after seeing the results.

## Method and fidelity

- The frozen engine (`backtest/backtest.py`) is imported, not modified: same
  `data/raw` bars through 2026-11-24, 0.05% per side, next-day-open fills,
  integer shares, 0% cash yield, guard evaluated at the close and effective next
  session (1.5% daily-loss block, 5% drawdown halt with a 20-day reset).
- **Engine self-check before the variant ran:** with the variant switched off, the copy
  reproduced the frozen guarded core-only backtest with max equity difference
  0.0e+00 over 2,992 sessions and identical fills
  (116 rows). The published core-only figures also reproduce exactly:
  2.2% CAGR / 0.77 Sharpe / -4.0% max DD / 53 trades in-sample and 0.9% / 0.32% / -2.1% /
  5 out-of-sample.
- Interpretation choices agreed before running: when one session's eligible entries
  exceed the 60% gross cap they are scaled pro rata to the headroom, and if close-marked
  gross later drifts above 60% existing positions are trimmed at the next open back to
  the cap (no other rebalancing); "trades" means closed round-trips (SELL fills), the
  report's convention. Exact close == SMA never occurs in the sample, so "<" vs "<="
  cannot matter. Gross trims are cap enforcement rather than the daily-loss rule, so a
  trim can still reduce positions on a day when new entries are blocked; the daily-loss
  rule itself never sells.
- Universe is the existing `allowed_symbols` (US.SPY, US.QQQ, US.IWM, US.XLK, US.XLF,
  US.XLV); no ticker was added and the tactical sleeve stays disabled.

## Results

Frozen = core-only SPY/QQQ with the SPY regime gate; Variant = per-ETF trend, no
regime gate, 60% cap. IS 2015-01-01 → 2025-11-23, OOS 2025-11-24 → 2026-11-24,
whole period IS start → data end.

| Metric | Frozen IS | Frozen OOS | Frozen whole | Variant IS | Variant OOS | Variant whole |
|---|---|---|---|---|---|---|
| CAGR | 2.2% | 0.9% | 2.1% | 2.4% | 3.7% | 2.6% |
| Volatility (ann.) | 2.8% | 2.8% | 2.8% | 5.6% | 7.1% | 5.8% |
| Sharpe | 0.77 | 0.32 | 0.75 | 0.44 | 0.54 | 0.46 |
| Max drawdown | -4.0% | -2.1% | -4.0% | -13.0% | -4.5% | -13.0% |
| Trades (closed round-trips) | 53 | 5 | 58 | 236 | 23 | 259 |
| % time invested | 77.2% | 94.0% | 78.6% | 80.9% | 99.6% | 82.5% |
| Average gross exposure | 16.7% | 16.3% | 16.6% | 36.2% | 51.0% | 37.4% |
| Worst 10-day drawdown | -3.2% | -1.4% | -3.2% | -8.6% | -2.6% | -8.6% |
| Windows w/ daily-loss block | 0.0% | 0.0% | 0.0% | 3.8% | 8.2% | 4.2% |
| Windows w/ 5% drawdown halt | 0.0% | 0.0% | 0.0% | 3.3% | 0.0% | 3.0% |

Guard-window rates are computed on each arm's own equity path within the segment;
"trades" counts closed round-trips (partial gross trims excluded).

## Robustness grid

In-sample Sharpe, with whole-period max drawdown in parentheses, variant rules held
fixed except for the two axes:

| SMA window \ vol target | 10% | 12% | 15% |
|---|---|---|---|
| 150 | 0.52 (-11.6%) | 0.58 (-11.7%) | 0.59 (-12.4%) |
| 200 | 0.44 (-12.1%) | 0.44 (-13.0%) | 0.46 (-13.5%) |
| 250 | 0.50 (-10.0%) | 0.58 (-11.3%) | 0.49 (-11.6%) |

Minimum cell: **0.44** in-sample Sharpe (pass mark 3 needs ≥ 0.30).

## Pre-registered pass marks

| # | Check | Threshold | Result | Verdict |
|---|---|---|---|---|
| 1 | Out-of-sample Sharpe | > 0.70 | 0.54 | Fail |
| 2 | Whole-period max drawdown | < 15% | -13.0% | Pass |
| 3 | Robustness grid min in-sample Sharpe | >= 0.30 | 0.44 | Pass |
| 4 | Rolling 10-day windows with drawdown halt | < 1% | 3.02% | Fail |
| 5 | Closed round-trips, whole period | >= 100 | 259 | Pass |

## Friday 27 Nov preview (information only)

From a flat US$100,000 account, using the latest bars in the frozen dataset — the
**2026-11-24 close** (bars for 25–26 Nov are not in `data/raw`; 26 Nov was a
market holiday). The real 22:45 SGT run fetches live bars and may differ.

| Symbol | 24 Nov close | SMA200 | Eligible | Target weight | Limit (+0.10%) | Shares (~) |
|---|---|---|---|---|---|---|
| SPY | 718.78 | 730.62 | no | 0.0% | 719.499 | 0 |
| QQQ | 638.10 | 682.42 | no | 0.0% | 638.738 | 0 |
| IWM | 267.14 | 278.70 | no | 0.0% | 267.407 | 0 |
| XLK | 157.09 | 171.22 | no | 0.0% | 157.247 | 0 |
| XLF | 56.11 | 53.77 | yes | 7.4% | 56.166 | 131 |
| XLV | 184.72 | 160.29 | yes | 7.4% | 184.905 | 39 |

BUY limits follow `config/risk.yaml` (last price +0.10%); shares are indicative and
would be sized from live equity at the open.

## Decision

At least one mark fails, so the rule rejects the variant. The frozen core-only strategy stays in place, `config/` and the skills are unchanged, and this is recorded as the second tested-and-rejected variant (after the risk-off T-bill sleeve). No parameter was changed after seeing these results.
