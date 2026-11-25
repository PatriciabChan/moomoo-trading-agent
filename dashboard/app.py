#!/usr/bin/env python3
"""Read-only local dashboard for the moomoo paper-trading agent.

Renders only what is already on disk: archived run records, the decision logs,
the frozen backtest report, reports/*.png and the agent's own config/registry
files. No moomoo calls, no Qoder API calls except the explicit Refresh action,
which shells out to scripts/pull_runs.py server-side. No credentials are read
here, and nothing that reaches the browser carries a token or a full account id.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Flask, abort, jsonify, send_from_directory

ROOT = Path(__file__).resolve().parent.parent
SGT = timezone(timedelta(hours=8))
NY = ZoneInfo("America/New_York")
RUNS_DIR = ROOT / "logs" / "runs"
STALE_MINUTES = 60
ACCOUNT_TERMINAL_STATUSES = {4}  # filled — the only terminal value in saved records

app = Flask(__name__, static_folder=str(ROOT / "dashboard" / "static"), static_url_path="/static")
app.config["JSON_SORT_KEYS"] = False


# ---------------------------------------------------------------- utilities

def _account_id():
    m = re.search(r'competition_account_id:\s*"?(\d+)"?', read_text(ROOT / "config" / "risk.yaml"))
    return m.group(1) if m else None


ACCOUNT_ID = None


def mask(text):
    """Strip anything that must not reach a browser."""
    global ACCOUNT_ID
    if not text:
        return text
    if ACCOUNT_ID is None:
        ACCOUNT_ID = _account_id()
    text = str(text)
    if ACCOUNT_ID:
        text = text.replace(ACCOUNT_ID, "****" + ACCOUNT_ID[-4:])
    text = re.sub(r"(?i)bearer\s+\S+", "Bearer ***", text)
    text = re.sub(r"\b[0-9a-fA-F]{32,}\b", "***", text)
    return text


def read_text(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def parse_sgt(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S SGT").replace(tzinfo=SGT)
    except ValueError:
        return None


def iso_sgt(dt):
    return dt.astimezone(SGT).strftime("%Y-%m-%d %H:%M:%S") if dt else None


def iso_utc(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M") if dt else None


def to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def extract_objects(text, key):
    """Objects of the JSON array `key` that are complete inside a truncated excerpt."""
    match = re.search(r'"%s"\s*:\s*\[' % re.escape(key), text or "")
    if not match:
        return [], False
    out, i, truncated = [], match.end(), False
    while True:
        while i < len(text) and text[i] in " ,\r\n\t":
            i += 1
        if i >= len(text):
            truncated = True
            break
        if text[i] == "]":
            break
        if text[i] != "{":
            truncated = True
            break
        start, depth, in_str, esc = i, 0, False, False
        while i < len(text):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        else:
            truncated = True
            break
        try:
            out.append(json.loads(text[start:i + 1]))
        except ValueError:
            truncated = True
            break
        i += 1
    return out, truncated


# ---------------------------------------------------------------- run records

def iter_runs():
    records = []
    for path in sorted(RUNS_DIR.glob("**/*.json")):
        record = read_json(path)
        if not isinstance(record, dict):
            continue
        schedule = record.get("schedule") if isinstance(record.get("schedule"), dict) else {}
        ts = parse_sgt(record.get("completed_at_sgt")) or parse_sgt(record.get("created_at_sgt"))
        name = schedule.get("name")
        kind = "schedule" if name else "manual"
        if not name:
            stem = path.stem
            name = "exectest" if stem.startswith("exectest") else stem.split("-")[0]
        records.append({
            "path": path,
            "record": record,
            "ts": ts,
            "kind": kind,
            "schedule_name": name,
            "run_id": record.get("run_id") or record.get("session_id") or path.stem,
        })
    records.sort(key=lambda r: r["ts"] or datetime.min.replace(tzinfo=SGT))
    return records


def cash_of(record):
    """Last successful cash_info in the run: (total_asset, balance, note)."""
    asset = balance = None
    for call in record.get("mcp_tool_calls") or []:
        if call.get("name") != "sim_trade_cash_info" or call.get("is_error"):
            continue
        excerpt = call.get("result_excerpt") or ""
        try:
            data = json.loads(excerpt).get("data") or {}
        except ValueError:
            data = {}
        a = to_float(data.get("total_asset")) if data else None
        b = to_float(data.get("balance")) if data else None
        if a is None:
            m = re.search(r'"total_asset":"([0-9.]+)"', excerpt)
            a = float(m.group(1)) if m else None
            m = re.search(r'"balance":"([0-9.]+)"', excerpt)
            b = float(m.group(1)) if m else None
        if a is not None:
            asset, balance = a, b
    return asset, balance


def _segments(text, first_field):
    """Row prefixes of a JSON array whose objects are cut by the 400-char capture."""
    starts = [m.start() for m in re.finditer(r'\{"%s":' % re.escape(first_field), text or "")]
    return [text[s:e] for s, e in zip(starts, starts[1:] + [len(text)])]


def _fields(segment, names):
    out = {}
    for name in names:
        m = re.search(r'"%s":("(?:[^"\\]|\\.)*"|null|[^,}]+)' % re.escape(name), segment)
        if not m:
            continue
        raw = m.group(1)
        if raw == "null":
            out[name] = None
        elif raw.startswith('"'):
            try:
                out[name] = json.loads(raw)
            except ValueError:
                out[name] = raw.strip('"')
        else:
            out[name] = raw
    return out


def position_rows(record):
    rows, truncated = [], False
    for call in record.get("mcp_tool_calls") or []:
        if call.get("name") != "sim_trade_position_list":
            continue
        excerpt = call.get("result_excerpt") or ""
        _, cut = extract_objects(excerpt, "positions")
        truncated = truncated or cut
        for seg in _segments(excerpt, "buy_avg_price"):
            obj = _fields(seg, ("symbol", "qty", "mv", "cost_price", "cur_price", "profit"))
            if not obj.get("symbol"):
                continue
            rows.append({
                "symbol": obj.get("symbol"),
                "qty": to_float(obj.get("qty")),
                "mv": to_float(obj.get("mv")),
                "cost_price": to_float(obj.get("cost_price")),
                "cur_price": to_float(obj.get("cur_price")),
                "profit": to_float(obj.get("profit")),
            })
    return rows, truncated


def order_rows(records):
    """Every order row visible anywhere in the archive, deduped by order id."""
    rows, truncated = {}, False
    for entry in records:
        for call in entry["record"].get("mcp_tool_calls") or []:
            if call.get("name") != "sim_trade_history_order_list":
                continue
            excerpt = call.get("result_excerpt") or ""
            _, cut = extract_objects(excerpt, "orders")
            truncated = truncated or cut
            for seg in _segments(excerpt, "aux_price"):
                obj = _fields(seg, ("order_id", "symbol", "side", "qty", "cum_qty",
                                    "avg_fill_price", "price", "status", "create_time", "text"))
                if not obj.get("order_id"):
                    continue
                oid = str(obj["order_id"])
                row = rows.get(oid) or {}
                for key in ("symbol", "text"):
                    if obj.get(key):
                        row[key] = obj[key]
                for key in ("qty", "cum_qty", "avg_fill_price", "price"):
                    if obj.get(key) is not None:
                        row[key] = to_float(obj[key])
                if obj.get("create_time"):
                    row["create_time"] = str(obj["create_time"])
                if obj.get("side") is not None:
                    side = to_float(obj["side"])
                    row["side"] = {1: "BUY", 2: "SELL"}.get(int(side), str(side)) if side is not None else None
                if obj.get("status") is not None:
                    status = to_float(obj["status"])
                    row["status"] = int(status) if status is not None else None
                rows[oid] = row
    out = []
    for oid, row in rows.items():
        created = None
        if row.get("create_time"):
            created = datetime.fromtimestamp(int(row["create_time"]) / 1e6, tz=timezone.utc).astimezone(SGT)
        out.append({
            "order_id": oid,
            "symbol": row.get("symbol"),
            "side": row.get("side"),
            "qty": row.get("qty"),
            "cum_qty": row.get("cum_qty"),
            "limit_price": row.get("price"),
            "fill_price": row.get("avg_fill_price"),
            "status": row.get("status"),
            "created_sgt": iso_sgt(created),
            "created_ms": int(created.timestamp() * 1000) if created else None,
            "text": mask(row.get("text")),
        })
    out.sort(key=lambda r: r["created_ms"] or 0)
    return out, truncated


PNL_RE = re.compile(r"Day P&L[*\s]*:[*\s]*[−+\-]?\$?[0-9]")
PNL_NUM_RE = re.compile(r"Day P&L[*\s]*:[*\s]*([−+\-]?)\$?([0-9][0-9,]*(?:\.[0-9]+)?)")


def day_pnl_of(record):
    message = record.get("final_message") or ""
    match = PNL_NUM_RE.search(message)
    if not match:
        return None
    sign = -1.0 if match.group(1) in ("−", "-") else 1.0
    value = sign * float(match.group(2).replace(",", ""))
    tail = message[match.end(): match.end() + 240]
    head = message[max(0, match.start() - 40): match.end()]
    haystack = head + tail
    known = {"no_exposure_today", "positions_reconstruction", "total_asset_vs_prior_close",
             "account.day_pnl", "session_close"}
    labelled = re.search(r"[Ss]ource:?\s*`([A-Za-z_.]+)`", haystack)
    if labelled and labelled.group(1) in known:
        source = labelled.group(1)
    elif "positions_reconstruction" in haystack:
        source = "positions_reconstruction"
    elif "no_exposure_today" in haystack:
        source = "no_exposure_today"
    elif "total_asset" in haystack:
        source = "total_asset_vs_prior_close"
    else:
        source = None
    note = re.split(r"\n", tail.strip(), maxsplit=1)[0]
    return {"value": value, "source": source, "note": mask(note.strip("*. ")).replace("`", "")[:160]}


# ---------------------------------------------------------------- decisions

def decision_rows():
    rows = []
    jsonl = []
    for line in read_text(ROOT / "logs" / "decisions.jsonl").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            jsonl.append(entry)
    by_run = {}
    for entry in jsonl:
        by_run.setdefault(entry.get("run_id"), entry)

    seen = set()
    for line in read_text(ROOT / "logs" / "decisions.md").splitlines():
        if not line.startswith("- "):
            continue
        cells = [c.strip() for c in line[2:].split(" | ")]
        if len(cells) < 4:
            continue
        time_et, run_id = cells[0], cells[1]
        words = {"APPROVED", "REJECTED", "NO_ACTION", "NO-ACTION", "MONITOR_OK", "HALTED"}
        first = cells[2].split()[0]
        second = cells[3].split()[0] if len(cells) > 3 else ""
        if first in words and second not in words:
            verdict, action = cells[2], cells[3]
        else:
            action, verdict = cells[2], cells[3]
        rest = cells[4:]
        if rest and rest[-1].startswith("acct"):
            rest = rest[:-1]
        detail = " | ".join(c for c in rest if "reconstructed from run record" not in c)
        entry = by_run.get(run_id, {})
        parenthetical = re.search(r"\(([^)]+)\)", verdict)
        fill = re.search(r"fill ([0-9.]+) x(\d+) \(order (\d+)\)", line)
        rule = parenthetical.group(1) if parenthetical else entry.get("rule_triggered")
        category = verdict.split()[0]
        if "account_identity" in (rule or "") or "authorization" in line or category == "HALTED":
            category = "AUTH_FAILED"
        source = entry.get("day_pnl_source")
        if not source:
            m = re.search(r"pnl ([a-z_]+)$", line.strip())
            source = m.group(1) if m else None
        rows.append({
            "time_et": time_et,
            "run_id": run_id,
            "action": mask(action)[:160],
            "verdict": category,
            "verdict_detail": mask(verdict),
            "rule": mask(rule) if rule else None,
            "source": source,
            "reconstructed": bool(entry.get("reconstructed")) or "reconstructed from run record" in line,
            "order_id": entry.get("order_id") or (fill.group(3) if fill else None),
            "fill_price": entry.get("fill_price") if entry.get("fill_price") is not None else (float(fill.group(1)) if fill else None),
            "fill_qty": entry.get("fill_qty") if entry.get("fill_qty") is not None else (int(fill.group(2)) if fill else None),
            "note": mask(detail or entry.get("notes") or "")[:220],
            "from": "decisions.md",
        })
        seen.add(run_id)
    for entry in jsonl:
        if entry.get("run_id") in seen:
            continue
        verdict = entry.get("risk_verdict") or "NO_ACTION"
        rows.append({
            "time_et": (entry.get("timestamp_et") or "")[:16].replace("T", " "),
            "run_id": entry.get("run_id"),
            "action": mask(((entry.get("proposed_action") or {}).get("side") or "") + " " + str((entry.get("proposed_action") or {}).get("qty") or "")).strip(),
            "verdict": "AUTH_FAILED" if entry.get("rule_triggered") == "account_identity" else verdict,
            "verdict_detail": verdict,
            "rule": entry.get("rule_triggered"),
            "source": entry.get("day_pnl_source"),
            "reconstructed": bool(entry.get("reconstructed")),
            "order_id": entry.get("order_id"),
            "fill_price": entry.get("fill_price"),
            "fill_qty": entry.get("fill_qty"),
            "note": mask(entry.get("notes") or "")[:220],
            "from": "decisions.jsonl",
        })
    rows.sort(key=lambda r: r["time_et"], reverse=True)
    return rows


# ---------------------------------------------------------------- config files

def risk_config():
    text = read_text(ROOT / "config" / "risk.yaml")
    config = {}
    for key in ("competition_account_id", "competition_account_name", "max_positions",
                "max_position_pct", "max_gross_exposure_pct", "max_daily_loss_pct",
                "max_drawdown_pct", "risk_per_trade_pct"):
        m = re.search(r"^%s:\s*\"?([^\"#\n]+)\"?" % key, text, re.M)
        if m:
            config[key] = m.group(1).strip()
    return config


CRON_FIELDS = (("minute", 0, 59), ("hour", 0, 23), ("dom", 1, 31), ("month", 1, 12), ("dow", 0, 6))


def _cron_field(spec, value, lo, hi):
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, step_raw = part.split("/", 1)
            step = int(step_raw)
        if part == "*":
            start, end = lo, hi
        elif "-" in part:
            a, b = part.split("-", 1)
            start, end = int(a), int(b)
        else:
            start = end = int(part)
        if start <= value <= end and (value - start) % step == 0:
            return True
    return False


def next_cron(expr, tzname, after):
    try:
        tz = ZoneInfo(tzname)
    except Exception:
        tz = timezone(timedelta(hours=-5), "EST")
    minute, hour, dom, month, dow = expr.split()
    local = after.astimezone(tz).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(60 * 24 * 370):
        cron_dow = (local.weekday() + 1) % 7
        day_ok = True
        if dom != "*" and dow != "*":
            day_ok = _cron_field(dom, local.day, 1, 31) or _cron_field(dow, cron_dow, 0, 6)
        else:
            day_ok = _cron_field(dom, local.day, 1, 31) and _cron_field(dow, cron_dow, 0, 6)
        if (_cron_field(minute, local.minute, 0, 59) and _cron_field(hour, local.hour, 0, 23)
                and _cron_field(month, local.month, 1, 12) and day_ok):
            return local
        local += timedelta(minutes=1)
    return None


def schedules(after):
    text = read_text(ROOT / "agents" / "SCHEDULES.md")
    out = []
    for line in text.splitlines():
        m = re.match(r"^\|\s*`(sched_[0-9a-f]+)`\s*\|([^|]+)\|([^|]+)\|([^|]+)\|", line)
        if not m:
            continue
        sid, name, trigger, tzname = m.group(1), m.group(2).strip(), m.group(3).strip(), m.group(4).strip()
        cron = re.search(r"cron `([^`]+)`", trigger)
        once = re.search(r"once `([^`]+)`", trigger)
        if cron:
            nxt = next_cron(cron.group(1), tzname, after)
            kind, spec = "cron", cron.group(1)
        elif once:
            moment = datetime.fromisoformat(once.group(1).replace("Z", "+00:00"))
            nxt = moment if moment > after else None
            kind, spec = "once", once.group(1)
        else:
            nxt, kind, spec = None, "unknown", trigger
        out.append({"id": sid, "name": name, "kind": kind, "spec": spec,
                    "tz": tzname, "next_sgt": iso_sgt(nxt), "next_utc": iso_utc(nxt),
                    "next_passed": kind == "once" and nxt is None})
    return out


def pinned_skills():
    text = read_text(ROOT / "agents" / "VERSIONS.md").split("## Pinning rule")[0]
    out = []
    for line in text.splitlines():
        m = re.match(r"^\|\s*(strategy-signals|risk-guard|decision-logger)\s*\|\s*`(\d+)`\s*\|\s*`([0-9a-f]{64})`\s*\|\s*([^|]+)\|", line)
        if m:
            out.append({"skill": m.group(1), "version": m.group(2),
                        "sha256": m.group(3), "uploaded_sgt": m.group(4).strip()})
    return out


# ---------------------------------------------------------------- backtest

def md_section(text, heading):
    m = re.search(r"^## %s\s*$" % re.escape(heading), text, re.M)
    if not m:
        return ""
    rest = text[m.end():]
    nxt = re.search(r"^## ", rest, re.M)
    return rest[:nxt.start()] if nxt else rest


def md_table(body, header_startswith=None):
    rows, in_table = [], False
    for line in body.splitlines():
        if not line.strip().startswith("|"):
            if in_table and rows:
                break
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not in_table:
            if header_startswith and not cells[0].startswith(header_startswith):
                continue
            in_table = True
            rows.append(cells)
            continue
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        rows.append(cells)
    return rows


def backtest():
    text = read_text(ROOT / "reports" / "backtest_report.md")
    start_equity = 100000.0
    m = re.search(r"Starting equity US\$([0-9,]+)", text)
    if m:
        start_equity = float(m.group(1).replace(",", ""))

    core_body = md_section(text, "Configured strategy: core only")
    core_rows = md_table(core_body, "Metric")
    core_metrics = []
    for cells in core_rows[1:]:
        if len(cells) >= 4:
            core_metrics.append({"metric": cells[0], "in_sample": cells[1],
                                 "out_of_sample": cells[2], "benchmark": cells[3]})
    core_header = core_rows[0][1:] if core_rows else []

    guard_body = md_section(text, "Risk-guard rules (config/risk.yaml)")
    guard_rows = md_table(guard_body, "Metric")
    whole_metrics, whole_header = [], []
    if guard_rows:
        whole_header = guard_rows[0][1:]
        for cells in guard_rows[1:]:
            if len(cells) >= 4:
                whole_metrics.append({"metric": cells[0], "no_guard": cells[1],
                                      "halt": cells[2], "reset": cells[3]})
    guard_notes = [mask(line.strip("- ").strip()) for line in guard_body.splitlines()
                   if line.strip().startswith("- **")]

    acceptance = []
    for cells in md_table(md_section(text, "Acceptance checks (pre-registered)"))[1:]:
        if len(cells) >= 5:
            acceptance.append({"check": cells[0], "pass_mark": cells[1], "result": cells[2],
                               "verdict": cells[3], "action": cells[4]})

    horizon = md_table(md_section(text, "Competition-horizon risk (core-only, guard with 20-day reset)"), "Statistic")

    decision_doc = ROOT / "docs" / "decisions" / "2026-11-26-riskoff-variant.md"
    first_line = read_text(decision_doc).splitlines()
    title = first_line[0].lstrip("# ").strip() if first_line else "Decision record"

    return {
        "start_equity": start_equity,
        "core": {"header": core_header, "rows": core_metrics},
        "whole": {"header": whole_header, "rows": whole_metrics, "notes": guard_notes,
                  "label": "whole period 2015-01-02 – 2026-11-24, guard: 20-day reset"},
        "acceptance": acceptance,
        "horizon": [{"statistic": r[0], "worst_10d": r[1]} for r in horizon[1:] if len(r) >= 2],
        "charts": [
            {"file": "equity_curve.png", "title": "Equity curve",
             "caption": "Core-only vs guarded equity vs SPY, with drawdown panel (backtest, not live)."},
            {"file": "variant_riskoff.png", "title": "Risk-off variant",
             "caption": "T-bill risk-off sleeve evaluated and not adopted — see the decision record."},
        ],
        "decision": {"title": title, "path": "docs/decisions/2026-11-26-riskoff-variant.md"},
    }


# ---------------------------------------------------------------- summary

def build_summary():
    now = datetime.now(tz=SGT)
    records = iter_runs()
    config = risk_config()
    last4 = str(config.get("competition_account_id", ""))[-4:]
    warnings = []

    points, missing_cash = [], []
    for entry in records:
        if entry["ts"] is None:
            warnings.append(f"record without a timestamp: {entry['path'].name}")
            continue
        asset, balance = cash_of(entry["record"])
        if asset is None:
            missing_cash.append(entry["run_id"])
            continue
        points.append({
            "t": int(entry["ts"].timestamp() * 1000),
            "t_sgt": iso_sgt(entry["ts"]),
            "asset": asset,
            "cash": balance,
            "run": entry["run_id"],
            "schedule": entry["schedule_name"],
            "kind": entry["kind"],
            "status": entry["record"].get("status"),
        })
    if missing_cash:
        warnings.append("no parseable cash_info in: " + ", ".join(missing_cash))

    orders, orders_truncated = order_rows(records)
    if orders_truncated:
        warnings.append("order-list results are archived truncated at 400 chars; only the first rows of each pull are visible")

    strategy = backtest()
    peak_floor = strategy["start_equity"]
    peak = max([peak_floor] + [p["asset"] for p in points]) if points else peak_floor
    dd_series = []
    for p in points:
        dd_series.append({**p, "dd_pct": (p["asset"] / peak - 1) * 100})
    now_asset = points[-1]["asset"] if points else None

    # header
    newest = records[-1] if records else None
    header = {
        "total_asset": points[-1]["asset"] if points else None,
        "cash": points[-1]["cash"] if points else None,
        "record_sgt": iso_sgt(newest["ts"]) if newest and newest["ts"] else None,
        "record_run": newest["run_id"] if newest else None,
        "record_kind": newest["kind"] if newest else None,
        "age_minutes": round((now - newest["ts"]).total_seconds() / 60, 1) if newest and newest["ts"] else None,
        "stale": bool(newest and newest["ts"] and (now - newest["ts"]) > timedelta(minutes=STALE_MINUTES)),
    }

    # day pnl: newest run that reported one
    day_pnl = None
    for entry in reversed(records):
        found = day_pnl_of(entry["record"])
        if found:
            day_pnl = {**found, "run": entry["run_id"], "at_sgt": iso_sgt(entry["ts"])}
            break
    if day_pnl is None:
        for row in reversed(decision_rows()):
            if row.get("note") and "day P&L" in row["note"]:
                m = re.search(r"day P&L (-?[0-9.]+)", row["note"])
                if m:
                    day_pnl = {"value": float(m.group(1)), "source": row.get("source"),
                               "note": None, "run": row["run_id"], "at_sgt": row["time_et"]}
                    break

    base = now_asset or peak_floor
    daily_budget = peak_floor * float(config.get("max_daily_loss_pct", 0.015))
    dd_now = (base / peak - 1) * 100
    dd_max = min([0.0] + [p["dd_pct"] for p in dd_series])
    halt_pct = -float(config.get("max_drawdown_pct", 0.05)) * 100

    # positions from newest record
    positions, pos_truncated = [], False
    if newest:
        positions, pos_truncated = position_rows(newest["record"])
    if pos_truncated:
        warnings.append("newest position list is archived truncated; only complete position objects are shown")
    held = [p for p in positions if (p["qty"] or 0) > 0]
    residue = [p for p in positions if (p["qty"] or 0) == 0]
    gross_value = sum((p["mv"] or 0) for p in held)
    gross_pct = gross_value / base * 100 if base else 0.0
    open_orders = [o for o in orders
                   if (o["cum_qty"] or 0) < (o["qty"] or 0) and o["status"] not in ACCOUNT_TERMINAL_STATUSES]

    # automation
    sched_list = schedules(now)
    for sched in sched_list:
        mine = [r for r in records if r["schedule_name"] == sched["name"]]
        sched["run_count"] = len(mine)
        if mine:
            last = mine[-1]
            sched["last_status"] = last["record"].get("status")
            sched["last_run_sgt"] = iso_sgt(last["ts"])
            sched["last_run_id"] = last["run_id"]
        else:
            sched["last_status"] = None
            sched["last_run_sgt"] = None
            sched["last_run_id"] = None
    manual_runs = [r for r in records if r["kind"] == "manual"]

    fills = [o for o in orders if o["status"] in ACCOUNT_TERMINAL_STATUSES or (o["cum_qty"] or 0) > 0]
    for fill in fills:
        nearest = None
        if fill["created_ms"] and points:
            nearest = min(points, key=lambda p: abs(p["t"] - fill["created_ms"]))
        fill["marker_asset"] = nearest["asset"] if nearest else (points[0]["asset"] if points else None)

    summary = {
        "generated_at_sgt": iso_sgt(now),
        "account": {"last4": last4, "name": config.get("competition_account_name")},
        "config": {
            "max_daily_loss_pct": config.get("max_daily_loss_pct"),
            "max_drawdown_pct": config.get("max_drawdown_pct"),
            "max_gross_exposure_pct": config.get("max_gross_exposure_pct"),
            "max_positions": config.get("max_positions"),
            "max_position_pct": config.get("max_position_pct"),
        },
        "header": header,
        "equity": {
            "points": points,
            "drawdown": dd_series,
            "fills": fills,
            "peak": peak,
            "peak_floor": peak_floor,
            "halt_equity": peak * (1 + halt_pct / 100),
            "dd_now_pct": dd_now,
            "dd_max_pct": dd_max,
            "halt_pct": halt_pct,
        },
        "risk": {
            "day_pnl": {**(day_pnl or {}), "budget": -daily_budget,
                        "pct_of_budget": (abs(day_pnl["value"]) / daily_budget * 100) if day_pnl else None,
                        "limit_pct": float(config.get("max_daily_loss_pct", 0.015)) * 100},
            "drawdown": {"now_pct": dd_now, "max_pct": dd_max, "halt_pct": halt_pct,
                         "peak": peak, "halt_equity": peak * (1 + halt_pct / 100)},
            "gross": {"value": gross_value, "pct": gross_pct,
                      "cap_pct": float(config.get("max_gross_exposure_pct", 0.6)) * 100,
                      "total_asset": base},
        },
        "positions": {
            "held": held,
            "residue": residue,
            "source_run": newest["run_id"] if newest else None,
            "source_sgt": iso_sgt(newest["ts"]) if newest and newest["ts"] else None,
            "capture_truncated": pos_truncated,
            "open_orders": open_orders,
            "orders_seen": len(orders),
            "order_capture_truncated": orders_truncated,
            "terminal_statuses": sorted(ACCOUNT_TERMINAL_STATUSES),
        },
        "decisions": decision_rows(),
        "automation": {
            "schedules": sched_list,
            "manual_runs": [{"run": r["run_id"], "at_sgt": iso_sgt(r["ts"]),
                             "status": r["record"].get("status")} for r in manual_runs],
            "skills": pinned_skills(),
            "run_records": len(records),
        },
        "strategy": strategy,
        "warnings": warnings,
    }
    return summary


# ---------------------------------------------------------------- routes

@app.get("/")
def index():
    response = send_from_directory(app.static_folder, "index.html")
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/summary")
def api_summary():
    return jsonify(build_summary())


@app.post("/api/refresh")
def api_refresh():
    script = ROOT / "scripts" / "pull_runs.py"
    if not script.exists():
        return jsonify({"ok": False, "error": "scripts/pull_runs.py not found"}), 404
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    try:
        proc = subprocess.run([sys.executable, str(script)], cwd=str(ROOT), env=env,
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=600)
        output = (proc.stdout or "") + (proc.stderr or "")
        lines = [mask(line) for line in output.splitlines() if line.strip()][-40:]
        return jsonify({"ok": proc.returncode == 0, "exit_code": proc.returncode,
                        "tail": lines, "ran_at_sgt": iso_sgt(datetime.now(tz=SGT))})
    except subprocess.TimeoutExpired:
        return jsonify({"ok": False, "error": "pull_runs.py timed out after 600 s"}), 504


@app.get("/charts/<name>")
def chart_file(name):
    if name not in {"equity_curve.png", "variant_riskoff.png"}:
        abort(404)
    return send_from_directory(ROOT / "reports", name)


@app.get("/decision-record")
def decision_record():
    path = ROOT / "docs" / "decisions" / "2026-11-26-riskoff-variant.md"
    if not path.exists():
        abort(404)
    body = read_text(path)
    html = ("<!doctype html><meta charset='utf-8'><title>Decision record</title>"
            "<style>body{background:#12161c;color:#d7dde6;font:14px/1.55 ui-monospace,Consolas,monospace;"
            "max-width:900px;margin:40px auto;padding:0 20px}pre{white-space:pre-wrap}a{color:#7fb4ff}</style>"
            "<p><a href='/'>&larr; dashboard</a></p><pre>" + _escape(body) + "</pre>")
    return html, 200, {"Content-Type": "text/html; charset=utf-8"}


def _escape(text):
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


if __name__ == "__main__":
    port = int(os.environ.get("DASHBOARD_PORT", "8811"))
    print(f"dashboard: http://127.0.0.1:{port}  (read-only; Ctrl-C to stop)")
    app.run(host="127.0.0.1", port=port, debug=False)
