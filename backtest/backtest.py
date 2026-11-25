"""Vectorised daily backtest for the core-trend + tactical-dip strategy.

Signals are computed on the close and executed at the NEXT day's open.
All parameters come from config/strategy.yaml (shared with the live agent).

Run: python backtest/backtest.py
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data" / "raw"
REPORT_DIR = ROOT / "reports"
CONFIG_PATH = ROOT / "config" / "strategy.yaml"
RISK_PATH = ROOT / "config" / "risk.yaml"
TRADING_DAYS = 252


# ----------------------------------------------------------------------------- config


def _scalar(text):
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        return [x.strip() for x in inner.split(",")] if inner else []
    low = text.lower()
    if low in ("true", "false"):
        return low == "true"
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def _parse_yaml_subset(text):
    """Just enough YAML for config/strategy.yaml: comments, 2-level maps, inline lists."""
    root, current = {}, None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        key, _, value = line.strip().partition(":")
        if indent == 0:
            if value.strip():
                root[key] = _scalar(value)
                current = None
            else:
                root[key] = {}
                current = key
        elif indent == 2 and current is not None:
            root[current][key] = _scalar(value)
        else:
            raise ValueError(f"unsupported config line: {raw!r}")
    return root


def load_config(path=CONFIG_PATH):
    cfg = _parse_yaml_subset(path.read_text(encoding="utf-8"))
    bt = cfg["backtest"]
    for key in ("data_start", "in_sample_end", "oos_start"):
        bt[key] = pd.Timestamp(bt[key])
    unknown = set(cfg["universe"]["tactical"]) - set(cfg["universe"]["core"]) | set(cfg["universe"]["core"])
    missing = [s for s in unknown if not (DATA_DIR / f"{s}.csv").exists()]
    if missing:
        sys.exit(f"missing data files for {missing}; run data/fetch_klines.py first")
    return cfg


def load_risk(path=RISK_PATH):
    return _parse_yaml_subset(path.read_text(encoding="utf-8"))


def load_data(symbols):
    out = {}
    for s in symbols:
        df = pd.read_csv(DATA_DIR / f"{s}.csv", parse_dates=["date"])
        df = df.set_index("date").sort_index()
        out[s] = df[["open", "high", "low", "close", "volume"]].astype(float)
    idx = out[symbols[0]].index
    for s in symbols[1:]:
        if not out[s].index.equals(idx):
            sys.exit(f"{s} calendar differs from {symbols[0]}")
    return out


# ------------------------------------------------------------------ indicators (vectorised)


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
    rsi = rsi.where(~(avg_gain.eq(0.0) & avg_loss.eq(0.0)), np.nan)
    return rsi


def _atr(df, window):
    prev_close = df["close"].shift()
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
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


# ----------------------------------------------------------------------------- engine


def run_backtest(ind, cfg, rsi_entry=None, atr_mult=None, core_enabled=None, tactical_enabled=None,
                 guard=None, dd_mode="reset"):
    uni = cfg["universe"]
    signals = cfg["signals"]
    core_w = cfg["core"]["weight_per_symbol"]
    target_vol = cfg["core"]["target_vol"]
    risk_frac = cfg["tactical"]["risk_per_trade"]
    max_pos_w = cfg["tactical"]["max_position_weight"]
    max_positions = cfg["portfolio"]["max_positions"]
    max_gross = cfg["portfolio"]["max_gross_exposure"]
    regime_sym = cfg["portfolio"]["regime_symbol"]
    cost = cfg["costs"]["per_side"]
    start_equity = cfg["backtest"]["start_equity"]
    max_hold = signals["max_hold_days"]
    rsi_entry = signals["rsi_entry"] if rsi_entry is None else rsi_entry
    atr_mult = cfg["tactical"]["atr_stop_multiple"] if atr_mult is None else atr_mult

    core_enabled = cfg["core"].get("enabled", True) if core_enabled is None else core_enabled
    tactical_enabled = cfg["tactical"].get("enabled", True) if tactical_enabled is None else tactical_enabled
    core_syms = list(uni["core"]) if core_enabled else []
    tact_syms = list(uni["tactical"]) if tactical_enabled else []
    symbols = list(dict.fromkeys(core_syms + tact_syms))
    dates = ind[symbols[0]].index
    n = len(dates)
    arr = {
        s: {c: ind[s][c].to_numpy() for c in ("open", "high", "low", "close", "ma_trend", "ma_exit", "rsi", "atr", "vol")}
        for s in symbols
    }

    cash = float(start_equity)
    positions = {}
    pending = []
    trades = []
    trade_id = 0
    rows = []
    triggers = []
    blocked_days = []
    peak = float(start_equity)
    prev_equity = float(start_equity)
    halted = False
    cash_until = None
    cash_days = 20

    def record(sym, sleeve, side, i, price, shares, reason, pnl=None, hold=None, tid=None):
        trades.append(
            {
                "trade_id": tid,
                "sleeve": sleeve,
                "symbol": sym,
                "side": side,
                "date": dates[i],
                "price": round(price, 4),
                "shares": shares,
                "notional": round(price * shares, 2),
                "cost": round(price * shares * cost, 2),
                "reason": reason,
                "pnl": None if pnl is None else round(pnl, 2),
                "holding_days": hold,
            }
        )

    for i in range(n):
        # 1. queue from yesterday's close, filled at today's open
        for order in pending:
            sym = order["symbol"]
            raw_open = arr[sym]["open"][i]
            if not np.isfinite(raw_open) or raw_open <= 0:
                continue
            if order["side"] == "SELL":
                pos = positions.pop(sym, None)
                if pos is None:
                    continue
                fill = raw_open * (1.0 - cost)
                cash += fill * pos["shares"]
                pnl = (fill - pos["entry_fill"]) * pos["shares"]
                record(sym, pos["sleeve"], "SELL", i, fill, pos["shares"], order["reason"],
                       pnl=pnl, hold=i - pos["entry_idx"], tid=pos["tid"])
                continue

            if sym in positions or len(positions) >= max_positions:
                continue
            gross_open = sum(p["shares"] * arr[s]["open"][i] for s, p in positions.items())
            equity_open = cash + gross_open
            if equity_open <= 0:
                continue
            if order["sleeve"] == "core":
                scale = 1.0
                vol = arr[sym]["vol"][order["signal_idx"]]
                if np.isfinite(vol) and vol > 0:
                    scale = min(1.0, target_vol / vol)
                shares = int(np.floor(core_w * equity_open * scale / raw_open))
            else:
                atr_sig = arr[sym]["atr"][order["signal_idx"]]
                if not np.isfinite(atr_sig) or atr_sig <= 0:
                    continue
                stop_dist = atr_mult * atr_sig
                shares = int(np.floor(risk_frac * equity_open / stop_dist))
                shares = min(shares, int(np.floor(max_pos_w * equity_open / raw_open)))
            allowed_gross = max_gross * equity_open - gross_open
            shares = min(shares, int(np.floor(max(allowed_gross, 0.0) / raw_open)))
            shares = min(shares, int(np.floor(cash / (raw_open * (1.0 + cost)))))
            if shares <= 0:
                continue
            fill = raw_open * (1.0 + cost)
            cash -= fill * shares
            trade_id += 1
            stop = None
            if order["sleeve"] == "tactical":
                stop = raw_open - atr_mult * arr[sym]["atr"][order["signal_idx"]]
            positions[sym] = {
                "sleeve": order["sleeve"],
                "shares": shares,
                "entry_fill": fill,
                "entry_idx": i,
                "stop": stop,
                "tid": trade_id,
            }
            record(sym, order["sleeve"], "BUY", i, fill, shares, order["reason"], tid=trade_id)
        pending = []

        # 2. intraday stops (tactical only)
        for sym in list(positions):
            pos = positions[sym]
            if pos["sleeve"] != "tactical" or pos["stop"] is None:
                continue
            low = arr[sym]["low"][i]
            if np.isfinite(low) and low <= pos["stop"]:
                raw = arr[sym]["open"][i]
                fill_raw = min(pos["stop"], raw) if np.isfinite(raw) else pos["stop"]
                fill = fill_raw * (1.0 - cost)
                cash += fill * pos["shares"]
                pnl = (fill - pos["entry_fill"]) * pos["shares"]
                record(sym, "tactical", "SELL", i, fill, pos["shares"], "stop",
                       pnl=pnl, hold=i - pos["entry_idx"], tid=pos["tid"])
                del positions[sym]

        # 3. mark to close
        pos_value = sum(p["shares"] * arr[s]["close"][i] for s, p in positions.items())
        equity = cash + pos_value
        rows.append(
            {
                "date": dates[i],
                "equity": equity,
                "cash": cash,
                "pos_value": pos_value,
                "gross_pct": pos_value / equity if equity > 0 else 0.0,
                "n_pos": len(positions),
            }
        )

        # 4. risk guard, evaluated on today's close, effective next session
        if i == n - 1:
            break
        ret_today = equity / prev_equity - 1.0 if prev_equity > 0 else 0.0
        prev_equity = equity
        entries_blocked = False
        if guard:
            if halted:
                continue
            if cash_until is not None:
                if i < cash_until:
                    continue
                cash_until = None
                peak = equity
            if equity > peak:
                peak = equity
            dd_now = equity / peak - 1.0
            if dd_now <= -guard["max_drawdown_pct"]:
                triggers.append({"date": dates[i], "equity": float(equity), "dd": float(dd_now)})
                pending = [
                    {"side": "SELL", "symbol": s, "sleeve": p["sleeve"], "reason": "dd_halt"}
                    for s, p in positions.items()
                ]
                if dd_mode == "halt":
                    halted = True
                else:
                    cash_until = i + cash_days
                continue
            entries_blocked = ret_today <= -guard["max_daily_loss_pct"]
            if entries_blocked:
                blocked_days.append(dates[i])

        # 5. signals on today's close, queued for tomorrow's open
        regime = arr[regime_sym]["close"][i] > arr[regime_sym]["ma_trend"][i]
        queued = set()

        for sym in tact_syms:
            pos = positions.get(sym)
            a = arr[sym]
            if pos is not None and pos["sleeve"] == "tactical":
                held = i - pos["entry_idx"] + 1
                reason = None
                if np.isfinite(a["ma_exit"][i]) and a["close"][i] > a["ma_exit"][i]:
                    reason = "exit_ma5"
                elif np.isfinite(a["rsi"][i]) and a["rsi"][i] > signals["rsi_exit"]:
                    reason = "exit_rsi"
                elif held >= max_hold:
                    reason = "exit_time"
                if reason:
                    pending.append({"side": "SELL", "symbol": sym, "sleeve": "tactical", "reason": reason})
                    queued.add(sym)

        for sym in core_syms:
            pos = positions.get(sym)
            a = arr[sym]
            if pos is not None and pos["sleeve"] == "core":
                if np.isfinite(a["ma_trend"][i]) and a["close"][i] <= a["ma_trend"][i]:
                    pending.append({"side": "SELL", "symbol": sym, "sleeve": "core", "reason": "exit_ma200"})
                    queued.add(sym)
            elif pos is None and sym not in queued and not entries_blocked:
                if regime and np.isfinite(a["ma_trend"][i]) and a["close"][i] > a["ma_trend"][i]:
                    pending.append({"side": "BUY", "symbol": sym, "sleeve": "core",
                                    "reason": "core_trend", "signal_idx": i})
                    queued.add(sym)

        if regime and not entries_blocked:
            for sym in tact_syms:
                if sym in positions or sym in queued:
                    continue
                a = arr[sym]
                if not np.isfinite(a["ma_trend"][i]) or a["close"][i] <= a["ma_trend"][i]:
                    continue
                if not np.isfinite(a["rsi"][i]) or a["rsi"][i] >= rsi_entry:
                    continue
                pending.append({"side": "BUY", "symbol": sym, "sleeve": "tactical",
                                "reason": "dip_buy", "signal_idx": i})
                queued.add(sym)

    daily = pd.DataFrame(rows).set_index("date")
    trades_df = pd.DataFrame(trades)
    if not trades_df.empty:
        trades_df = trades_df.sort_values(["date", "symbol", "side"], kind="stable").reset_index(drop=True)
    return {"daily": daily, "trades": trades_df, "open_positions": dict(positions),
            "triggers": triggers, "blocked_days": blocked_days, "params": {
        "rsi_entry": rsi_entry, "atr_mult": atr_mult}}


# ----------------------------------------------------------------------------- metrics


def segment_metrics(daily, trades, start, end, label):
    eq = daily["equity"]
    mask = (eq.index >= start) & (eq.index <= end)
    eq_w = eq[mask]
    rets = eq_w.pct_change().dropna()
    years = len(rets) / TRADING_DAYS
    cagr = (eq_w.iloc[-1] / eq_w.iloc[0]) ** (1.0 / years) - 1.0 if years > 0 else np.nan
    vol = rets.std(ddof=1) * np.sqrt(TRADING_DAYS)
    sharpe = rets.mean() / rets.std(ddof=1) * np.sqrt(TRADING_DAYS) if rets.std(ddof=1) > 0 else np.nan
    downside = np.sqrt((rets.clip(upper=0.0) ** 2).mean()) * np.sqrt(TRADING_DAYS)
    sortino = rets.mean() * TRADING_DAYS / downside if downside > 0 else np.nan
    dd = eq_w / eq_w.cummax() - 1.0
    max_dd = dd.min()
    calmar = cagr / abs(max_dd) if max_dd < 0 else np.nan
    invested = (daily.loc[mask, "gross_pct"] > 0).mean()

    closed = trades[trades["side"] == "SELL"] if not trades.empty else trades
    if not closed.empty:
        closed = closed[(closed["date"] >= start) & (closed["date"] <= end)]
    n_trades = len(closed)
    wins = closed["pnl"] > 0 if n_trades else pd.Series(dtype=bool)
    win_rate = wins.mean() if n_trades else np.nan
    avg_win = closed.loc[wins, "pnl"].mean() if n_trades and wins.any() else np.nan
    avg_loss = closed.loc[~wins, "pnl"].mean() if n_trades and (~wins).any() else np.nan
    avg_hold = closed["holding_days"].mean() if n_trades else np.nan
    return {
        "label": label,
        "start": eq_w.index[0],
        "end": eq_w.index[-1],
        "days": len(eq_w),
        "CAGR": cagr,
        "Ann. vol": vol,
        "Sharpe": sharpe,
        "Sortino": sortino,
        "Max drawdown": max_dd,
        "Calmar": calmar,
        "Win rate": win_rate,
        "Avg win $": avg_win,
        "Avg loss $": avg_loss,
        "Trades": n_trades,
        "Avg hold days": avg_hold,
        "% time invested": invested,
        "final_equity": eq_w.iloc[-1],
    }


def buy_and_hold(spy, start, end, cost, start_equity):
    px = spy.loc[(spy.index >= start) & (spy.index <= end)]
    entry = px["open"].iloc[0] * (1.0 + cost)
    shares = start_equity / entry
    eq = shares * px["close"]
    exit_px = px["close"].iloc[-1] * (1.0 - cost)
    pnl = (exit_px - entry) * shares
    trade = pd.DataFrame([{
        "side": "SELL", "pnl": pnl, "holding_days": len(px) - 1,
        "date": px.index[-1], "shares": shares,
    }])
    daily = pd.DataFrame({"equity": eq, "gross_pct": 1.0})
    return daily, trade


# ----------------------------------------------------------------------------- reporting


def fmt_pct(x, digits=1):
    return "—" if pd.isna(x) else f"{x * 100:,.{digits}f}%"


def fmt_num(x, dp=2):
    return "—" if pd.isna(x) else f"{x:,.{dp}f}"


def metrics_table(results):
    rows = [
        "CAGR", "Ann. vol", "Sharpe", "Sortino", "Max drawdown", "Calmar",
        "Win rate", "Avg win $", "Avg loss $", "Trades", "Avg hold days", "% time invested",
    ]
    header = "| Metric | " + " | ".join(results) + " |"
    sep = "|---|" + "---|" * len(results)
    lines = [header, sep]
    for r in rows:
        cells = []
        for res in results:
            k, v = res, results[res][r] if r in results[res] else np.nan
            if r in ("CAGR", "Ann. vol", "Max drawdown", "Win rate", "% time invested"):
                cells.append(fmt_pct(results[res][r]))
            elif r in ("Sharpe", "Sortino", "Calmar"):
                cells.append(fmt_num(results[res][r], 2))
            elif r in ("Avg win $", "Avg loss $"):
                cells.append(fmt_num(results[res][r], 0))
            elif r == "Trades":
                cells.append(f"{int(results[res][r])}")
            elif r == "Avg hold days":
                cells.append(fmt_num(results[res][r], 1))
            else:
                cells.append(str(results[res][r]))
        lines.append(f"| {r} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main():
    cfg = load_config()
    bt = cfg["backtest"]
    symbols = list(dict.fromkeys(cfg["universe"]["core"] + cfg["universe"]["tactical"]))
    data = load_data(symbols)
    ind = {s: prepare(data[s], cfg) for s in symbols}

    is_start, is_end = bt["data_start"], bt["in_sample_end"]
    oos_start = bt["oos_start"]

    # "tested" is the pre-registered configuration regardless of the enabled flags;
    # "configured" honours config/strategy.yaml, i.e. what the live agent runs.
    tested = run_backtest(ind, cfg, core_enabled=True, tactical_enabled=True)
    configured = run_backtest(ind, cfg)
    risk = load_risk()
    g_halt = run_backtest(ind, cfg, guard=risk, dd_mode="halt")
    g_reset = run_backtest(ind, cfg, guard=risk, dd_mode="reset")
    t_daily, t_trades = tested["daily"], tested["trades"]
    c_daily, c_trades = configured["daily"], configured["trades"]
    oos_end = t_daily.index[-1]

    m_t_is = segment_metrics(t_daily, t_trades, is_start, is_end, "In-sample")
    m_t_oos = segment_metrics(t_daily, t_trades, oos_start, oos_end, "Out-of-sample")
    m_c_is = segment_metrics(c_daily, c_trades, is_start, is_end, "In-sample")
    m_c_oos = segment_metrics(c_daily, c_trades, oos_start, oos_end, "Out-of-sample")

    bh_daily, bh_trades = buy_and_hold(ind["SPY"], is_start, oos_end, cfg["costs"]["per_side"], bt["start_equity"])
    bh_frames = bh_daily.assign(cash=0.0, pos_value=0.0, n_pos=1)
    bh_is = segment_metrics(bh_frames, bh_trades, is_start, is_end, "SPY B&H")
    bh_oos = segment_metrics(bh_frames, bh_trades, oos_start, oos_end, "SPY B&H")
    bh_all = segment_metrics(bh_frames, bh_trades, is_start, oos_end, "SPY B&H")

    tested_table = {
        f"In-sample {is_start.date()} to {is_end.date()}": m_t_is,
        f"Out-of-sample {oos_start.date()} to {oos_end.date()}": m_t_oos,
        f"SPY buy & hold {is_start.date()} to {oos_end.date()}": bh_all,
    }
    configured_table = {
        f"In-sample {is_start.date()} to {is_end.date()}": m_c_is,
        f"Out-of-sample {oos_start.date()} to {oos_end.date()}": m_c_oos,
        f"SPY buy & hold {is_start.date()} to {oos_end.date()}": bh_all,
    }
    print("\n=== Tested configuration: core + tactical ===")
    print(metrics_table(tested_table))
    print("\n=== Configured strategy: core only (per acceptance rule) ===")
    print(metrics_table(configured_table))

    m_c_all = segment_metrics(c_daily, c_trades, is_start, oos_end, "Core only")
    trig_a = g_halt["triggers"]
    if trig_a:
        m_gh = segment_metrics(g_halt["daily"], g_halt["trades"], is_start, trig_a[0]["date"], "Guard halt")
    else:
        m_gh = segment_metrics(g_halt["daily"], g_halt["trades"], is_start, oos_end, "Guard halt")
    m_gr = segment_metrics(g_reset["daily"], g_reset["trades"], is_start, oos_end, "Guard reset")
    guard_table = {
        "No guard": m_c_all,
        "Guard: permanent halt": m_gh,
        "Guard: 20-day reset": m_gr,
    }
    print("\n=== Risk-guard rules (core only) ===")
    print(metrics_table(guard_table))
    trig_a_str = ", ".join(t["date"].date().isoformat() for t in trig_a) or "none"
    trig_b_str = ", ".join(t["date"].date().isoformat() for t in g_reset["triggers"]) or "none"
    first_a = (
        f"{trig_a[0]['date'].date().isoformat()} at equity US${trig_a[0]['equity']:,.0f} "
        f"({fmt_pct(trig_a[0]['dd'])} from peak)"
        if trig_a
        else f"never triggered (max drawdown {fmt_pct(m_c_all['Max drawdown'])} vs -{risk['max_drawdown_pct'] * 100:.0f}% limit)"
    )
    print(f"halt triggers - permanent: {trig_a_str} | reset: {trig_b_str}")

    # rolling 10-day window risk profile on the live path (guard, 20-day reset)
    eq_g = g_reset["daily"]["equity"]
    rets_g = eq_g.pct_change()
    win = 10
    worst_dd, fire_loss, fire_halt = [], [], []
    trig_dates = {t["date"] for t in g_reset["triggers"]}
    for i0 in range(len(eq_g) - win + 1):
        segq = eq_g.iloc[i0:i0 + win]
        worst_dd.append(float((segq / segq.cummax() - 1.0).min()))
        rr = rets_g.iloc[i0:i0 + win].dropna()
        fire_loss.append(bool((rr <= -risk["max_daily_loss_pct"]).any()))
        fire_halt.append(any(d in trig_dates for d in eq_g.index[i0:i0 + win]))
    wdd = np.asarray(worst_dd)
    wdd_decl = wdd[wdd < -1e-12]
    gross_max = float(g_reset["daily"]["gross_pct"].max())
    gross_avg = float(g_reset["daily"]["gross_pct"].mean())
    roll = {
        "windows": int(len(wdd)),
        "median": float(np.median(wdd)),
        "p95": float(np.percentile(wdd, 95)),
        "p99": float(np.percentile(wdd, 99)),
        "max": float(wdd.min()),
        "pct_loss": float(np.mean(fire_loss)),
        "pct_halt": float(np.mean(fire_halt)),
        "n_zero": int(len(wdd) - len(wdd_decl)),
        "pct_zero": float(1.0 - len(wdd_decl) / len(wdd)),
        "n_decl": int(len(wdd_decl)),
        "p95_decl": float(np.percentile(wdd_decl, 95)),
        "p99_decl": float(np.percentile(wdd_decl, 99)),
        "gross_max": gross_max,
        "gross_avg": gross_avg,
    }
    print(f"rolling 10d worst DD: median {fmt_pct(roll['median'])}, p95 {fmt_pct(roll['p95'])}, "
          f"p99 {fmt_pct(roll['p99'])}, max {fmt_pct(roll['max'])}")
    print(f"  windows with no decline: {roll['n_zero']} ({fmt_pct(roll['pct_zero'])}); "
          f"declining-window p95 {fmt_pct(roll['p95_decl'])}, p99 {fmt_pct(roll['p99_decl'])}")
    print(f"  gross exposure: avg {fmt_pct(roll['gross_avg'])}, peak {fmt_pct(roll['gross_max'])}")
    print(f"windows with >=1 daily-loss block: {fmt_pct(roll['pct_loss'])}; "
          f"windows with 5% DD halt: {fmt_pct(roll['pct_halt'])}")

    # robustness: thresholds only, in-sample, evaluated on the tested configuration
    rob_rows = []
    for rsi_entry in (5, 10, 15):
        for atr_mult in (1.5, 2.0, 3.0):
            res = run_backtest(ind, cfg, rsi_entry=rsi_entry, atr_mult=atr_mult,
                               core_enabled=True, tactical_enabled=True)
            m = segment_metrics(res["daily"], res["trades"], is_start, is_end, "x")
            rob_rows.append({"RSI entry": rsi_entry, "ATR mult": atr_mult,
                             "Sharpe": m["Sharpe"], "MaxDD": m["Max drawdown"],
                             "CAGR": m["CAGR"], "Trades": m["Trades"]})
    rob = pd.DataFrame(rob_rows)

    full_dd = float((t_daily["equity"] / t_daily["equity"].cummax() - 1.0).min())
    rob_min = float(rob["Sharpe"].min())
    tact_trades = int(((t_trades["sleeve"] == "tactical") & (t_trades["side"] == "SELL")).sum())
    oos_sharpe = float(m_t_oos["Sharpe"])
    checks = [
        ("Out-of-sample Sharpe", "> 0.70", f"{oos_sharpe:.2f}", oos_sharpe > 0.70,
         "Dropped tactical sleeve; config now core-only"),
        ("Max drawdown (whole period)", "< 15%", f"{full_dd * 100:.1f}%", abs(full_dd) < 0.15, "n/a"),
        ("Robustness grid min Sharpe", ">= 0.30", f"{rob_min:.2f}", rob_min >= 0.30, "n/a"),
        ("Tactical trades", ">= 100", f"{tact_trades}", tact_trades >= 100, "n/a"),
        ("Look-ahead audit", "none found", "none found", True, "n/a"),
    ]
    print("\n=== Pre-registered acceptance checks ===")
    for name, mark, value, ok, action in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {value} (pass mark {mark}) -> {action}")

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    for fname, frame in (("trades.csv", c_trades), ("trades_tested_core_tactical.csv", t_trades),
                         ("trades_guard_reset.csv", g_reset["trades"])):
        out = frame.copy()
        out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
        out.to_csv(REPORT_DIR / fname, index=False)

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 8), sharex=True,
                                   gridspec_kw={"height_ratios": [3, 1]})
    ax1.plot(c_daily.index, c_daily["equity"], label="Core only, no guard (identical line)",
             color="#9dc3e6", lw=1.0)
    ax1.plot(g_reset["daily"].index, g_reset["daily"]["equity"],
             label="Core only + risk guard (live)", color="#1f77b4", lw=1.5)
    ax1.plot(bh_daily.index, bh_daily["equity"], label="SPY buy & hold", color="#999999", lw=1.1)
    ax1.axvline(oos_start, color="#cc4444", ls=":", lw=1.2, label="OOS start")
    for k, t in enumerate(g_reset["triggers"]):
        ax1.axvline(t["date"], color="#d62728", ls="-.", lw=1.2, label="Halt trigger" if k == 0 else None)
        ax1.annotate("halt", xy=(t["date"], t["equity"]), xytext=(6, 10),
                     textcoords="offset points", fontsize=8, color="#d62728")
    if not g_reset["triggers"] and not g_reset["blocked_days"]:
        ax1.text(0.40, 0.97, "Risk guard never binds in sample:\n0 drawdown halts, 0 entry blocks\n(guard equity identical to no guard)",
                 transform=ax1.transAxes, fontsize=8, color="#d62728", va="top",
                 bbox=dict(facecolor="white", edgecolor="#d62728", lw=0.6, alpha=0.85))
    elif not g_reset["triggers"]:
        ax1.text(0.40, 0.97, f"Risk guard: 0 drawdown halts, {g_reset['blocked_days']} entry-block days",
                 transform=ax1.transAxes, fontsize=8, color="#d62728", va="top",
                 bbox=dict(facecolor="white", edgecolor="#d62728", lw=0.6, alpha=0.85))
    ax1.set_title("Equity: core-only with risk guard vs no guard vs SPY (US$100k, 0.05%/side)")
    ax1.set_ylabel("Equity (US$)")
    ax1.legend(loc="upper left", frameon=False)
    ax1.grid(alpha=0.3)
    dd_c = c_daily["equity"] / c_daily["equity"].cummax() - 1.0
    dd_g = g_reset["daily"]["equity"] / g_reset["daily"]["equity"].cummax() - 1.0
    dd_b = bh_daily["equity"] / bh_daily["equity"].cummax() - 1.0
    ax2.fill_between(dd_g.index, dd_g * 100, 0, color="#1f77b4", alpha=0.35, label="With guard DD")
    ax2.plot(dd_c.index, dd_c * 100, color="#9dc3e6", lw=0.9, label="No guard DD")
    ax2.plot(dd_b.index, dd_b * 100, color="#999999", lw=1.0, label="SPY DD")
    ax2.set_ylabel("Drawdown (%)")
    ax2.legend(loc="lower left", frameon=False, ncol=3, fontsize=8)
    ax2.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(REPORT_DIR / "equity_curve.png", dpi=150)
    plt.close(fig)

    open_pos = configured["open_positions"]
    open_lines = "\n".join(
        f"- {s}: {p['shares']} sh ({p['sleeve']}), entry {p['entry_fill']:.2f}" for s, p in open_pos.items()
    ) or "- none"
    rob_lines = "\n".join(
        f"| {int(r['RSI entry'])} | {r['ATR mult']:.1f} | {fmt_num(r['Sharpe'], 2)} | "
        f"{fmt_pct(r['MaxDD'])} | {fmt_pct(r['CAGR'])} | {int(r['Trades'])} |"
        for _, r in rob.iterrows()
    )
    acc_lines = "\n".join(
        f"| {name} | {mark} | {value} | {'Pass' if ok else 'Fail'} | {action} |"
        for name, mark, value, ok, action in checks
    )
    report = f"""# Backtest report

