#!/usr/bin/env python3
"""Pull scheduled-run records for the moomoo Cloud Agent schedules.

Read-only on the Qoder side: GET requests to api.qoder.com only. QODER_PAT is
read from .env and sent to that host alone; it is never printed.

For every run not saved yet, writes
    logs/runs/<SGT date>/<schedule>-<run_id>.json
with the run metadata, the final message, and every MCP tool call with its
permission and result status. New decision lines are appended to
logs/decisions.md in time order.

After saving, every archived record (run or manual session) is scanned once
more: each sim_trade_input_order / cancel / modify call whose order is not
already recorded in the run's final message or in logs/decisions.{md,jsonl}
becomes a reconstructed decision line, and risk-monitor runs with no order
actions get a MONITOR_OK heartbeat. Append-only; re-running changes nothing.

Usage:
    python scripts/pull_runs.py                 # all four schedules
    python scripts/pull_runs.py --run-id srun_xxx
"""

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.qoder.com"
IDENTITY_ID = "idn_2524487957131d08ab2ec627"
SCHEDULES = {
    "sched_92837c859bac6dc0ca21a71e": "open-execution",
    "sched_9c52abfe402c9850100fdce2": "risk-monitor",
    "sched_73b8d2e44ef1b9e6fba60b64": "eod-report",
    "sched_b9a2c383ee99d07c3b4cde85": "eod-report-halfday",
}
RUNS_DIR = ROOT / "logs" / "runs"
DECISIONS = ROOT / "logs" / "decisions.md"
DECISIONS_JSONL = ROOT / "logs" / "decisions.jsonl"
SGT = timezone(timedelta(hours=8))
ET = timezone(timedelta(hours=-5))  # November: EST
TZ_OFFSET_MIN = {"ET": -5 * 60, "SGT": 8 * 60}
DECISION_RE = re.compile(r"^-\s+(\d{4}-\d{2}-\d{2} \d{2}:\d{2}) (ET|SGT) \|")
ORDER_TOOLS = {
    "sim_trade_input_order": None,  # BUY/SELL from order_side
    "sim_trade_cancel_order": "CANCEL",
    "sim_trade_modify_order": "MODIFY",
}
FILL_RE = re.compile(
    r'"avg_fill_price":"([0-9.]+)","create_time":"(\d+)","cum_qty":"(\d+)",'
    r'"market":\d+,"order_id":"(\d+)"'
)
ORDER_ID_RE = re.compile(r'"order_id":"(\d+)"')
MD_ORDER_RE = re.compile(r"\border (\d{4,})\b")
MD_ACTION_RE = re.compile(r"\b(BUY|SELL|CANCEL|MODIFY)\b")
HEARTBEAT = "MONITOR_OK"
ACCOUNT_LAST4 = "****9807"


def load_pat():
    env = ROOT / ".env"
    if not env.exists():
        sys.exit("error: .env not found")
    for line in env.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("QODER_PAT="):
            value = line.split("=", 1)[1].strip().strip('"').strip("'")
            if value:
                return value
    sys.exit("error: QODER_PAT not set in .env")


def api_get(path, params, pat):
    url = API + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url, headers={"Authorization": "Bearer " + pat, "Accept": "application/json"}
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            if e.code >= 500 and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            sys.exit(f"error: GET {path} -> HTTP {e.code}: {body}")
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            sys.exit(f"error: GET {path} failed: {e}")


def paged_get(path, params, pat):
    items, cursor = [], None
    for _ in range(50):
        page_params = dict(params)
        if cursor:
            page_params["after_id"] = cursor
        page = api_get(path, page_params, pat)
        data = page.get("data") or []
        items.extend(data)
        if not page.get("has_more") or not data:
            break
        cursor = page.get("last_id") or data[-1].get("id")
    return items


def list_runs(pat, schedule_id):
    return paged_get(
        "/api/v1/forward/schedule_runs",
        {
            "identity_id": IDENTITY_ID,
            "schedule_id": schedule_id,
            "sort_by": "triggered_at",
            "order": "asc",
            "limit": 100,
        },
        pat,
    )


def list_events(pat, session_id):
    return paged_get(
        f"/api/v1/forward/sessions/{session_id}/events", {"limit": 100}, pat
    )


