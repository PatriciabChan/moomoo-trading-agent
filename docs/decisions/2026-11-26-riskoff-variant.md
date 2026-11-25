# Decision: risk-off T-bill sleeve not adopted

- **Date:** 2026-11-26 (SGT)
- **Status:** decided — not adopted
- **Scope:** research only. The frozen core-only strategy, `config/`, the skills and the
  Cloud deployment are unchanged.

## Context

On 25–26 Nov the agent was idle by design: SPY was below its 200-day SMA, so the regime
gate blocked new entries and both core lots had been closed (QQQ 16 Nov, SPY 20 Nov).
The competition account was 100% cash, earning nothing.

With the competition still ahead and a rate environment at 4–5%, one idea was to add a
risk-off sleeve: whenever a core symbol (SPY or QQQ) is below its 200-day SMA, hold that
symbol's 15% allocation in a short-term Treasury bill ETF (BIL) instead of cash. The
question was whether that was justified as a post-freeze change or should be left alone.

Context on the alternative, not a reason for the decision: the moomoo paper account pays
0% on idle cash, so no carry is visible in the competition account. In a real brokerage
account an idle-cash sweep (for example, a money-market fund) could capture similar carry
without a strategy change; that is a separate execution-level choice, not part of this
variant.

## Evidence

`backtest/variant_riskoff.py` reruns the frozen engine (imported, not modified) with the
sleeve added: same signals, 0.05% per side, next-day-open fills, same daily-loss block
and 5% halt, same 20-day post-halt reset. With the sleeve switched off it reproduces the
frozen guard-aware backtest exactly (max daily-equity difference 0.0e+00; 116 vs 116
fills), so every difference below is the sleeve.

BIL data: Yahoo Finance via yfinance, split- and dividend-adjusted (total return),
2015-01-02 → 2026-11-24. BIL has every core session, so no SGOV splice was used. Core
symbols use the frozen moomoo data.

| | Frozen core-only | Core + risk-off |
|---|---|---|
| In-sample 2015-01-01 → 2025-11-23 — CAGR / vol / Sharpe / max DD | 2.2% / 2.8% / 0.77 / −4.0% | 2.2% / 2.8% / 0.78 / −3.9% |
| Out-of-sample 2025-11-24 → 2026-11-24 — CAGR / vol / Sharpe / max DD | 0.9% / 2.8% / 0.32 / −2.1% | 0.9% / 2.8% / 0.32 / −2.1% |
| Whole period — CAGR / vol / Sharpe / max DD | 2.1% / 2.8% / 0.75 / −4.0% | 2.1% / 2.8% / 0.75 / −3.9% |
| Trades (core / BIL), whole period | 58 / 0 | 58 / 57 |
| % time invested / of that in T-bills | 78.6% / 0% | 93.3% / 19.7% |
| Worst 10-day drawdown, whole period | −3.2% | −3.2% |
| Rolling 10-day windows triggering either guard rule | 0.0% | 0.0% |
| End equity, whole period | US$127,850 | US$128,022 (+0.13%) |

Why the effect is negligible:

- The sleeve only pays when the strategy is defensive, and the strategy's defensive years
  were the near-zero-rate years: 233 of 251 sessions in T-bills in 2022 (BIL +1.4%),
  74 sessions in 2016 (BIL +0.1%), 59 sessions in 2020 (BIL +0.4%).
- Rates of 4–5% (2023: +4.9%, 2024: +5.2%, 2025: +4.1%, 2026: +3.2% year-to-date) arrived
  when the strategy was mostly long; only 93 risk-off sessions fell in 2023–2026 combined.
- The extra rotations are not free: 116 BIL fills cost US$953 at 0.05% a side, leaving
  US$180 net sleeve P&L over 59 rotations.
- Most of the sleeve's measured time-in-market gain is not a return gain at all — it is
  exposure to a near-zero-vol asset, which is why volatility and the worst 10-day window
  do not improve.

## Decision

**Not adopted.** The frozen core-only strategy stays unchanged. No config, skill or Cloud
change was made; the research code is kept for reference
(`backtest/variant_riskoff.py`, `reports/variant_riskoff.md`).

## Reasons

1. **Negligible effect.** +0.13% on end equity over the whole period, Sharpe +0.01
   in-sample and unchanged whole-period, max drawdown 0.1 pp better (−4.0% → −3.9%), and
   an out-of-sample year that is identical to the frozen arm. The variant does not earn
   its complexity.
2. **A post-freeze change is not justified by this evidence.** The strategy was frozen
   before the out-of-sample window, and any change now would be made after seeing the
   whole period. A +0.13% result is well inside noise and would not clear any
   pre-registered gate.
3. **The order path is already verified.** The 25 Nov declared execution test placed a
   1-share SPY order (fill 702.075) and the next run closed it on the rule-based exit
   (fill 699.31, reason `exit_ma200`). The broker integration, guard and exit logic that
   matter for the competition are proven; a second symbol and a new order path would add
   failure modes for no measured return.
4. **Deployment would require changing two live risk limits.** Both are values in
   `config/risk.yaml`:
   - `allowed_symbols` (line 9) lists `US.SPY, US.QQQ, US.IWM, US.XLK, US.XLF, US.XLV`.
     `US.BIL` is absent, so the guard rejects every BIL order with `symbol_not_allowed`.
   - `max_position_pct` (line 4, `0.15`) is a per-symbol cap. With both core symbols
     risk-off, the BIL position would be ~30% of net, so the guard cuts the second lot to
     whatever room the 15% cap leaves — normally zero shares, which is a rejection ("no
     room: max_position_pct allows 0 shares") — unless the cap is raised or the sleeve
     gets its own cap.
   Separately, the `duplicate_open_order` check (`skills/risk-guard/scripts/guard.py:614`)
   rejects a second open BUY for the same symbol, so the two lots would have to be sent as
   one order — but a single 30% order still breaches `max_position_pct`. Changing two live
   risk limits for a +0.13% backtest effect is not warranted.

## Revisiting

Reopen this after the competition, and only with a **forward-looking rate assumption**
(e.g. an assumed T-bill path for the remaining horizon), not the 2015–2026 realised
history — that history is precisely the sample in which the sleeve looks worthless
because the defensive years had no yield. A test worth running then would compare three
options: frozen cash, an idle-cash sweep, and a sleeve over the whole balance rather than
just the strategy's 15% allocations.

## Evidence

- `reports/variant_riskoff.md` — full results, forward projections, limitations
- `reports/variant_riskoff.png` — equity and drawdown, T-bill periods shaded
- `backtest/variant_riskoff.py` — the analysis (imports `backtest.py`, does not modify it)
- `data/variant/BIL_yfinance_adjusted.csv` — BIL cache, adjusted, aligned to the core calendar
- `logs/decisions.md` — 25 Nov execution test and rule-based exit lines

---

**Corrected 26 Nov (SGT).** Two of the original reasons were written loosely and are
corrected above. (1) "Loosening three guard rules" was wrong: only two `config/risk.yaml`
values would change — `allowed_symbols` (adding `US.BIL`) and `max_position_pct` (0.15,
a per-symbol cap that cuts or rejects the second lot) — while `duplicate_open_order`
concerns how the two lots are submitted, not another limit. (2) The idle-cash sweep was
listed as a reason for rejection; it is now context, because the paper account pays 0% on
cash while a real brokerage sweep is a separate execution choice. The decision is
unchanged: not adopted.
