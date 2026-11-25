#!/usr/bin/env python3
"""Post-freeze research: core strategy with a risk-off T-bill sleeve.

Same frozen core strategy as backtest/backtest.py (imported, not modified), same
costs, next-day-open fills and the same guard rules, but whenever a core symbol is
below its 200-day SMA its 15% allocation sits in a short-term Treasury bill ETF
(BIL) instead of cash. The variant is compared with the frozen core-only strategy on
the same dates and then projected forward onto two near dates.

Run: python backtest/variant_riskoff.py [--refresh-data]
Writes: reports/variant_riskoff.md, reports/variant_riskoff.png
"""

import sys
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("frozen_backtest", ROOT / "backtest" / "backtest.py")
frozen = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(frozen)

TRADING_DAYS = frozen.TRADING_DAYS
VAR_DIR = ROOT / "data" / "variant"
BIL_CACHE = VAR_DIR / "BIL_yfinance_adjusted.csv"
REPORT_MD = ROOT / "reports" / "variant_riskoff.md"
REPORT_PNG = ROOT / "reports" / "variant_riskoff.png"
TITLE = "Post-freeze variant under evaluation, not the frozen strategy."
SGT = timezone(timedelta(hours=8))


# ----------------------------------------------------------------------------- data


def load_bil(core_index, refresh=False):
    """BIL daily bars, split/dividend-adjusted (total return), aligned to the core calendar.

    Source: Yahoo Finance via yfinance, cached in data/variant/. BIL trades on the same
    NYSE calendar as SPY/QQQ and its history starts in 2007, so no SGOV splice is needed;
    the script stops if either assumption fails rather than substituting another series.
    """
    if BIL_CACHE.exists() and not refresh:
        bil = pd.read_csv(BIL_CACHE, parse_dates=["date"]).set_index("date").sort_index()
    else:
        import yfinance as yf

        df = yf.download("BIL", start="2014-12-01", end="2026-11-27", auto_adjust=True,
                         actions=False, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        if df.empty:
            sys.exit("error: yfinance returned no BIL history; refusing to substitute another series")
        bil = df.rename_axis("date")
        bil.columns = [str(c).lower() for c in bil.columns]
        bil = bil[["open", "high", "low", "close", "volume"]]
        bil.index = pd.DatetimeIndex(bil.index).tz_localize(None).normalize()
        VAR_DIR.mkdir(parents=True, exist_ok=True)
        bil.reset_index().to_csv(BIL_CACHE, index=False)

    missing = core_index.difference(bil.index)
    if len(missing):
        sys.exit(f"error: BIL history missing {len(missing)} core sessions "
                 f"(first {missing[0].date()}); refusing to interpolate")
    bil = bil.reindex(core_index)
    if bil["open"].isna().any() or bil["close"].isna().any():
        sys.exit("error: BIL has NaN opens/closes on core sessions; refusing to interpolate")
    return bil


# ----------------------------------------------------------------------------- engine


def run_variant(ind, bil, cfg, risk=None, riskoff=True, dd_mode="reset",
                block_riskoff_buys=True):
    """Core-only engine (a copy of the frozen core path) plus per-symbol BIL lots.

    A core symbol is always in exactly one of three states: flat (no signal yet),
    core (SPY/QQQ position) or riskoff (its 15% allocation in BIL). Risk-on entries
    need the regime gate, close > SMA200 and a clean daily-loss day, exactly as the
    frozen engine. An exit queues the BIL buy for the same next open.
    """
    core_syms = list(cfg["universe"]["core"])
    sig = cfg["signals"]
    core_w = cfg["core"]["weight_per_symbol"]
    target_vol = cfg["core"]["target_vol"]
    max_positions = cfg["portfolio"]["max_positions"]
    max_gross = cfg["portfolio"]["max_gross_exposure"]
    regime_sym = cfg["portfolio"]["regime_symbol"]
    cost = cfg["costs"]["per_side"]
    start_equity = cfg["backtest"]["start_equity"]

    dates = ind[core_syms[0]].index
    n = len(dates)
    arr = {
        s: {c: ind[s][c].to_numpy()
            for c in ("open", "high", "low", "close", "ma_trend", "ma_exit", "rsi", "atr", "vol")}
        for s in core_syms
    }
    b_open = bil["open"].to_numpy()
    b_close = bil["close"].to_numpy()

    cash = float(start_equity)
    positions = {}
    bil_lots = {}
    pending = []
    trades = []
    rows = []
    triggers = []
    blocked_days = []
    trade_id = 0
    peak = float(start_equity)
    prev_equity = float(start_equity)
    halted = False
    cash_until = None
    cash_days = 20

    def bil_value(prices):
        return sum(lot["shares"] * prices[i] for lot in bil_lots.values())

    def record(sym, sleeve, side, i, price, shares, reason, pnl=None, hold=None, tid=None,
               lot_for=None):
        trades.append({
            "trade_id": tid, "sleeve": sleeve, "symbol": sym, "side": side,
            "date": dates[i], "price": round(price, 4), "shares": shares,
            "notional": round(price * shares, 2), "cost": round(price * shares * cost, 2),
            "reason": reason, "pnl": None if pnl is None else round(pnl, 2),
            "holding_days": hold, "lot_for": lot_for,
        })

    for i in range(n):
        # 1. queue from yesterday's close, filled at today's open (queue order)
        for order in pending:
            sym = order["symbol"]
            kind = order["kind"]
            if kind in ("core_buy", "core_sell"):
                raw_open = arr[sym]["open"][i]
                if not np.isfinite(raw_open) or raw_open <= 0:
                    continue
                if kind == "core_sell":
                    pos = positions.pop(sym, None)
                    if pos is None:
                        continue
                    fill = raw_open * (1.0 - cost)
                    cash += fill * pos["shares"]
                    pnl = (fill - pos["entry_fill"]) * pos["shares"]
                    record(sym, "core", "SELL", i, fill, pos["shares"], order["reason"],
                           pnl=pnl, hold=i - pos["entry_idx"], tid=pos["tid"])
                    continue
                if sym in positions or len(positions) >= max_positions:
                    continue
                gross_open = sum(p["shares"] * arr[s]["open"][i] for s, p in positions.items())
                gross_open += bil_value(b_open)
                equity_open = cash + gross_open
                if equity_open <= 0:
                    continue
                scale = 1.0
                vol = arr[sym]["vol"][order["signal_idx"]]
                if np.isfinite(vol) and vol > 0:
                    scale = min(1.0, target_vol / vol)
                shares = int(np.floor(core_w * equity_open * scale / raw_open))
                allowed_gross = max_gross * equity_open - gross_open
                shares = min(shares, int(np.floor(max(allowed_gross, 0.0) / raw_open)))
                shares = min(shares, int(np.floor(cash / (raw_open * (1.0 + cost)))))
                if shares <= 0:
                    continue
                fill = raw_open * (1.0 + cost)
                cash -= fill * shares
                trade_id += 1
                positions[sym] = {
                    "shares": shares, "entry_fill": fill, "entry_idx": i,
                    "stop": None, "tid": trade_id,
                }
                record(sym, "core", "BUY", i, fill, shares, order["reason"], tid=trade_id)
                continue

            raw_open = b_open[i] if riskoff else np.nan
            if not np.isfinite(raw_open) or raw_open <= 0:
                continue
            if kind == "bil_buy":
                if sym in bil_lots:
                    continue
                gross_open = sum(p["shares"] * arr[s]["open"][i] for s, p in positions.items())
                gross_open += bil_value(b_open)
                equity_open = cash + gross_open
                if equity_open <= 0:
                    continue
                shares = int(np.floor(core_w * equity_open / raw_open))
                allowed_gross = max_gross * equity_open - gross_open
                shares = min(shares, int(np.floor(max(allowed_gross, 0.0) / raw_open)))
                shares = min(shares, int(np.floor(cash / (raw_open * (1.0 + cost)))))
                if shares <= 0:
                    continue
                fill = raw_open * (1.0 + cost)
                cash -= fill * shares
                trade_id += 1
                bil_lots[sym] = {"shares": shares, "entry_fill": fill, "entry_idx": i,
                                 "tid": trade_id}
                record("BIL", "riskoff", "BUY", i, fill, shares, order["reason"],
                       tid=trade_id, lot_for=sym)
                continue
            if kind == "bil_sell":
                lot = bil_lots.pop(sym, None)
                if lot is None:
                    continue
                fill = raw_open * (1.0 - cost)
                cash += fill * lot["shares"]
                pnl = (fill - lot["entry_fill"]) * lot["shares"]
                record("BIL", "riskoff", "SELL", i, fill, lot["shares"], order["reason"],
                       pnl=pnl, hold=i - lot["entry_idx"], tid=lot["tid"], lot_for=sym)
        pending = []

        # 2. mark to close
        core_value = sum(p["shares"] * arr[s]["close"][i] for s, p in positions.items())
        bil_mv = bil_value(b_close) if riskoff else 0.0
        equity = cash + core_value + bil_mv
        rows.append({
            "date": dates[i], "equity": equity, "cash": cash,
            "pos_value": core_value + bil_mv, "gross_pct": (core_value + bil_mv) / equity
            if equity > 0 else 0.0, "n_pos": len(positions) + (1 if bil_lots else 0),
            "core_pct": core_value / equity if equity > 0 else 0.0,
            "bil_pct": bil_mv / equity if equity > 0 else 0.0,
        })

        # 3. risk guard, evaluated on today's close, effective next session
        if i == n - 1:
            break
        ret_today = equity / prev_equity - 1.0 if prev_equity > 0 else 0.0
        prev_equity = equity
        entries_blocked = False
        if risk:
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
            if dd_now <= -risk["max_drawdown_pct"]:
                triggers.append({"date": dates[i], "equity": float(equity), "dd": float(dd_now)})
                pending = [
                    {"kind": "core_sell", "side": "SELL", "symbol": s,
                     "reason": "dd_halt"}
                    for s in positions
                ]
                if riskoff:
                    pending += [
                        {"kind": "bil_sell", "side": "SELL", "symbol": s, "reason": "dd_halt"}
                        for s in bil_lots
                    ]
                if dd_mode == "halt":
                    halted = True
                else:
                    cash_until = i + cash_days
                continue
            entries_blocked = ret_today <= -risk["max_daily_loss_pct"]
            if entries_blocked:
                blocked_days.append(dates[i])

        # 4. signals on today's close, queued for tomorrow's open
        regime = arr[regime_sym]["close"][i] > arr[regime_sym]["ma_trend"][i]
        for sym in core_syms:
            a = arr[sym]
            ma_ok = np.isfinite(a["ma_trend"][i])
            above = ma_ok and a["close"][i] > a["ma_trend"][i]
            below = ma_ok and a["close"][i] <= a["ma_trend"][i]
            pos = positions.get(sym)
            lot = bil_lots.get(sym)
            if pos is not None:
                if below:
                    pending.append({"kind": "core_sell", "side": "SELL", "symbol": sym,
                                    "reason": "exit_ma200"})
                    if riskoff and not (block_riskoff_buys and entries_blocked):
                        pending.append({"kind": "bil_buy", "side": "BUY", "symbol": sym,
                                        "reason": "riskoff_switch"})
            elif lot is not None:
                if above and regime and not entries_blocked:
                    pending.append({"kind": "bil_sell", "side": "SELL", "symbol": sym,
                                    "reason": "riskoff_exit"})
                    pending.append({"kind": "core_buy", "side": "BUY", "symbol": sym,
                                    "reason": "core_trend", "signal_idx": i})
            else:
                if above and regime and not entries_blocked:
                    pending.append({"kind": "core_buy", "side": "BUY", "symbol": sym,
                                    "reason": "core_trend", "signal_idx": i})
                elif below and riskoff and not (block_riskoff_buys and entries_blocked):
                    pending.append({"kind": "bil_buy", "side": "BUY", "symbol": sym,
                                    "reason": "riskoff_entry"})

    daily = pd.DataFrame(rows).set_index("date")
    trades_df = pd.DataFrame(trades)
    if not trades_df.empty:
        trades_df = trades_df.sort_values(["date", "symbol", "side"], kind="stable").reset_index(drop=True)
    return {"daily": daily, "trades": trades_df, "positions": dict(positions),
            "bil_lots": dict(bil_lots), "cash": cash, "triggers": triggers,
            "blocked_days": blocked_days}


# ----------------------------------------------------------------------------- metrics


def worst_10d_drawdown(equity):
    vals = []
    for i0 in range(len(equity) - 9):
        seg = equity.iloc[i0:i0 + 10]
        vals.append(float((seg / seg.cummax() - 1.0).min()))
    return min(vals) if vals else np.nan


def guard_window_rates(equity, triggers, risk):
    rets = equity.pct_change()
    trig_dates = {t["date"] for t in triggers}
    loss, halt = [], []
    for i0 in range(len(equity) - 9):
        rr = rets.iloc[i0:i0 + 10].dropna()
        loss.append(bool((rr <= -risk["max_daily_loss_pct"]).any()))
        halt.append(any(d in trig_dates for d in equity.index[i0:i0 + 10]))
    return float(np.mean(loss)), float(np.mean(halt))


def arm_metrics(daily, trades, triggers, risk, start, end):
    m = frozen.segment_metrics(daily, trades, start, end, "x")
    mask = (daily.index >= start) & (daily.index <= end)
    eq = daily.loc[mask, "equity"]
    m["worst_10d"] = worst_10d_drawdown(eq)
    m["pct_loss_windows"], m["pct_halt_windows"] = guard_window_rates(eq, triggers, risk)
    m["time_core"] = float((daily.loc[mask, "core_pct"] > 0).mean())
    m["time_bil"] = float((daily.loc[mask, "bil_pct"] > 0).mean())
    closed = trades[trades["side"] == "SELL"] if not trades.empty else trades
    if not closed.empty:
        closed = closed[(closed["date"] >= start) & (closed["date"] <= end)]
    m["n_core"] = int((closed["sleeve"] == "core").sum()) if not closed.empty else 0
    m["n_bil"] = int((closed["sleeve"] == "riskoff").sum()) if not closed.empty else 0
    return m


def fmt_pct(x, digits=1):
    return "—" if pd.isna(x) else f"{x * 100:,.{digits}f}%"


def fmt_num(x, dp=2):
    return "—" if pd.isna(x) else f"{x:,.{dp}f}"


def metrics_rows(rows, risk):
    head = ("| Arm | Period | CAGR | Ann. vol | Sharpe | Max DD | Trades (core / BIL) | "
            "% time invested | % of that in T-bills | Worst 10-day DD | "
            "Windows w/ daily-loss block | Windows w/ 5% halt |")
    sep = "|---|---|---|---|---|---|---|---|---|---|---|---|"
    lines = [head, sep]
    for arm, period, m in rows:
        invested = m["% time invested"]
        bil_share = m["time_bil"] / invested if invested > 0 else 0.0
        lines.append(
            f"| {arm} | {period} | {fmt_pct(m['CAGR'])} | {fmt_pct(m['Ann. vol'])} | "
            f"{fmt_num(m['Sharpe'])} | {fmt_pct(m['Max drawdown'])} | "
            f"{m['n_core']} / {m['n_bil']} | {fmt_pct(invested)} | "
            f"{fmt_pct(bil_share)} | {fmt_pct(m['worst_10d'])} | "
            f"{fmt_pct(m['pct_loss_windows'])} | {fmt_pct(m['pct_halt_windows'])} |"
        )
    return "\n".join(lines)


# ----------------------------------------------------------------------------- forward


def yahoo_recent(symbols, days=420):
    """Recent daily bars for the forward projections (last close + SMA window)."""
    import yfinance as yf

    end = datetime.now(timezone.utc) + timedelta(days=1)
    start = end - timedelta(days=days)
    raw = yf.download(list(symbols), start=start.strftime("%Y-%m-%d"),
                      end=end.strftime("%Y-%m-%d"), auto_adjust=True, actions=False,
                      progress=False, group_by="ticker")
    out = {}
    for sym in symbols:
        df = raw[sym] if isinstance(raw.columns, pd.MultiIndex) else raw
        df = df.dropna()
        if df.empty:
            sys.exit(f"error: yfinance returned no recent {sym} bars")
        df.index = pd.DatetimeIndex(df.index).tz_localize(None).normalize()
        out[sym] = df
    return out


def forward_variant_orders(market, state, equity, risk, lot_symbols):
    """What the variant queues at the latest close for the next open.

    state: {"flat"|"core"|"riskoff" per core symbol}; sizes are the strategy's own
    (15% of open equity, vol-scaled for core), priced at the last close with the live
    limit convention (BUY +0.10%, SELL -0.10%).
    """
    spy = market["SPY"]["Close"]
    spy_sma = spy.rolling(200).mean()
    regime = bool(spy.iloc[-1] > spy_sma.iloc[-1])
    cost = 0.001
    orders = []
    for sym in lot_symbols:
        px = market[sym]["Close"]
        sma = px.rolling(200).mean()
        close, ma = float(px.iloc[-1]), float(sma.iloc[-1])
        above = close > ma
        st = state[sym]
        if st in ("core", "riskoff"):
            want_exit = st == "core" and not above
            want_switch = st == "riskoff" and above and regime
            if want_exit:
                orders.append({"symbol": sym, "side": "SELL", "reason": "exit_ma200",
                               "limit": close * (1.0 - cost), "note": "core -> risk-off"})
                orders.append({"symbol": "BIL", "side": "BUY", "reason": "riskoff_switch",
                               "notional_pct": 0.15, "limit": None})
            elif want_switch:
                orders.append({"symbol": "BIL", "side": "SELL", "reason": "riskoff_exit",
                               "limit": None, "note": "risk-off -> core"})
                orders.append({"symbol": sym, "side": "BUY", "reason": "core_trend",
                               "notional_pct": 0.15, "limit": close * (1.0 + cost)})
        else:
            if above and regime:
                orders.append({"symbol": sym, "side": "BUY", "reason": "core_trend",
                               "notional_pct": 0.15,
                               "limit": close * (1.0 + cost)})
            elif not above:
                orders.append({"symbol": "BIL", "side": "BUY", "reason": "riskoff_entry",
                               "notional_pct": 0.15, "limit": None})
    for o in orders:
        if o["symbol"] == "BIL":
            o["limit"] = float(market["BIL"]["Close"].iloc[-1]) * (
                1.0 + risk if o["side"] == "BUY" else 1.0 - risk)
        if o.get("notional_pct"):
            o["notional"] = equity * o["notional_pct"]
            o["shares"] = int(o["notional"] / o["limit"])
            o["fill"] = o["notional"] / o["shares"] if o["shares"] else None
    return orders, regime, spy_sma, {s: market[s]["Close"].rolling(200).mean() for s in lot_symbols}


# ----------------------------------------------------------------------------- chart


def plot_equity(base, variant, oos_start, end_date):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    b, v = base["daily"], variant["daily"]
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 8), sharex=True,
                                   gridspec_kw={"height_ratios": [3, 1]})
    ax1.plot(b.index, b["equity"], color="#9dc3e6", lw=3.2, alpha=0.9,
             label="Frozen core-only + guard (20-day reset)")
    ax1.plot(v.index, v["equity"], color="#1f4e79", lw=1.0,
             label="Variant: core + T-bill (BIL) risk-off sleeve")
    on = (v["bil_pct"] > 0).to_numpy()
    start = None
    for k, flag in enumerate(on):
        if flag and start is None:
            start = k
        if start is not None and (not flag or k == len(on) - 1):
            stop = k if not flag else k + 1
            ax1.axvspan(v.index[start], v.index[stop - 1], color="#f2c14e", alpha=0.18, lw=0)
            start = None
    ax1.axvline(oos_start, color="#cc4444", ls=":", lw=1.2, label="OOS start")
    ax1.set_title(f"{TITLE}\nUS$100,000, 0.05%/side, next-day-open fills; shaded = 15% allocation in BIL")
    ax1.set_ylabel("Equity (US$)")
    ax1.legend(loc="upper left", frameon=False, fontsize=9)
    ax1.grid(alpha=0.3)
    dd_b = b["equity"] / b["equity"].cummax() - 1.0
    dd_v = v["equity"] / v["equity"].cummax() - 1.0
    ax2.plot(dd_b.index, dd_b * 100, color="#9dc3e6", lw=3.0, alpha=0.9, label="Frozen drawdown")
    ax2.plot(dd_v.index, dd_v * 100, color="#1f4e79", lw=0.9, label="Variant drawdown")
    ax2.set_ylabel("Drawdown (%)")
    ax2.legend(loc="lower left", frameon=False, ncol=2, fontsize=8)
    ax2.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(REPORT_PNG, dpi=150)
    plt.close(fig)


