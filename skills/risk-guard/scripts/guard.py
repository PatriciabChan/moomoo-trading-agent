#!/usr/bin/env python3
"""Gate proposed actions against every limit in config/risk.yaml.

Order of checks:
  all actions: account identity -> account state -> day-P&L resolution
  -> drawdown halt (sets halt; new entries rejected per action)
  per action (first failure wins):
  limit-only -> symbol whitelist -> options -> trading window
  -> duplicate open order -> reducing-sell check (no shorting)
  -> drawdown halt / day-P&L-unavailable / daily-loss block (buys only)
  -> max positions -> per-symbol cap -> gross exposure -> per-trade risk
  -> cash -> max orders.

Day P&L comes from one calculation (fills, marks and commissions), cross-checked
against the total-asset move since a previous *session* close; a baseline figure
such as the starting balance is reported as loss_since_start and never gates.
Exits that reduce a held position stay allowed when day P&L is unavailable, when
the daily-loss block is active, or during a drawdown halt. A halt flattening SELL
may waive only the session-edge buffers; outside 09:30-16:00 ET it is rejected
``market_closed`` and marked pending for the next regular session.

Sources: risk.yaml for limits/identity, strategy.yaml for sleeve weights
(tactical max_position_weight, portfolio caps). Without a workspace config/
folder the copies in ../references/ are used. Account state that is missing or
malformed rejects everything. This script never places orders.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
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
    raise SystemExit(f"cannot find {name}: pass --config-strategy/--config-risk")


def load_yaml(path):
    text = Path(path).read_text(encoding="utf-8")
    try:
        import yaml
    except ModuleNotFoundError:
        return parse_yaml_subset(text)
    return yaml.safe_load(text)


def et_now(override=None):
    """Current time in New York without tzinfo (matches broker session clock)."""
    if override:
        return dt.datetime.fromisoformat(override).replace(tzinfo=None)
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None)
    except Exception:
        return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(hours=5)


def norm_symbol(sym):
    sym = str(sym).strip().upper()
    return sym if "." in sym else f"US.{sym}"


def last4(account_id):
    digits = re.sub(r"[^0-9A-Za-z]", "", str(account_id))
    return digits[-4:] if digits else "????"


def is_option_symbol(sym):
    base = sym.split(".")[-1]
    return bool(re.search(r"\d", base))


# --------------------------------------------------------------------------- account


def normalise_account(account):
    """Return (positions, open_orders, problems) with everything numeric or None."""
    problems = []
    raw_positions = account.get("positions") or {}
    positions = {}
    items = raw_positions.items() if isinstance(raw_positions, dict) else [
        (p.get("symbol"), p) for p in raw_positions
    ]
    for sym, p in items:
        if not sym:
            problems.append("position without symbol")
            continue
        key = norm_symbol(sym)
        qty = int(p.get("qty", 0) or 0)
        mv = p.get("market_value")
        if mv is None and p.get("last_price") is not None:
            mv = qty * float(p["last_price"])
        if mv is None and p.get("avg_cost") is not None:
            mv = qty * float(p["avg_cost"])
        if mv is None:
            problems.append(f"{key}: position has no market_value/last_price")
            mv = 0.0
        positions[key] = {
            "qty": qty,
            "market_value": float(mv),
            "sleeve": p.get("sleeve"),
            "entry_date": p.get("entry_date"),
            "entry_price": p.get("entry_price"),
            "stop_price": p.get("stop_price"),
        }
    orders = []
    for o in account.get("open_orders") or []:
        price = o.get("limit_price")
        if price is None and o.get("qty"):
            price = (o.get("est_notional") or 0) / float(o["qty"]) or None
        orders.append({
            "symbol": norm_symbol(o.get("symbol", "")),
            "side": str(o.get("side", "")).upper(),
            "qty": int(o.get("qty", 0) or 0),
            "price": float(price) if price else None,
        })
    return positions, orders, problems


# ----------------------------------------------------------------------------- gate

def _first_num(mapping, keys):
    for key in keys:
        value = (mapping or {}).get(key)
        if value in (None, ""):
            continue
        try:
            return float(value), key
        except (TypeError, ValueError):
            continue
    return None, None


def default_state_path():
    for base in [Path.cwd(), *Path.cwd().parents]:
        if (base / "logs").is_dir():
            return base / "logs" / "guard_state.json"
    return Path.cwd() / "logs" / "guard_state.json"


def load_state(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")), None
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError) as exc:
        return None, f"state file unreadable ({exc.__class__.__name__}); using start/current peak only"


def save_state(path, account_id, peak, net):
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "account_id": str(account_id),
            "peak_equity": peak,
            "net_assets": net,
            "updated_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }, indent=1), encoding="utf-8")
        return None
    except OSError as exc:
        return f"could not write state file ({exc.__class__.__name__}); peak will not persist"


QUOTE_LAST_KEYS = ("last_price", "current_price", "last", "price")
QUOTE_PREV_KEYS = ("prev_close", "last_close", "prev_close_price", "previous_close")
COST_KEYS = ("cost_basis", "cost_price", "avg_cost", "cost")
COMMISSION_KEYS = ("commission", "fee", "fees", "total_fee",
                   "commission_amount", "total_commission")
PREV_EQUITY_KEYS = ("prev_close_net_assets", "prev_close_total_asset")
CROSSCHECK_TOLERANCE = 1.0


def _num(mapping, keys):
    for key in keys:
        value = (mapping or {}).get(key)
        if value in (None, ""):
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def _positions_qty(account, moomoo):
    """symbol -> current qty, preferring the moomoo position list."""
    qty = {}
    rows = moomoo.get("positions")
    if isinstance(rows, list):
        for p in rows:
            sym = norm_symbol(p.get("symbol", ""))
            if not sym or p.get("symbol") in (None, ""):
                continue
            q = p.get("qty")
            if q is None:
                q = p.get("quantity")
            try:
                qty[sym] = qty.get(sym, 0.0) + float(q or 0)
            except (TypeError, ValueError):
                qty[sym] = qty.get(sym, 0.0)
        return qty
    for sym, p in (account.get("positions") or {}).items():
        try:
            qty[norm_symbol(sym)] = float(p.get("qty") or 0)
        except (TypeError, ValueError):
            qty[norm_symbol(sym)] = 0.0
    return qty


def calculate_day_pnl(account, moomoo, today_et):
    """One formula for today's P&L, commissions included.

    day_pnl = held since yesterday x (last - prev close)
            + bought today and still held x (last - today's avg fill)
            + today's sells x (fill - cost basis)
            - commissions on every deal today

    Returns (day_pnl, source, detail, missing). day_pnl is None when a required
    quote, prev close, fill price or cost basis is unavailable, with missing
    naming it. A deal without a commission field counts as zero and is listed
    under detail["commissions"]["missing"]; evaluate() cross-checks the result
    against the total-asset move since the previous close.
    """
    positions_qty = _positions_qty(account, moomoo)
    deals = moomoo.get("deals_today")
    if deals is None:
        deals = moomoo.get("deals")
    if deals is None:
        deals = account.get("deals_today") or account.get("deals") or []
    quotes = moomoo.get("quotes") or account.get("quotes") or {}
    quotes = {norm_symbol(k): v for k, v in quotes.items()}

    buys, sells, symbols = {}, {}, set(positions_qty)
    commission_total = 0.0
    commission_by_symbol = {}
    commission_missing = []
    for deal in deals:
        sym = norm_symbol(deal.get("symbol", ""))
        if not sym:
            continue
        symbols.add(sym)
        side = str(deal.get("side", "")).upper()
        try:
            q = float(deal.get("qty") or deal.get("quantity") or 0)
            px = float(deal.get("price") or deal.get("fill_price") or 0)
        except (TypeError, ValueError):
            q = px = 0.0
        commission = _num(deal, COMMISSION_KEYS)
        if commission is None:
            commission = 0.0
            commission_missing.append(f"{sym} {side or 'deal'} qty {q:g}")
        commission_total += commission
        commission_by_symbol[sym] = round(
            commission_by_symbol.get(sym, 0.0) + commission, 4)
        if side == "BUY" and q > 0:
            b = buys.setdefault(sym, {"qty": 0.0, "notional": 0.0})
            b["qty"] += q
            b["notional"] += q * px
        elif side == "SELL" and q > 0:
            sells.setdefault(sym, []).append((q, px, deal))

    detail = {"as_of_et": today_et.strftime("%Y-%m-%d"),
              "held_since_yesterday": [], "bought_today": [],
              "realised_today": [], "gross": 0.0,
              "commissions": {"total": 0.0, "by_symbol": {},
                              "missing": commission_missing},
              "total": 0.0}
    missing = []

    def quote_for(sym):
        q = quotes.get(sym)
        if not isinstance(q, dict):
            missing.append(f"quote for {sym} (last_price and prev_close)")
            return None, None
        last = _num(q, QUOTE_LAST_KEYS)
        prev = _num(q, QUOTE_PREV_KEYS)
        if last is None:
            missing.append(f"quote last_price for {sym}")
        if prev is None:
            missing.append(f"quote prev_close (last_close) for {sym}")
        return last, prev

    total = 0.0
    for sym in sorted(symbols):
        held = positions_qty.get(sym, 0.0)
        bought = buys.get(sym, {"qty": 0.0, "notional": 0.0})
        if bought["qty"] > 0 and bought["notional"] <= 0:
            missing.append(f"fill price on today's BUY deals for {sym}")
        explicit = (moomoo.get("held_since_yesterday") or account.get("held_since_yesterday") or {})
        try:
            held_keep = min(max(0.0, float(explicit[sym])), held) if sym in explicit \
                else max(0.0, held - bought["qty"])
        except (TypeError, ValueError):
            held_keep = max(0.0, held - bought["qty"])
        bought_keep = max(0.0, held - held_keep)
        if bought_keep > 0 and bought["qty"] <= 0:
            bought_keep = 0.0  # held shares of unknown age are treated as overnight

        last = prev = None
        if (held_keep > 0) or (bought_keep > 0 and bought["qty"] > 0):
            last, prev = quote_for(sym)

        if held_keep > 0 and last is not None and prev is not None:
            pnl = held_keep * (last - prev)
            total += pnl
            detail["held_since_yesterday"].append({
                "symbol": sym, "qty": held_keep, "last_price": last,
                "prev_close": prev, "pnl": round(pnl, 4)})

        if bought_keep > 0 and bought["qty"] > 0 and last is not None:
            avg = bought["notional"] / bought["qty"]
            pnl = bought_keep * (last - avg)
            total += pnl
            detail["bought_today"].append({
                "symbol": sym, "qty": bought_keep, "last_price": last,
                "avg_fill": round(avg, 6), "pnl": round(pnl, 4)})

        for q, px, deal in sells.get(sym, []):
            cost = _num(deal, COST_KEYS)
            if cost is None:
                missing.append(f"cost_basis on today's SELL deal for {sym} (qty {q:g} @ {px:g})")
                continue
            if px <= 0:
                missing.append(f"fill price on today's SELL deal for {sym} (qty {q:g})")
                continue
            pnl = (px - cost) * q
            total += pnl
            detail["realised_today"].append({
                "symbol": sym, "qty": q, "fill": px, "cost_basis": cost,
                "pnl": round(pnl, 4)})

    if not positions_qty and not deals:
        detail["total"] = 0.0
        return 0.0, "no_exposure_today", detail, []

    if missing:
        return None, "positions_reconstruction", detail, missing

    detail["gross"] = round(total, 4)
    detail["commissions"]["total"] = round(commission_total, 4)
    detail["commissions"]["by_symbol"] = commission_by_symbol
    detail["total"] = round(total - commission_total, 4)
    return detail["total"], "positions_reconstruction", detail, []


def prev_close_equity(account, moomoo, today_et):
    """Previous session's closing equity, its source, and its basis.

    Only a figure labelled ``session_close`` may drive the day-P&L cross-check.
    A scalar without ``prev_close_basis`` is treated as ``baseline`` (the
    starting balance), which measures loss since start, not today's P&L.
    ``nav_history`` rows carry their own date, so they are session closes.
    """
    basis = str(account.get("prev_close_basis") or "").strip().lower()
    prev, key = _first_num(account, PREV_EQUITY_KEYS)
    if prev is not None:
        return (prev, f"account.{key}",
                "session_close" if basis == "session_close" else "baseline")
    hist = account.get("nav_history") or moomoo.get("nav_history") or []
    today = today_et.date().isoformat()
    rows = [h for h in hist
            if str(h.get("date", "")) < today and _first_num(h, ["net_assets"])[0] is not None]
    if rows:
        latest = max(rows, key=lambda h: str(h["date"]))
        return _first_num(latest, ["net_assets"])[0], "nav_history (previous close)", "session_close"
    return None, None, None


NO_CALENDAR = "next weekday (not checked against holidays)"


def supplied_calendar(account, moomoo):
    """Session dates from the agent's quote_trading_days payload, if it passed one.

    Accepts ``account.trading_days`` / ``moomoo.trading_days`` as the
    ``data.trading_days`` array (rows like ``{"time": "2026-11-27",
    "trade_date_type": "MORNING"}``) or plain ``YYYY-MM-DD`` strings, and also the
    raw ``quote_trading_days`` envelope. Returns a sorted list of dates, or [].
    """
    rows = account.get("trading_days") or moomoo.get("trading_days")
    if not rows:
        raw = moomoo.get("quote_trading_days")
        if isinstance(raw, dict):
            rows = (raw.get("data") or {}).get("trading_days")
    dates = []
    for row in rows or []:
        value = (row.get("time") or row.get("date")) if isinstance(row, dict) else row
        try:
            dates.append(dt.date.fromisoformat(str(value)[:10]))
        except (TypeError, ValueError):
            continue
    return sorted(set(dates))


def next_regular_session(now_et, calendar=None):
    """Next session date: from the supplied calendar when given, else next weekday."""
    day = now_et.date()
    if day.weekday() < 5 and now_et.time() < dt.time(9, 30):
        candidate = day
    else:
        candidate = day + dt.timedelta(days=1)
    if calendar:
        for d in calendar:
            if d >= candidate:
                return d
        return None
    while candidate.weekday() >= 5:
        candidate += dt.timedelta(days=1)
    return candidate


def evaluate(proposals, account, risk, strategy, now_et, state_path=None):
    moomoo = account.get("moomoo") or {}
    cash_info = moomoo.get("cash_info") or {}
    calendar = supplied_calendar(account, moomoo)
    warnings = []

    # net assets and cash: account.json first, then the raw moomoo payload
    net, net_key = _first_num(account, ["net_assets"])
    net_source = "account.net_assets" if net is not None else None
    if net is None:
        net, net_key = _first_num(cash_info, ["total_asset", "total_assets", "net_assets"])
        net_source = f"moomoo.cash_info.{net_key}" if net_key else None
    cash, cash_key = _first_num(account, ["cash"])
    cash_source = "account.cash" if cash is not None else None
    if cash is None:
        cash, cash_key = _first_num(cash_info, ["balance", "cash"])
        cash_source = f"moomoo.cash_info.{cash_key}" if cash_key else None

    # today's P&L: one calculation (fills and marks, commissions included),
    # cross-checked against the total-asset move since the previous close
    day_pnl, day_source, day_detail, recon_missing = calculate_day_pnl(
        account, moomoo, now_et)
    cross = None
    loss_since_start = None
    prev_equity, prev_src, prev_basis = prev_close_equity(account, moomoo, now_et)
    if net is not None and prev_equity is not None:
        current, cur_key = _first_num(cash_info, ["total_asset", "total_assets"])
        if current is None:
            current, cur_src = net, "net_assets"
        else:
            cur_src = f"moomoo.cash_info.{cur_key}"
        delta_src = f"{cur_src} - {prev_src}"
        delta = round(current - prev_equity, 4)
        if prev_basis != "session_close":
            # Not a previous close: report it, never gate on it.
            loss_since_start = {"value": delta, "baseline": prev_equity,
                                "source": prev_src,
                                "note": "loss since start, not a daily figure; no gate uses it"}
            warnings.append(
                f"{prev_src} is a baseline, not a previous session close: {delta:.2f} "
                f"since {prev_equity:.2f} is reported as loss_since_start and is not "
                f"used as day P&L")
        else:
            cross = {"calculated": day_pnl, "total_asset_delta": delta,
                     "current_equity_source": cur_src,
                     "previous_close_source": prev_src,
                     "total_asset_source": delta_src}
            if day_pnl is None:
                day_pnl = delta
                day_source = f"total_asset: {delta_src}"
                cross["selected"] = "total_asset_delta"
            else:
                diff = round(day_pnl - delta, 4)
                cross["difference"] = diff
                if abs(diff) > CROSSCHECK_TOLERANCE:
                    if day_pnl <= delta:
                        chosen, selected = day_pnl, "calculated"
                    else:
                        chosen, selected = delta, "total_asset_delta"
                    warnings.append(
                        f"day P&L sources differ by ${abs(diff):.2f}: calculation "
                        f"{day_pnl:.2f}, total-asset delta {delta:.2f}; using the lower "
                        f"figure {chosen:.2f} ({selected})")
                    cross["selected"] = selected
                    if selected == "calculated":
                        day_source = (f"{day_source} (lower of {day_pnl:.2f} and "
                                      f"{delta:.2f} total-asset delta)")
                    else:
                        day_source = (f"total_asset: {delta_src} (lower of {day_pnl:.2f} "
                                      f"and {delta:.2f})")
                    day_pnl = chosen
                else:
                    day_source = f"{day_source} (total-asset delta {delta:.2f} agrees within $1)"
                    cross["selected"] = "calculated"
            cross["selected_value"] = day_pnl
    elif net is not None and day_pnl is not None:
        warnings.append("no previous session close supplied: day P&L is today's marks "
                        "only (no total-asset cross-check)")

    if account.get("day_pnl") not in (None, ""):
        warnings.append("account.day_pnl supplied but ignored: the guard computes day "
                        "P&L itself (positions/deals/quotes with commissions, "
                        "cross-checked against the total-asset move)")

    positions, open_orders, problems = normalise_account(account)

    # peak: max(starting balance, current net assets, recorded peak from the state file)
    start_equity = float(strategy["backtest"]["start_equity"])
    state_file = Path(state_path) if state_path else default_state_path()
    peak, peak_source = None, None
    if net is not None:
        peak = max(start_equity, net)
        peak_source = "max(start_equity, net_assets)"
        state, state_err = load_state(state_file)
        if state_err:
            warnings.append(state_err)
        if state and str(state.get("account_id")) == str(account.get("account_id", "")).strip():
            try:
                peak = max(peak, float(state["peak_equity"]))
                peak_source = "max(start_equity, net_assets, state peak)"
            except (KeyError, TypeError, ValueError):
                warnings.append("state file has no usable peak_equity; using start/net floor")

    result = {
        "run": {
            "checked_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "checked_at_et": now_et.strftime("%Y-%m-%dT%H:%M:%S"),
            "account_id_last4": last4(account.get("account_id", "")),
            "net_assets_source": net_source,
            "cash_source": cash_source,
            "day_pnl_source": day_source,
            "day_pnl_crosscheck": cross,
            "day_pnl_detail": day_detail,
            "peak_source": peak_source,
            "state_file": str(state_file),
            "warnings": warnings,
        },
        "account_check": {"ok": False, "rule": None, "detail": None},
        "halt": False,
        "summary": {},
        "actions": [],
    }

    def reject_all(rule, detail):
        result["account_check"] = {"ok": False, "rule": rule, "detail": detail,
                                   "account_id_last4": result["run"]["account_id_last4"]}
        for a in proposals:
            result["actions"].append({
                "symbol": norm_symbol(a.get("symbol", "")), "side": a.get("side"),
                "qty_proposed": int(a.get("qty", 0) or 0), "qty_approved": 0,
                "verdict": "REJECTED", "rule": rule, "detail": detail,
                "limit_price": a.get("limit_price"), "sleeve": a.get("sleeve"),
                "reason": a.get("reason"), "notional_approved": 0.0, "reductions": [],
                "signal_values": a.get("signal_values"),
            })
        result["summary"] = summarize(result["actions"])
        return result

    # 1. identity - the only guard against trading the wrong account
    cfg_id = str(risk.get("competition_account_id", "")).strip()
    cfg_name = str(risk.get("competition_account_name", "")).strip()
    acc_id = str(account.get("account_id", "")).strip()
    acc_name = str(account.get("account_name", "")).strip()
    if acc_id != cfg_id or acc_name != cfg_name:
        return reject_all(
            "account_identity",
            f"account mismatch: got id ****{last4(acc_id)} name '{acc_name[:40]}', expected "
            f"id ****{last4(cfg_id)} name '{cfg_name[:40]}'",
        )

    # 2. account state must be complete and sane
    if net is None:
        problems.append("net_assets missing: account.net_assets absent and moomoo.cash_info has no total_asset")
    elif net <= 0:
        problems.append(f"net_assets must be positive (got {net})")
    if cash is None:
        problems.append("cash missing: account.cash absent and moomoo.cash_info has no balance")
    elif cash < 0:
        problems.append(f"cash must be >= 0 (got {cash})")
    if problems:
        return reject_all("account_state_invalid", "; ".join(problems))

    # 3. today's P&L: an unavailable figure blocks new entries, not exits
    day_pnl_missing = None
    if day_pnl is None:
        day_pnl_missing = ("day_pnl missing: could not calculate today's P&L from "
                           "positions, quotes and deals, and no session-close "
                           "cross-check was possible (no prev_close_net_assets labelled "
                           "session_close / prev_close_total_asset and no nav_history "
                           "entry before today; moomoo exposes no account NAV-history API)")
        if recon_missing:
            day_pnl_missing += "; calculation missing: " + "; ".join(recon_missing)
        day_pnl_missing += (". Supply moomoo.positions, moomoo.quotes and "
                            "moomoo.deals_today (a per-deal commission helps when "
                            "known), plus a previous session close labelled "
                            "prev_close_basis: \"session_close\" when one exists.")

    state_err = save_state(state_file, account.get("account_id"), peak, net)
    if state_err:
        warnings.append(state_err)

    # 4. drawdown halt - no new entries; flattening exits stay allowed
    halt_detail = None
    dd = net / peak - 1.0
    if dd <= -float(risk["max_drawdown_pct"]):
        result["halt"] = True
        halt_detail = (f"net assets {net:.2f} are {dd * 100:.2f}% below peak {peak:.2f} "
                       f"(limit -{float(risk['max_drawdown_pct']) * 100:.1f}%): "
                       f"flatten all positions and halt")

    result["account_check"] = {"ok": True, "rule": None, "detail": None,
                               "day_pnl_available": day_pnl is not None,
                               "halting": result["halt"],
                               "account_id_last4": last4(acc_id)}
    result["run"]["day_pnl_basis"] = (
        "session_close" if cross else ("today_marks_only" if day_pnl is not None else None))
    result["run"]["loss_since_start"] = loss_since_start

    # session clock
    first_min = int(risk["no_trade_first_minutes"])
    last_min = int(risk["no_trade_last_minutes"])
    t_open = (dt.datetime.combine(now_et.date(), dt.time(9, 30)) + dt.timedelta(minutes=first_min)).time()
    t_close = (dt.datetime.combine(now_et.date(), dt.time(16, 0)) - dt.timedelta(minutes=last_min)).time()
    weekday = now_et.weekday() < 5
    in_window = weekday and t_open <= now_et.time() <= t_close

    whitelist = {norm_symbol(s) for s in risk["allowed_symbols"]}
    max_positions = min(int(risk["max_positions"]), int(strategy["portfolio"]["max_positions"]))
    max_gross = float(risk["max_gross_exposure_pct"])
    max_gross = min(max_gross, float(strategy["portfolio"]["max_gross_exposure"]))
    risk_pct = float(risk["risk_per_trade_pct"])
    daily_loss_pct = float(risk["max_daily_loss_pct"])
    max_orders = int(risk["max_orders_per_run"])
    order_type = str(risk.get("order_type", "LIMIT")).upper()
    tact_cap = min(float(risk["max_position_pct"]), float(strategy["tactical"]["max_position_weight"]))
    core_cap = float(risk["max_position_pct"])

    held = {s for s, p in positions.items() if p["qty"] > 0}
    gross_now = sum(p["market_value"] for p in positions.values())
    open_buy_notional = sum(o["qty"] * (o["price"] or 0.0) for o in open_orders if o["side"] == "BUY")
    open_buy_syms = {o["symbol"] for o in open_orders if o["side"] == "BUY"}
    gross_room = max_gross * net - gross_now - open_buy_notional
    cash_room = cash - open_buy_notional
    projected_syms = set(held) | open_buy_syms
    daily_loss_hit = day_pnl is not None and (day_pnl / net) <= -daily_loss_pct

    approved_count = 0
    verdicts = []

    for a in proposals:
        sym = norm_symbol(a.get("symbol", ""))
        side = str(a.get("side", "")).upper()
        qty_in = int(a.get("qty", 0) or 0)
        price = a.get("limit_price")
        sleeve = (a.get("sleeve") or ("core" if sym in {norm_symbol(s) for s in strategy["universe"]["core"]} else "tactical")).lower()
        verdict = {"symbol": sym, "side": side, "qty_proposed": qty_in, "qty_approved": 0,
                   "limit_price": price, "sleeve": sleeve, "reason": a.get("reason"),
                   "signal_values": a.get("signal_values"), "reductions": []}

        def reject(rule, detail):
            verdict.update(verdict="REJECTED", rule=rule, detail=detail)
            return verdict

        def approve(qty):
            verdict.update(verdict="APPROVED", rule=None,
                           detail=("resized from %d to %d" % (qty_in, qty)) if qty < qty_in else "within all limits")
            verdict["qty_approved"] = qty
            verdict["notional_approved"] = round(qty * float(price), 2)
            return verdict

        if side not in ("BUY", "SELL"):
            verdicts.append(reject("invalid_side", f"side must be BUY or SELL, got {side!r}"))
            continue
        if qty_in <= 0:
            verdicts.append(reject("invalid_quantity", f"qty must be positive, got {qty_in}"))
            continue
        # limit orders only
        if order_type != "LIMIT" or a.get("order_type", "LIMIT").upper() != "LIMIT":
            verdicts.append(reject("limit_only", f"order_type {order_type}, market orders not allowed"))
            continue
        if price is None or float(price) <= 0:
            verdicts.append(reject("limit_only", "missing or non-positive limit_price"))
            continue
        price = float(price)
        # whitelist / options
        if sym not in whitelist:
            if is_option_symbol(sym) and not risk.get("allow_options", False):
                verdicts.append(reject("options_not_allowed", f"{sym} looks like an option; options disabled"))
            else:
                verdicts.append(reject("symbol_not_allowed", f"{sym} not in allowed_symbols"))
            continue
        if is_option_symbol(sym):
            verdicts.append(reject("options_not_allowed", f"{sym} looks like an option; options disabled"))
            continue
        # session window (halt flattening may waive only the session-edge buffers)
        in_regular_session = (weekday and dt.time(9, 30) <= now_et.time() < dt.time(16, 0))
        window_waived = False
        if not in_window:
            held_now = positions.get(sym, {}).get("qty", 0)
            flatten_exit = (side == "SELL" and halt_detail
                            and 0 < qty_in <= held_now)
            if flatten_exit and in_regular_session:
                window_waived = True
            elif flatten_exit:
                session_day = next_regular_session(now_et, calendar)
                basis = ("quote_trading_days" if calendar and session_day is not None
                         else NO_CALENDAR)
                if session_day is None:
                    session_day = next_regular_session(now_et)
                why = ("weekend" if not weekday else
                       "pre-market" if now_et.time() < dt.time(9, 30) else "after-hours")
                verdicts.append(reject(
                    "market_closed",
                    f"market closed ({why}, {now_et.strftime('%H:%M')} ET): flattening "
                    f"SELL not placed; pending for the next regular session "
                    f"{session_day.isoformat()} ({basis})"))
                verdict["pending"] = True
                verdict["pending_for"] = session_day.isoformat()
                verdict["pending_for_basis"] = basis
                continue
            else:
                why = "weekend" if not weekday else f"outside {t_open.strftime('%H:%M')}-{t_close.strftime('%H:%M')} ET"
                verdicts.append(reject("time_window", f"{why} (no_trade_first/last_minutes)"))
                continue
        # duplicate open order
        if any(o["symbol"] == sym and o["side"] == side for o in open_orders):
            verdicts.append(reject("duplicate_open_order", f"open {side} order already exists for {sym}"))
            continue

        if side == "SELL":
            held_qty = positions.get(sym, {}).get("qty", 0)
            if held_qty <= 0 and not risk.get("allow_short", False):
                verdicts.append(reject("no_short", f"no {sym} position to sell; shorting disabled"))
                continue
            if qty_in > held_qty and not risk.get("allow_short", False):
                verdicts.append(reject(
                    "no_short",
                    f"SELL {qty_in} exceeds held {held_qty:g} of {sym}; "
                    f"only reducing sells are allowed"))
                continue
            if approved_count >= max_orders:
                verdicts.append(reject("max_orders_per_run",
                                       f"already {approved_count} orders this run (limit {max_orders})"))
                continue
            approved_count += 1
            verdicts.append(approve(qty_in))
            notes = []
            if halt_detail:
                notes.append("flattening exit allowed during drawdown halt")
                if window_waived:
                    notes.append("no-trade window waived for halt flattening")
            elif day_pnl_missing:
                notes.append("reducing exit allowed while day P&L is unavailable")
            if notes:
                verdict["detail"] = verdict["detail"] + "; " + "; ".join(notes)
            continue

        # BUY
        if halt_detail:
            verdicts.append(reject("drawdown_halt",
                                   f"{halt_detail}; new entries rejected during the halt"))
            continue
        if day_pnl_missing:
            verdicts.append(reject("day_pnl_unavailable",
                                   f"{day_pnl_missing} New entries are blocked until it "
                                   f"resolves; reducing sells are still allowed."))
            continue
        if daily_loss_hit:
            verdicts.append(reject("daily_loss_block",
                                   f"day P&L {day_pnl / net * 100:.2f}% <= -{daily_loss_pct * 100:.1f}%; no new entries"))
            continue
        if sym not in projected_syms and len(projected_syms) >= max_positions:
            verdicts.append(reject("max_positions", f"{len(projected_syms)} positions held/pending vs limit {max_positions}"))
            continue

        cap_pct = core_cap if sleeve == "core" else tact_cap
        sym_value = positions.get(sym, {}).get("market_value", 0.0)
        sym_value += sum(o["qty"] * (o["price"] or 0.0) for o in open_orders if o["symbol"] == sym and o["side"] == "BUY")
        symbol_room = cap_pct * net - sym_value

        caps = [("max_position_pct", math.floor(max(symbol_room, 0.0) / price))]
        caps.append(("max_gross_exposure_pct", math.floor(max(gross_room, 0.0) / price)))
        stop = (a.get("signal_values") or {}).get("stop_price")
        if stop is not None and float(stop) < price:
            risk_room = risk_pct * net
            caps.append(("risk_per_trade_pct", math.floor(risk_room / (price - float(stop)))))
        caps.append(("insufficient_cash", math.floor(max(cash_room, 0.0) / price)))

        binding_rule, binding_cap = min(caps, key=lambda c: c[1])
        qty = min(qty_in, binding_cap)
        for rule, cap in caps:
            if 0 < cap < qty_in:
                verdict["reductions"].append({"rule": rule, "from": qty_in, "to": cap})
        if qty <= 0:
            verdicts.append(reject(binding_rule,
                                   f"no room: {binding_rule} allows 0 shares at {price:.2f}"))
            continue
        if approved_count >= max_orders:
            verdicts.append(reject("max_orders_per_run", f"already {approved_count} orders this run (limit {max_orders})"))
            continue

        approved_count += 1
        projected_syms.add(sym)
        gross_room -= qty * price
        cash_room -= qty * price
        verdicts.append(approve(qty))

    result["actions"] = verdicts
    result["summary"] = summarize(verdicts)
    result["summary"]["orders_remaining"] = max_orders - approved_count
    result["inputs"] = {
        "net_assets": net, "cash": cash, "peak_equity": peak,
        "drawdown_pct": round(dd * 100, 4),
        "day_pnl": None if day_pnl is None else round(float(day_pnl), 2),
        "day_pnl_basis": result["run"]["day_pnl_basis"],
        "loss_since_start": loss_since_start,
        "net_assets_source": net_source, "cash_source": cash_source,
        "day_pnl_source": day_source, "day_pnl_crosscheck": cross,
        "day_pnl_detail": day_detail, "peak_source": peak_source,
        "gross_now_pct": round(gross_now / net * 100, 2),
        "positions": len(held), "open_orders": len(open_orders),
        "max_positions": max_positions, "max_gross_exposure_pct": max_gross,
        "max_position_pct_core": core_cap, "max_position_pct_tactical": tact_cap,
        "risk_per_trade_pct": risk_pct, "max_daily_loss_pct": daily_loss_pct,
        "max_orders_per_run": max_orders,
        "limits_sources": {"risk": str(risk.get("_source")), "strategy": str(strategy.get("_source"))},
    }
    return result


def summarize(actions):
    return {
        "proposed": len(actions),
        "approved": sum(1 for a in actions if a["verdict"] == "APPROVED"),
        "rejected": sum(1 for a in actions if a["verdict"] == "REJECTED"),
        "resized": sum(1 for a in actions if a["verdict"] == "APPROVED" and a["qty_approved"] < a["qty_proposed"]),
    }


# ----------------------------------------------------------------------------- CLI


def main():
    ap = argparse.ArgumentParser(description="Risk gate for proposed actions; never places orders.")
    ap.add_argument("--proposals", required=True, help="JSON from strategy-signals")
    ap.add_argument("--account", required=True, help="account state JSON (id, name, net_assets, cash, positions, open_orders, moomoo.positions/quotes/deals_today/cash_info, optional prev_close_net_assets)")
    ap.add_argument("--now-et", help="override the New York clock, e.g. 2026-11-25T10:45:00")
    ap.add_argument("--state", help="peak state file (default <logs>/guard_state.json; write is best-effort)")
    ap.add_argument("--config-strategy")
    ap.add_argument("--config-risk")
    ap.add_argument("--out", help="write verdicts JSON here (default stdout)")
    ap.add_argument("--pretty", action="store_true")
    args = ap.parse_args()

    strategy_path = find_config("strategy.yaml", args.config_strategy)
    risk_path = find_config("risk.yaml", args.config_risk)
    strategy = load_yaml(strategy_path)
    risk = load_yaml(risk_path)
    strategy["_source"] = strategy_path
    risk["_source"] = risk_path

    proposals = json.loads(Path(args.proposals).read_text(encoding="utf-8"))
    account = json.loads(Path(args.account).read_text(encoding="utf-8"))
    actions = proposals.get("actions", proposals if isinstance(proposals, list) else [])

    result = evaluate(actions, account, risk, strategy, et_now(args.now_et), args.state)
    text = json.dumps(result, indent=2 if args.pretty else None, allow_nan=False)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
        s = result["summary"]
        print(f"wrote {args.out}: {s['approved']} approved, {s['rejected']} rejected, {s['resized']} resized")
    else:
        print(text)


if __name__ == "__main__":
    main()
