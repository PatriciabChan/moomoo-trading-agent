#!/usr/bin/env python3
"""Pre-registered research: per-ETF trend variant (v2-candidate).

Implements docs/decisions/2026-11-26-per-etf-trend-prereg.md exactly. The frozen
engine in backtest/backtest.py is imported, never modified: same data, 0.05%/side
costs, next-day-open fills, guard rules (1.5% daily-loss block, 5% drawdown halt with
20-day reset) and IS/OOS periods. The only changes are the pre-registered ones:
all six allowed symbols may be held on their own trend, no market-wide regime filter,
gross capped at 60% with pro-rata entry scaling and trims when drift breaches the cap.

The same engine with the variant switched off must reproduce the frozen core-only
backtest bit for bit; the script stops before reporting if it does not.

Run: python backtest/variant_per_etf_trend.py
Writes: reports/variant_per_etf_trend.md, reports/variant_per_etf_trend.png
"""

import importlib.util
import sys
from copy import deepcopy
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("frozen_backtest", ROOT / "backtest" / "backtest.py")
frozen = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(frozen)

TRADING_DAYS = frozen.TRADING_DAYS
REPORT_MD = ROOT / "reports" / "variant_per_etf_trend.md"
REPORT_PNG = ROOT / "reports" / "variant_per_etf_trend.png"
TITLE = "Pre-registered variant: test results"
PREREG = "docs/decisions/2026-11-26-per-etf-trend-prereg.md (commit 1be9324)"
CASH_DAYS = 20


def variant_symbols(risk):
    syms = [s.split(".")[-1] for s in risk["allowed_symbols"]]
    return syms


# ----------------------------------------------------------------------------- engine


