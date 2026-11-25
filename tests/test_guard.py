"""Tests for the risk-guard day P&L calculation and entry/exit gating."""

import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "skills" / "risk-guard" / "scripts"))

import guard  # noqa: E402

ACCOUNT_ID = "5829807"
ACCOUNT_NAME = "Moomoo x Qoder AI Paper Trading Agent Challenge"
NOW_ET = dt.datetime(2026, 11, 25, 10, 0)  # Wednesday, in session


def load_configs():
    return (
        guard.load_yaml(ROOT / "config" / "strategy.yaml"),
        guard.load_yaml(ROOT / "config" / "risk.yaml"),
    )


def account(net=99995.245, **moomoo):
    return {
        "account_id": ACCOUNT_ID,
        "account_name": ACCOUNT_NAME,
        "net_assets": net,
        "cash": net,
        "positions": {},
        "open_orders": [],
        "moomoo": moomoo,
    }


def buy(symbol="US.SPY", qty=1, price=702.9):
    return {"symbol": symbol, "side": "BUY", "qty": qty, "limit_price": price,
            "sleeve": "core", "reason": "test"}


def sell(symbol="US.SPY", qty=1, price=699.0):
    return {"symbol": symbol, "side": "SELL", "qty": qty, "limit_price": price,
            "sleeve": "core", "reason": "test"}


def session_close(acc, value):
    """Label a previous close as a real session close for the cross-check."""
    acc["prev_close_net_assets"] = value
    acc["prev_close_basis"] = "session_close"
    return acc


