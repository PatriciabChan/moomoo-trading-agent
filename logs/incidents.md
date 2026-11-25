# Incidents and operator changes

All timestamps are SGT (UTC+8), and snapshot filenames use the same SGT clock.

## 2026-11-25 22:05 SGT — bound the moomoo MCP server to template `moomoo-trader`

**Trigger.** Sessions from `tmpl_d8ee7dc4f3a5370b1cb55de2` had no moomoo tools at all: the vault was bound (`vault_00wh6i00g56gwh2uxxzm`) but `mcp_servers` was `[]` and no `mcp_toolset` existed, so the vault's OAuth credential had no server to authenticate.

**Credential verification (read-only).** `GET /api/v1/forward/vaults/vault_00wh6i00g56gwh2uxxzm/credentials` → one entry, `vcred_00wkg5kpydedcq8zal96`:
- `auth.type`: `mcp_oauth`
- `auth.mcp_server_url`: `https://mcp.moomoo.com/mcp`
- `archived_at`: `null`
- `auth.expires_at`: `2026-11-25T15:56:56Z` (refresh token present; auto-refresh)
- scope: `quote:read quote:write trade:read trade:write accid:*`, token endpoint `https://webapi.moomoo.com/oauth2/token`

No token or client secret was printed or stored. The exact server URL was used verbatim in the template; it is **not** the qoder-hosted connector URL.

**Change applied.** `POST /api/v1/forward/templates/tmpl_d8ee7dc4f3a5370b1cb55de2` (idempotency key `moomoo-mcp-binding-20261125T140522`, header `X-Qoder-Beta: browser-use-2026-07-14`):
- `mcp_servers`: `[{name: "moomoo", type: "url", url: "https://mcp.moomoo.com/mcp"}]`
- `tools`: added `{type: "mcp_toolset", mcp_server_name: "moomoo", permission_policy: always_allow, configs: [...8 entries...]}`
- `skills`: pinned to `1795613754371914` / `1795613762289968` / `1795613766439238`
- unchanged: `vaults`, `managed_tool_config` (`["schedule"]`), `environment_id`, `model`, `files`, `github_repositories`, `environment_variables`

Policies: 7 real-account order tools `always_deny` (`trading_order_place|replace|cancel|confirm`, `crypto_account_create_order|modify_order|cancel_order`); `quote_modify_user_security` `always_ask` (watchlist write, not market data); the other 99 tools inherit the toolset default `always_allow`.

**Deviations from the docs / tool schema, and why.**
1. `mcp_servers[].type` is `"url"` — the qca tool schema requires that literal; docs still say `"http"`. The backend accepted `"url"`, and the compiled Effective Config returns `type: "url"` with the server present.
2. The built-in toolset was re-expressed as `default_config.enabled=false` + 12 explicit `configs` instead of `enabled_tools`, because the qca schema's tool-name enum omits `VideoGen` and rejected the array. Effective allowlist unchanged (12 tools, `always_allow`).
3. `mcp_toolset.configs` is capped at 64 entries by the tool schema, so 107 per-tool entries cannot be listed. Default-allow + explicit deny was chosen instead of leaving order tools on a default. Consequence: any **future** tool added server-side inherits `always_allow`, including a hypothetical new order tool.

**Verified after the change.** `GET .../identities/idn_2524487957131d08ab2ec627/templates/tmpl_.../effective` → `mcp_servers` with the moomoo URL, `session.vault_ids: ["vault_00wh6i00g56gwh2uxxzm"]`, `mcp_toolset` bound to `moomoo`, 3 pinned skills. `effective_hash: sha256:adcfbf8e66297292d48ace32523c6253d4d64f164264c9972be7847421dd263a`.

**Not verified / open risks.**
- Environment `env_00wh6f5cywdttyvbvo3t` reports `networking.allow_mcp_servers: false`. That field is undocumented in the environments and container-reference pages; whether it blocks outbound MCP is unknown. First failure mode to check in a new session.
- `created_at` on the template moved to the update time (22:05:24 SGT); the update appears to rewrite the record. No data loss observed.
- Sessions `sess_00wkgcrld1u681pck23s` and `sess_00wkf28yn7n5sel0iwdl` predate this change and will never see the tools.