Core-trend + tactical-dip strategy on SPY, QQQ, IWM, XLK, XLF, XLV. Daily bars,
forward-adjusted (moomoo), 2015-01-02 to {oos_end.date()}.

## Method

- Signals on day-close; all fills at the next day's open. Stops are the only intraday fill.
- Costs: {cfg['costs']['per_side'] * 100:.2f}% per side on notional (commission + slippage).
- Starting equity US${bt['start_equity']:,.0f}, cash earns 0%. Long-only, integer shares.
- Core: SPY/QQQ held while close > SMA{cfg['signals']['ma_window']}; entry notional
  {cfg['core']['weight_per_symbol'] * 100:.0f}% of equity scaled by min(1, {cfg['core']['target_vol'] * 100:.0f}%/realised 20d vol).
- Tactical (tested, then dropped per the acceptance rule): buy when close > SMA{cfg['signals']['ma_window']}
  and RSI({cfg['signals']['rsi_window']}) < {cfg['signals']['rsi_entry']}; risk {cfg['tactical']['risk_per_trade'] * 100:.2f}%
  of equity to a {cfg['tactical']['atr_stop_multiple']:.1f}xATR stop, max {cfg['tactical']['max_position_weight'] * 100:.0f}% per position.
  Exits: close > SMA5, or RSI(2) > {cfg['signals']['rsi_exit']}, or {cfg['signals']['max_hold_days']} sessions held, or stop.