class GuardDayPnlTest(unittest.TestCase):
    def setUp(self):
        self.strategy, self.risk = load_configs()
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "guard_state.json"

    def tearDown(self):
        self.tmp.cleanup()

    def evaluate(self, proposals, acc, now=NOW_ET):
        return guard.evaluate(proposals, acc, self.risk, self.strategy,
                              now, self.state)

    def round_trip(self, commission=True):
        def deal(side, price, **extra):
            row = {"symbol": "US.SPY", "side": side, "qty": 1, "price": price}
            if commission:
                row["commission"] = 0.995
            row.update(extra)
            return row
        return {
            "positions": [],
            "quotes": {"US.SPY": {"last_price": 699.46, "prev_close": 700.0}},
            "deals_today": [
                deal("BUY", 702.075),
                deal("SELL", 699.31, cost_basis=702.075),
            ],
        }

    def test_round_trip_with_commissions_is_minus_4_755(self):
        acc = session_close(account(**self.round_trip()), 100000.0)
        res = self.evaluate([buy()], acc)

        detail = res["run"]["day_pnl_detail"]
        self.assertAlmostEqual(detail["gross"], -2.765, places=4)
        self.assertAlmostEqual(detail["commissions"]["total"], 1.99, places=4)
        self.assertAlmostEqual(detail["total"], -4.755, places=4)
        self.assertAlmostEqual(res["inputs"]["day_pnl"], -4.755, delta=0.006)
        self.assertEqual(res["run"]["day_pnl_crosscheck"]["selected"], "calculated")
        self.assertEqual(res["run"]["day_pnl_crosscheck"]["total_asset_delta"], -4.755)
        self.assertEqual(res["run"]["day_pnl_basis"], "session_close")
        self.assertIsNone(res["run"]["loss_since_start"])
        self.assertEqual(res["actions"][0]["verdict"], "APPROVED")

    def test_missing_commission_falls_back_to_lower_total_asset_delta(self):
        acc = session_close(account(**self.round_trip(commission=False)), 100000.0)
        res = self.evaluate([buy()], acc)

        cross = res["run"]["day_pnl_crosscheck"]
        self.assertAlmostEqual(cross["calculated"], -2.765, places=4)
        self.assertAlmostEqual(cross["total_asset_delta"], -4.755, places=4)
        self.assertEqual(cross["selected"], "total_asset_delta")
        self.assertAlmostEqual(res["inputs"]["day_pnl"], -4.755, delta=0.006)
        detail = res["run"]["day_pnl_detail"]
        self.assertEqual(len(detail["commissions"]["missing"]), 2)
        self.assertTrue(any("differ by $1.99" in w for w in res["run"]["warnings"]))
        self.assertIn("lower of", res["run"]["day_pnl_source"])

    def test_agreement_within_one_dollar_keeps_the_calculation(self):
        acc = session_close(account(**self.round_trip()), 99999.745)  # delta -4.50
        res = self.evaluate([buy()], acc)

        cross = res["run"]["day_pnl_crosscheck"]
        self.assertAlmostEqual(cross["difference"], -0.255, places=4)
        self.assertEqual(cross["selected"], "calculated")
        self.assertAlmostEqual(res["inputs"]["day_pnl"], -4.755, delta=0.006)
        self.assertIn("agrees within $1", res["run"]["day_pnl_source"])

    def test_daily_loss_block_uses_the_crosschecked_figure(self):
        acc = session_close(account(net=100000.0, **self.round_trip(commission=False)),
                            101700.0)  # delta -1700 = -1.70%
        res = self.evaluate([buy()], acc)

        self.assertAlmostEqual(res["inputs"]["day_pnl"], -1700.0, places=2)
        self.assertEqual(res["actions"][0]["verdict"], "REJECTED")
        self.assertEqual(res["actions"][0]["rule"], "daily_loss_block")

    def test_buy_commission_reduces_mark_to_market(self):
        acc = account(net=100000.0, **{
            "positions": [{"symbol": "US.SPY", "qty": 1}],
            "quotes": {"US.SPY": {"last_price": 700.0, "prev_close": 699.0}},
            "deals_today": [{"symbol": "US.SPY", "side": "BUY", "qty": 1,
                             "price": 702.075, "commission": 2.0}],
        })
        res = self.evaluate([buy(price=700.0)], acc)

        detail = res["run"]["day_pnl_detail"]
        self.assertAlmostEqual(detail["bought_today"][0]["pnl"], -2.075, places=4)
        self.assertAlmostEqual(detail["total"], -4.075, places=4)

    def test_replay_25_nov_round_trip_flat_account(self):
        """25 Nov: buy 702.075, sell 699.31, position gone; no commission, no session close."""
        acc = account(net=99995.245, **{
            "positions": [],
            "deals_today": [
                {"symbol": "US.SPY", "side": "BUY", "qty": 1, "price": 702.075,
                 "create_time": "1795619580000000"},
                {"symbol": "US.SPY", "side": "SELL", "qty": 1, "price": 699.31,
                 "cost_basis": 702.075, "create_time": "1795620639000000"},
            ],
        })
        res = self.evaluate([buy(price=700.0)], acc)

        detail = res["run"]["day_pnl_detail"]
        self.assertAlmostEqual(detail["gross"], -2.765, places=4)
        self.assertAlmostEqual(detail["total"], -2.765, places=4)
        self.assertEqual(len(detail["commissions"]["missing"]), 2)
        self.assertAlmostEqual(res["inputs"]["day_pnl"], -2.765, delta=0.006)
        self.assertEqual(res["run"]["day_pnl_basis"], "today_marks_only")
        self.assertIsNone(res["run"]["day_pnl_crosscheck"])
        self.assertEqual(res["actions"][0]["verdict"], "APPROVED")

    def test_sell_without_cost_basis_rejects_buys_only(self):
        acc = account(net=100000.0, **{
            "positions": {"US.SPY": {"qty": 1, "market_value": 699.31}},
            "quotes": {"US.SPY": {"last_price": 699.31, "prev_close": 700.0}},
            "deals_today": [{"symbol": "US.SPY", "side": "SELL", "qty": 1,
                             "price": 699.31}],
        })
        acc["positions"] = {"US.SPY": {"qty": 1, "market_value": 699.31}}
        res = self.evaluate([buy(price=700.0), sell(qty=1, price=699.31)], acc)

        buy_v, sell_v = res["actions"]
        self.assertEqual(buy_v["rule"], "day_pnl_unavailable")
        self.assertIn("cost_basis on today's SELL deal for US.SPY", buy_v["detail"])
        self.assertEqual(sell_v["verdict"], "APPROVED")
        self.assertIn("reducing exit allowed while day P&L is unavailable",
                      sell_v["detail"])

    def test_supplied_day_pnl_is_not_trusted(self):
        acc = account(**self.round_trip(commission=False))
        acc["day_pnl"] = 0.0
        res = self.evaluate([buy()], acc)

        self.assertAlmostEqual(res["inputs"]["day_pnl"], -2.765, delta=0.006)
        self.assertNotEqual(res["run"]["day_pnl_source"].split(" ")[0], "account.day_pnl")
        self.assertTrue(any("account.day_pnl supplied but ignored" in w
                            for w in res["run"]["warnings"]))

    def test_flat_without_history_is_zero(self):
        acc = account(net=100000.0)
        res = self.evaluate([buy()], acc)

        self.assertEqual(res["inputs"]["day_pnl"], 0.0)
        self.assertTrue(res["run"]["day_pnl_source"].startswith("no_exposure_today"))
        self.assertEqual(res["run"]["day_pnl_basis"], "today_marks_only")
        self.assertTrue(any("no previous session close supplied" in w
                            for w in res["run"]["warnings"]))

    def test_fails_closed_when_nothing_resolves(self):
        acc = account(**{"positions": [{"symbol": "US.SPY", "qty": 1}]})
        res = self.evaluate([buy()], acc)

        self.assertEqual(res["actions"][0]["rule"], "day_pnl_unavailable")
        self.assertIn("quote for US.SPY", res["actions"][0]["detail"])
        self.assertFalse(res["account_check"]["day_pnl_available"])

    # --- items 1-2: a baseline is loss since start, never day P&L -----------

    def test_unlabelled_previous_close_is_loss_since_start_only(self):
        acc = account(net=99995.245)
        acc["prev_close_net_assets"] = 100000.0  # no prev_close_basis
        res = self.evaluate([buy()], acc)

        self.assertEqual(res["inputs"]["day_pnl"], 0.0)
        self.assertEqual(res["run"]["day_pnl_basis"], "today_marks_only")
        self.assertIsNone(res["run"]["day_pnl_crosscheck"])
        self.assertAlmostEqual(res["run"]["loss_since_start"]["value"], -4.755, places=4)
        self.assertEqual(res["run"]["loss_since_start"]["baseline"], 100000.0)
        self.assertTrue(any("is a baseline, not a previous session close" in w
                            for w in res["run"]["warnings"]))
        self.assertEqual(res["actions"][0]["verdict"], "APPROVED")

    def test_baseline_loss_never_trips_the_daily_loss_block(self):
        acc = account(net=97000.0)
        acc["prev_close_net_assets"] = 100000.0  # -3% since start, no basis
        res = self.evaluate([buy()], acc)

        self.assertEqual(res["inputs"]["day_pnl"], 0.0)
        self.assertAlmostEqual(res["run"]["loss_since_start"]["value"], -3000.0, places=2)
        self.assertEqual(res["actions"][0]["verdict"], "APPROVED")

    def test_nav_history_row_is_a_session_close(self):
        acc = account(net=100000.0)
        acc["nav_history"] = [
            {"date": "2026-11-23", "net_assets": 99500.0},
            {"date": "2026-11-24", "net_assets": 100000.0},
        ]
        res = self.evaluate([buy()], acc)

        cross = res["run"]["day_pnl_crosscheck"]
        self.assertEqual(cross["selected"], "calculated")
        self.assertEqual(cross["previous_close_source"], "nav_history (previous close)")
        self.assertEqual(res["run"]["day_pnl_basis"], "session_close")

    # --- item 4: unavailable P&L / daily loss / halt gate BUYs only ---------

    def held_one(self, net=100000.0):
        acc = account(net=net)
        acc["positions"] = {"US.SPY": {"qty": 1, "market_value": 700.0}}
        return acc

    def test_day_pnl_unavailable_rejects_buys_but_allows_reducing_sell(self):
        res = self.evaluate([buy(price=700.0), sell(qty=1, price=699.0)],
                            self.held_one())

        buy_v, sell_v = res["actions"]
        self.assertEqual(buy_v["verdict"], "REJECTED")
        self.assertEqual(buy_v["rule"], "day_pnl_unavailable")
        self.assertEqual(sell_v["verdict"], "APPROVED")
        self.assertEqual(sell_v["qty_approved"], 1)
        self.assertIn("reducing exit allowed while day P&L is unavailable",
                      sell_v["detail"])

    def test_oversized_sell_is_rejected_not_resized(self):
        res = self.evaluate([sell(qty=2, price=699.0)], self.held_one())

        verdict = res["actions"][0]
        self.assertEqual(verdict["verdict"], "REJECTED")
        self.assertEqual(verdict["rule"], "no_short")
        self.assertIn("only reducing sells are allowed", verdict["detail"])
        self.assertEqual(verdict["qty_approved"], 0)

    def test_daily_loss_block_rejects_buys_only(self):
        acc = session_close(account(net=100000.0, **{
            "positions": [{"symbol": "US.SPY", "qty": 2}],
            "quotes": {"US.SPY": {"last_price": 700.0, "prev_close": 700.0}},
        }), 101700.0)
        acc["positions"] = {"US.SPY": {"qty": 2, "market_value": 1400.0}}
        res = self.evaluate([buy(price=700.0), sell(qty=2, price=700.0)], acc)

        self.assertAlmostEqual(res["inputs"]["day_pnl"], -1700.0, places=2)
        buy_v, sell_v = res["actions"]
        self.assertEqual(buy_v["rule"], "daily_loss_block")
        self.assertEqual(sell_v["verdict"], "APPROVED")

    def test_drawdown_halt_rejects_buys_and_allows_flattening(self):
        acc = account(net=94999.0, **{
            "positions": [{"symbol": "US.SPY", "qty": 2}],
            "quotes": {"US.SPY": {"last_price": 700.0, "prev_close": 700.0}},
        })
        acc["positions"] = {"US.SPY": {"qty": 2, "market_value": 1400.0}}
        res = self.evaluate([buy(price=700.0), sell(qty=2, price=700.0)], acc)

        self.assertTrue(res["halt"])
        self.assertTrue(res["account_check"]["halting"])
        buy_v, sell_v = res["actions"]
        self.assertEqual(buy_v["verdict"], "REJECTED")
        self.assertEqual(buy_v["rule"], "drawdown_halt")
        self.assertEqual(sell_v["verdict"], "APPROVED")
        self.assertIn("flattening exit allowed during drawdown halt", sell_v["detail"])

    def halted_one(self):
        acc = account(net=94999.0, **{
            "positions": [{"symbol": "US.SPY", "qty": 1}],
            "quotes": {"US.SPY": {"last_price": 700.0, "prev_close": 700.0}},
        })
        acc["positions"] = {"US.SPY": {"qty": 1, "market_value": 700.0}}
        return acc

    def test_halt_flattening_waives_only_the_session_edge_buffers(self):
        for clock in (dt.datetime(2026, 11, 25, 9, 35),   # first 15 minutes
                      dt.datetime(2026, 11, 25, 15, 55)):  # last 10 minutes
            with self.subTest(clock=clock):
                res = self.evaluate([sell(qty=1, price=700.0)], self.halted_one(),
                                    now=clock)
                verdict = res["actions"][0]
                self.assertTrue(res["halt"])
                self.assertEqual(verdict["verdict"], "APPROVED")
                self.assertIn("no-trade window waived for halt flattening",
                              verdict["detail"])
                self.assertFalse(verdict.get("pending", False))

    def test_halt_flattening_pre_market_is_rejected_pending(self):
        res = self.evaluate([sell(qty=1, price=700.0)], self.halted_one(),
                            now=dt.datetime(2026, 11, 25, 9, 20))

        verdict = res["actions"][0]
        self.assertEqual(verdict["verdict"], "REJECTED")
        self.assertEqual(verdict["rule"], "market_closed")
        self.assertTrue(verdict["pending"])
        self.assertEqual(verdict["pending_for"], "2026-11-25")
        self.assertEqual(verdict["pending_for_basis"], guard.NO_CALENDAR)
        self.assertIn("pre-market", verdict["detail"])
        self.assertIn("pending for the next regular session", verdict["detail"])

    def test_halt_flattening_after_hours_is_rejected_pending(self):
        res = self.evaluate([sell(qty=1, price=700.0)], self.halted_one(),
                            now=dt.datetime(2026, 12, 2, 16, 5))

        verdict = res["actions"][0]
        self.assertEqual(verdict["rule"], "market_closed")
        self.assertTrue(verdict["pending"])
        self.assertEqual(verdict["pending_for"], "2026-12-03")
        self.assertEqual(verdict["pending_for_basis"], guard.NO_CALENDAR)
        self.assertIn("after-hours", verdict["detail"])

    def test_halt_flattening_on_weekend_is_rejected_pending(self):
        res = self.evaluate([sell(qty=1, price=700.0)], self.halted_one(),
                            now=dt.datetime(2026, 11, 28, 10, 0))

        verdict = res["actions"][0]
        self.assertEqual(verdict["rule"], "market_closed")
        self.assertTrue(verdict["pending"])
        self.assertEqual(verdict["pending_for"], "2026-11-30")
        self.assertEqual(verdict["pending_for_basis"], guard.NO_CALENDAR)
        self.assertIn("weekend", verdict["detail"])

    def test_pending_for_uses_supplied_trading_calendar(self):
        # 2026-11-26 is Thanksgiving: the weekday fallback would pick it, but the
        # quote_trading_days calendar skips to Friday's half day.
        acc = self.halted_one()
        acc["trading_days"] = [
            {"time": "2026-11-23", "trade_date_type": "WHOLE", "trade_second": 23400},
            {"time": "2026-11-24", "trade_date_type": "WHOLE", "trade_second": 23400},
            {"time": "2026-11-25", "trade_date_type": "WHOLE", "trade_second": 23400},
            {"time": "2026-11-27", "trade_date_type": "MORNING", "trade_second": 12600},
        ]
        res = self.evaluate([sell(qty=1, price=700.0)], acc,
                            now=dt.datetime(2026, 11, 25, 16, 5))

        verdict = res["actions"][0]
        self.assertEqual(verdict["rule"], "market_closed")
        self.assertEqual(verdict["pending_for"], "2026-11-27")
        self.assertEqual(verdict["pending_for_basis"], "quote_trading_days")
        self.assertIn("quote_trading_days", verdict["detail"])

    def test_pending_for_falls_back_when_calendar_is_exhausted(self):
        acc = self.halted_one()
        acc["trading_days"] = ["2026-11-24", "2026-11-25"]
        res = self.evaluate([sell(qty=1, price=700.0)], acc,
                            now=dt.datetime(2026, 11, 25, 16, 5))

        verdict = res["actions"][0]
        self.assertEqual(verdict["pending_for"], "2026-11-26")
        self.assertEqual(verdict["pending_for_basis"], guard.NO_CALENDAR)


if __name__ == "__main__":
    unittest.main()
