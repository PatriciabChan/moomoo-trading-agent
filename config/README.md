# config/

Committed YAML configuration, separate from secrets (those live in `.env`).

- `strategy.yaml` — universe, signal parameters, sleeve sizes, costs and the
  backtest split. Frozen for the competition (`frozen_at`); the backtest and the
  live agent both read their numbers from here.
- `risk.yaml` — the risk guard's limits: account identity, position/exposure caps,
  daily-loss and drawdown halt thresholds, tradable symbols and order rules
  (limit only, no shorting, no options).
