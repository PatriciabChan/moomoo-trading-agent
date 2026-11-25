# moomoo-trading-agent

Moomoo x Qoder AI Paper Trading Agent Challenge entry. Scheduled Qoder Cloud Agents
trade the competition paper account (ending ****9807, US$100,000) once a day, monitor
risk every 30 minutes, and produce an end-of-day audit. Every step runs under hard,
fail-closed limits: `sim_trade_*` tools only, LIMIT orders only, a six-ETF universe,
no shorting, no options, and a risk gate that rejects on missing data rather than
guessing. Strategy, risk rules, guard, logging, and run archiving are separate,
independently packaged skills, so a component can be inspected or replaced on its own.

## 1. What this is

- A **paper-trading agent**, not a trading bot library: the unit of work is a scheduled
  Cloud Agent run that reads account state, proposes trades, gates them, and logs the
  outcome.
- **Stateless by design.** Every scheduled run starts a new session from the current
  template. Nothing in the sandbox survives to the next run, so each run ends with a
  complete final message and `scripts/pull_runs.py` archives it afterwards.
- **Competition account only.** The account id and name are checked twice (prompt and
  guard); a mismatch rejects the whole run.

## 2. Architecture

```mermaid
flowchart TD
    T[Qoder schedule<br/>new_session, max 1 concurrent run] --> R[Cloud Agent run]
    R --> A[Read account + quotes<br/>sim_trade_* / quote_*]
    A --> S[strategy-signals<br/>skill]
    S --> G[risk-guard<br/>skill, fail-closed]
    G -->|APPROVED| E[Executor<br/>sim_trade_input_order, LIMIT]
    G -->|REJECTED or HALT| D
    E --> D[decision-logger line<br/>+ final message]
    D --> P[scripts/pull_runs.py<br/>read-only GET api.qoder.com]
    P --> L[(logs/runs/&lt;SGT date&gt;/<br/>&lt;schedule&gt;-&lt;run_id&gt;.json)]
```

- **Vault:** a Qoder Cloud Vault holds the moomoo OAuth credential bound to
  `https://mcp.moomoo.com/mcp`; the template declares that MCP server, so the credential
  authenticates the tools every run.
- **Deny-by-default toolset:** the moomoo `mcp_toolset` defaults to `always_deny` with 18
  explicit `always_allow` tools (8 `sim_trade_*`, 7 `quote_*`, 3 research) and 7 explicit
  denials for real-account and crypto order tools. Anything added upstream is blocked
  until someone allows it.
- **Skills pinned:** `strategy-signals`, `risk-guard`, `decision-logger` are pinned to
  exact uploaded versions (see `agents/VERSIONS.md`).

## 3. Strategy

Single source of truth: `config/strategy.yaml`, shared by the live agent and the backtest.

- **Core trend sleeve (enabled).** SPY and QQQ are held while the close is above their
  200-day SMA; entry notional is 15% of equity scaled by `min(1, 12% / realised 20-day
  vol)`. A SPY regime gate blocks all new entries while SPY is below its 200-day SMA.
- **Tactical dip sleeve (disabled).** RSI(2) dip entries with a 2.0×ATR stop were tested
  and dropped by the pre-registered acceptance rule: out-of-sample Sharpe 0.52 against a
  > 0.70 gate. Exit logic is still emitted, so tactical positions could always be closed.
- **Risk-off T-bill sleeve (tested, not adopted).** Parking each core symbol's 15% in BIL
  while it is below SMA200 added +0.13% over the whole period (US$128,022 vs US$127,850)
  and left the out-of-sample year identical, so core-only stays frozen — see
  `docs/decisions/2026-11-26-riskoff-variant.md`.
- **Per-ETF trend (tested, not adopted).** Holding any of the six allowed symbols while
  its own close is above SMA200, with a 60% gross cap and no regime gate, failed the
  pre-registered gate — out-of-sample Sharpe 0.54 vs > 0.70 and the 5% halt in 3.02% of
  rolling 10-day windows vs < 1% — and ran a −13.0% whole-period drawdown against −4.0%
  frozen; core-only stays — see `docs/decisions/2026-11-26-per-etf-trend-result.md`.

