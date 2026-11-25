# Schedules — template `tmpl_d8ee7dc4f3a5370b1cb55de2`

Captured 2026-11-25 22:41:39 SGT (14:41Z). Identity `idn_2524487957131d08ab2ec627`, template `moomoo-trader`. 4 schedules, all `active`, all `execution.session_mode: new_session`, `max_concurrent_runs: 1`, `max_attempts: 1`, `timeout_ms: 1800000`.

| ID | Name | Trigger | TZ | Next run (UTC) | Next run (SGT) |
|---|---|---|---|---|---|
| `sched_92837c859bac6dc0ca21a71e` | open-execution | cron `45 9 * * 1-5` | America/New_York | 2026-11-25 14:45Z | 2026-11-25 22:45 |
| `sched_9c52abfe402c9850100fdce2` | risk-monitor | cron `0,30 10-15 * * 1-5` | America/New_York | 2026-11-25 15:00Z | 2026-11-25 23:00 |
| `sched_73b8d2e44ef1b9e6fba60b64` | eod-report | cron `45 15 * * 1-5` | America/New_York | 2026-11-25 20:45Z | 2026-11-26 04:45 |
| `sched_b9a2c383ee99d07c3b4cde85` | eod-report-halfday | once `2026-11-27T17:45:00Z` | America/New_York | 2026-11-27 17:45Z | 2026-11-28 01:45 |

Cron schedules use the NY session clock (09:45 open execution, half-hour risk checks 10:00–15:30, 15:45 EOD). The half-day variant is a single 2026-11-27 trigger at 12:45 EST.

## Session mode

Changed 2026-11-25 22:41 SGT from `reuse_session` to `new_session` on all four (open-execution first, read back before the rest). This is what makes a template change reach scheduled runs: a reused session keeps the config it was compiled with, and every session that existed before the MCP fix had no moomoo tools. `max_concurrent_runs` stayed at `1`.

Snapshots: `agents/schedules-backup-20261125T224024.json` (before), `agents/schedules-after-20261125T2241SGT.json` (after). Only `execution` differs; triggers, status, inputs and resources are unchanged. Details in `logs/incidents.md`.

Each run now compiles a fresh session from the current template: moomoo MCP server bound to `https://mcp.moomoo.com/mcp`, toolset default `always_deny` with 18 allowed tools, 3 skills pinned to the versions in `agents/VERSIONS.md`.