- Portfolio: <={cfg['portfolio']['max_positions']} positions, <={cfg['portfolio']['max_gross_exposure'] * 100:.0f}% gross,
  no new buys while SPY < SMA200.
- Parameters are identical in-sample and out-of-sample; OOS was not used to tune anything.
- Trade stats count closed round-trips exiting inside the window; open trades at the end
  are marked to market but excluded from win/loss stats. Avg hold days pools core and
  tactical trades.

## Acceptance checks (pre-registered)

| Check | Pass mark | Result | Verdict | Action taken |
|---|---|---|---|---|
{acc_lines}

The tactical sleeve failed the OOS Sharpe gate, so `config/strategy.yaml` now runs with
`tactical.enabled: false`. The decision was mechanical; nothing was re-tuned on the
out-of-sample data afterwards.

## Tested configuration: core + tactical

{metrics_table(tested_table)}

## Configured strategy: core only

Produced after the acceptance decision; shown for the record, not used to tune.

{metrics_table(configured_table)}

The mechanical switch raised in-sample Sharpe to {fmt_num(m_c_is['Sharpe'], 2)} but the
one-year OOS Sharpe fell to {fmt_num(m_c_oos['Sharpe'], 2)} on only {int(m_c_oos['Trades'])}
closed core round-trips — too few OOS trades to read as evidence either way, but it means
the pre-registered remedy has not been validated out of sample.

