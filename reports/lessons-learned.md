# Lessons learned: Moomoo x Qoder AI Trading Agent

Period covered: 24–26 Nov 2026 (build, first live session and first post-freeze research). Evidence paths are relative to the repo root.
First completed and path-checked 25 Nov 2026, 22:57 SGT; §1.4 added 26 Nov 2026; §1.5 added 26 Nov 2026.

## Summary
The agent completed its first fully automated session on 25 Nov 22:45 SGT: a scheduled Cloud Agent run in a new session, using only approved tools, confirmed the competition account, ran signals and the risk guard, and correctly placed no orders because the regime filter was off (SPY −4.65% below its 200-day average). Getting there surfaced 11 issues. Most were found by verifying before acting, and every fix is logged.

## 1. Strategy and risk design

### 1.1 The backtest did not model the live risk halts
- What: risk.yaml had a 1.5% daily-loss block and a 5% drawdown halt, but the backtest simulated neither. Over the whole backtest period (2015-01-01 to 2026-11-24), the tactical-inclusive run hit a 6.48% drawdown from 2020-02-19 (equity US$107,885.33) to 2020-03-09 (US$100,890.33), which would have tripped the halt.
- Found by: Qoder's review of the backtest against risk.yaml.
- Fix: added both rules to the engine without changing thresholds; drawdown halt tested in "permanent" and "20-day reset" modes; added a competition-horizon analysis (rolling 10-day windows).
- Evidence: backtest/backtest.py, reports/backtest_report.md, reports/trades_tested_core_tactical.csv
- Result (whole period 2015-01-01 to 2026-11-24, core-only): 0.0% of the 2,983 rolling 10-day windows trigger either rule. Worst 10-day drawdown −3.2% (2020-02-19 to 2020-03-03); max drawdown −4.0% vs the −5% halt. Adding the guard changes nothing there: 58 trades, CAGR 2.1% and Sharpe 0.75 in all three modes — whole-period figures; the separately reported in-sample core-only Sharpe (2015-01-01 to 2025-11-23) is 0.77. The halt only has teeth on the core+tactical config, whose whole-period −6.5% exceeds the −5% limit.
- Lesson: a backtest must include the same risk rules the live agent enforces, or its numbers overstate safety.

### 1.2 Tactical sleeve disabled; strategy runs core-only
- What: the tactical sleeve failed the pre-registered out-of-sample Sharpe gate — 0.52 against > 0.70 required over 2025-11-24 to 2026-11-24 — and was the only failed acceptance check (whole-period max drawdown −6.5% < 15%, in-sample robustness-grid minimum Sharpe 0.53 ≥ 0.30, 363 in-sample tactical trades ≥ 100 all passed). The gate applied to the tactical sleeve; core-only was the fallback, and its own out-of-sample Sharpe (0.32 on 5 closed trades) is too small a sample to judge.
- Fix: tactical_enabled false in strategy.yaml with the reason recorded inline; exits still emitted so positions can always be closed.
- Evidence: config/strategy.yaml, reports/backtest_report.md
- Lesson: drop a component when out-of-sample evidence is weak, and record why. Nothing was re-tuned on the out-of-sample data afterwards.

### 1.3 The regime filter kept the agent in cash (worked as designed)
- What: on 25 Nov, SPY was −4.65%, QQQ −10.76%, IWM −6.29% and XLK −13.02% below their 200-day averages. The agent proposed no trades and placed none.
- Evidence: logs/runs/2026-11-25/open-execution-srun_c730fcb553eb6f5f98a98b75.json
- Lesson: in a falling market, standing aside is a valid, risk-controlled result.

### 1.4 A T-bill risk-off sleeve was tested and not adopted
- What: with the regime off and the account 100% in cash, a post-freeze variant parked each core symbol's 15% allocation in BIL (a 1–3 month Treasury bill ETF) while it was below its 200-day SMA — same signals, 0.05% per side, next-day-open fills and guard rules, BIL from yfinance (total return, complete from 2015, no SGOV splice).
- Result: whole-period end equity US$127,850 frozen vs US$128,022 variant (+0.13%); CAGR 2.1% both, Sharpe 0.75 both, max drawdown −4.0% vs −3.9%, worst 10-day drawdown −3.2% both; the out-of-sample year is identical (0.9% CAGR, Sharpe 0.32, −2.1%). The sleeve was in T-bills 19.7% of invested time, but that time was concentrated where yields were nil — 233 of 251 sessions in 2022 (BIL +1.4%), 74 sessions in 2016 (+0.1%), 59 in 2020 (+0.4%) — while the 2023–26 4–5% rate era contained only 93 risk-off sessions. Its 116 fills cost US$953, leaving US$180 net over 59 rotations.
- Decision: not adopted; the frozen core-only strategy is unchanged. The order path was already verified by the 25 Nov execution test and its rule-based exit. Revisit only after the competition, with a forward-looking rate assumption rather than this history.
- Evidence: docs/decisions/2026-11-26-riskoff-variant.md, reports/variant_riskoff.md, backtest/variant_riskoff.py
- Lesson: the sleeve's value depends on yields during the strategy's defensive periods, not on average yields. Check that overlap before adding a defensive asset.