def run_engine(ind, cfg, risk, variant=True, target_vol=None, dd_mode="reset"):
    """Frozen core path, plus the pre-registered variant behind `variant`.

    variant=False reproduces backtest.run_backtest(..., guard=risk, dd_mode="reset"):
    SPY/QQQ only, SPY regime gate, one order per symbol in queue order.
    variant=True holds any allowed symbol while its own close > SMA, with no regime
    gate, pro-rata entry scaling against the 60% gross cap, and trims at the next open
    when close-marked gross drifts above the cap.
    """
    core_w = cfg["core"]["weight_per_symbol"]
    tvol = cfg["core"]["target_vol"] if target_vol is None else target_vol
    max_positions = cfg["portfolio"]["max_positions"]
    max_gross = cfg["portfolio"]["max_gross_exposure"]
    regime_sym = cfg["portfolio"]["regime_symbol"]
    cost = cfg["costs"]["per_side"]
    start_equity = cfg["backtest"]["start_equity"]

    core_syms = variant_symbols(risk) if variant else list(cfg["universe"]["core"])
    dates = ind[core_syms[0]].index
    n = len(dates)
    cols = ("open", "close", "ma_trend", "vol")
    arr = {s: {c: ind[s][c].to_numpy() for c in cols} for s in core_syms}

    cash = float(start_equity)
    positions = {}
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

    def gross_at(i, price_key="open"):
        return sum(p["shares"] * arr[s][price_key][i] for s, p in positions.items())

    def record(sym, side, i, price, shares, reason, pnl=None, hold=None, tid=None, closed=None):
        trades.append({
            "trade_id": tid, "sleeve": "core", "symbol": sym, "side": side,
            "date": dates[i], "price": round(price, 4), "shares": shares,
            "notional": round(price * shares, 2), "cost": round(price * shares * cost, 2),
            "reason": reason, "pnl": None if pnl is None else round(pnl, 2),
            "holding_days": hold, "closed": closed,
        })

    for i in range(n):
        # 1. fills at today's open from yesterday's close
        if not variant:
            for order in pending:
                sym = order["symbol"]
                raw = arr[sym]["open"][i]
                if not np.isfinite(raw) or raw <= 0:
                    continue
                if order["side"] == "SELL":
                    pos = positions.pop(sym, None)
                    if pos is None:
                        continue
                    fill = raw * (1.0 - cost)
                    cash += fill * pos["shares"]
                    pnl = (fill - pos["entry_fill"]) * pos["shares"]
                    record(sym, "SELL", i, fill, pos["shares"], order["reason"],
                           pnl=pnl, hold=i - pos["entry_idx"], tid=pos["tid"], closed=True)
                    continue
                if sym in positions or len(positions) >= max_positions:
                    continue
                equity_open = cash + gross_at(i)
                if equity_open <= 0:
                    continue
                scale = 1.0
                vol = arr[sym]["vol"][order["signal_idx"]]
                if np.isfinite(vol) and vol > 0:
                    scale = min(1.0, tvol / vol)
                shares = int(np.floor(core_w * equity_open * scale / raw))
                allowed = max_gross * equity_open - gross_at(i)
                shares = min(shares, int(np.floor(max(allowed, 0.0) / raw)))
                shares = min(shares, int(np.floor(cash / (raw * (1.0 + cost)))))
                if shares <= 0:
                    continue
                fill = raw * (1.0 + cost)
                cash -= fill * shares
                trade_id += 1
                positions[sym] = {"shares": shares, "entry_fill": fill,
                                  "entry_idx": i, "tid": trade_id}
                record(sym, "BUY", i, fill, shares, order["reason"], tid=trade_id, closed=False)
        else:
            sells = [o for o in pending if o["side"] == "SELL"]
            buys = [o for o in pending if o["side"] == "BUY"]
            for order in sells:
                sym = order["symbol"]
                raw = arr[sym]["open"][i]
                if sym not in positions or not np.isfinite(raw) or raw <= 0:
                    continue
                if order.get("trim"):
                    continue  # trims are sized collectively below
                pos = positions.pop(sym)
                fill = raw * (1.0 - cost)
                cash += fill * pos["shares"]
                pnl = (fill - pos["entry_fill"]) * pos["shares"]
                record(sym, "SELL", i, fill, pos["shares"], order["reason"],
                       pnl=pnl, hold=i - pos["entry_idx"], tid=pos["tid"], closed=True)

            if any(o.get("trim") for o in sells) and positions:
                equity_open = cash + gross_at(i)
                target = max_gross * equity_open
                gross_open = gross_at(i)
                if gross_open > target + 1e-9:
                    k = target / gross_open
                    for order in (o for o in sells if o.get("trim")):
                        sym = order["symbol"]
                        pos = positions.get(sym)
                        raw = arr[sym]["open"][i]
                        if pos is None or not np.isfinite(raw) or raw <= 0:
                            continue
                        sell_shares = int(np.floor(pos["shares"] * (1.0 - k)))
                        if sell_shares <= 0:
                            continue
                        full = sell_shares >= pos["shares"]
                        fill = raw * (1.0 - cost)
                        cash += fill * sell_shares
                        pnl = (fill - pos["entry_fill"]) * sell_shares
                        record(sym, "SELL", i, fill, sell_shares, "gross_trim",
                               pnl=pnl, hold=i - pos["entry_idx"], tid=pos["tid"], closed=full)
                        if full:
                            positions.pop(sym)
                        else:
                            pos["shares"] -= sell_shares

            candidates = []
            for order in buys:
                sym = order["symbol"]
                raw = arr[sym]["open"][i]
                if not np.isfinite(raw) or raw <= 0:
                    continue
                if sym in positions or len(positions) >= max_positions:
                    continue
                equity_open = cash + gross_at(i)
                if equity_open <= 0:
                    continue
                vol = arr[sym]["vol"][order["signal_idx"]]
                scale = min(1.0, tvol / vol) if np.isfinite(vol) and vol > 0 else 1.0
                shares = int(np.floor(core_w * equity_open * scale / raw))
                if shares <= 0:
                    continue
                candidates.append((order, sym, raw, shares))
            if candidates:
                equity_open = cash + gross_at(i)
                headroom = max(max_gross * equity_open - gross_at(i), 0.0)
                desired = sum(sh * raw for _, _, raw, sh in candidates)
                k = min(1.0, headroom / desired) if desired > 0 else 0.0
                for order, sym, raw, shares in candidates:
                    if sym in positions or len(positions) >= max_positions:
                        continue
                    shares = int(np.floor(shares * k))
                    shares = min(shares, int(np.floor(cash / (raw * (1.0 + cost)))))
                    if shares <= 0:
                        continue
                    fill = raw * (1.0 + cost)
                    cash -= fill * shares
                    trade_id += 1
                    positions[sym] = {"shares": shares, "entry_fill": fill,
                                      "entry_idx": i, "tid": trade_id}
                    record(sym, "BUY", i, fill, shares, order["reason"], tid=trade_id, closed=False)
        pending = []

        # 2. mark to close
        pos_value = gross_at(i, "close")
        equity = cash + pos_value
        rows.append({"date": dates[i], "equity": equity, "cash": cash,
                     "pos_value": pos_value,
                     "gross_pct": pos_value / equity if equity > 0 else 0.0,
                     "n_pos": len(positions)})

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
                pending = [{"side": "SELL", "symbol": s, "reason": "dd_halt"}
                           for s in positions]
                if dd_mode == "halt":
                    halted = True
                else:
                    cash_until = i + CASH_DAYS
                continue
            entries_blocked = ret_today <= -risk["max_daily_loss_pct"]
            if entries_blocked:
                blocked_days.append(dates[i])

        # 4. signals on today's close, queued for tomorrow's open
        if variant:
            if equity > 0 and pos_value / equity > max_gross + 1e-12:
                pending += [{"side": "SELL", "symbol": s, "trim": True, "reason": "gross_trim"}
                            for s in positions]
            for sym in core_syms:
                a = arr[sym]
                ma_ok = np.isfinite(a["ma_trend"][i])
                above = ma_ok and a["close"][i] > a["ma_trend"][i]
                below = ma_ok and a["close"][i] < a["ma_trend"][i]
                if sym in positions:
                    if below:
                        pending.append({"side": "SELL", "symbol": sym, "reason": "exit_ma200"})
                elif above and not entries_blocked:
                    pending.append({"side": "BUY", "symbol": sym, "reason": "core_trend",
                                    "signal_idx": i})
        else:
            regime = arr[regime_sym]["close"][i] > arr[regime_sym]["ma_trend"][i]
            for sym in core_syms:
                a = arr[sym]
                if sym in positions:
                    if np.isfinite(a["ma_trend"][i]) and a["close"][i] <= a["ma_trend"][i]:
                        pending.append({"side": "SELL", "symbol": sym, "reason": "exit_ma200"})
                elif not entries_blocked and regime and np.isfinite(a["ma_trend"][i]) \
                        and a["close"][i] > a["ma_trend"][i]:
                    pending.append({"side": "BUY", "symbol": sym, "reason": "core_trend",
                                    "signal_idx": i})

    daily = pd.DataFrame(rows).set_index("date")
    trades_df = pd.DataFrame(trades)
    if not trades_df.empty:
        trades_df = trades_df.sort_values(["date", "symbol", "side"], kind="stable").reset_index(drop=True)
    return {"daily": daily, "trades": trades_df, "positions": dict(positions),
            "cash": cash, "triggers": triggers, "blocked_days": blocked_days}


