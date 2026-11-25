"""Tests for the risk-guard day P&L calculation (25 Nov 2026 round trip)."""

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


class GuardDayPnlTest(unittest.TestCase):
    def setUp(self):
        self.strategy, self.risk = load_configs()
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "guard_state.json"

    def tearDown(self):
        self.tmp.cleanup()

    def evaluate(self, proposals, acc):
        return guard.evaluate(proposals, acc, self.risk, self.strategy,
                              NOW_ET, self.state)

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
        acc = account(**self.round_trip())
        acc["prev_close_net_assets"] = 100000.0
        res = self.evaluate([buy()], acc)

        detail = res["run"]["day_pnl_detail"]
        self.assertAlmostEqual(detail["gross"], -2.765, places=4)
        self.assertAlmostEqual(detail["commissions"]["total"], 1.99, places=4)
        self.assertAlmostEqual(detail["total"], -4.755, places=4)
        self.assertAlmostEqual(res["inputs"]["day_pnl"], -4.755, delta=0.006)
        self.assertEqual(res["run"]["day_pnl_crosscheck"]["selected"], "calculated")
        self.assertEqual(res["run"]["day_pnl_crosscheck"]["total_asset_delta"], -4.755)
        self.assertEqual(res["actions"][0]["verdict"], "APPROVED")

    def test_missing_commission_falls_back_to_lower_total_asset_delta(self):
        acc = account(**self.round_trip(commission=False))
        acc["prev_close_net_assets"] = 100000.0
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
        acc = account(**self.round_trip())
        acc["prev_close_net_assets"] = 99999.745  # delta -4.50
        res = self.evaluate([buy()], acc)

        cross = res["run"]["day_pnl_crosscheck"]
        self.assertAlmostEqual(cross["difference"], -0.255, places=4)
        self.assertEqual(cross["selected"], "calculated")
        self.assertAlmostEqual(res["inputs"]["day_pnl"], -4.755, delta=0.006)
        self.assertIn("agrees within $1", res["run"]["day_pnl_source"])

    def test_daily_loss_block_uses_the_crosschecked_figure(self):
        moomoo = self.round_trip(commission=False)
        acc = account(net=100000.0, **moomoo)
        acc["prev_close_net_assets"] = 101700.0  # delta -1700 = -1.70%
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

    def test_supplied_day_pnl_is_not_trusted(self):
        moomoo = self.round_trip(commission=False)
        acc = account(**moomoo)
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

    def test_fails_closed_when_nothing_resolves(self):
        acc = account(**{"positions": [{"symbol": "US.SPY", "qty": 1}]})
        res = self.evaluate([buy()], acc)

        self.assertEqual(res["actions"][0]["rule"], "day_pnl_unavailable")
        self.assertIn("quote for US.SPY", res["actions"][0]["detail"])


if __name__ == "__main__":
    unittest.main()
