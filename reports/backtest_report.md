# Backtest report

Core-trend + tactical-dip strategy on SPY, QQQ, IWM, XLK, XLF, XLV. Daily bars,
forward-adjusted (moomoo), 2015-01-02 to 2026-11-24.

## Method

- Signals on day-close; all fills at the next day's open. Stops are the only intraday fill.
- Costs: 0.05% per side on notional (commission + slippage).
- Starting equity US$100,000, cash earns 0%. Long-only, integer shares.
- Core: SPY/QQQ held while close > SMA200; entry notional
  15% of equity scaled by min(1, 12%/realised 20d vol).
- Tactical (tested, then dropped per the acceptance rule): buy when close > SMA200
  and RSI(2) < 10; risk 0.50%
  of equity to a 2.0xATR stop, max 10% per position.
  Exits: close > SMA5, or RSI(2) > 70, or 5 sessions held, or stop.
- Portfolio: <=6 positions, <=60% gross,
  no new buys while SPY < SMA200.
- Parameters are identical in-sample and out-of-sample; OOS was not used to tune anything.
- Trade stats count closed round-trips exiting inside the window; open trades at the end
  are marked to market but excluded from win/loss stats. Avg hold days pools core and
  tactical trades.

## Acceptance checks (pre-registered)

| Check | Pass mark | Result | Verdict | Action taken |
|---|---|---|---|---|
| Out-of-sample Sharpe | > 0.70 | 0.52 | Fail | Dropped tactical sleeve; config now core-only |
| Max drawdown (whole period) | < 15% | -6.5% | Pass | n/a |
| Robustness grid min Sharpe | >= 0.30 | 0.53 | Pass | n/a |
| Tactical trades | >= 100 | 363 | Pass | n/a |
| Look-ahead audit | none found | none found | Pass | n/a |

The tactical sleeve failed the OOS Sharpe gate, so `config/strategy.yaml` now runs with
`tactical.enabled: false`. The decision was mechanical; nothing was re-tuned on the
out-of-sample data afterwards.

## Tested configuration: core + tactical

| Metric | In-sample 2015-01-01 to 2025-11-23 | Out-of-sample 2025-11-24 to 2026-11-24 | SPY buy & hold 2015-01-01 to 2026-11-24 |
|---|---|---|---|
| CAGR | 2.4% | 2.0% | 12.9% |
| Ann. vol | 3.9% | 3.8% | 17.6% |
| Sharpe | 0.63 | 0.52 | 0.78 |
| Sortino | 0.85 | 0.73 | 1.10 |
| Max drawdown | -6.5% | -3.3% | -33.7% |
| Calmar | 0.37 | 0.59 | 0.38 |
| Win rate | 57.0% | 72.5% | 100.0% |
| Avg win $ | 286 | 270 | 320,081 |
| Avg loss $ | -213 | -295 | — |
| Trades | 370 | 51 | 1 |
| Avg hold days | 12.8 | 16.9 | 2,991.0 |
| % time invested | 77.2% | 94.0% | 100.0% |

## Configured strategy: core only

Produced after the acceptance decision; shown for the record, not used to tune.

| Metric | In-sample 2015-01-01 to 2025-11-23 | Out-of-sample 2025-11-24 to 2026-11-24 | SPY buy & hold 2015-01-01 to 2026-11-24 |
|---|---|---|---|
| CAGR | 2.2% | 0.9% | 12.9% |
| Ann. vol | 2.8% | 2.8% | 17.6% |
| Sharpe | 0.77 | 0.32 | 0.78 |
| Sortino | 1.05 | 0.43 | 1.10 |
| Max drawdown | -4.0% | -2.1% | -33.7% |
| Calmar | 0.55 | 0.41 | 0.38 |
| Win rate | 26.4% | 80.0% | 100.0% |
| Avg win $ | 2,272 | 1,049 | 320,081 |
| Avg loss $ | -207 | -90 | — |
| Trades | 53 | 5 | 1 |
| Avg hold days | 72.8 | 147.2 | 2,991.0 |
| % time invested | 77.2% | 94.0% | 100.0% |

The mechanical switch raised in-sample Sharpe to 0.77 but the
one-year OOS Sharpe fell to 0.32 on only 5
closed core round-trips — too few OOS trades to read as evidence either way, but it means
the pre-registered remedy has not been validated out of sample.

## Risk-guard rules (config/risk.yaml)

Evaluated at each close, effective next session:

- A close at or below -1.5% day-over-day blocks all new
  entries for the next session. Existing positions are not sold by this rule.
- Equity at or below -5% relative to its running peak
  sells everything at the next open and halts.

| Mode | Behavior |
|---|---|
| As configured | Permanent halt after the first trigger; metrics are up to the trigger date |
| With reset | Stay in cash 20 trading days, reset the peak, then resume; full-period metrics |

| Metric | No guard | Guard: permanent halt | Guard: 20-day reset |
|---|---|---|---|
| CAGR | 2.1% | 2.1% | 2.1% |
| Ann. vol | 2.8% | 2.8% | 2.8% |
| Sharpe | 0.75 | 0.75 | 0.75 |
| Sortino | 1.01 | 1.01 | 1.01 |
| Max drawdown | -4.0% | -4.0% | -4.0% |
| Calmar | 0.52 | 0.52 | 0.52 |
| Win rate | 31.0% | 31.0% | 31.0% |
| Avg win $ | 2,000 | 2,000 | 2,000 |
| Avg loss $ | -204 | -204 | -204 |
| Trades | 58 | 58 | 58 |
| Avg hold days | 79.2 | 79.2 | 79.2 |
| % time invested | 78.6% | 78.6% | 78.6% |