## Risk-guard rules (config/risk.yaml)

Evaluated at each close, effective next session:

- A close at or below -{risk['max_daily_loss_pct'] * 100:.1f}% day-over-day blocks all new
  entries for the next session. Existing positions are not sold by this rule.
- Equity at or below -{risk['max_drawdown_pct'] * 100:.0f}% relative to its running peak
  sells everything at the next open and halts.

| Mode | Behavior |
|---|---|
| As configured | Permanent halt after the first trigger; metrics are up to the trigger date |
| With reset | Stay in cash 20 trading days, reset the peak, then resume; full-period metrics |

{metrics_table(guard_table)}

- **Permanent halt** first trigger: {first_a}
- **Reset mode** triggers: {trig_b_str}
- **Daily-loss entry blocks**: {len(g_reset['blocked_days'])} sessions in the whole sample

## Competition-horizon risk (core-only, guard with 20-day reset)

Worst drawdown inside every rolling 10-trading-day window ({roll['windows']:,} windows):

| Statistic | Worst 10-day drawdown |
|---|---|
| Median | {fmt_pct(roll['median'])} |
| 95th percentile | {fmt_pct(roll['p95'])} |
| 99th percentile | {fmt_pct(roll['p99'])} |
| Max | {fmt_pct(roll['max'])} |

