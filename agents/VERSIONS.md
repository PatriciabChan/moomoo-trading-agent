# Uploaded skill versions

What is actually installed in the agent runtime, and the exact bytes it was built
from. Regenerate the hashes with:

```bash
sha256sum dist/strategy-signals.zip dist/risk-guard.zip dist/decision-logger.zip
```

| Skill | Uploaded version | Zip SHA-256 | Uploaded at (SGT) |
|---|---|---|---|
| strategy-signals | `1795613754371914` | `88d305d83c52de3f5e467dc952bd57b6d37f02485ced69c7158d17ae44dc1fab` | 2026-11-25 21:35:54 +08 |
| risk-guard | `1795613762289968` | `d626e2dacecba639c5b493003a8dc8f1d4d3739410dc3b4271b364f70b9a0eac` | 2026-11-25 21:36:02 +08 |
| decision-logger | `1795613766439238` | `ed483ee1cd808a2feed14757f52e444bc20b7e7761ab9c39d7c7488d7d3db83c` | 2026-11-25 21:36:06 +08 |

Upload times are derived from the version id (epoch microseconds) converted to
Asia/Singapore.

## Pinning rule

Agents must be pinned to **these exact versions**. The version id and the zip hash
are the only proof that the deployed skill is the one that was audited; a matching
name with a different id is a different artifact. If a version id does not match
the table, or `sha256sum` of the local zip does not match, re-upload from `dist/`
before running anything that can reach the paper account.

The three zips share the same `references/strategy.yaml` and `references/risk.yaml`
as the workspace `config/` (checked by hash at packaging time). Any config change
means a new zip, a new upload, and a new row here - do not edit `references/` inside
an installed skill.

## Pending release (branch `fix/day-pnl-commission`, 2026-11-26)

`config/risk.yaml` changed by **comment only**: the `max_daily_loss_pct` and
`max_drawdown_pct` comments now state "block new entries for the day; exits still
allowed" and "flatten and halt (reducing exits always allowed)". Every limit value is
unchanged, but the bytes differ from the copy frozen in the uploaded `risk-guard.zip`,
so the packaging hash check will flag drift until the release is re-zipped and
uploaded.

| File | SHA-256 before (frozen in the uploaded zips) | SHA-256 now (workspace) |
|---|---|---|
| `config/risk.yaml` | `e3dbaf0fd99805ae342cbf3dcf85ee6389ed6af5648625bde5083acc54e88bb0` | `4328ed00236003ee4c08ba9e213ad89b8459565f9a161286ed3ebc3926303ce4` |
| `skills/risk-guard/references/risk.yaml` | `e3dbaf0fd99805ae342cbf3dcf85ee6389ed6af5648625bde5083acc54e88bb0` | `4328ed00236003ee4c08ba9e213ad89b8459565f9a161286ed3ebc3926303ce4` |

The same pending release changes risk-guard (`guard.py`, `SKILL.md`, `README.md`) and
decision-logger (`log_decision.py`, `SKILL.md`) plus the guard tests. None of it is
uploaded; until the three zips are rebuilt and new rows are added above, the deployed
skills remain the versions in the table and must not be treated as matching this
workspace.