Backtest 2015-01-01 → 2026-11-24, fills at next open, 0.05% per side
(`reports/backtest_report.md`):

| Core-only | In-sample 2015-01-01 → 2025-11-23 | Out-of-sample 2025-11-24 → 2026-11-24 | SPY buy & hold, whole period 2015-01-01 → 2026-11-24 |
|---|---|---|---|
| CAGR | 2.2% | 0.9% | 12.9% |
| Sharpe | 0.77 | 0.32 | 0.78 |
| Max drawdown | −4.0% | −2.1% | −33.7% |
| Trades | 53 | 5 | 1 |

- **Core-only was the fallback, not the plan.** The pre-registered > 0.70 OOS Sharpe gate
  applied to the tactical sleeve; failing it (tactical OOS Sharpe 0.52 over
  2025-11-24 → 2026-11-24) left the core-only configuration. Core-only's own
  out-of-sample record is Sharpe 0.32 on 5 closed trades — too small a sample to judge.
- Core-only trades CAGR for a much shallower drawdown; it is not expected to beat
  buy-and-hold on return (out-of-sample: 0.9% vs 12.9% CAGR).
- The tested core+tactical config peaked at −6.5% drawdown (whole period,
  2020-02-19 → 2020-03-09) and failed the OOS gate, so it is not the live configuration.
- Live gross exposure is effectively capped near 30% — two 15% core positions,
  volatility-scaled; whole-period average 16.6%, peak 31.7%, against a 60% limit. That is
  why the 1.5% daily-loss block and the 5% halt never bound on the core-only path:
  0.0% of 2,983 rolling 10-day windows over the whole period, worst 10-day drawdown −3.2%,
  worst single day −1.05% (2016-06-24).

## 4. Risk controls

All limits live in `config/risk.yaml` and are enforced by `skills/risk-guard/scripts/guard.py`
(not only by prompt text):

| Limit (`config/risk.yaml`) | Value | Also enforced by |
|---|---|---|
| Competition account id + name | account ending ****9807, exact name match | prompt (agent rule), guard rule 0 |
| Allowed symbols | US.SPY, US.QQQ, US.IWM, US.XLK, US.XLF, US.XLV | prompt, guard |
| Order type | LIMIT, positive limit price, never market | prompt, guard |
| Max positions | 6 | guard |
| Max position size | 15% per symbol | guard |
| Max gross exposure | 60% | guard (strategy.yaml caps it too) |
| Risk per trade | 0.5% of net assets to the stop | guard |
| Daily-loss block | −1.5% of net assets blocks new BUYs; exits allowed | guard |
| Drawdown halt | −5% from peak rejects new BUYs and flattens positions (reducing exits allowed inside the regular session; outside it marked pending) | guard |
| No-trade windows | first 15 min / last 10 min of the 09:30–16:00 ET session (halt flattening may waive only these buffers) | guard |
| Max orders per run | 6 | guard |
| No shorting / no options | `allow_short: false`, `allow_options: false` | guard |
| Real-account and crypto order tools | 7 tools denied | template toolset (`always_deny` default) |

Three layers keep the real SG margin account untouched:

1. **Platform permissions.** The toolset allowlist admits only sim and read tools; the
   real-account order tools are explicitly denied, and unknown tools are denied by default.
2. **No trading password.** The moomoo trading password was never entered anywhere; the
   OAuth credential is read-only beyond what the toolset permits.
3. **Guard identity check.** Any order whose account id or name is not the competition
   account is rejected before an order is built.

The guard is fail-closed: missing account fields reject every action, and an
unresolvable day P&L rejects every BUY while reducing exits still pass; each rejection
names what was missing. Day P&L is computed once from positions, quotes and today's
deals (commissions included); a previous close only feeds the cross-check when it is
labelled `prev_close_basis: "session_close"`, otherwise it is reported as
`loss_since_start` and never gated.