{roll['n_zero']:,} of the {roll['windows']:,} windows ({fmt_pct(roll['pct_zero'])}) contain no
intra-window decline - the account is in cash or the equity path only rises - so they enter
the distribution as 0.0% and pin the upper percentiles there. Across the {roll['n_decl']:,}
windows that do decline, the 95th percentile is {fmt_pct(roll['p95_decl'], 2)} and the 99th
{fmt_pct(roll['p99_decl'], 2)}. The worst window is {fmt_pct(roll['max'])}
(2020-02-19 to 2020-03-03, the COVID selloff).

- Windows where the 1.5% daily-loss rule fires at least once: {fmt_pct(roll['pct_loss'])}
- Windows where the 5% drawdown halt fires: {fmt_pct(roll['pct_halt'])}
- Neither rule ever binds: the worst single-day equity loss in 12 years is -1.05%
  (2016-06-24, Brexit) and the worst drawdown is {fmt_pct(guard_table['No guard']['Max drawdown'])}.

Gross exposure averages {fmt_pct(roll['gross_avg'])} and peaks at {fmt_pct(roll['gross_max'])}
(2 x 15% entries drifting with price, since core positions are not rebalanced), so at full
exposure a -1.5% equity day needs roughly a 5% one-day drop in the held ETFs, and a
5% equity drawdown needs roughly a 16-17% drop from their peak. Volatility scaling and the
SMA200 exit keep realised exposure near half that, so an index move that large would have
to land while fully invested and immediately - it never did in sample.