**Rollback.** `POST /api/v1/forward/templates/tmpl_d8ee7dc4f3a5370b1cb55de2` with `{"mcp_servers": [], "tools": [{"type": "agent_toolset_20260401", "enabled_tools": ["Bash","Read","Write","Edit","Glob","Grep","WebFetch","WebSearch","ImageSearch","ImageGen","VideoGen","DeliverArtifacts"], "default_config": {"permission_policy": {"type": "always_allow"}}}, {"type": "browser_toolset_20260714"}], "skills": [{"type":"custom","skill_id":"skill_00wkeanq56y9suspwe3s"},{"type":"custom","skill_id":"skill_00wkeafqcd8g0u1rpa0c"},{"type":"custom","skill_id":"skill_00wkea0h3q1a8pl4vifd"}]}` plus the beta header. Pre-change snapshot: `agents/template-backup-20261125T220425.json`; post-change: `agents/template-after-20261125T2205SGT.json`.

**Next action (operator).** Start a new session from the template, confirm the `mcp__moomoo__*` tools appear, run only read-only calls (`quote_stock_quote`, `sim_trade_account_list`) and check account 5829807 name match before any order path is used. No orders were placed in this change.

## 2026-11-25 22:08 SGT — switched the moomoo toolset to default-deny

**Trigger.** Operator rule: account data only through `sim_trade_*`; never `account_*` or `trading_*`. The previous configuration left 21 real-account read tools on the toolset default `always_allow`, i.e. the rule was prompt-enforced only.

**Snapshot.** `agents/template-backup-20261125T220749.json`. Applied `POST /api/v1/forward/templates/tmpl_d8ee7dc4f3a5370b1cb55de2`, HTTP 200, idempotency key `moomoo-mcp-denydefault-20261125T140803`, beta header sent.

**Policy now in force.** `mcp_toolset` default `always_deny`; 25 configs:
- `always_allow` (18): 8 `sim_trade_*`; 7 quote (`quote_stock_quote`, `quote_history_kline`, `quote_cur_kline`, `quote_market_snapshot`, `quote_market_state`, `quote_trading_days`, `quote_rt_data`); 3 research (`news_search`, `quote_economic_calendar_hot`, `quote_economic_calendar_search`).
- `always_deny` (7, explicit): `trading_order_place`, `trading_order_replace`, `trading_order_cancel`, `trading_order_confirm`, `crypto_account_create_order`, `crypto_account_modify_order`, `crypto_account_cancel_order`.
- Everything else denied by the default, including `quote_modify_user_security`, all `account_*`, `trading_margin_ratio` and all `crypto_account_*` reads.

**Pre-flight coverage check.** Skills: strategy-signals -> `quote_history_kline` (allowed); risk-guard -> `sim_trade_cash_info` (allowed) and mentions `account_funds` only as a documented failure mode, so denying it is correct; decision-logger -> no moomoo tools. The Executor role is prompt-only (no file in the repo) and uses `sim_trade_account_list`, `sim_trade_history_order_list`, `sim_trade_input_order`, `sim_trade_cancel_order` — all allowed. No skill or role needs a tool that is now denied.

**Verified.** Read-back shows 25 configs, default `always_deny`, server/vault/skills/managed/env unchanged. Effective Config: default `always_deny`, 25 configs, `vault_ids: ["vault_00wh6i00g56gwh2uxxzm"]`, `effective_hash: sha256:c43b4f71607096f35ee627b0a24008a260a15ee79fbb8986e38e3351b443c364`. Post-change snapshot: `agents/template-after-20261125T2208SGT.json`.

**Rollback.** Re-apply the previous toolset from `agents/template-backup-20261125T220749.json` (default `always_allow`, 8 configs) with the same POST + beta header.

**Caveat unchanged.** `created_at` moves with every update. Sessions created before 22:08 SGT keep the old policy; only new sessions pick this up.

## 2026-11-25 22:41 SGT — schedules switched from reuse_session to new_session

**Trigger.** All four schedules on the template reported `session_mode: reuse_session`. A reused session keeps the configuration it was compiled with, and every existing session predates the MCP/toolset changes, so scheduled runs would have seen no `mcp__moomoo__*` tools at all.

**Snapshot.** `agents/schedules-backup-20261125T224024.json` (all four, full objects). Pre-change: `{session_mode: reuse_session, max_concurrent_runs: 1, max_attempts: 1, timeout_ms: 1800000}` on every schedule.

