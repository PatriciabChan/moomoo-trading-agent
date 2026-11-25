# backtest/

Replays historical data from `data/raw/` through the strategy rules, so a change can
be measured before it trades capital.

`backtest.py` is the current engine: core-trend (SPY/QQQ above SMA200) with an optional
tactical dip-buy sleeve (RSI(2) < 10, 2×ATR stop), all parameters read from
`config/strategy.yaml`. Sleeves are toggled by `core.enabled` / `tactical.enabled`; the
tactical sleeve is currently disabled because it failed the pre-registered OOS Sharpe
gate. Signals are computed vectorised on closes; fills happen at the next open. It writes
`reports/backtest_report.md`, `reports/equity_curve.png` and `reports/trades.csv`.

The two risk-guard rules in `config/risk.yaml` are simulated too: a −1.5% day blocks new
entries for the next session, and a −5% drawdown from the running peak sells everything.
Both modes are reported (permanent halt vs 20-day cash reset), plus the distribution of the
worst drawdown in every rolling 10-day window. On the core-only strategy neither rule ever
fires — worst equity day −1.05%, max drawdown −4.0% — so the guard paths match the
unguarded run; see the report for details.

Run with the project venv: `.venv/Scripts/python.exe backtest/backtest.py`.
