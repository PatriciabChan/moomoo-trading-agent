# Decision: per-ETF trend variant — pre-registered, untested

## Status
Pre-registered, untested. Written before any backtest of this variant.

## Context
- Frozen strategy: core-only, SPY/QQQ above their 200-day SMA, 15% each, volatility-scaled (12% target).
- On 25 Nov 2026 the agent stayed in cash: SPY −4.65% and QQQ −10.76% below SMA200. XLF and XLV were above their SMA200 at the 22:45 SGT run. Disclosure: this was seen before designing the variant, so there is a selection-bias risk. Mitigations: universe fixed to the existing allowed_symbols (no tickers added), pass marks identical to the original pre-registration, and this record committed before any test.

## Variant rules (v2-candidate "per-ETF trend")
- Universe: allowed_symbols from config/risk.yaml, unchanged: US.SPY, US.QQQ, US.IWM, US.XLK, US.XLF, US.XLV.
- Entry: a symbol is held when its daily close > its 200-day SMA (signal on close, fill next open). No market-wide regime filter.
- Exit: close < its 200-day SMA (exit_ma200), fill next open.
- Size per symbol: 15% × min(1, 12% / 20-day annualised volatility), as in the frozen core sleeve.
- Gross cap: 60% (config/risk.yaml). If eligible positions exceed it, scale all new entries proportionally; no rebalancing of existing positions except when the cap is breached.
- Tactical sleeve: stays disabled.
- All risk-guard rules unchanged: 1.5% daily-loss block on new entries, 5% drawdown halt (reset mode for backtest), LIMIT orders, max 6 positions, max 15% per position.
- Costs 0.05% per side; same data, periods and engine as backtest/backtest.py (in-sample 2015-01-01 → 2025-11-23, out-of-sample 2025-11-24 → 2026-11-24).

## Pass marks (all must pass; same as the original pre-registration)
1. Out-of-sample Sharpe > 0.70
2. Whole-period max drawdown < 15%
3. Robustness grid (SMA 150/200/250 × vol target 10/12/15%): minimum in-sample Sharpe ≥ 0.30
4. Rolling 10-day windows (whole period): drawdown halt triggered in < 1% of windows
5. At least 100 trades over the whole period

## Decision rule
- All pass → adopt as strategy v2: version bump, release through the normal path (re-zip, upload, pin, dry run), CHANGELOG entry, deck and lessons-learned updated.
- Any fail → reject; keep frozen core-only; record as the second tested-and-rejected variant.
- No parameter changes after seeing results. Any re-test would need a new pre-registration.

## Addendum — clarifications (recorded after the test)

Two rules were clarified before the variant was run:

1. **Gross cap.** When one session's eligible entries exceed the 60% cap, scale that day's entries pro rata to the remaining headroom; if close-marked gross later drifts above 60%, trim existing positions at the next open back to the cap (no other rebalancing).
2. **Trade count.** "At least 100 trades" counts closed round-trips (a SELL fill); partial gross trims are excluded from that count but are included in costs and P&L.

Both clarifications were answered at ~02:51 SGT, before the variant was run, but were committed together with the results in 23e5c67 rather than separately beforehand.