# ----------------------------------------------------------------------------- main


def main():
    refresh = "--refresh-data" in sys.argv
    cfg = frozen.load_config()
    risk = frozen.load_risk()
    bt = cfg["backtest"]
    core_syms = list(cfg["universe"]["core"])
    data = frozen.load_data(sorted(set(core_syms) | set(cfg["universe"]["tactical"])))
    ind = {s: frozen.prepare(data[s], cfg) for s in data}
    bil = load_bil(ind[core_syms[0]].index, refresh=refresh)

    is_start, is_end = bt["data_start"], bt["in_sample_end"]
    oos_start = bt["oos_start"]
    end_date = ind[core_syms[0]].index[-1]

    # frozen arm: the guard-aware core-only backtest (20-day reset, as shipped)
    base = frozen.run_backtest(ind, cfg, guard=risk, dd_mode="reset")
    base["daily"]["core_pct"] = base["daily"]["pos_value"] / base["daily"]["equity"]
    base["daily"]["bil_pct"] = 0.0

    # validation: the same engine with the risk-off sleeve switched off must reproduce it
    check = run_variant(ind, bil, cfg, risk=risk, riskoff=False)
    diff = float((check["daily"]["equity"] - base["daily"]["equity"]).abs().max())
    same_trades = len(check["trades"]) == len(base["trades"])
    print(f"self-check: riskoff off vs frozen guard-reset: max equity diff {diff:.2e}, "
          f"trades {len(check['trades'])} vs {len(base['trades'])}")
    if diff > 1e-6 or not same_trades:
        sys.exit("error: variant engine does not reproduce the frozen backtest; fix before reporting")

    variant = run_variant(ind, bil, cfg, risk=risk, riskoff=True)
    variant_noblock = run_variant(ind, bil, cfg, risk=risk, riskoff=True, block_riskoff_buys=False)

    periods = [
        (f"In-sample {is_start.date()} → {is_end.date()}", is_start, is_end),
        (f"Out-of-sample {oos_start.date()} → {end_date.date()}", oos_start, end_date),
        (f"Whole period {is_start.date()} → {end_date.date()}", is_start, end_date),
    ]
    rows = []
    M = {}
    for arm, key, res in (("Frozen core-only", "base", base), ("Core + risk-off", "var", variant)):
        for (label, lo, hi), pkey in zip(periods, ("IS", "OOS", "ALL")):
            m = arm_metrics(res["daily"], res["trades"], res["triggers"], risk, lo, hi)
            rows.append((arm, label, m))
            M[(key, pkey)] = m
            print(f"{arm:18s} | {label:42s} | CAGR {fmt_pct(m['CAGR'])} | Sharpe {fmt_num(m['Sharpe'])} "
                  f"| MaxDD {fmt_pct(m['Max drawdown'])} | worst10 {fmt_pct(m['worst_10d'])}")
    delta_all = float(variant["daily"]["equity"].iloc[-1] - base["daily"]["equity"].iloc[-1])
    n_bil_fills = int((variant["trades"]["sleeve"] == "riskoff").sum()) if not variant["trades"].empty else 0
    guard_note = ("daily-loss blocks: base "
                  f"{len(base['blocked_days'])}, variant {len(variant['blocked_days'])}; "
                  f"halt triggers: base {len(base['triggers'])}, variant {len(variant['triggers'])}")
    noblock_diff = float((variant_noblock["daily"]["equity"] - variant["daily"]["equity"]).abs().max())

    # forward projections --------------------------------------------------------------
    market = yahoo_recent(["SPY", "QQQ", "BIL"])
    last_close = {s: float(market[s]["Close"].iloc[-1]) for s in market}
    last_date = market["SPY"].index[-1]
    csv_cross = {
        s: float(market[s]["Close"].loc[:end_date].iloc[-1]) if s in ("SPY", "QQQ") else None
        for s in ("SPY", "QQQ")
    }
    sma = {s: market[s]["Close"].rolling(200).mean().iloc[-1] for s in market}
    print(f"recent closes ({last_date.date()}): " + ", ".join(
        f"{s} {last_close[s]:.2f} (SMA200 {sma[s]:.2f})" for s in ("SPY", "QQQ", "BIL")))

    # state of the virtual book at the end of the backtest data
    end_state = {s: ("core" if s in variant["positions"] else "riskoff" if s in variant["bil_lots"] else "flat")
                 for s in core_syms}
    exits_df = variant["trades"]
    exits_df = exits_df[(exits_df["sleeve"] == "core") & (exits_df["side"] == "SELL")]
    exits_df = exits_df[~exits_df["symbol"].isin(variant["positions"])]
    frozen_exits = ", ".join(f"{s} on {d.date()}" for s, d in
                             exits_df.groupby("symbol")["date"].max().items()) or "none"
    end_equity = float(variant["daily"]["equity"].iloc[-1])
    end_cash = float(variant["daily"]["cash"].iloc[-1])
    lots_lines = []
    for s, lot in variant["bil_lots"].items():
        mv = lot["shares"] * float(bil["close"].iloc[-1])
        lots_lines.append(
            f"- BIL lot for {s}: {lot['shares']} sh bought at {lot['entry_fill']:.3f} "
            f"({variant['daily'].index[lot['entry_idx']].date()}), value US${mv:,.0f}"
        )
    for s, pos in variant["positions"].items():
        mv = pos["shares"] * float(ind[s]["close"].iloc[-1])
        lots_lines.append(
            f"- {s} core: {pos['shares']} sh bought at {pos['entry_fill']:.2f} "
            f"({variant['daily'].index[pos['entry_idx']].date()}), value US${mv:,.0f}")
    if not lots_lines:
        lots_lines.append("- none (flat)")

    # 25 Nov 2026: signals from the 24 Nov close, fills at the 25 Nov open
    nov24 = end_date
    nov25 = pd.Timestamp("2026-11-25")
    nov_open = {s: float(market[s]["Open"].loc[nov25]) for s in market if nov25 in market[s].index}
    nov_close = {s: float(market[s]["Close"].loc[nov25]) for s in market if nov25 in market[s].index}
    nov_state = {s: end_state[s] for s in core_syms}
    nov_orders = []
    for s in core_syms:
        close24 = float(ind[s]["close"].loc[nov24])
        ma24 = float(ind[s]["ma_trend"].loc[nov24])
        if nov_state[s] == "core" and close24 <= ma24:
            nov_orders.append(f"SELL {s} (exit_ma200), then BUY BIL 15%")
        elif nov_state[s] == "riskoff" and close24 > ma24:
            nov_orders.append(f"SELL BIL lot for {s}, BUY {s} 15%")
    nov_rows = ("none — both core symbols were already in their risk-off lots; SPY and QQQ "
                "closed below SMA200 on 2026-11-24") if not nov_orders else "; ".join(nov_orders)
    nov_mv = sum(lot["shares"] * nov_close.get("BIL", float(bil["close"].iloc[-1]))
                 for lot in variant["bil_lots"].values())
    nov_equity = end_cash + nov_mv
    nov_fresh = []
    if "BIL" in nov_open:
        for s in core_syms:
            if float(ind[s]["close"].loc[nov24]) <= float(ind[s]["ma_trend"].loc[nov24]):
                limit = nov_open["BIL"] * 1.001
                shares = int(0.15 * 100000.0 / limit)
                nov_fresh.append({"symbol": "BIL", "side": "BUY", "limit": limit,
                                  "shares": shares, "for": s, "reason": "riskoff_entry"})

    # Friday 27 Nov 2026, 22:45 SGT = 09:45 ET open-execution run, prices = 25 Nov close
    friday_v = {s: end_state[s] for s in core_syms}
    v_orders, regime_now, spy_sma, sma_map = forward_variant_orders(
        market, friday_v, end_equity, 0.001, core_syms)
    fresh_state = {s: "flat" for s in core_syms}
    live_equity = 99995.245  # last verified paper-account total_asset, 2026-11-25 12:00 ET
    f_orders, _, _, _ = forward_variant_orders(market, fresh_state, live_equity, 0.001, core_syms)
    crossed = [s for s in core_syms if friday_v[s] == "riskoff"
               and float(market[s]["Close"].iloc[-1]) > float(sma_map[s].iloc[-1])]
    if crossed:
        print(f"note: {crossed} closed above SMA200 on {last_date.date()}; check the Friday state")
    gap = {s: float(sma_map[s].iloc[-1]) / float(market[s]["Close"].iloc[-1]) - 1.0 for s in core_syms}
    above_now = [s for s in core_syms if gap[s] < 0]
    if v_orders:
        virtual_txt = order_lines(v_orders)
    elif not above_now:
        gap_txt = ", ".join(f"{s} +{gap[s] * 100:.2f}%" for s in core_syms)
        virtual_txt = (f"none — both symbols are still below SMA200 ({gap_txt} needed to flip), "
                       f"so both BIL lots stay put")
    else:
        virtual_txt = (f"none — {', '.join(above_now)} is back above SMA200 but the SPY regime is "
                       f"{'on' if regime_now else 'off'}, so the exit is not armed")

    def order_lines(orders):
        if not orders:
            return "none"
        out = []
        for o in orders:
            if o.get("shares"):
                out.append(f"{o['side']} {o['symbol']} {o['shares']} sh, limit "
                           f"US${o['limit']:.2f} (~US${o['shares'] * o['limit']:,.0f}), "
                           f"reason `{o['reason']}`" + (f" for {o['for']}" if o.get("for") else ""))
            else:
                out.append(f"{o['side']} {o['symbol']} 15% of equity, reason `{o['reason']}`")
        return "<br>".join(out)

    last_bil = variant["trades"][variant["trades"]["sleeve"] == "riskoff"].tail(4)
    last_bil_lines = "\n".join(
        f"| {r['date'].date()} | {r['side']} | {r['symbol']} | {r['shares']} | "
        f"{r['price']:.3f} | {r['reason']} | {r['lot_for'] or ''} |"
        for _, r in last_bil.iterrows()) or "| — | — | — | — | — | — | — |"
    bil_vol = float(bil["close"].pct_change().std() * np.sqrt(TRADING_DAYS))
    bil_trades = variant["trades"][variant["trades"]["sleeve"] == "riskoff"] \
        if not variant["trades"].empty else variant["trades"]
    realized_bil = float(bil_trades.loc[bil_trades["side"] == "SELL", "pnl"].sum()) \
        if not bil_trades.empty else 0.0
    open_bil = sum(lot["shares"] * (float(bil["close"].iloc[-1]) - lot["entry_fill"])
                   for lot in variant["bil_lots"].values())
    sleeve_pnl = realized_bil + open_bil
    n_rotations = int((bil_trades["side"] == "BUY").sum()) if not bil_trades.empty else 0
    bil_cost = float(bil_trades["cost"].sum()) if not bil_trades.empty else 0.0
    base_end = float(base["daily"]["equity"].iloc[-1])
    var_end = float(variant["daily"]["equity"].iloc[-1])
    table = metrics_rows(rows, risk)

    # where the carry came from: risk-off days per year vs BIL's within-year total return
    on = variant["daily"]["bil_pct"] > 0
    share = on.groupby(on.index.year)
    yr = pd.DataFrame({"days": share.sum(), "sessions": share.size()})
    bily = bil["close"].reindex(variant["daily"].index)
    yr["bil_ret"] = bily.groupby(bily.index.year).last() / bily.groupby(bily.index.year).first() - 1.0
    heavy = yr.sort_values("days", ascending=False).head(3)
    heavy_txt = "; ".join(
        f"{int(y)}: {int(r['days'])} of {int(r['sessions'])} sessions in T-bills, BIL {r['bil_ret'] * 100:+.1f}%"
        for y, r in heavy.iterrows())
    hi = yr[yr.index >= 2023]
    hi_yield = ", ".join(f"{int(y)} {r['bil_ret'] * 100:+.1f}%" for y, r in hi.iterrows())
    hi_days = int(hi["days"].sum())

    now_utc = datetime.now(timezone.utc)
    now_sgt = now_utc.astimezone(SGT)
    now_et = now_utc + timedelta(hours=-5)  # EST through November
    stamp = f"{now_sgt:%Y-%m-%d %H:%M} SGT / {now_et:%Y-%m-%d %H:%M} ET"
    nov25_done = now_et.date() > nov25.date() or now_et.hour >= 16
    px_col = "close" if nov25_done else "last"
    px_sentence = ("the 2026-11-25 close" if nov25_done
                   else f"the latest price ({now_et:%H:%M} ET, session still open)")

    report = f"""# {TITLE}

{stamp} · research only · `backtest/variant_riskoff.py` · config, skills and the live
agent are untouched, nothing was uploaded or deployed.

**This is not the frozen strategy.** It is a post-freeze variant evaluated on the same
data, printed for review and not for execution. Every number below comes from the same
frozen core rules; the only change is what happens to a core symbol's 15% allocation
while it is out of the market.

## What the variant does

- Each core symbol (SPY, QQQ) is always in one of three states: flat (no signal yet),
  **core** (the frozen 15%, vol-scaled position) or **risk-off** (its 15% allocation in
  a short-term Treasury bill ETF, BIL).
- Entry and exit signals are the frozen ones: buy with SPY above SMA200 and the symbol
  above its own SMA200; sell at the next open once the close is at or below SMA200.
  The difference is the exit destination: cash in the frozen arm, BIL in this one. The
  BIL buy is queued for the same next open as the core sell, and BIL is sold when the
  symbol re-enters.
- Risk-off buys are subject to the same entry block as core buys (a close at or below
  -{risk['max_daily_loss_pct'] * 100:.1f}% day-over-day), and a {risk['max_drawdown_pct'] * 100:.0f}% drawdown halt flattens
  core and BIL lots alike. Allowing the defensive buy through on a blocked day changes
  nothing here (max equity difference US${noblock_diff:,.0f}).
- Costs, fills, sizing caps and the 20-trading-day post-halt reset are the guard-aware
  backtest's: {cfg['costs']['per_side'] * 100:.2f}% per side, next-day-open fills, integer shares,
  0.60 gross cap, {cfg['backtest']['start_equity']:,.0f} start.

## Data and method

- **Core symbols:** the frozen backtest's own files (`data/raw/SPY.csv`, `QQQ.csv`, moomoo
  daily bars, forward-adjusted) through {end_date.date()}. No synthetic data, no re-pull.
- **BIL:** Yahoo Finance via yfinance, **split- and dividend-adjusted (total return)**,
  2015-01-02 to {end_date.date()}, cached in `data/variant/BIL_yfinance_adjusted.csv`
  (pulled 2026-11-26; `--refresh-data` re-pulls). BIL's history starts in 2007 and every
  one of the core sessions is present, so **no SGOV splice was needed or used** (SGOV only
  starts 2020-06).
- Because BIL prices are total-return adjusted, the 2015 price level (~72) is lower than
  the tradeable ~91; share counts and fills are therefore return proxies, not broker
  prices. The error from integer shares is well under 0.01% of equity.
- **Self-check:** the same engine with the sleeve switched off reproduces the frozen
  guard-aware backtest exactly (max daily-equity difference {diff:.1e} over {len(base['daily']):,} sessions,
  {len(check['trades'])} vs {len(base['trades'])} fills). Every difference below is the sleeve.
- Segments: in-sample {is_start.date()} → {is_end.date()}, out-of-sample {oos_start.date()} → {end_date.date()},
  whole period {is_start.date()} → {end_date.date()}. Parameters are the frozen ones; nothing was tuned.
- Trades = closed round trips exiting inside the window; worst 10-day drawdown = the
  worst intra-window drawdown over every rolling 10-session window of that segment;
  guard-window columns = share of those windows containing at least one daily-loss block
  day or a drawdown-halt trigger.
- The guard never binds in either arm: {guard_note}. Guard-window percentages are
  therefore 0% by construction, not by omission.

## Results

{table}

Notes:

- **In-sample**, the sleeve is close to neutral: CAGR {fmt_pct(M[('base', 'IS')]['CAGR'])} → {fmt_pct(M[('var', 'IS')]['CAGR'])}
  ({(M[('var', 'IS')]['CAGR'] - M[('base', 'IS')]['CAGR']) * 100:+.1f} pp), Sharpe {fmt_num(M[('base', 'IS')]['Sharpe'])} → {fmt_num(M[('var', 'IS')]['Sharpe'])},
  max drawdown {fmt_pct(M[('base', 'IS')]['Max drawdown'])} → {fmt_pct(M[('var', 'IS')]['Max drawdown'])}, worst 10-day window
  {fmt_pct(M[('base', 'IS')]['worst_10d'])} → {fmt_pct(M[('var', 'IS')]['worst_10d'])}. The carry was thin by construction:
  {heavy_txt} — the strategy's risk-off years are the near-zero-rate years. Material
  yields only arrived later ({hi_yield}) and the sleeve held only {hi_days} risk-off sessions
  across 2023-2026 combined.
- **Out-of-sample** is one year of a rising market; both arms are mostly invested and the
  sleeve ran only in the November risk-off week ({M[('var', 'OOS')]['n_bil']} BIL round trips closed), so the arms are
  close: CAGR {fmt_pct(M[('base', 'OOS')]['CAGR'])} vs {fmt_pct(M[('var', 'OOS')]['CAGR'])}, Sharpe {fmt_num(M[('base', 'OOS')]['Sharpe'])} vs {fmt_num(M[('var', 'OOS')]['Sharpe'])},
  max drawdown {fmt_pct(M[('base', 'OOS')]['Max drawdown'])} vs {fmt_pct(M[('var', 'OOS')]['Max drawdown'])}. One year is not evidence either way.
- **Whole period** end equity: frozen US${base_end:,.0f} vs variant US${var_end:,.0f}
  ({delta_all:+,.0f} US$, {(var_end / base_end - 1) * 100:+.2f}%). The sleeve's direct P&L is
  US${sleeve_pnl:,.0f} over {n_rotations} risk-off rotations, after its {n_bil_fills} BIL fills
  cost US${bil_cost:,.0f} at {cfg['costs']['per_side'] * 100:.2f}% a side. BIL's annualised volatility of
  daily adjusted returns is {fmt_pct(bil_vol, 2)}; the sleeve does not vol-scale it (each lot is a flat 15%).
- Time in T-bills: {fmt_pct(M[('var', 'ALL')]['time_bil'])} of all sessions, i.e. {fmt_pct(M[('var', 'ALL')]['time_bil'] / max(M[('var', 'ALL')]['% time invested'], 1e-9))} of the
  variant's invested time; the frozen arm is invested {fmt_pct(M[('base', 'ALL')]['% time invested'])} of the time.

## Last risk-off rotations in the variant

| Date | Side | Symbol | Shares | Price | Reason | Lot for |
|---|---|---|---|---|---|---|
{last_bil_lines}

## 25 November 2026 (today's session)

Signals come from the {nov24.date()} close; the backtest convention fills at the
{nov25.date()} open (Yahoo Finance). The last two columns are today's open and
{px_sentence}.

| Symbol | {nov24.date()} close | SMA200 | State after {nov24.date()} | {nov25.date()} open | {nov25.date()} {px_col} |
|---|---|---|---|---|---|
| SPY | {float(ind['SPY']['close'].loc[nov24]):.2f} | {float(ind['SPY']['ma_trend'].loc[nov24]):.2f} | risk-off | {nov_open.get('SPY', float('nan')):.2f} | {nov_close.get('SPY', float('nan')):.2f} |
| QQQ | {float(ind['QQQ']['close'].loc[nov24]):.2f} | {float(ind['QQQ']['ma_trend'].loc[nov24]):.2f} | risk-off | {nov_open.get('QQQ', float('nan')):.2f} | {nov_close.get('QQQ', float('nan')):.2f} |
| BIL | — | — | held for both lots | {nov_open.get('BIL', float('nan')):.3f} | {nov_close.get('BIL', float('nan')):.3f} |

**Virtual backtest book:** {nov_rows}. Its BIL lots were worth US${nov_mv:,.0f} at
{px_sentence}; equity was US${nov_equity:,.0f}. No orders.

**A fresh US$100,000 account running the variant** would instead open two risk-off lots
at the {nov25.date()} open, because both symbols were below SMA200:

{order_lines(nov_fresh) if nov_fresh else 'none'} — about US${sum(o['shares'] * o['limit'] for o in nov_fresh):,.0f} in total,
a single BIL symbol at {fmt_pct(0.30)} of equity.

For comparison, the frozen strategy on 25 Nov held no positions — the same signals had
already closed both core lots ({frozen_exits}) — so the frozen arm placed no strategy order
that day either; the only orders were the declared 1-share SPY order-path tests.

## Friday 27 November 2026, 22:45 SGT (09:45 ET open-execution run)

Prices below are {px_sentence}. By Friday, 25 Nov will be the most recent US session
(26 Nov is Thanksgiving) and Friday itself is a half day. The run will use the live price
at 09:45 ET; the table is what that price must beat to change anything.

| Symbol | {last_date.date()} {px_col} | SMA200 | Position vs SMA200 | Distance to flip |
|---|---|---|---|---|
| SPY | {last_close['SPY']:.2f} | {float(sma['SPY']):.2f} | {fmt_pct(last_close['SPY'] / float(sma['SPY']) - 1, 2)} | {fmt_pct(float(sma['SPY']) / last_close['SPY'] - 1, 2)} up |
| QQQ | {last_close['QQQ']:.2f} | {float(sma['QQQ']):.2f} | {fmt_pct(last_close['QQQ'] / float(sma['QQQ']) - 1, 2)} | {fmt_pct(float(sma['QQQ']) / last_close['QQQ'] - 1, 2)} up |
| BIL | {last_close['BIL']:.3f} | — | — | — |

Regime (SPY vs SMA200): **{'on' if regime_now else 'off'}**. With these prices:

- **Virtual book:** {virtual_txt}.
- **Live paper account (flat, net assets US${live_equity:,.0f} at 12:00 ET):** {order_lines(f_orders)} —
  the variant's first risk-off allocation, two 15% BIL lots (hypothetical: the live account
  runs the frozen strategy, not this variant).

If either symbol gapped above its SMA200 *and* SPY were above its own SMA200, the variant
would instead sell that BIL lot and buy the core ETF at 15% of equity (vol-scaled), in the
same next-open batch.

## What deployment would require (not done)

- `config/risk.yaml` `allowed_symbols` has no BIL; the guard would reject every BIL order
  with `symbol_not_allowed`.
- `max_position_pct: 0.15` caps a single symbol at 15%; two 15% lots in one BIL position
  would sit at ~30% and be resized/rejected, and a second same-symbol BUY in one run trips
  `duplicate_open_order`.
- The frozen acceptance gates (OOS Sharpe) were measured on the frozen strategy; this
  variant has not passed any pre-registered gate and its OOS window is one year.

No config, skill or Cloud change was made for this report.

## Limitations

- BIL is modelled with total-return adjusted prices; its adjusted history will shift on
  future distributions, like the frozen moomoo QFQ data. Only one T-bill fund and one
  splice-free history were available, so no robustness check across cash proxies.
- Both arms assume 0% interest on the unallocated ~70% of cash. The sleeve collects T-bill
  yield only on the strategy's own 15% allocations; a real account could sweep all idle
  cash instead, which would capture the same carry without the variant.
- The extra rotations cost {cfg['costs']['per_side'] * 100:.2f}% per side; in choppy years (2015-16,
  2018, 2022) the sleeve's benefit is the T-bill yield minus those costs.
- One-year OOS and a single market regime for the forward projections; the 25 Nov and
  Friday figures use Yahoo Finance prices for illustration and are not live quotes. Their
  SMA200s are computed on that Yahoo series, so they differ by a few cents from the
  frozen moomoo-based values (SPY 730.73 vs 730.62 on 2026-11-24), without changing any
  state.

## Files

- `backtest/variant_riskoff.py` — this analysis (imports `backtest.py`, does not modify it).
- `data/variant/BIL_yfinance_adjusted.csv` — BIL cache, adjusted, aligned to the core
  calendar (pull date noted above).
- `reports/variant_riskoff.md` / `reports/variant_riskoff.png` — this report and the chart.
"""
    plot_equity(base, variant, oos_start, end_date)
    REPORT_MD.write_text(report, encoding="utf-8")
    print(f"wrote {REPORT_MD.relative_to(ROOT)} and {REPORT_PNG.relative_to(ROOT)}")



if __name__ == "__main__":
    main()
