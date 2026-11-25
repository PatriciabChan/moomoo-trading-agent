# dashboard/ — local read-only account view

A single-page Flask dashboard that reads only files already in this repo: archived
run records, the decision logs, the frozen backtest report and its charts, and the
agent's own config/registry files. It makes **no moomoo calls** and holds **no
credentials**; nothing in the page or in `/api/summary` contains a token or a full
account number (the account is shown as `****9807`).

## Run it

```bash
.venv/Scripts/python.exe dashboard/app.py
```

then open <http://127.0.0.1:8811>. Port override: `DASHBOARD_PORT=8900 ...`.
Flask is the only extra dependency (`dashboard/requirements.txt`); it is already
installed in `.venv`.

## Data sources (files only)

| Panel | Source |
|---|---|
| Header: assets, cash, "as of" age | newest `logs/runs/**/*.json`, last `sim_trade_cash_info` excerpt |
| Equity curve + fill markers | total assets from every run record; order rows from `sim_trade_history_order_list` excerpts; BUY/SELL timing from `sim_trade_input_order` order ids |
| Drawdown vs 5% halt | the same equity series; peak floored at the $100,000 competition start equity |
| Risk limits | `config/risk.yaml`; day P&L and its source from the newest run's final message |
| Positions / open orders | newest run record (positions truncated at 400 chars in the archive; only complete rows are shown) |
| Decision log | `logs/decisions.md` joined by run id with `logs/decisions.jsonl` |
| Automation | `agents/SCHEDULES.md` (cron parsed locally in America/New_York, market holidays not applied), `agents/VERSIONS.md` |
| Strategy tab | `reports/backtest_report.md` tables, `reports/equity_curve.png`, `reports/variant_riskoff.png`, `docs/decisions/2026-11-26-riskoff-variant.md` |

Archived tool results are stored truncated to 400 characters, so position and order
lists show only the rows that fit; the page flags this in "Data warnings" rather than
guessing.

## Refresh button

`POST /api/refresh` runs `scripts/pull_runs.py` server-side (read-only GETs to the
Qoder API; it reads `QODER_PAT` from `.env` itself) and returns only the tail of its
output, scrubbed. The page then reloads `/api/summary`. If the pull fails, the exit
code and output tail are shown and the page keeps the existing archive.

## Notes

- Bind address is `127.0.0.1` only.
- Chart.js 4.4.1 is vendored at `static/chart.umd.min.js` (no CDN at runtime).
- The page is a snapshot of what the runs recorded; it does not compute or correct
  the agent's day P&L. Where a run recorded a source (e.g. `account.day_pnl` =
  total assets vs start-of-day equity), that label is shown next to the figure.
