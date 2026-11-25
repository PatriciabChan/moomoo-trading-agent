# Uploaded skill versions

What is actually installed in the agent runtime, and the exact bytes it was built
from. Regenerate the hashes with:

```bash
sha256sum dist/strategy-signals.zip dist/risk-guard.zip dist/decision-logger.zip
```

| Skill | Uploaded version | Zip SHA-256 | Uploaded at (SGT) |
|---|---|---|---|
| strategy-signals | `1795629869798044` | `c151b809094d32c7af80afd528cb5319bbb9cb1e29401da8c3b979402834d52a` | 2026-11-26 02:04:29 +08 |
| risk-guard | `1795629869219074` | `0b4537681cc6ee47094d7f4fb877370c351e04ac39e9be98a21485330aad9bd9` | 2026-11-26 02:04:29 +08 |
| decision-logger | `1795629870126784` | `0acd7a61781797ab8a0866a63fc4f6652849bb4e9dfaf9e1446036c37488bf32` | 2026-11-26 02:04:30 +08 |

Upload times are derived from the version id (epoch microseconds) converted to
Asia/Singapore. Version ids: risk-guard `skill_00wkeafqcd8g0u1rpa0c`,
strategy-signals `skill_00wkea0h3q1a8pl4vifd`, decision-logger
`skill_00wkeanq56y9suspwe3s`.

## Pinning rule

Agents must be pinned to **these exact versions**. The version id and the zip hash
are the only proof that the deployed skill is the one that was audited; a matching
name with a different id is a different artifact. If a version id does not match
the table, or `sha256sum` of the local zip does not match, re-upload from `dist/`
before running anything that can reach the paper account.

The three zips share the same `references/strategy.yaml` and `references/risk.yaml`
as the workspace `config/` (checked by hash at packaging time): `d7887449…` and
`520caf21…`. Any config change means a new zip, a new upload, and a new row here -
do not edit `references/` inside an installed skill.

## Package verification (2026-11-26 02:04 SGT)

The upload endpoint stores a **repacked** archive, so the server's own
`content_sha256` and `content_size` differ from the zip hashes above (for example
risk-guard: 21,707 B stored vs 21,765 B built). Verification is file-by-file:
`GET /api/v1/cloud/skills/{skill_id}/versions/{version}/content` was downloaded for
each new version and all five files in each matched the local zip and the working
tree byte for byte (README.md, SKILL.md, references/risk.yaml,
references/strategy.yaml, scripts/*.py). No `__pycache__`, no `.pyc`, and the
secrets scan (token/key/JWT/email/long-hex/home-path patterns) was clean.

## Previous versions (superseded 2026-11-26 02:04 SGT)

| Skill | Version | Zip SHA-256 | Superseded because |
|---|---|---|---|
| strategy-signals | `1795613754371914` | `88d305d83c52de3f5e467dc952bd57b6d37f02485ced69c7158d17ae44dc1fab` | stale `references/risk.yaml` (comment-only drift); scripts unchanged |
| risk-guard | `1795613762289968` | `d626e2dacecba639c5b493003a8dc8f1d4d3739410dc3b4271b364f70b9a0eac` | commission-aware day P&L, labelled previous close, calendar-aware `pending_for`, deals/open-order rules by US date, SELL cost-basis precedence |
| decision-logger | `1795613766439238` | `ed483ee1cd808a2feed14757f52e444bc20b7e7761ab9c39d7c7488d7d3db83c` | `log_decision.py` changes plus refreshed `references/risk.yaml` |

Old versions remain fetchable by id; templates pinned to them keep working until
their pin is advanced. At the time of writing the template still pins the three
previous versions - the pin update is a separate, later step.
