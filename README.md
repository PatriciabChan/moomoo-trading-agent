# moomoo-trading-agent

An agentic trading system built on the moomoo (Futu) OpenD API. Strategy logic is
composed from small, independently packaged skills, with risk checks and decision
logging as first-class stages rather than afterthoughts.

> Status: scaffolding only. No strategy code, config values, or credentials exist yet.

## Layout

| Path | Purpose |
| --- | --- |
| `config/` | Runtime configuration (`strategy.yaml`, `risk.yaml`). |
| `data/raw/` | Downloaded market data, immutable and gitignored. |
| `backtest/` | Historical replay of the skill pipeline. |
| `skills/` | Packaged skills: `strategy-signals`, `risk-guard`, `decision-logger`. |
| `agents/` | Versioned local copies of every agent config. |
| `logs/` | Local `decisions.jsonl` copy. The durable record for scheduled Cloud Agent runs is Slack (`SLACK_WEBHOOK_URL`), because cloud-run files do not persist. |
| `dashboard/` | UI for positions, decisions, and performance. |
| `reports/` | Generated outputs (summaries, tearsheets). |
| `dist/` | Build artifacts — zipped skills ready to install. |

## Setup

1. Copy `.env.example` to `.env` and fill in real values. `.env` is gitignored.
2. Keep secrets out of `config/*.yaml`, which is committed.