### 1.5 Two post-freeze variants were tested; both were rejected
- Risk-off T-bill sleeve (26 Nov): +0.13% over the whole period, out-of-sample year identical, US$180 net over 59 rotations — not adopted (§1.4).
- Per-ETF trend (26 Nov): the six allowed symbols held on their own SMA200 with a 60% gross cap and no regime gate failed 2 of 5 pre-registered marks — out-of-sample Sharpe 0.54 vs > 0.70, and the 5% halt fired in 3.02% of rolling 10-day windows vs < 1% — so the rule rejected it; whole-period max drawdown −13.0% vs −4.0% frozen.
- Process: both variants were pre-registered before any test; the per-ETF engine first reproduced the frozen core-only backtest bit for bit (max equity difference 0, identical fills), then applied the rules mechanically. No parameter was changed after seeing results.
- Evidence: docs/decisions/2026-11-26-riskoff-variant.md, docs/decisions/2026-11-26-per-etf-trend-prereg.md, docs/decisions/2026-11-26-per-etf-trend-result.md, reports/variant_per_etf_trend.md, backtest/variant_per_etf_trend.py
- Lesson: widening the universe lifts gross exposure and drawdowns (37.4% and −13.0% vs 16.6% and −4.0%) without lifting out-of-sample Sharpe; the frozen core-only stays.

## 2. Data and state

### 2.1 The moomoo paper account has no day-P&L field and no NAV history
- What: sim_trade_cash_info returns no day P&L and there is no NAV-history API, so the fail-closed guard would reject every trade.
- Found by: a live read-only test.
- Fix: day P&L calculated from positions, quotes and today's deals (held × (last − prev close) + bought today × (last − fill) + realised P&L from today's sells − commissions on today's deals). A previous close feeds the cross-check only when labelled `prev_close_basis: "session_close"`; any other value is a baseline, reported as `loss_since_start` (loss since the starting balance) and never gated, so a baseline cannot latch the daily-loss block shut. If no exposure and no deals, P&L = 0. A missing input rejects BUYs with `day_pnl_unavailable` naming the piece; reducing SELLs still pass. Cloud order history returns no commission, so deals built from it carry none (about $1 per fill) and are listed in `commissions.missing`.
- Evidence: skills/risk-guard/scripts/guard.py (calculate_day_pnl, prev_close_equity), tests/test_guard.py, cases in logs/test/decisions.md and logs/test/decisions.jsonl — test-20261125-recon-01 (approved, pnl no_exposure_today), test-20261125-recon-02…04 (approved, pnl positions_reconstruction), test-20261125-recon-05 and test-20261125-state-01 (rejected, day_pnl_unavailable). The live read-only case live-20261125-recon-01 stays in logs/decisions.md.
- Lesson: don't assume a broker field exists; derive it from data you can verify. And label what a comparison figure is - an unlabelled "previous close" turned a cumulative loss into a daily one and froze all exits.

### 2.2 Scheduled runs keep no state between runs
- What: each scheduled run is a new session; files written inside it (decision log, peak equity) do not survive.
- Fix: (a) drawdown peak floored at the US$100,000 starting balance (documented limitation); (b) every run ends with a final message containing all its decision lines; (c) scripts/pull_runs.py pulls run records, tool calls and decision lines from the Qoder API into logs/runs/ after each session.
- Evidence: scripts/pull_runs.py, logs/runs/, logs/decisions.md
- Lesson: in stateless cloud runs, make each run's output complete and collect it afterwards.

## 3. Authentication and security

### 3.1 The Desktop moomoo connector kept losing authorisation
- What: Desktop calls failed with "MCP authorization is required" several times on 25 Nov, sometimes mid-run.
- Fix: scheduled runs use the Cloud Vault (OAuth with automatic token renewal); Desktop is used for code only. Every agent has a rule: retry a read-only call once after 30 s, never retry an order, and on repeated failure place nothing and log AUTH_FAILED.
- Lesson: keep the trading path on the most reliable sign-in, and make auth failure a safe, logged outcome.