# ----------------------------------------------------------------------------- metrics


def worst_10d_drawdown(equity):
    vals = [float((equity.iloc[i0:i0 + 10] / equity.iloc[i0:i0 + 10].cummax() - 1.0).min())
            for i0 in range(len(equity) - 9)]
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
    m["avg_gross"] = float(daily.loc[mask, "gross_pct"].mean())
    closed = trades[(trades["side"] == "SELL") & (trades["closed"].fillna(False))] \
        if not trades.empty else trades
    if not closed.empty:
        closed = closed[(closed["date"] >= start) & (closed["date"] <= end)]
    m["Trades"] = int(len(closed))
    return m


def fmt_pct(x, digits=1):
    return "—" if pd.isna(x) else f"{x * 100:,.{digits}f}%"


def fmt_num(x, dp=2):
    return "—" if pd.isna(x) else f"{x:,.{dp}f}"


# ----------------------------------------------------------------------------- chart


def plot_equity(base, variant, oos_start):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    b, v = base["daily"], variant["daily"]
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 8), sharex=True,
                                   gridspec_kw={"height_ratios": [3, 1]})
    ax1.plot(b.index, b["equity"], color="#9dc3e6", lw=2.6,
             label="Frozen core-only + guard (20-day reset)")
    ax1.plot(v.index, v["equity"], color="#1f4e79", lw=1.1,
             label="Per-ETF trend (pre-registered variant)")
    ax1.axvline(oos_start, color="#cc4444", ls=":", lw=1.2, label="OOS start")
    ax1.set_title(f"{TITLE}\nUS$100,000, 0.05%/side, next-day-open fills, 60% gross cap")
    ax1.set_ylabel("Equity (US$)")
    ax1.legend(loc="upper left", frameon=False, fontsize=9)
    ax1.grid(alpha=0.3)
    dd_b = b["equity"] / b["equity"].cummax() - 1.0
    dd_v = v["equity"] / v["equity"].cummax() - 1.0
    ax2.plot(dd_b.index, dd_b * 100, color="#9dc3e6", lw=2.4, label="Frozen drawdown")
    ax2.plot(dd_v.index, dd_v * 100, color="#1f4e79", lw=1.0, label="Variant drawdown")
    ax2.set_ylabel("Drawdown (%)")
    ax2.legend(loc="lower left", frameon=False, ncol=2, fontsize=8)
    ax2.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(REPORT_PNG, dpi=150)
    plt.close(fig)