- **Permanent halt** first trigger: never triggered (max drawdown -4.0% vs -5% limit)
- **Reset mode** triggers: none
- **Daily-loss entry blocks**: 0 sessions in the whole sample

## Competition-horizon risk (core-only, guard with 20-day reset)

Worst drawdown inside every rolling 10-trading-day window (2,983 windows):

| Statistic | Worst 10-day drawdown |
|---|---|
| Median | -0.3% |
| 95th percentile | 0.0% |
| 99th percentile | 0.0% |
| Max | -3.2% |

533 of the 2,983 windows (17.9%) contain no
intra-window decline - the account is in cash or the equity path only rises - so they enter
the distribution as 0.0% and pin the upper percentiles there. Across the 2,450
windows that do decline, the 95th percentile is -0.04% and the 99th
-0.01%. The worst window is -3.2%
(2020-02-19 to 2020-03-03, the COVID selloff).

- Windows where the 1.5% daily-loss rule fires at least once: 0.0%
- Windows where the 5% drawdown halt fires: 0.0%
- Neither rule ever binds: the worst single-day equity loss in 12 years is -1.05%
  (2016-06-24, Brexit) and the worst drawdown is -4.0%.

Gross exposure averages 16.6% and peaks at 31.7%
(2 x 15% entries drifting with price, since core positions are not rebalanced), so at full
exposure a -1.5% equity day needs roughly a 5% one-day drop in the held ETFs, and a
5% equity drawdown needs roughly a 16-17% drop from their peak. Volatility scaling and the
SMA200 exit keep realised exposure near half that, so an index move that large would have
to land while fully invested and immediately - it never did in sample.

Reference SPY buy & hold per segment:

| Metric | In-sample | Out-of-sample |
|---|---|---|
| CAGR | 13.2% | 8.7% |
| Ann. vol | 17.8% | 15.0% |
| Sharpe | 0.78 | 0.63 |
| Max drawdown | -33.7% | -11.5% |

## Robustness (stability check, not an optimisation)

In-sample, RSI entry 5/10/15 x ATR stop 1.5/2/3, on the tested configuration:

| RSI entry | ATR mult | Sharpe | Max DD | CAGR | Trades |
|---|---|---|---|---|---|
| 5 | 1.5 | 0.60 | -6.1% | 2.1% | 241 |
| 5 | 2.0 | 0.59 | -6.5% | 2.1% | 233 |
| 5 | 3.0 | 0.54 | -6.2% | 1.9% | 216 |
| 10 | 1.5 | 0.56 | -6.1% | 2.1% | 393 |
| 10 | 2.0 | 0.63 | -6.5% | 2.4% | 370 |
| 10 | 3.0 | 0.61 | -6.2% | 2.3% | 347 |
| 15 | 1.5 | 0.53 | -6.0% | 2.1% | 564 |
| 15 | 2.0 | 0.58 | -6.2% | 2.4% | 528 |
| 15 | 3.0 | 0.59 | -6.2% | 2.4% | 496 |

## Look-ahead audit

- Indicators (SMA, RSI, ATR, 20d vol) use only bars up to and including the signal day
  (rolling/ewm windows, no centring, no shifted-back values).
- Orders are queued at close t and filled at open t+1. Sizing uses open-time equity and
  the signal-day ATR; the stop is fixed from the signal-day ATR, not re-estimated later.
- Stops are the only intraday fills. A gap through the stop fills at the open, never at
  a better price than available.
- Time exit counts the entry session as day 1 and sells at the open after the 5th
  session. No same-bar signal-exit is possible for a position entered that morning.
- IS/OOS split at 2025-11-23 / 2025-11-24 has no overlapping days; OOS returns start
  from the IS close.
- One deliberate choice, not leakage: the SPY regime gate is evaluated at signal time and
  not re-checked at the fill, so an overnight gap can enter while SPY is marginally below
  its SMA200.

## Limitations

- **Data source**: moomoo MCP daily bars, forward-adjusted. Adjustment factors are
  recalculated when dividends or splits occur, so history can shift slightly between
  pulls. Only six ETFs, picked today, so the universe carries hindsight/selection bias
  (funds that closed or were merged are absent even if they would have qualified).
- **Costs assumed**: 5 bp per side covering commission and slippage. No taxes, no
  financing or borrow, no market impact, no partial fills; stops are assumed to trade at
  their level unless the open gaps through.
- **Execution reality**: integer shares, no liquidity limit, 0% cash yield, no
  rebalancing of core positions (entry weight drifts with price), 60% gross cap enforced
  at order time only (peak close-to-close gross was 60.8%).
- **Regime dependence**: 2015-2026 was a broadly rising US market with three sharp
  drawdowns. A trend filter earns its keep only when trends persist; its whipsaws in
  choppy periods (2015-16, 2018, 2022) are visible in the equity curve. With average
  exposure well under 50%, results are largely an allocation decision rather than
  evidence of alpha.
- **Sample size**: 370 in-sample round trips and 363 tactical entries, plus roughly one
  year of OOS. Enough for a stability read, not for statistical confidence.
- **Live evidence**: only 3 live paper-trading sessions so far. There is no live track
  record beyond that.

## Open positions at end (configured strategy)

- none

## Files

- `reports/trades.csv` — every simulated fill of the configured (core-only) strategy.
- `reports/trades_tested_core_tactical.csv` — fills of the tested both-sleeve configuration.
- `reports/trades_guard_reset.csv` — fills with the risk guard applied (20-day reset mode).
- `reports/equity_curve.png` — core-only vs guarded equity vs SPY, with drawdown panel.