## 5. Schedules

Four schedules on template `moomoo-trader` (all `new_session`, `max_concurrent_runs: 1`,
`max_attempts: 1`). Times shown for EST (UTC−5); the SGT column shifts by one hour when
the US moves to EDT.

| Name | Cron (America/New_York) | SGT time | What it does |
|---|---|---|---|
| open-execution | `45 9 * * 1-5` | 22:45 | Full run: account check, signals, guard, approved orders, decision line |
| risk-monitor | `0,30 10-15 * * 1-5` | 23:00–04:30, every 30 min | Exit signals for held symbols only, account state, daily loss and drawdown |
| eod-report | `45 15 * * 1-5` | 04:45 next day | Read-only end-of-day audit report |
| eod-report-halfday | once, `2026-11-27T17:45:00Z` | 2026-11-28 01:45 | One-off audit for the Thanksgiving half-day |

Snapshot and current state: `agents/SCHEDULES.md`.

## 6. How to run it

Prerequisites:

- Python 3.13 with a local venv: `python -m venv .venv` then
  `.venv/Scripts/python.exe -m pip install numpy pandas matplotlib`.
- A Qoder Cloud Agents workspace: a template, an identity, a Cloud Vault credential for
  `https://mcp.moomoo.com/mcp`, and the moomoo MCP server reachable from the agent.
- `.env` (gitignored; copy `.env.example`): moomoo gateway host/port, account id and
  password, dashboard port, and `QODER_PAT` used only by `scripts/pull_runs.py`.

Build and deploy:

1. Edit skills under `skills/` and zip each one into `dist/` with a single top-level
   folder named after the skill: `dist/risk-guard.zip` unpacks to `risk-guard/` with
   `SKILL.md` at its root.
2. Upload the three zips, then pin the exact version ids in the template and record them
   in `agents/VERSIONS.md`. A different version id is a different artifact.
3. The template must carry all three pieces: the vault entry, `mcp_servers` with the
   moomoo URL, and the `mcp_toolset` allowlist. Snapshot before every change and keep a
   read-back copy (`agents/template-*.json`).
4. Create the four schedules with `execution.session_mode: new_session` and
   `max_attempts: 1`. Snapshot the schedule objects (`agents/schedules-*.json`).
5. After each session, run `.venv/Scripts/python.exe scripts/pull_runs.py` (or
   `--run-id srun_…` / `--schedule-id sched_…`). It lists the four schedules' runs with
   the PAT, saves each new run with every MCP tool call and its permission, and appends
   new decision lines to `logs/decisions.md` in time order. It then re-scans every saved
   record: an order call with no decision line of its own becomes a
   `reconstructed from run record` line, and a risk-monitor run that placed no orders
   gets a `MONITOR_OK` heartbeat, both mirrored into `logs/decisions.jsonl` and deduped
   by order id + action. Re-running is safe.

Local checks:

- Guard tests: `.venv/Scripts/python.exe -m unittest discover -s tests -v`.
- Backtest: `.venv/Scripts/python.exe backtest/backtest.py` regenerates
  `reports/backtest_report.md` and `reports/equity_curve.png`.

## 7. Repo map

