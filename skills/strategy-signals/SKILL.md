---
name: strategy-signals
description: Compute the core-trend and tactical dip-buy trade proposals for the moomoo paper-trading competition from the last 250 daily bars per allowed symbol, using the exact rules and parameters of backtest/backtest.py. Use when a trading run needs today's signals, or when asked what the strategy would buy or sell now. Reads config/strategy.yaml and config/risk.yaml; emits JSON proposals only and never places orders.
version: 0.1.0
---

# Strategy signals

Turns market data into candidate actions. It decides **what** the strategy would do;
sizing caps, account checks and the final veto belong to `risk-guard`.

## Workflow

1. Read `config/strategy.yaml` (universe, indicators, sleeve toggles, costs) and
   `config/risk.yaml` (`allowed_symbols`). In Cloud Agents the workspace copies may be
   absent: the scripts fall back to `references/strategy.yaml` and
   `references/risk.yaml`, which are byte-identical copies.
2. The **agent**, using the moomoo tools it already has (vault-attached in Cloud Agents),
   fetches the **last 250 daily bars** for each symbol in
   `universe.core + universe.tactical` (+ any currently held symbol) with
   `quote_history_kline({symbol: "US.SPY", end: "<today>", num: 250, ktype: 2, autype: 1})`
   and passes them to the script as JSON:

   ```json
   {"bars": {"US.SPY": [{"date": "2026-11-24", "open": 601.1, "high": 604.0,
                         "low": 599.8, "close": 603.2, "volume": 48210000}, ...]}}
   ```

   The skill holds no credentials, reads no token and opens no network connection.
   If the agent cannot supply bars for a symbol, that symbol gets no signals and the
   output carries `"data_unavailable": [...]` plus a `skipped` entry and a
   `data_unavailable:` line on stderr; if the regime symbol (SPY) is among them, the
   output has **no actions at all**.
3. Run:

   ```bash
   python skills/strategy-signals/scripts/signals.py \
     --bars data/cache/live_bars_2026-11-25.json \
     --equity 100000 \
     --positions '{"US.SPY": {"qty": 21, "sleeve": "core", "entry_date": "2026-10-02", "entry_price": 655.1}}' \
     --out proposals.json --pretty
   ```

   `--positions` is `{}` when flat; entry fields are only needed for tactical exits.
   `--as-of YYYY-MM-DD` pins the signal bar (useful for replay/testing).
4. Hand `proposals.json` to `risk-guard`.

## Rules (same as `backtest/backtest.py`)

- **Core** (`core.enabled`): hold SPY/QQQ while close > SMA(200). Entry notional =
  `weight_per_symbol × equity × min(1, target_vol / realised 20-day vol)`, integer shares.
  Exit when close ≤ SMA(200). No stop.
- **Tactical** (`tactical.enabled`, currently false): buy when close > SMA(200) and
  RSI(2) < `rsi_entry`; risk `risk_per_trade` of equity to a `atr_stop_multiple × ATR(14)`
  stop, capped at `max_position_weight`. Exits: stop (low/close ≤ stop), close > SMA(5),
  RSI(2) > `rsi_exit`, or `max_hold_days` sessions. Exits are emitted even when the
  sleeve is disabled so an existing position can always be flattened.
- **Portfolio**: no new buys while the regime symbol (SPY) closes below its SMA(200).
  Position-count and exposure caps are enforced by `risk-guard`, not here.
- Limit price is the signal-day close ±0.10% (BUY ×1.001, SELL ×0.999), per the
  `risk.yaml` order rules. The runner may improve the limit but never use market orders.

## Output

```json
{
  "run": {"generated_at_utc": "...", "as_of": "2026-11-24", "bars_per_symbol": 250,
          "data_source": "moomoo quote_history_kline ...", "regime_on": true,
          "sleeves": {"core": true, "tactical": false}},
  "account": {"equity": 100000},
  "actions": [
    {"symbol": "US.SPY", "side": "BUY", "qty": 21, "limit_price": 603.2,
     "sleeve": "core", "reason": "core_trend",
     "signal_values": {"close": 603.2, "sma200": 590.4, "rsi2": 61.2, "atr14": 7.1,
                       "vol20_ann": 0.14, "regime": true, "vol_scale": 0.857,
                       "target_notional": 12855.0}}
  ],
  "skipped": [{"symbol": "US.IWM", "reason": "size_below_one_share"}],
  "notes": ["tactical sleeve disabled in strategy.yaml ..."],
  "data_unavailable": []
}
```

`side` is BUY or SELL; sells are listed first; `reason` is one of `core_trend`,
`dip_buy`, `exit_ma200`, `exit_ma5`, `exit_rsi`, `exit_time`, `stop_atr`.

## Guardrails

- **Never places orders.** No order tool is called anywhere in this skill.
- **No credentials.** The script never reads or sends a token; bars arrive as JSON from
  the agent's own moomoo tool calls.
- **No hard-coded strategy numbers** - every threshold comes from the YAML.
- Missing bars are reported as `data_unavailable`; nothing is fetched or substituted
  by the skill itself.
- Stale or short data is reported in `skipped`/`notes`, never silently substituted.
