#!/usr/bin/env python3
"""Append one JSON line per decision (approved or rejected) to logs/decisions.jsonl,
plus a short human-readable line to logs/decisions.md.

Safety rules enforced here:
  - never write credentials; any pt-... token in a string field is replaced
  - never write a full account number; only the last four digits are stored
  - append-only: existing lines are never rewritten
  - the Slack webhook URL is read from SLACK_WEBHOOK_URL and never logged

Run after risk-guard, with optional fills from the execution step.

Cloud Agent runs start fresh each time and their local files are not a durable
store, so one compact line per decision is also posted to Slack when
SLACK_WEBHOOK_URL is set. Slack is the durable record; logs/ is the local copy.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------------------- config


def _scalar(text):
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        return [_scalar(x) for x in inner.split(",")] if inner else []
    low = text.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("null", "none", ""):
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def parse_yaml_subset(text):
    root, current = {}, None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        key, _, value = line.strip().partition(":")
        value = value.strip()
        if indent == 0:
            if value:
                root[key] = _scalar(value)
                current = None
            else:
                root[key] = {}
                current = key
        elif indent >= 2 and current is not None:
            root[current][key] = _scalar(value)
        else:
            raise ValueError(f"unsupported config line: {raw!r}")
    return root


def find_config(name, explicit=None):
    if explicit:
        return Path(explicit)
    here = Path(__file__).resolve()
    for base in [Path.cwd(), *Path.cwd().parents]:
        cand = base / "config" / name
        if cand.exists():
            return cand
    for base in [here.parent.parent, *here.parent.parent.parents]:
        cand = base / "references" / name
        if cand.exists():
            return cand
    return None


def load_yaml(path):
    if path is None:
        return {}
    text = Path(path).read_text(encoding="utf-8")
    try:
        import yaml
    except ModuleNotFoundError:
        return parse_yaml_subset(text)
    return yaml.safe_load(text) or {}


def et_now():
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("America/New_York"))
    except Exception:
        return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(hours=5)


def frontmatter(path):
    meta = {}
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != "---":
        return meta
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, _, value = line.partition(":")
        if key.strip():
            meta[key.strip()] = value.strip().strip("\"'")
    return meta


def skill_versions():
    bases = []
    env = os.environ.get("SKILLS_DIR")
    if env:
        bases.append(Path(env))
    bases.append(Path(__file__).resolve().parents[2])  # <skills>/
    for base in [Path.cwd(), *Path.cwd().parents]:
        if (base / "skills").is_dir():
            bases.append(base / "skills")
    out = {}
    for base in bases:
        if not base.is_dir():
            continue
        for skill in sorted(p for p in base.iterdir() if p.is_dir()):
            f = skill / "SKILL.md"
            if f.is_file():
                meta = frontmatter(f)
                out[meta.get("name") or skill.name] = meta.get("version", "unversioned")
    return dict(sorted(out.items()))


# ----------------------------------------------------------------------------- util


def scrub(value, full_ids):
    if isinstance(value, str):
        out = value
        for fid in full_ids:
            if fid:
                out = out.replace(fid, "****" + fid[-4:])
        return re.sub(r"pt-[A-Za-z0-9_\-]{8,}", "[redacted-token]", out)
    if isinstance(value, dict):
        return {k: scrub(v, full_ids) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, full_ids) for v in value]
    return value


def append_lines(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    needs_nl = path.exists() and path.stat().st_size > 0
    if needs_nl:
        with path.open("rb") as fh:
            fh.seek(-1, os.SEEK_END)
            needs_nl = fh.read(1) != b"\n"
    with path.open("a", encoding="utf-8") as fh:
        if needs_nl:
            fh.write("\n")
        for line in lines:
            fh.write(line + "\n")


def match_fill(fills, symbol, side):
    hits = [f for f in fills if str(f.get("symbol", "")).upper().replace("US.", "") == symbol.replace("US.", "")
            and str(f.get("side", "")).upper() == side]
    if not hits:
        return None
    qty = sum(float(f.get("fill_qty") or 0) for f in hits)
    notional = sum(float(f.get("fill_qty") or 0) * float(f.get("fill_price") or 0) for f in hits)
    price = notional / qty if qty else None
    order_ids = [str(f["order_id"]) for f in hits if f.get("order_id")]
    return {"order_id": ",".join(order_ids) if order_ids else None,
            "fill_price": round(price, 4) if price else None,
            "fill_qty": int(qty) if qty else None}


def post_slack(webhook, lines):
    """POST each decision as one compact message. Returns (sent, errors)."""
    sent, errors = 0, []
    for line in lines:
        body = json.dumps({"text": line}, ensure_ascii=True).encode("utf-8")
        req = urllib.request.Request(
            webhook, data=body, method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                if 200 <= resp.status < 300:
                    sent += 1
                else:
                    errors.append(f"HTTP {resp.status}")
        except Exception as exc:  # noqa: BLE001 - every failure mode means "not recorded"
            errors.append(exc.__class__.__name__)
    return sent, errors


# ----------------------------------------------------------------------------- main


def main():
    ap = argparse.ArgumentParser(description="Append decisions to logs/decisions.jsonl and logs/decisions.md")
    ap.add_argument("--proposals", required=True, help="strategy-signals JSON")
    ap.add_argument("--verdicts", required=True, help="risk-guard JSON")
    ap.add_argument("--account", required=True, help="account state JSON used for the verdict")
    ap.add_argument("--fills", help="optional JSON list of {symbol, side, order_id, fill_price, fill_qty}")
    ap.add_argument("--run-id")
    ap.add_argument("--agent-name", default="moomoo-trading-agent")
    ap.add_argument("--agent-version", default="0.1.0")
    ap.add_argument("--logs-dir")
    ap.add_argument("--config-risk")
    ap.add_argument("--notes", default="")
    ap.add_argument("--no-slack", action="store_true",
                    help="skip the Slack post even if SLACK_WEBHOOK_URL is set (local files only)")
    args = ap.parse_args()

    risk = load_yaml(find_config("risk.yaml", args.config_risk))
    proposals = json.loads(Path(args.proposals).read_text(encoding="utf-8"))
    verdicts = json.loads(Path(args.verdicts).read_text(encoding="utf-8"))
    account = json.loads(Path(args.account).read_text(encoding="utf-8"))
    fills = json.loads(Path(args.fills).read_text(encoding="utf-8")) if args.fills else []
    if isinstance(fills, dict):
        fills = list(fills.values())

    full_ids = [str(risk.get("competition_account_id") or ""), str(account.get("account_id") or "")]
    full_ids = [f for f in full_ids if f]
    acct_id = str(account.get("account_id") or risk.get("competition_account_id") or "")
    acct_last4 = re.sub(r"[^0-9A-Za-z]", "", acct_id)[-4:] or "????"

    if args.logs_dir:
        logs_dir = Path(args.logs_dir)
    else:
        logs_dir = None
        for base in [Path.cwd(), *Path.cwd().parents]:
            if (base / "logs").is_dir():
                logs_dir = base / "logs"
                break
        logs_dir = logs_dir or Path.cwd() / "logs"

    now_utc = dt.datetime.now(dt.timezone.utc)
    now_et = et_now()
    ts_utc = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    ts_et = now_et.strftime("%Y-%m-%dT%H:%M:%S%z") if now_et.tzinfo else now_et.strftime("%Y-%m-%dT%H:%M:%S") + "-0500"
    run_id = args.run_id or f"run-{now_utc.strftime('%Y%m%dT%H%M%SZ')}-{os.urandom(3).hex()}"
    versions = skill_versions()

    by_key = {}
    for p in proposals.get("actions", []):
        by_key.setdefault((p.get("symbol"), str(p.get("side", "")).upper()), []).append(p)

    json_lines, md_lines = [], []
    pnl_source = (verdicts.get("run") or {}).get("day_pnl_source")
    pnl_basis = (verdicts.get("run") or {}).get("day_pnl_basis")
    for v in verdicts.get("actions", []):
        key = (v.get("symbol"), str(v.get("side", "")).upper())
        prop = (by_key.get(key) or [{}])[0]
        proposed_action = {
            "side": prop.get("side") or v.get("side"),
            "qty": prop.get("qty", v.get("qty_proposed")),
            "limit_price": prop.get("limit_price", v.get("limit_price")),
            "sleeve": prop.get("sleeve", v.get("sleeve")),
            "reason": prop.get("reason", v.get("reason")),
        }
        fill = match_fill(fills, v.get("symbol", ""), str(v.get("side", "")).upper())
        note_bits = [args.notes] if args.notes else []
        if v.get("detail"):
            note_bits.append(v["detail"])
        for r in v.get("reductions") or []:
            note_bits.append(f"resized {r['from']}->{r['to']} by {r['rule']}")
        if verdicts.get("halt") and not (
                v.get("verdict") == "APPROVED" and str(v.get("side", "")).upper() == "SELL"):
            note_bits.append("account in drawdown halt; liquidation required")
        if not verdicts.get("account_check", {}).get("ok"):
            note_bits.insert(0, "account identity/state check failed")

        record = {
            "timestamp_utc": ts_utc,
            "timestamp_et": ts_et,
            "run_id": run_id,
            "agent_name": args.agent_name,
            "agent_version": args.agent_version,
            "skill_versions": versions,
            "symbol": v.get("symbol"),
            "proposed_action": proposed_action,
            "risk_verdict": v.get("verdict"),
            "rule_triggered": v.get("rule"),
            "pending_for": v.get("pending_for"),
            "day_pnl_source": pnl_source,
            "day_pnl_basis": pnl_basis,
            "order_id": fill["order_id"] if fill else None,
            "fill_price": fill["fill_price"] if fill else None,
            "fill_qty": fill["fill_qty"] if fill else None,
            "account_id_last4": acct_last4,
            "notes": scrub("; ".join(n for n in note_bits if n), full_ids),
        }
        record = scrub(record, full_ids)
        json_lines.append(json.dumps(record, ensure_ascii=True, separators=(",", ":")))

        pa = record["proposed_action"]
        fill_txt = ""
        if record["fill_qty"]:
            fill_txt = f" | fill {record['fill_price']} x{record['fill_qty']} ({record['order_id']})"
        md_lines.append(
            f"- {ts_et[:16].replace('T', ' ')} ET | {run_id} | {pa['side']} {record['symbol']} "
            f"x{pa['qty']} @ {pa['limit_price']} | {record['risk_verdict']}"
            f"{' (' + record['rule_triggered'] + ')' if record['rule_triggered'] else ''}"
            f"{fill_txt} | acct ****{acct_last4}"
            f"{' | pending ' + record['pending_for'] if record['pending_for'] else ''}"
            f"{' | pnl ' + pnl_source if pnl_source else ''}"
        )

    append_lines(logs_dir / "decisions.jsonl", json_lines)
    append_lines(logs_dir / "decisions.md", md_lines)
    print(f"{len(json_lines)} decisions -> {logs_dir / 'decisions.jsonl'} and {logs_dir / 'decisions.md'}")
    for line in md_lines:
        print(line)

    webhook = os.environ.get("SLACK_WEBHOOK_URL", "").strip()
    if args.no_slack:
        print("Slack post skipped (--no-slack); local files are not a durable record in Cloud Agent runs.")
        return
    if not webhook:
        print("SLACK_WEBHOOK_URL not set: decisions are in local files only, which do not persist "
              "across scheduled Cloud Agent runs.")
        return
    if not md_lines:
        return
    sent, errors = post_slack(webhook, md_lines)
    print(f"Slack: {sent}/{len(md_lines)} decisions posted to the durable record.")
    if errors:
        print(f"Slack post FAILED for {len(errors)} decision(s) ({', '.join(errors)}); "
              "those decisions are only in the non-durable local files.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