**Applied.** `POST /api/v1/forward/schedules/{id}` with `execution = {session_mode: "new_session", max_concurrent_runs: 1, max_attempts: 1, timeout_ms: 1800000}`, one schedule at a time, open-execution first and read back before the others:
1. `sched_92837c859bac6dc0ca21a71e` open-execution — 200, read-back `new_session`, active, upcoming `2026-11-25T14:45:00Z`
2. `sched_9c52abfe402c9850100fdce2` risk-monitor — 200, read-back `new_session`
3. `sched_73b8d2e44ef1b9e6fba60b64` eod-report — 200, read-back `new_session`
4. `sched_b9a2c383ee99d07c3b4cde85` eod-report-halfday — 200, read-back `new_session`

**Diff vs snapshot.** All four: only `execution` changed (plus server-set `updated_at`). `name`, `status` (all `active`), `trigger_policy`, `template_id`, `identity_id`, `initial_events`, `resources` unchanged. No schedule was paused or archived. Post-change snapshot: `agents/schedules-after-20261125T2241SGT.json`.

**Note on source.** open-execution carries `source: tool`, `source_session_id: sess_00wkjjzdftqtcvhjga7y` (created from inside a session); unaffected by this change.

**Verified timing.** The 14:45Z open-execution run had not yet been created when checked at 14:44Z (`list_forward_schedule_runs` returned empty), so the new mode applies to it. First run to confirm end-to-end is that one; `risk-monitor` at 15:00Z is the second.

**Rollback.** Same POST per schedule with `session_mode: "reuse_session"`, or re-apply `agents/schedules-backup-20261125T224024.json`.

## 2026-11-26 00:53 SGT — Thursday fixes: EXECUTION_TEST round trip and logging gaps

**What happened.** The declared order-path test ran twice on 25 Nov:

1. **Desktop attempt, 10:11 ET (23:11 SGT).** `quote_market_state` and `sim_trade_account_list` returned `MCP authorization is required`; retried once after 30 s, same error. No quote, no account identity, no order attempted. Logged `exectest-20261125-01`, REJECTED (`account_identity`), notes AUTH_FAILED.
2. **Manual Cloud Agent session, 10:13 ET (23:13 SGT).** Session `sess_00wkmvdx4wcn41a4tfzg` (template v13, `source_type: api`, title "Manual"). BUY 1 US.SPY LIMIT 702.90 (the ask), guard APPROVED, order `3311558` filled 702.075 in 3 s; note "EXECUTION_TEST order-path check (declared test)". Record saved: `logs/runs/2026-11-25/exectest-sess_00wkmvdx4wcn41a4tfzg.json`.
3. **Scheduled risk-monitor, 10:30 ET (23:30 SGT).** Run `srun_7031858d0bfe1c0039a617d2` saw 1 SPY @ 702.075, computed exit signal `exit_ma200` (close 698.91 < SMA200 730.68), guard APPROVED, SELL LIMIT 698.21, filled 699.31, order `3311719`.

**Round trip P&L.** Realised −2.77 (1 sh, 702.075 → 699.31). Commission ≈1.99 (difference between the total-asset change and the realised figure), so day P&L −4.76; total assets 99,995.245 vs 100,000 prior close. Account flat after; 00:00 and 00:30 SGT runs confirm 0 positions, 0 open orders.

**Fix 1 — missing decision line for the scheduled sell.** The 23:30 run produced no decision line in its final message; the agent wrote its decision to sandbox-local `logs/`, which does not survive the run. `logs/decisions.md` and `logs/decisions.jsonl` now carry reconstructed lines for both orders (marked "reconstructed from run record"), built from the `sim_trade_input_order` calls and `sim_trade_history_order_list` results in the two records: BUY `exectest-20261125-cloud` (order 3311558, fill 702.075) and SELL `run-20261125-02` (order 3311719, fill 699.31). The Desktop line `exectest-20261125-01` was annotated "Desktop attempt; auth failed, no order"; that annotation is recorded here rather than edited silently.

**Fix 2 — day_pnl/commission mismatch.** The 10:30 run fed guard `account.day_pnl` = −4.76 (total_asset vs prior-close net assets, realised −2.77 plus ≈1.99 commission). The next run (11:00 ET / 00:00 SGT) reported −2.77 "from today's two SPY fills". Both describe the same day; the correct figure is −4.755 from `total_asset` vs prior close. Follow-up: compute day P&L in one place (total_asset vs prior-close net assets) and state explicitly whether commission is included.

**Evidence.** `logs/runs/2026-11-25/exectest-sess_00wkmvdx4wcn41a4tfzg.json`, `logs/runs/2026-11-25/risk-monitor-srun_7031858d0bfe1c0039a617d2.json` (order history shows both orders, status 4 = filled). The Desktop attempt's own temp JSONs were deleted; its record is the `logs/decisions.*` entry.