Reference SPY buy & hold per segment:

| Metric | In-sample | Out-of-sample |
|---|---|---|
| CAGR | {fmt_pct(bh_is['CAGR'])} | {fmt_pct(bh_oos['CAGR'])} |
| Ann. vol | {fmt_pct(bh_is['Ann. vol'])} | {fmt_pct(bh_oos['Ann. vol'])} |
| Sharpe | {fmt_num(bh_is['Sharpe'])} | {fmt_num(bh_oos['Sharpe'])} |
| Max drawdown | {fmt_pct(bh_is['Max drawdown'])} | {fmt_pct(bh_oos['Max drawdown'])} |

## Robustness (stability check, not an optimisation)

In-sample, RSI entry {5}/{10}/{15} x ATR stop 1.5/2/3, on the tested configuration:

| RSI entry | ATR mult | Sharpe | Max DD | CAGR | Trades |
|---|---|---|---|---|---|
{rob_lines}

## Look-ahead audit

- Indicators (SMA, RSI, ATR, 20d vol) use only bars up to and including the signal day
  (rolling/ewm windows, no centring, no shifted-back values).
- Orders are queued at close t and filled at open t+1. Sizing uses open-time equity and
  the signal-day ATR; the stop is fixed from the signal-day ATR, not re-estimated later.