| Path | Contents |
|---|---|
| `config/` | `strategy.yaml` (signals, sleeves, costs) and `risk.yaml` (every limit) — one source of truth for backtest and live |
| `skills/strategy-signals/` | Skill: regime filter and entry/exit signals, `skills/strategy-signals/scripts/signals.py` |
| `skills/risk-guard/` | Skill: fail-closed trade gate, 17 rule keys, sizing caps, `skills/risk-guard/scripts/guard.py` |
| `skills/decision-logger/` | Skill: one-line decision record per action, `skills/decision-logger/scripts/log_decision.py` |
| `dist/` | Zipped, uploadable skill builds (`strategy-signals.zip`, `risk-guard.zip`, `decision-logger.zip`) |
| `agents/` | Cloud Agent snapshots: template and schedule exports, `SCHEDULES.md`, `VERSIONS.md` |
| `scripts/pull_runs.py` | Read-only run archiver: saves run metadata, final message and MCP calls; appends decision lines |
| `backtest/` | `backtest.py`, the daily-bar engine behind the report |
| `reports/` | Backtest report, trade CSVs, equity curve, lessons learned, variant research |
| `docs/decisions/` | Decision records for changes considered, including ones declined |
| `logs/` | Live decisions, run archives, incidents, separated test records |
| `data/` | `raw/` CSVs for the six ETFs (git-ignored download target); `fetch_klines.py` legacy bar helper |
| `dashboard/` | Local read-only dashboard: positions, P&L, equity/drawdown, open orders, decision log, automation, strategy tabs |

## 8. Evidence index

| What | Where |
|---|---|
| Live decisions (one line per action) | `logs/decisions.md` |
| Test decisions, kept separate | `logs/test/decisions.md`, `logs/test/decisions.jsonl` |
| Structured decision records | `logs/decisions.jsonl` (live entries only; see limitations) |
| Archived runs, per MCP call | `logs/runs/2026-11-25/` |
| Change log, every config edit with before/after | `logs/incidents.md` |
| Lessons learned, verified against the repo | `reports/lessons-learned.md` |
| Backtest evidence | `reports/backtest_report.md`, `reports/trades*.csv`, `reports/equity_curve.png` |
| Research decisions (accepted or declined) | `docs/decisions/` |
| Competition deck (sources in speaker notes) | `reports/deck/deck.pptx`, `reports/deck/deck.pdf` |
| Requirement-by-requirement map for the submission | `SUBMISSION.md` |
| Config snapshots | `agents/template-*.json`, `agents/schedules-*.json`, `agents/SCHEDULES.md`, `agents/VERSIONS.md` |

Raw run records (`logs/runs/*.full.json`) contain the unmasked paper-trading account ID as returned by moomoo; all derived logs, reports and the dashboard show only the last 4 digits.

The first two scheduled runs are archived as
`open-execution-srun_c730fcb553eb6f5f98a98b75.json` and
`risk-monitor-srun_22bdc8d0b5aa8f02e6738293.json`: 13 and 5 MCP calls, all permitted,
no errors, no orders (the regime filter kept the agent in cash).

## 9. Known limitations

- **Drawdown peak floors at US$100,000.** Scheduled runs keep no files between sessions,
  so unless a state file survives, the −5% halt compares net assets with the starting
  balance rather than a previous high-water mark.
- **Paper trading only.** All order paths are `sim_trade_*` against account ****9807.
- **`logs/decisions.jsonl` backfill pending.** Runs write their own decision lines to
  `logs/decisions.md` (and the run archives). The jsonl holds Desktop-session entries
  plus reconstructed order lines and `MONITOR_OK` heartbeats derived from saved records,
  not the runs' original lines.
- **Live window is short.** The agent went live on 25 Nov 2026; remaining US sessions in
  the competition window are 25 Nov and 27 Nov (half day, 13:00 ET close; 26 Nov is a
  market holiday). Live results should not be read as evidence of the strategy's edge.
- **Slack delivery not wired.** Schedule prompts describe conditional Slack output, but
  the schedules' `sinks` are empty; treat delivery as an open item.
- **Core-only config not validated out of sample.** Out-of-sample (2025-11-24 →
  2026-11-24) Sharpe 0.32 on 5 closed round-trips is too small a sample to read either way.
- **Persistent peak tracking** for the drawdown halt is not built (see the first bullet);
  the dashboard's drawdown panel applies the same $100,000 floor.

## 10. Disclaimer

Educational simulation for a paper-trading competition. Nothing here is financial advice,
and past backtest performance does not predict future results.
