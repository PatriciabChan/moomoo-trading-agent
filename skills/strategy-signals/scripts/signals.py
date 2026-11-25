#!/usr/bin/env python3
"""Compute core-trend and tactical dip-buy proposals for the moomoo paper account.

Signal rules mirror backtest/backtest.py (keep the two in sync):
  core      hold SPY/QQQ while close > SMA(ma_window); entry notional is
            weight_per_symbol * equity * min(1, target_vol / realised 20d vol)
  tactical  buy close > SMA(ma_window) and RSI(rsi_window) < rsi_entry, risk
            risk_per_trade to a atr_stop_multiple * ATR stop, capped at
            max_position_weight; exit close > SMA(exit_ma_window), RSI > rsi_exit,
            max_hold_days sessions, or the stop.
  portfolio no new buys while the regime symbol closes below its SMA(ma_window).

All numbers come from config/strategy.yaml; the symbol whitelist from
config/risk.yaml. Without a workspace config/ folder the copies in
../references/ are used (Cloud Agents). This script never places orders.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

TRADING_DAYS = 252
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
    """Comments, 2-level maps, inline lists and scalars - enough for the config files."""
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
    """Workspace config/<name> first (single source of truth), then <skill>/references/<name>."""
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
    raise SystemExit(f"cannot find {name}: pass --config-strategy/--config-risk or add it to config/")


def load_yaml(path):
    text = Path(path).read_text(encoding="utf-8")
    try:
        import yaml  # Cloud Agents may ship PyYAML; the repo venv does not
    except ModuleNotFoundError:
        return parse_yaml_subset(text)
    return yaml.safe_load(text)


# ----------------------------------------------------------------- indicators (vectorised)


def _wilder(series, window):
    return series.ewm(alpha=1.0 / window, adjust=False, min_periods=window).mean()


def _rsi(close, window):
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = _wilder(gain, window)
    avg_loss = _wilder(loss, window)
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - 100.0 / (1.0 + rs)
    rsi = rsi.where(avg_loss.ne(0.0), 100.0)
    return rsi.where(~(avg_gain.eq(0.0) & avg_loss.eq(0.0)), np.nan)


def _atr(df, window):
    prev_close = df["close"].shift()
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev_close).abs(), (df["low"] - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    return _wilder(tr, window)


def prepare(df, cfg):
    sig = cfg["signals"]
    out = df.copy()
    out["ma_trend"] = out["close"].rolling(sig["ma_window"], min_periods=sig["ma_window"]).mean()
    out["ma_exit"] = out["close"].rolling(sig["exit_ma_window"], min_periods=sig["exit_ma_window"]).mean()
    out["rsi"] = _rsi(out["close"], sig["rsi_window"])
    out["atr"] = _atr(out, sig["atr_window"])
    out["vol"] = (
        out["close"].pct_change()
        .rolling(cfg["core"]["vol_window"], min_periods=cfg["core"]["vol_window"])
        .std(ddof=0)
        * np.sqrt(TRADING_DAYS)
    )
    return out


# -------------------------------------------------------------------------- signals


def norm_symbol(sym):
    sym = str(sym).strip().upper()
    if "." in sym:
        return sym
    return f"US.{sym}"


def bare_symbol(sym):
    return sym.split(".")[-1]


def r4(x, nd=4):
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return x
    return round(v, nd) if math.isfinite(v) else None


def frames_from_bars(bars):
    out = {}
    for sym, rows in bars.items():
        if not rows:
            continue
        df = pd.DataFrame(rows)
        df["date"] = pd.to_datetime(df["date"])
        df = df.set_index("date").sort_index()
        out[sym] = df[["open", "high", "low", "close", "volume"]].astype(float)
    return out


def build_signals(bars, cfg, risk, equity, positions, as_of=None):
    sig = cfg["signals"]
    uni = cfg["universe"]
    regime_sym = norm_symbol(cfg["portfolio"]["regime_symbol"])
    core_on = bool(cfg["core"].get("enabled", True))
    tact_on = bool(cfg["tactical"].get("enabled", True))
    cost_side = float(cfg["costs"]["per_side"])

    pos = {norm_symbol(k): v for k, v in (positions or {}).items()}
    for v in pos.values():
        v["qty"] = int(v.get("qty", 0))

    wanted = []
    for s in list(uni["core"]) + list(uni["tactical"]) + [bare_symbol(k) for k in pos]:
        w = norm_symbol(s)
        if w not in wanted:
            wanted.append(w)

    data = frames_from_bars({norm_symbol(k): v for k, v in bars.items() if norm_symbol(k) in wanted})
    notes, actions, skipped = [], [], []
    blocked = [s for s in wanted if s not in data]

    def no_actions(detail):
        notes.append("data_unavailable: " + detail)
        for sym in blocked or wanted:
            skipped.append({"symbol": sym, "reason": "data_unavailable",
                            "detail": "no bars supplied; fetch the last 250 daily bars through moomoo"})
        return {
            "run": {
                "generated_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "as_of": as_of,
                "bars_per_symbol": 0,
                "data_source": "agent-supplied daily bars (moomoo quote_history_kline ktype=2 autype=1)",
                "strategy_frozen_at": cfg.get("frozen_at"),
                "strategy_config": str(Path(cfg["_source"])) if cfg.get("_source") else None,
                "cost_per_side": cost_side,
                "regime_on": None,
                "sleeves": {"core": core_on, "tactical": tact_on},
            },
            "account": {"equity": float(equity)},
            "actions": [],
            "skipped": skipped,
            "notes": notes,
            "data_unavailable": wanted,
        }

    if regime_sym not in data:
        return no_actions(f"no bars for regime symbol {regime_sym}; no signals computed")
    if blocked:
        notes.append("data_unavailable: " + ", ".join(blocked))

    as_of = pd.Timestamp(as_of) if as_of else data[regime_sym].index[-1]
    ind = {}
    for sym, df in data.items():
        if as_of not in df.index:
            skipped.append({"symbol": sym, "reason": "no_bar_on_as_of_date",
                            "detail": f"last bar {df.index[-1].date()}"})
            blocked.append(sym)
            continue
        ind[sym] = prepare(df, cfg)
    if regime_sym not in ind:
        return no_actions(f"regime symbol {regime_sym} has no bar on {as_of.date()}")

    regime_row = ind[regime_sym].loc[as_of]
    regime = bool(np.isfinite(regime_row["ma_trend"]) and regime_row["close"] > regime_row["ma_trend"])

    def values(sym, extra=None):
        row = ind[sym].loc[as_of]
        v = {
            "close": r4(row["close"]),
            "sma200": r4(row["ma_trend"]),
            "sma5": r4(row["ma_exit"]),
            "rsi2": r4(row["rsi"]),
            "atr14": r4(row["atr"]),
            "vol20_ann": r4(row["vol"]),
            "regime": regime,
            "pct_from_sma200": r4((row["close"] / row["ma_trend"] - 1.0) * 100.0 if np.isfinite(row["ma_trend"]) else None),
        }
        if extra:
            v.update({k: r4(x) if isinstance(x, (int, float, np.floating)) and not isinstance(x, bool) else x
                      for k, x in extra.items()})
        return v

    def limit_price(close, side):
        # risk.yaml: "limit at last price +/- 0.10%, never market orders"
        return round(close * (1.001 if side == "BUY" else 0.999), 2)

    def sessions_held(sym, entry_date):
        if not entry_date:
            return None
        try:
            idx = ind[sym].index.get_loc(pd.Timestamp(entry_date))
        except KeyError:
            return None
        return int(idx) + 1 if isinstance(idx, int) else None

    if not tact_on:
        notes.append("tactical sleeve disabled in strategy.yaml (OOS Sharpe gate); exits for any existing tactical position are still emitted")

    for sym in wanted:
        if sym not in ind:
            if not any(s["symbol"] == sym and s["reason"] in ("data_unavailable", "no_bar_on_as_of_date")
                       for s in skipped):
                skipped.append({"symbol": sym, "reason": "data_unavailable",
                                "detail": "no bars supplied; fetch the last 250 daily bars through moomoo"})
            continue
        row = ind[sym].loc[as_of]
        if not np.isfinite(row["ma_trend"]):
            skipped.append({"symbol": sym, "reason": "insufficient_history",
                            "detail": f"need {sig['ma_window']} bars, have {len(ind[sym])}"})
            continue
        held = pos.get(sym, {})
        qty_held = int(held.get("qty", 0))
        sleeve = held.get("sleeve") or ("core" if bare_symbol(sym) in uni["core"] else "tactical")

        # exits first
        if qty_held > 0 and sleeve == "core":
            if row["close"] <= row["ma_trend"]:
                actions.append({
                    "symbol": sym, "side": "SELL", "qty": qty_held,
                    "limit_price": limit_price(row["close"], "SELL"), "sleeve": "core",
                    "reason": "exit_ma200", "signal_values": values(sym),
                })
                continue
        if qty_held > 0 and sleeve == "tactical":
            stop = held.get("stop_price")
            stop_dist = float(cfg["tactical"]["atr_stop_multiple"]) * float(row["atr"]) if np.isfinite(row["atr"]) else None
            if stop is None and held.get("entry_price") and stop_dist:
                stop = float(held["entry_price"]) - stop_dist
            held_n = sessions_held(sym, held.get("entry_date"))
            reason = None
            if stop is not None and (row["low"] <= float(stop) or row["close"] <= float(stop)):
                reason = "stop_atr"
            elif np.isfinite(row["ma_exit"]) and row["close"] > row["ma_exit"]:
                reason = "exit_ma5"
            elif np.isfinite(row["rsi"]) and row["rsi"] > sig["rsi_exit"]:
                reason = "exit_rsi"
            elif held_n is not None and held_n >= sig["max_hold_days"]:
                reason = "exit_time"
            if reason:
                actions.append({
                    "symbol": sym, "side": "SELL", "qty": qty_held,
                    "limit_price": limit_price(row["close"], "SELL"), "sleeve": "tactical",
                    "reason": reason,
                    "signal_values": values(sym, {"stop_price": r4(stop), "held_sessions": held_n}),
                })
                continue

        if qty_held > 0:
            continue

        # entries
        if sleeve == "core":
            if not core_on:
                notes.append(f"{sym}: core sleeve disabled; no entry")
                continue
            if regime and row["close"] > row["ma_trend"]:
                w = float(cfg["core"]["weight_per_symbol"])
                target = float(cfg["core"]["target_vol"])
                vol = float(row["vol"]) if np.isfinite(row["vol"]) else None
                scale = 1.0 if not vol or vol <= 0 else min(1.0, target / vol)
                notional = w * equity * scale
                qty = int(notional // row["close"])
                if qty < 1:
                    skipped.append({"symbol": sym, "reason": "size_below_one_share",
                                    "detail": f"notional {notional:.2f} vs price {row['close']:.2f}"})
                    continue
                actions.append({
                    "symbol": sym, "side": "BUY", "qty": qty,
                    "limit_price": limit_price(row["close"], "BUY"), "sleeve": "core",
                    "reason": "core_trend",
                    "signal_values": values(sym, {"vol_scale": round(scale, 4),
                                                  "target_notional": round(notional, 2)}),
                })
        else:
            if not tact_on:
                continue
            if regime and row["close"] > row["ma_trend"] and np.isfinite(row["rsi"]) and row["rsi"] < sig["rsi_entry"]:
                atr = float(row["atr"])
                stop_dist = float(cfg["tactical"]["atr_stop_multiple"]) * atr
                if not np.isfinite(stop_dist) or stop_dist <= 0:
                    skipped.append({"symbol": sym, "reason": "atr_unavailable"})
                    continue
                risk_usd = float(cfg["tactical"]["risk_per_trade"]) * equity
                qty = min(int(risk_usd // stop_dist),
                          int(float(cfg["tactical"]["max_position_weight"]) * equity // row["close"]))
                if qty < 1:
                    skipped.append({"symbol": sym, "reason": "size_below_one_share",
                                    "detail": f"risk {risk_usd:.2f} / stop {stop_dist:.2f}"})
                    continue
                actions.append({
                    "symbol": sym, "side": "BUY", "qty": qty,
                    "limit_price": limit_price(row["close"], "BUY"), "sleeve": "tactical",
                    "reason": "dip_buy",
                    "signal_values": values(sym, {"stop_price": round(row["close"] - stop_dist, 2),
                                                  "risk_per_trade_usd": round(risk_usd, 2)}),
                })

    actions.sort(key=lambda a: (0 if a["side"] == "SELL" else 1, a["symbol"]))

    return {
        "run": {
            "generated_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "as_of": as_of.date().isoformat(),
            "bars_per_symbol": len(next(iter(data.values()))) if data else 0,
            "data_source": "agent-supplied daily bars (moomoo quote_history_kline ktype=2 autype=1)",
            "strategy_frozen_at": cfg.get("frozen_at"),
            "strategy_config": str(Path(cfg["_source"])) if cfg.get("_source") else None,
            "cost_per_side": cost_side,
            "regime_on": regime,
            "sleeves": {"core": core_on, "tactical": tact_on},
        },
        "account": {"equity": float(equity)},
        "actions": actions,
        "skipped": skipped,
        "notes": notes,
        "data_unavailable": sorted(set(x for x in blocked if x not in ind)),
    }


# ----------------------------------------------------------------------------- CLI


def main():
    ap = argparse.ArgumentParser(description="Core/tactical proposals from agent-supplied bars; never places orders.")
    ap.add_argument("--bars", help="JSON file with {'bars': {'US.SPY': [{date,open,high,low,close,volume}, ...]}}; "
                                   "omit only when no bars could be fetched (all symbols reported data_unavailable)")
    ap.add_argument("--equity", type=float, required=True, help="account net assets in USD")
    ap.add_argument("--positions", default="{}", help="JSON object or @file: {US.SPY: {qty, sleeve, entry_date, entry_price, stop_price}}")
    ap.add_argument("--as-of", help="signal date YYYY-MM-DD (default: last common bar)")
    ap.add_argument("--config-strategy", help="path to strategy.yaml")
    ap.add_argument("--config-risk", help="path to risk.yaml")
    ap.add_argument("--out", help="write the proposal JSON here (default stdout)")
    ap.add_argument("--pretty", action="store_true")
    args = ap.parse_args()

    cfg_path = find_config("strategy.yaml", args.config_strategy)
    risk_path = find_config("risk.yaml", args.config_risk)
    cfg = load_yaml(cfg_path)
    risk = load_yaml(risk_path)
    cfg["_source"] = cfg_path

    pos_arg = args.positions
    if pos_arg.startswith("@"):
        pos_arg = Path(pos_arg[1:]).read_text(encoding="utf-8")
    positions = json.loads(pos_arg)

    if args.bars:
        bars = json.loads(Path(args.bars).read_text(encoding="utf-8"))["bars"]
    else:
        bars = {}
        print("data_unavailable: no --bars file supplied; the agent must fetch the last 250 daily "
              "bars per symbol through the moomoo tools", file=sys.stderr)

    result = build_signals(bars, cfg, risk, args.equity, positions, args.as_of)
    if result["data_unavailable"]:
        print("data_unavailable: no signals for " + ", ".join(result["data_unavailable"]),
              file=sys.stderr)
    text = json.dumps(result, indent=2 if args.pretty else None, allow_nan=False)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(f"wrote {args.out}: {len(result['actions'])} actions")
    else:
        print(text)


if __name__ == "__main__":
    main()
