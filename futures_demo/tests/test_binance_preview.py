from argparse import Namespace
from decimal import Decimal as D
from types import SimpleNamespace as N
import unittest
from unittest.mock import patch
import urllib.parse

from futures_demo import binance_preview as bp

RULES = {
    "PRICE_FILTER":{"tickSize":".1","minPrice":".1","maxPrice":"1000000"},
    "LOT_SIZE":{"minQty":".001","stepSize":".001","maxQty":"1000"},
    "MIN_NOTIONAL":{"notional":"5"},
}

class PreviewTests(unittest.TestCase):
    def test_long_and_short_with_costs_and_caps(self):
        for side, stop, tp, order_side in (("LONG", 98, 105, "BUY"), ("SHORT", 102, 95, "SELL")):
            with self.subTest(side=side):
                p = bp.preview("ETHUSDT", side, 100, stop, tp, ".08", RULES, "99.9", "100.1")
                self.assertEqual(p["entry_test_payload"]["side"], order_side)
                self.assertEqual(p["entry_test_payload"]["timeInForce"], "GTX")
                self.assertLessEqual(D(p["estimated_stop_loss_usdt"]), 1)
                self.assertLessEqual(D(p["notional_usdt"]), 100)
                self.assertFalse(p["submitted_to_matching_engine"])

    def test_funding_cost_keeps_size_smaller(self):
        def qty(funding):
            p = bp.preview("ETHUSDT", "LONG", 100, 98, 105, funding, RULES, "99.9", "100.1")
            return D(p["entry_test_payload"]["quantity"])
        self.assertLess(qty(".5"), qty("0"))
        self.assertEqual(qty("-.5"), qty("0"))

    def test_invalid_crossed_too_small(self):
        for stop, ask, funding in [("NaN","101","0"),("99","100","0"),("75","101",".05")]:
            with self.subTest(stop=stop, ask=ask):
                with self.assertRaises(bp.Reject):
                    bp.preview("ETHUSDT", "LONG", 100, stop, 105, funding, RULES, 99, ask)

    def test_candidate_from_current_scanner_schema(self):
        p = N(side="SHORT", entry=100, stop_loss=102, take_profit_1=95, funding_cost_pct=.08,
              entry_basis="order block + funding-adjusted", entry_low=99, entry_high=101, funding_applied=True)
        item = N(symbol="ETH/USDT", setup_grade="A", trade_plan=p)
        c = N(trade_setups=[item])
        self.assertEqual(bp.candidate(c, "ETHUSDT"), ("SHORT", 100, 102, 95, .08))
        p.funding_applied = False
        self.assertIsNone(bp.candidate(c, "ETHUSDT"))

    @patch.object(bp, "_http", return_value={})
    def test_only_signed_endpoint_is_non_matching_demo(self, http):
        bp.signed_test_order({"symbol":"ETHUSDT"}, "fake-key", "fake-secret", 123)
        req = http.call_args.args[0]
        self.assertEqual(req.full_url, "https://demo-fapi.binance.com/fapi/v1/order/test")
        self.assertEqual(req.get_method(), "POST")
        body = urllib.parse.parse_qs(req.data.decode())
        self.assertEqual(body["timestamp"], ["123"])
        self.assertEqual(len(body["signature"][0]), 64)

    @patch.object(bp, "_http")
    def test_fixture_refuses_signing_before_network(self, http):
        with self.assertRaises(bp.Reject):
            bp.run(Namespace(symbol="ETHUSDT", fixture=True, signed_test=True))
        http.assert_not_called()

if __name__ == "__main__":
    unittest.main()