# ----------------------------------------------------------------------------- main


def main():
    cfg = frozen.load_config()
    risk = frozen.load_risk()
    bt = cfg["backtest"]
    is_start, is_end, oos_start = bt["data_start"], bt["in_sample_end"], bt["oos_start"]

    def symbols_of(mode=True):
        return variant_symbols(risk) if mode else list(cfg["universe"]["core"])

    all_syms = sorted(set(symbols_of(True)) | set(symbols_of(False)))
    data = frozen.load_data(all_syms)
    ind = {s: frozen.prepare(data[s], cfg) for s in all_syms}
    end_date = ind[all_syms[0]].index[-1]

    # --- fidelity: the engine with the variant off must equal the frozen guarded run
    base = run_engine(ind, cfg, risk, variant=False)
    ref = frozen.run_backtest(ind, cfg, guard=risk, dd_mode="reset")
    eq_diff = float((base["daily"]["equity"] - ref["daily"]["equity"]).abs().max())
    same_n = len(base["trades"]) == len(ref["trades"])
    key = ["date", "symbol", "side", "shares", "price"]
    same_rows = same_n and base["trades"][key].reset_index(drop=True).equals(
        ref["trades"][key].reset_index(drop=True))
    print(f"self-check: variant off vs frozen guard-reset: max equity diff {eq_diff:.3e}, "
          f"trades {len(base['trades'])} vs {len(ref['trades'])}, rows match {same_rows}")
    if eq_diff > 1e-6 or not same_rows:
        sys.exit("error: engine with the variant off does not reproduce the frozen backtest")

    m_b_is = arm_metrics(base["daily"], base["trades"], base["triggers"], risk, is_start, is_end)
    m_b_oos = arm_metrics(base["daily"], base["trades"], base["triggers"], risk, oos_start, end_date)
    m_b_all = arm_metrics(base["daily"], base["trades"], base["triggers"], risk, is_start, end_date)
    published = [
        ("IS CAGR 2.2%", f"{m_b_is['CAGR'] * 100:.1f}%", "2.2%"),
        ("IS Sharpe 0.77", f"{m_b_is['Sharpe']:.2f}", "0.77"),
        ("IS max DD -4.0%", fmt_pct(m_b_is["Max drawdown"]), "-4.0%"),
        ("IS trades 53", f"{m_b_is['Trades']}", "53"),
        ("OOS CAGR 0.9%", f"{m_b_oos['CAGR'] * 100:.1f}%", "0.9%"),
        ("OOS Sharpe 0.32", f"{m_b_oos['Sharpe']:.2f}", "0.32"),
        ("OOS max DD -2.1%", fmt_pct(m_b_oos["Max drawdown"]), "-2.1%"),
        ("OOS trades 5", f"{m_b_oos['Trades']}", "5"),
    ]
    pub_bad = [f"{name}: {got} != {want}" for name, got, want in published if got != want]
    print("published core-only figures: " + ("all reproduced" if not pub_bad else "; ".join(pub_bad)))
    if pub_bad:
        sys.exit("error: frozen core-only figures do not match reports/backtest_report.md")

    # --- variant
    var = run_engine(ind, cfg, risk, variant=True)
    m_v_is = arm_metrics(var["daily"], var["trades"], var["triggers"], risk, is_start, is_end)
    m_v_oos = arm_metrics(var["daily"], var["trades"], var["triggers"], risk, oos_start, end_date)
    m_v_all = arm_metrics(var["daily"], var["trades"], var["triggers"], risk, is_start, end_date)
    for label, m in (("Frozen IS", m_b_is), ("Frozen OOS", m_b_oos), ("Variant IS", m_v_is),
                     ("Variant OOS", m_v_oos)):
        print(f"{label:12s} CAGR {fmt_pct(m['CAGR'])} Sharpe {fmt_num(m['Sharpe'])} "
              f"MaxDD {fmt_pct(m['Max drawdown'])} trades {m['Trades']}")

    # --- robustness grid: SMA 150/200/250 x vol target 10/12/15%, in-sample Sharpe
    grid = []
    for sma in (150, 200, 250):
        row = {"sma": sma}
        for tv in (0.10, 0.12, 0.15):
            cfg2 = deepcopy(cfg)
            cfg2["signals"]["ma_window"] = sma
            ind2 = {s: frozen.prepare(data[s], cfg2) for s in all_syms}
            res = run_engine(ind2, cfg2, risk, variant=True, target_vol=tv)
            m = frozen.segment_metrics(res["daily"], res["trades"], is_start, is_end, "x")
            row[tv] = (float(m["Sharpe"]), float(m["Max drawdown"]))
        grid.append(row)
    grid_min = min(v[0] for row in grid for k, v in row.items() if isinstance(k, float))
    print(f"robustness grid min in-sample Sharpe: {grid_min:.2f}")

    # --- pre-registered pass marks
    dd_all = float(m_v_all["Max drawdown"])
    halt_rate = float(m_v_all["pct_halt_windows"])
    n_trades = int(m_v_all["Trades"])
    marks = [
        ("Out-of-sample Sharpe", "> 0.70", f"{m_v_oos['Sharpe']:.2f}", m_v_oos["Sharpe"] > 0.70),
        ("Whole-period max drawdown", "< 15%", fmt_pct(dd_all), abs(dd_all) < 0.15),
        ("Robustness grid min in-sample Sharpe", ">= 0.30", f"{grid_min:.2f}", grid_min >= 0.30),
        ("Rolling 10-day windows with drawdown halt", "< 1%", fmt_pct(halt_rate, 2), halt_rate < 0.01),
        ("Closed round-trips, whole period", ">= 100", f"{n_trades}", n_trades >= 100),
    ]
    adopt = all(ok for *_, ok in marks)
    outcome = "ADOPT" if adopt else "REJECT"

    # --- Friday 27 Nov preview: what the variant would order from flat, latest bars
    i = len(ind[all_syms[0]]) - 1
    flat = float(bt["start_equity"])
    preview = []
    for sym in symbols_of(True):
        a = ind[sym]
        close = float(a["close"].iloc[i])
        ma = float(a["ma_trend"].iloc[i])
        vol = float(a["vol"].iloc[i])
        above = close > ma
        scale = min(1.0, cfg["core"]["target_vol"] / vol) if np.isfinite(vol) and vol > 0 else 1.0
        weight = cfg["core"]["weight_per_symbol"] * scale if above else 0.0
        limit = close * (1.0 + 0.001)  # risk.yaml: BUY limit at last price +0.10%
        shares = int(np.floor(flat * weight / limit)) if weight > 0 else 0
        preview.append({"symbol": sym, "close": close, "sma": ma, "vol": vol,
                        "above": above, "weight": weight, "limit": limit, "shares": shares})

    # --- report
    def mcell(m, key, kind):
        if kind == "pct":
            return fmt_pct(m[key])
        if kind == "pct2":
            return fmt_pct(m[key], 2)
        if kind == "num":
            return fmt_num(m[key])
        return f"{int(m[key])}"

    metric_rows = [
        ("CAGR", "CAGR", "pct"),
        ("Volatility (ann.)", "Ann. vol", "pct"),
        ("Sharpe", "Sharpe", "num"),
        ("Max drawdown", "Max drawdown", "pct"),
        ("Trades (closed round-trips)", "Trades", "int"),
        ("% time invested", "% time invested", "pct"),
        ("Average gross exposure", "avg_gross", "pct"),
        ("Worst 10-day drawdown", "worst_10d", "pct"),
        ("Windows w/ daily-loss block", "pct_loss_windows", "pct"),
        ("Windows w/ 5% drawdown halt", "pct_halt_windows", "pct"),
    ]
    res_table = ["| Metric | Frozen IS | Frozen OOS | Frozen whole | Variant IS | Variant OOS | Variant whole |",
                 "|---|---|---|---|---|---|---|"]
    for label, key, kind in metric_rows:
        res_table.append(
            f"| {label} | {mcell(m_b_is, key, kind)} | {mcell(m_b_oos, key, kind)} | "
            f"{mcell(m_b_all, key, kind)} | {mcell(m_v_is, key, kind)} | {mcell(m_v_oos, key, kind)} | "
            f"{mcell(m_v_all, key, kind)} |")

    grid_table = ["| SMA window \\ vol target | 10% | 12% | 15% |", "|---|---|---|---|"]
    for row in grid:
        cells = " | ".join(f"{row[k][0]:.2f} ({fmt_pct(row[k][1])})" for k in (0.10, 0.12, 0.15))
        grid_table.append(f"| {row['sma']} | {cells} |")

    mark_table = ["| # | Check | Threshold | Result | Verdict |", "|---|---|---|---|---|"]
    for idx, (name, threshold, value, ok) in enumerate(marks, 1):
        mark_table.append(f"| {idx} | {name} | {threshold} | {value} | {'Pass' if ok else 'Fail'} |")

    prev_table = ["| Symbol | 24 Nov close | SMA200 | Eligible | Target weight | Limit (+0.10%) | Shares (~) |",
                  "|---|---|---|---|---|---|---|"]
    for p in preview:
        prev_table.append(
            f"| {p['symbol']} | {p['close']:,.2f} | {p['sma']:,.2f} | {'yes' if p['above'] else 'no'} | "
            f"{p['weight'] * 100:.1f}% | {p['limit']:,.3f} | {p['shares']} |")

    failed = [f"{name} {value} vs {threshold}" for name, threshold, value, ok in marks if not ok]
    if adopt:
        decision = (
            "All five marks pass. Under the rule this is adopted as strategy v2 — version bump, "
            "release through the normal path (re-zip, upload, pin, dry run), CHANGELOG entry, deck "
            "and lessons-learned updated. None of that release work is done in this step.")
        outcome_line = (f"**Outcome: ADOPT** — all five pre-registered marks pass "
                        f"(OOS Sharpe {m_v_oos['Sharpe']:.2f}, whole-period max drawdown "
                        f"{fmt_pct(dd_all)}, grid min {grid_min:.2f}, halt windows "
                        f"{fmt_pct(halt_rate, 2)}, {n_trades} closed round-trips).")
    else:
        decision = (
            "At least one mark fails, so the rule rejects the variant. The frozen core-only strategy "
            "stays in place, `config/` and the skills are unchanged, and this is recorded as the "
            "second tested-and-rejected variant (after the risk-off T-bill sleeve). No parameter was "
            "changed after seeing these results.")
        outcome_line = (f"**Outcome: REJECT** — {len(failed)} of 5 pre-registered marks fail "
                        f"({'; '.join(failed)}).")

    report = f"""# {TITLE}

{outcome_line}

Pre-registration: `{PREREG}`. This test applies that document mechanically; no
parameter was changed before or after seeing the results.

## Method and fidelity

- The frozen engine (`backtest/backtest.py`) is imported, not modified: same
  `data/raw` bars through {end_date.date()}, 0.05% per side, next-day-open fills,
  integer shares, 0% cash yield, guard evaluated at the close and effective next
  session (1.5% daily-loss block, 5% drawdown halt with a 20-day reset).
- **Engine self-check before the variant ran:** with the variant switched off, the copy
  reproduced the frozen guarded core-only backtest with max equity difference
  {eq_diff:.1e} over {len(ref['daily']):,} sessions and identical fills
  ({len(ref['trades'])} rows). The published core-only figures also reproduce exactly:
  2.2% CAGR / 0.77 Sharpe / -4.0% max DD / 53 trades in-sample and 0.9% / 0.32% / -2.1% /
  5 out-of-sample.
- Interpretation choices agreed before running: when one session's eligible entries
  exceed the 60% gross cap they are scaled pro rata to the headroom, and if close-marked
  gross later drifts above 60% existing positions are trimmed at the next open back to
  the cap (no other rebalancing); "trades" means closed round-trips (SELL fills), the
  report's convention. Exact close == SMA never occurs in the sample, so "<" vs "<="
  cannot matter. Gross trims are cap enforcement rather than the daily-loss rule, so a
  trim can still reduce positions on a day when new entries are blocked; the daily-loss
  rule itself never sells.
- Universe is the existing `allowed_symbols` (US.SPY, US.QQQ, US.IWM, US.XLK, US.XLF,
  US.XLV); no ticker was added and the tactical sleeve stays disabled.

## Results

Frozen = core-only SPY/QQQ with the SPY regime gate; Variant = per-ETF trend, no
regime gate, 60% cap. IS 2015-01-01 → 2025-11-23, OOS 2025-11-24 → {end_date.date()},
whole period IS start → data end.

{chr(10).join(res_table)}

Guard-window rates are computed on each arm's own equity path within the segment;
"trades" counts closed round-trips (partial gross trims excluded).

## Robustness grid

In-sample Sharpe, with whole-period max drawdown in parentheses, variant rules held
fixed except for the two axes:

{chr(10).join(grid_table)}

Minimum cell: **{grid_min:.2f}** in-sample Sharpe (pass mark 3 needs ≥ 0.30).

## Pre-registered pass marks

{chr(10).join(mark_table)}

## Friday 27 Nov preview (information only)

From a flat US$100,000 account, using the latest bars in the frozen dataset — the
**{end_date.date()} close** (bars for 25–26 Nov are not in `data/raw`; 26 Nov was a
market holiday). The real 22:45 SGT run fetches live bars and may differ.

{chr(10).join(prev_table)}

BUY limits follow `config/risk.yaml` (last price +0.10%); shares are indicative and
would be sized from live equity at the open.

## Decision

{decision}
"""
    REPORT_MD.write_text(report, encoding="utf-8")
    plot_equity(base, var, oos_start)
    print(f"outcome: {outcome}")
    print(f"wrote {REPORT_MD}")
    print(f"wrote {REPORT_PNG}")


if __name__ == "__main__":
    main()