def parse_utc(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def fmt_sgt(dt, seconds=False):
    if not dt:
        return None
    return dt.astimezone(SGT).strftime(
        "%Y-%m-%d %H:%M:%S SGT" if seconds else "%Y-%m-%d %H:%M SGT"
    )


def norm_permission(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("permission", "decision", "result", "policy"):
            if isinstance(value.get(key), str):
                return value[key]
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def flatten(content):
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                parts.append(
                    block.get("text")
                    or block.get("content")
                    or json.dumps(block, ensure_ascii=False)
                )
            else:
                parts.append(str(block))
        return "\n".join(parts)
    if isinstance(content, dict):
        return content.get("text") or json.dumps(content, ensure_ascii=False)
    return str(content)


def event_body(event):
    data = event.get("data")
    return data if isinstance(data, dict) else event


def extract_mcp_calls(events):
    calls, results = [], []
    for event in events:
        etype = event.get("type")
        body = event_body(event)
        if etype == "agent.mcp_tool_use":
            calls.append(
                {
                    "tool_use_id": body.get("mcp_tool_use_id")
                    or body.get("tool_use_id")
                    or body.get("id"),
                    "name": body.get("name"),
                    "mcp_server_name": body.get("mcp_server_name"),
                    "permission": norm_permission(body.get("evaluated_permission")),
                    "input": body.get("input"),
                }
            )
        elif etype == "agent.mcp_tool_result":
            results.append(body)
    for call, result in zip(calls, results):
        if call["tool_use_id"] is None:
            call["tool_use_id"] = result.get("mcp_tool_use_id")
        call["is_error"] = result.get("is_error")
        call["result_excerpt"] = flatten(result.get("content"))[:400]
    for call in calls:
        call.setdefault("is_error", None)
        call.setdefault("result_excerpt", None)
    return calls


def collect_texts(run, events):
    # Only the run's own output; tool results can echo documentation examples.
    texts = []
    if run.get("result_payload"):
        texts.append(run["result_payload"])
    for event in events:
        if event.get("type") != "agent.message":
            continue
        texts.append(flatten(event_body(event).get("content")))
    return texts


def decision_key(line):
    match = DECISION_RE.match(line)
    stamp = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M")
    return stamp - timedelta(minutes=TZ_OFFSET_MIN[match.group(2)])


def saved_path(schedule_name, run_id):
    for path in RUNS_DIR.glob(f"*/{schedule_name}-{run_id}.json"):
        return path
    return None


def record_schedule_name(record, stem):
    schedule = record.get("schedule")
    if isinstance(schedule, dict) and schedule.get("name"):
        return schedule["name"]
    kind = (record.get("kind") or "").lower()
    if "exectest" in kind or "execution_test" in kind:
        return "exectest"
    for name in sorted(SCHEDULES.values(), key=len, reverse=True):
        if stem.startswith(name):
            return name
    return stem.split("-")[0]


def record_run_id(record, schedule_name):
    if record.get("run_id"):
        return record["run_id"]
    return f"{schedule_name}-{record.get('session_id') or 'unknown'}"


def record_fills(record):
    """order_id -> (fill_price, fill_qty, epoch_us) from order-list results."""
    texts = [record.get("final_message") or ""]
    texts += [c.get("result_excerpt") or "" for c in record.get("mcp_tool_calls") or []]
    fills = {}
    for text in texts:
        for match in FILL_RE.finditer(text):
            price, created, qty, order_id = match.groups()
            fills.setdefault(order_id, (float(price), int(qty), int(created)))
    return fills


def order_index(extra_lines=()):
    """(order_id, action) pairs already recorded on a decision line."""
    index = set()
    texts = []
    if DECISIONS.exists():
        texts.append(DECISIONS.read_text(encoding="utf-8"))
    texts.extend(extra_lines)
    for text in texts:
        for line in text.splitlines():
            if not DECISION_RE.match(line):
                continue
            order = MD_ORDER_RE.search(line)
            action = MD_ACTION_RE.search(line)
            if order:
                index.add((order.group(1), action.group(1) if action else None))
    if DECISIONS_JSONL.exists():
        for line in DECISIONS_JSONL.read_text(encoding="utf-8").splitlines():
            entry = parse_jsonl(line)
            if entry and entry.get("order_id"):
                side = (entry.get("proposed_action") or {}).get("side")
                index.add((str(entry["order_id"]), side or entry.get("action")))
    return index


def parse_jsonl(line):
    try:
        entry = json.loads(line)
    except ValueError:
        return None
    return entry if isinstance(entry, dict) else None


def heartbeat_index():
    runs = set()
    if DECISIONS.exists():
        for line in DECISIONS.read_text(encoding="utf-8").splitlines():
            if f"| {HEARTBEAT} |" in line:
                runs.add(line.split("|")[1].strip())
    if DECISIONS_JSONL.exists():
        for line in DECISIONS_JSONL.read_text(encoding="utf-8").splitlines():
            entry = parse_jsonl(line)
            if entry and entry.get("risk_verdict") == "NO_ACTION":
                runs.add(entry.get("run_id"))
    return runs


def record_when(record, fills_used=None, triggered=None):
    if fills_used:
        return datetime.fromtimestamp(fills_used[2] / 1e6, tz=timezone.utc)
    for key in ("triggered_at_utc", "created_at_utc"):
        stamp = parse_utc(record.get(key))
        if stamp:
            return stamp
    for key in ("completed_at_sgt", "triggered_at_sgt", "started_at_sgt"):
        value = record.get(key)
        if value:
            try:
                return datetime.strptime(value, "%Y-%m-%d %H:%M:%S SGT").replace(tzinfo=SGT)
            except ValueError:
                continue
    return triggered or datetime.now(SGT).astimezone(timezone.utc)


def reconstruct_record(path, orders_seen, heartbeats_seen):
    record = json.loads(path.read_text(encoding="utf-8"))
    name = record_schedule_name(record, path.stem)
    run_id = record_run_id(record, name)
    calls = record.get("mcp_tool_calls") or []
    order_calls = [c for c in calls if c.get("name") in ORDER_TOOLS]
    final = record.get("final_message") or ""
    reported = set()
    for line in final.splitlines():
        if DECISION_RE.match(line):
            reported.update(m.group(1) for m in MD_ORDER_RE.finditer(line))
    fills = record_fills(record)
    source = str(path.relative_to(ROOT)).replace("\\", "/")
    entries = []

    for call in order_calls:
        data = call.get("input") or {}
        tool = call.get("name")
        action = ORDER_TOOLS[tool]
        if tool == "sim_trade_input_order":
            action = {1: "BUY", 2: "SELL"}.get(data.get("order_side"))
        match = ORDER_ID_RE.search(call.get("result_excerpt") or "")
        order_id = match.group(1) if match else str(data.get("order_id") or "")
        if not order_id or not action:
            print(f"warn   {path.name}: {tool} without parseable order id/action")
            continue
        if order_id in reported:
            print(f"match  order {order_id} {action}: already on a decision line in the run's final message")
            continue
        if (order_id, action) in orders_seen:
            print(f"match  order {order_id} {action}: already recorded in logs/decisions")
            continue

        fill = fills.get(order_id)
        when = record_when(record, fill)
        stamp = when.astimezone(ET).strftime("%Y-%m-%d %H:%M")
        symbol = data.get("symbol") or "?"
        try:
            qty = int(data.get("qty"))
        except (TypeError, ValueError):
            qty = data.get("qty")
        limit = data.get("price")
        detail = f"{(action + ' ' + symbol + ' x' + str(qty)).strip()}"
        if action in ("BUY", "SELL") and limit:
            detail += f" @ {limit}"
        if fill:
            detail += f" | APPROVED | fill {fill[0]:g} x{fill[1]} (order {order_id})"
        else:
            detail += f" | APPROVED | order {order_id} (fill unknown)"
        line = (
            f"- {stamp} ET | {run_id} | {detail} | reconstructed from run record"
            f" | acct {ACCOUNT_LAST4}"
        )
        try:
            limit_price = float(limit) if limit else None
        except ValueError:
            limit_price = None
        entry = {
            "agent_name": "moomoo-trading-agent",
            "reconstructed": True,
            "timestamp_utc": when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "timestamp_et": when.astimezone(ET).strftime("%Y-%m-%dT%H:%M:%S%z"),
            "run_id": run_id,
            "symbol": symbol,
            "proposed_action": {"side": action, "qty": qty, "limit_price": limit_price},
            "risk_verdict": "APPROVED",
            "rule_triggered": None,
            "order_id": order_id,
            "fill_price": fill[0] if fill else None,
            "fill_qty": fill[1] if fill else None,
            "reconstruction_source": source,
            "notes": f"Reconstructed from run record: {tool} result; the run wrote no decision line for this order.",
        }
        entries.append((decision_key(line), line, entry))
        orders_seen.add((order_id, action))

    if name == "risk-monitor" and not order_calls and run_id not in heartbeats_seen:
        if record.get("status") not in (None, "completed"):
            print(f"skip   {run_id}: risk-monitor did not complete ({record.get('status')})")
            return entries
        if not any(str(c.get("name", "")).startswith("sim_trade") for c in calls):
            print(f"skip   {run_id}: no sim_trade calls, run never reached the account")
            return entries
        when = record_when(record)
        stamp = when.astimezone(ET).strftime("%Y-%m-%d %H:%M")
        line = (
            f"- {stamp} ET | {run_id} | {HEARTBEAT} | no action | flat: no positions,"
            f" no orders; no exit signals | reconstructed from run record"
            f" | acct {ACCOUNT_LAST4}"
        )
        entry = {
            "agent_name": "moomoo-trading-agent",
            "reconstructed": True,
            "timestamp_utc": when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "timestamp_et": when.astimezone(ET).strftime("%Y-%m-%dT%H:%M:%S%z"),
            "run_id": run_id,
            "symbol": None,
            "proposed_action": {"side": "NONE", "qty": 0, "limit_price": None},
            "risk_verdict": "NO_ACTION",
            "rule_triggered": None,
            "order_id": None,
            "fill_price": None,
            "fill_qty": None,
            "reconstruction_source": source,
            "notes": "MONITOR_OK: risk-monitor run placed no orders; reconstructed from run record.",
        }
        entries.append((decision_key(line), line, entry))
        heartbeats_seen.add(run_id)
    return entries


def reconstruct_saved(extra_lines=()):
    if not RUNS_DIR.exists():
        return []
    orders_seen = order_index(extra_lines)
    heartbeats_seen = heartbeat_index()
    entries = []
    for path in sorted(RUNS_DIR.glob("*/*.json")):
        entries.extend(reconstruct_record(path, orders_seen, heartbeats_seen))
    return entries


def append_md(lines):
    existing = set()
    if DECISIONS.exists():
        existing = {l.strip() for l in DECISIONS.read_text(encoding="utf-8").splitlines()}
    added = 0
    with DECISIONS.open("a", encoding="utf-8", newline="\n") as fh:
        if DECISIONS.stat().st_size:
            with DECISIONS.open("rb") as probe:
                probe.seek(-1, 2)
                if probe.read(1) not in (b"\n", b"\r"):
                    fh.write("\n")
        for line in lines:
            if line in existing:
                continue
            fh.write(line + "\n")
            existing.add(line)
            added += 1
    return added


def append_jsonl(entries):
    seen = set()
    if DECISIONS_JSONL.exists():
        for line in DECISIONS_JSONL.read_text(encoding="utf-8").splitlines():
            item = parse_jsonl(line)
            if not item:
                continue
            if item.get("order_id"):
                side = (item.get("proposed_action") or {}).get("side") or item.get("action")
                seen.add((item.get("run_id"), str(item["order_id"]), side))
            elif item.get("risk_verdict") == "NO_ACTION":
                seen.add((item.get("run_id"), None, "MONITOR_OK"))
    added = 0
    with DECISIONS_JSONL.open("a", encoding="utf-8", newline="\n") as fh:
        if DECISIONS_JSONL.stat().st_size:
            with DECISIONS_JSONL.open("rb") as probe:
                probe.seek(-1, 2)
                if probe.read(1) not in (b"\n", b"\r"):
                    fh.write("\n")
        for entry in entries:
            if entry.get("order_id"):
                key = (entry["run_id"], str(entry["order_id"]), entry["proposed_action"]["side"])
            else:
                key = (entry["run_id"], None, "MONITOR_OK")
            if key in seen:
                continue
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            seen.add(key)
            added += 1
    return added


def process_run(pat, run, schedule_name):
    session_id = run.get("session_id")
    events = list_events(pat, session_id) if session_id else []
    triggered = parse_utc(run.get("triggered_at") or run.get("created_at"))
    calls = extract_mcp_calls(events)

    texts = collect_texts(run, events)
    seen, decisions = set(), []
    for text in texts:
        for line in text.splitlines():
            line = line.strip()
            if DECISION_RE.match(line) and line not in seen:
                seen.add(line)
                decisions.append(line)

    record = {
        "run_id": run.get("id"),
        "schedule": {"id": run.get("schedule_id"), "name": schedule_name},
        "status": run.get("status"),
        "attempt": run.get("attempt"),
        "session_id": session_id,
        "template_id": run.get("template_id"),
        "identity_id": run.get("identity_id"),
        "trigger_context": run.get("trigger_context"),
        "triggered_at_utc": run.get("triggered_at"),
        "triggered_at_sgt": fmt_sgt(triggered, seconds=True),
        "started_at_sgt": fmt_sgt(parse_utc(run.get("started_at")), seconds=True),
        "completed_at_sgt": fmt_sgt(parse_utc(run.get("completed_at")), seconds=True),
        "duration_ms": run.get("duration_ms"),
        "error": run.get("error"),
        "error_message": run.get("error_message"),
        "final_message": run.get("result_payload"),
        "decision_lines": decisions,
        "mcp_tool_calls": calls,
        "totals": {
            "mcp_calls": len(calls),
            "mcp_errors": sum(1 for c in calls if c.get("is_error")),
            "events": len(events),
            "decision_lines": len(decisions),
        },
        "pulled_at_sgt": datetime.now(SGT).strftime("%Y-%m-%d %H:%M:%S SGT"),
    }

    day = triggered.astimezone(SGT).strftime("%Y-%m-%d") if triggered else datetime.now(
        SGT
    ).strftime("%Y-%m-%d")
    out = RUNS_DIR / day / f"{schedule_name}-{run.get('id')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out, decisions, record["totals"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", help="only fetch this run id")
    parser.add_argument("--schedule-id", help="only scan this schedule id")
    args = parser.parse_args()

    pat = load_pat()
    targets = (
        {args.schedule_id: SCHEDULES.get(args.schedule_id, args.schedule_id)}
        if args.schedule_id
        else SCHEDULES
    )

    runs = []
    for schedule_id, name in targets.items():
        for run in list_runs(pat, schedule_id):
            runs.append((name, run))
    runs.sort(key=lambda item: item[1].get("triggered_at") or "")

    pending_decisions = []
    saved_count = 0
    for schedule_name, run in runs:
        run_id = run.get("id")
        if args.run_id and run_id != args.run_id:
            continue
        existing = saved_path(schedule_name, run_id)
        if existing:
            print(f"skip   {schedule_name} {run_id} (already saved: {existing.relative_to(ROOT)})")
            continue
        out, decisions, totals = process_run(pat, run, schedule_name)
        saved_count += 1
        print(
            f"saved  {schedule_name} {run_id} status={run.get('status')} "
            f"mcp_calls={totals['mcp_calls']} mcp_errors={totals['mcp_errors']} "
            f"-> {out.relative_to(ROOT)}"
        )
        for line in decisions:
            pending_decisions.append((decision_key(line), line))

    print(f"saved {saved_count} new run(s)")

    print("reconstruction over saved records:")
    reconstructed = reconstruct_saved([line for _, line in pending_decisions])
    entries = [(key, line, None) for key, line in pending_decisions] + reconstructed
    entries.sort(key=lambda item: item[0])

    if not entries:
        print("no new decision lines")
        return

    added = append_md([line for _, line, _ in entries])
    print(f"decisions: {added} line(s) appended to {DECISIONS.relative_to(ROOT)}")

    jsonl_entries = [entry for _, _, entry in entries if entry]
    added = append_jsonl(jsonl_entries)
    print(f"decisions: {added} line(s) appended to {DECISIONS_JSONL.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