### 3.2 A Qoder PAT was used inside a trading skill
- What: strategy-signals sent the Qoder PAT to Qoder's MCP gateway (mcp.qoder.com) to fetch bars when running headless. It was never sent to a moomoo domain, but a skill should hold no credentials.
- Found by: a secrets scan of the skill zips before upload.
- Fix: the network and PAT code were removed; the agent fetches bars with its moomoo tools and passes them in as JSON. Re-scan: zero hits.
- Lesson: skills should compute, not authenticate; credentials stay with the platform.

### 3.3 Three layers of protection against real-account trades
- The OAuth consent covers the real SG margin account, so real trading tools exist on the server.
- Layer 1: the template's moomoo toolset is deny-by-default with 18 allowed tools (8 sim_trade, 7 quote, 3 research). The 7 real-account and crypto order tools are explicitly denied. Tools added later are blocked automatically.
- Layer 2: the moomoo trading password was never entered anywhere.
- Layer 3: the risk guard rejects any order whose account ID and name don't match the competition account (****9807).
- Evidence: agents/template-after-20261125T2208SGT.json, logs/incidents.md
- Lesson: enforce limits in platform permissions, not only in prompts.

## 4. Platform configuration

### 4.1 Cloud sessions had no moomoo tools
- What: the vault was attached to the template, but the template declared no MCP server (mcp_servers: []) and no mcp_toolset, so the OAuth credential authenticated nothing.
- Found by: asking a new session to list its moomoo tools, then reading the template config through the qca connector.
- Fix: added the moomoo server (https://mcp.moomoo.com/mcp, the same URL as the vault credential) and the toolset, and pinned skill versions. Backup, apply, read-back diff, logged.
- Evidence: agents/template-backup-20261125T220425.json, agents/template-after-20261125T2205SGT.json, logs/incidents.md
- Lesson: authentication (vault), tool declaration (server) and exposure (toolset) are three separate settings.

### 4.2 Schedules were set to reuse old sessions
- What: schedules used reuse_session, so runs would attach to sessions created before the fix, which had no moomoo tools.
- Found by: Qoder's review of the schedule config, minutes before the first run.
- Fix: all four switched to new_session (open-execution first and confirmed), with max_attempts 1 so a failed run never retries an order.
- Evidence: agents/schedules-backup-20261125T224024.json, agents/schedules-after-20261125T2241SGT.json, agents/SCHEDULES.md
- Proof: the 22:45 SGT run started a new session with the updated template and made 13 moomoo calls, all allowed, with zero errors.

## 5. Process and audit trail

### 5.1 Test records kept separate from live records
- What: after the first session the live logs still contained 14 LOCAL TEST lines (run IDs starting test-).
- Fix: on 25 Nov the lines were moved, append-only and in original order, to logs/test/decisions.md and logs/test/decisions.jsonl (14 lines each). logs/decisions.md now holds only real runs — live-20261125-recon-01, run-20261125-exec-01, run-20261125-01 — and logs/decisions.jsonl holds live-20261125-recon-01.
- Caveat: logs/decisions.jsonl never received the Executor or scheduled-run lines, because those runs' sandbox files do not persist. Their lines exist in the run record and in logs/decisions.md, appended by pull_runs.py.
- Evidence: logs/decisions.md, logs/decisions.jsonl, logs/test/decisions.md, logs/test/decisions.jsonl
- Lesson: separate test from live records from the start; treat the jsonl as best-effort in stateless runs.

### 5.2 The log-collection script picked up example lines
- What: pull_runs.py's first version also captured sample decision lines from skill documentation that the agent read during the run.
- Fix: extract only from the run's own messages and final output; verified that a second run of the script skips already-saved runs.
- Evidence: scripts/pull_runs.py, logs/runs/2026-11-25/open-execution-srun_c730fcb553eb6f5f98a98b75.json
- Lesson: check the collector's output against the source before trusting it.

### 5.3 Snapshot filenames mislabelled the time zone
- What: some snapshot names used the UTC clock but were labelled SGT.
- Fix: renamed, and the change was recorded in incidents.md.
- Evidence: agents/template-backup-20261125T220425.json, logs/incidents.md
- Lesson: audit-trail files are never edited silently; corrections are logged.

## What worked
- Fail-closed by default: missing data, a failed sign-in or an account mismatch means no trade, logged.
- Verify before acting: quote checks before account checks, read-only tests before trading, and inspecting config before changing it.
- Every change followed backup → apply → read-back diff → log.
- Separate jobs: signals propose, the guard approves, the executor only places approved orders, the auditor checks afterwards.

## Open items
- Slack delivery for scheduled runs.
- Dashboard built on logs/runs/.
- Persistent peak tracking for the drawdown halt.
