#!/usr/bin/env python3
"""Pull scheduled-run records for the moomoo Cloud Agent schedules.

Read-only on the Qoder side: GET requests to api.qoder.com only. QODER_PAT is
read from .env and sent to that host alone; it is never printed.

For every run not saved yet, writes
    logs/runs/<SGT date>/<schedule>-<run_id>.json
with the run metadata, the final message, and every MCP tool call with its
permission and result status. New decision lines are appended to
logs/decisions.md in time order.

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
SGT = timezone(timedelta(hours=8))
TZ_OFFSET_MIN = {"ET": -5 * 60, "SGT": 8 * 60}  # November: EST
DECISION_RE = re.compile(r"^-\s+(\d{4}-\d{2}-\d{2} \d{2}:\d{2}) (ET|SGT) \|")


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

    if not pending_decisions:
        print("no new decision lines")
        return

    existing_lines = set()
    if DECISIONS.exists():
        existing_lines = {l.strip() for l in DECISIONS.read_text(encoding="utf-8").splitlines()}
    pending_decisions.sort(key=lambda item: item[0])
    added = 0
    with DECISIONS.open("a", encoding="utf-8", newline="\n") as fh:
        if DECISIONS.stat().st_size:
            with DECISIONS.open("rb") as probe:
                probe.seek(-1, 2)
                if probe.read(1) not in (b"\n", b"\r"):
                    fh.write("\n")
        for _, line in pending_decisions:
            if line in existing_lines:
                continue
            fh.write(line + "\n")
            existing_lines.add(line)
            added += 1
    print(f"decisions: {added} line(s) appended to {DECISIONS.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
