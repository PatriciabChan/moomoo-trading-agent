# skills/

Each subfolder is one self-contained skill with a narrow contract. Skills are
developed here, then zipped into `dist/` for installation. Keeping them separate
means risk logic can be audited independently of signal logic.

- `strategy-signals/` — turns market data into candidate trade signals.
- `risk-guard/` — vetoes or resizes signals against the rules in `config/risk.yaml`.
- `decision-logger/` — appends every accept/reject to `logs/decisions.jsonl`.

Each folder is self-contained: `SKILL.md` (contract), `scripts/` (implementation) and
`references/` (copies of `config/strategy.yaml` and `config/risk.yaml`, used when the
skill runs in Cloud Agents without the repo's `config/` folder).