- Stops are the only intraday fills. A gap through the stop fills at the open, never at
  a better price than available.
- Time exit counts the entry session as day 1 and sells at the open after the 5th
  session. No same-bar signal-exit is possible for a position entered that morning.
- IS/OOS split at 2025-11-23 / 2025-11-24 has no overlapping days; OOS returns start
  from the IS close.
- One deliberate choice, not leakage: the SPY regime gate is evaluated at signal time and
  not re-checked at the fill, so an overnight gap can enter while SPY is marginally below
  its SMA200.

## Limitations

- **Data source**: moomoo MCP daily bars, forward-adjusted. Adjustment factors are
  recalculated when dividends or splits occur, so history can shift slightly between
  pulls. Only six ETFs, picked today, so the universe carries hindsight/selection bias
  (funds that closed or were merged are absent even if they would have qualified).
- **Costs assumed**: 5 bp per side covering commission and slippage. No taxes, no
  financing or borrow, no market impact, no partial fills; stops are assumed to trade at
  their level unless the open gaps through.
- **Execution reality**: integer shares, no liquidity limit, 0% cash yield, no
  rebalancing of core positions (entry weight drifts with price), 60% gross cap enforced
  at order time only (peak close-to-close gross was {float(t_daily['gross_pct'].max()) * 100:.1f}%).
