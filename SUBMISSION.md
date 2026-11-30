# Submission — Moomoo x Qoder AI Paper Trading Agent

Deadline: **Monday 30 November 2026, 23:59 SGT**. Status values: **done** — the
artifact is in the repo and submission-ready; **pending Friday** — the final artifact
depends on the 27 Nov session or on a change scheduled for 26–27 Nov; **missing**.

| Requirement | Where it is | Status |
|---|---|---|
| Qoder-generated presentation deck | `reports/deck/deck.pptx` (13 slides, every figure sourced in its speaker notes) and `reports/deck/deck.pdf`; slide 13 is the reserved Friday-results page | pending Friday |
| Runnable trading-agent package (skills, code, config, README, how to run) | `skills/` (three skills) -> `dist/*.zip`; `config/strategy.yaml`, `config/risk.yaml`; `backtest/backtest.py`; `scripts/pull_runs.py`; `dashboard/`; `tests/`; `README.md` §6 "How to run it" | done |
| Strategy explanation | `README.md` §3; `config/strategy.yaml`; results in `reports/backtest_report.md`; deck slides 4–5 | done |
| Risk limits | `config/risk.yaml`; `README.md` §4; dashboard "Risk limits" panel; deck slide 6 | done |
| Log of trading decisions | `logs/decisions.md` (one line per action, live); `logs/decisions.jsonl` (structured, live plus reconstructed lines); per-call archives in `logs/runs/` | done |
| Trade fills and results | Orders 3311558 (BUY 702.075) and 3311719 (SELL 699.31) in `logs/decisions.md`; day P&L −$4.76 in `logs/decisions.jsonl`; dashboard header and equity curve; deck slide 8. Results for 27 Nov appended 28 Nov | done |
| Demo: what worked, what failed and why | `reports/lessons-learned.md`; deck slide 9 (top five failures and fixes) | done |
| Dashboard: positions, P&L, equity curve, open orders, drawdown, decision log | `dashboard/app.py`; panel-to-source map in `dashboard/README.md`; screenshot `reports/dashboard.png` (30 Nov 23:24 SGT) | done |
| Evidence of automation (schedule runs, channel output) | `agents/SCHEDULES.md`, `agents/schedules-*.json`, 15 archived runs in `logs/runs/`, dashboard Automation panel (`reports/deck/automation-panel.png`). Channel output is not live yet: the Slack post is built into `skills/decision-logger` but the schedules' `sinks` are empty and no `SLACK_WEBHOOK_URL` is set | pending Friday |
| Exact agent/skill versions used for the final submission | `agents/VERSIONS.md` records the three 26 Nov version ids and zip SHA-256. The template snapshot still pins the superseded 25 Nov ids, so the pin update is still owed | pending Friday |
| Optional: short screen recording of the dashboard | not recorded | missing |

Two post-freeze variants were pre-registered, tested and rejected:

- Risk-off T-bill sleeve (26 Nov): +0.13% over the whole period, out-of-sample year unchanged — `docs/decisions/2026-11-26-riskoff-variant.md`.
- Per-ETF trend (26 Nov): out-of-sample Sharpe 0.54 vs > 0.70 required, and the 5% halt in 3.02% of rolling 10-day windows vs < 1% — `docs/decisions/2026-11-26-per-etf-trend-result.md`.

## Still to do before 30 Nov 23:59 SGT

- **Thu 26 Nov, after 05:00 SGT** — pin the three 26 Nov skill versions in the template
  (1795629869219074 / 1795629869798044 / 1795629870126784), snapshot -> apply ->
  read-back -> `logs/incidents.md`, and update `agents/VERSIONS.md`; apply the rev 2
  schedule task text (day P&L basis, commissions-missing handling). Needs go-ahead.
- **Thu 26 Nov** — wire channel output: create the Slack webhook for #trading-agent and
  set `SLACK_WEBHOOK_URL` only in the agent environment (never in the repo), with the
  schedules' `sinks` pointing at it.
- **Thu 26 Nov** — manual read-only dry run on the closed market (expect
  `MARKET_CLOSED`, no orders) to prove the rev 2 text on the pinned build.
- **Fri 27 Nov, before 22:45 SGT** — pre-session check that pins match `VERSIONS.md`
  and no orders are open, then the last live session: open-execution 22:45,
  risk-monitor 23:00–04:30, eod-report-halfday 28 Nov 01:45.
- **Sat 28 Nov** — `scripts/pull_runs.py`; fill deck slide 13 and re-export the PDF;
  refresh `reports/dashboard.png` and `reports/deck/automation-panel.png`; update the
  statuses above; record the optional dashboard clip; commit.
- **Sun 29 Nov** — freeze: run the 23 tests, re-check every path and number in this
  file and in the deck notes, final commit.
- **Mon 30 Nov, before 23:59 SGT** — submit.