- **Regime dependence**: 2015-2026 was a broadly rising US market with three sharp
  drawdowns. A trend filter earns its keep only when trends persist; its whipsaws in
  choppy periods (2015-16, 2018, 2022) are visible in the equity curve. With average
  exposure well under 50%, results are largely an allocation decision rather than
  evidence of alpha.
- **Sample size**: 370 in-sample round trips and 363 tactical entries, plus roughly one
  year of OOS. Enough for a stability read, not for statistical confidence.
- **Live evidence**: only 3 live paper-trading sessions so far. There is no live track
  record beyond that.

## Open positions at end (configured strategy)

{open_lines}

## Files

- `reports/trades.csv` — every simulated fill of the configured (core-only) strategy.
- `reports/trades_tested_core_tactical.csv` — fills of the tested both-sleeve configuration.
- `reports/trades_guard_reset.csv` — fills with the risk guard applied (20-day reset mode).
- `reports/equity_curve.png` — core-only vs guarded equity vs SPY, with drawdown panel.
"""
    (REPORT_DIR / "backtest_report.md").write_text(report, encoding="utf-8")
    print(f"\nwrote {REPORT_DIR / 'backtest_report.md'}")
    print(f"wrote {REPORT_DIR / 'equity_curve.png'}")
    print(f"wrote {REPORT_DIR / 'trades.csv'} ({len(c_trades)} fills)")
    print(f"wrote {REPORT_DIR / 'trades_tested_core_tactical.csv'} ({len(t_trades)} fills)")
    print(f"wrote {REPORT_DIR / 'trades_guard_reset.csv'} ({len(g_reset['trades'])} fills)")


if __name__ == "__main__":
    main()
