import contextlib
import io
import json
import unittest
from unittest.mock import MagicMock, patch

from futures_demo import gold_watch as gold


class GoldWatchTests(unittest.TestCase):
    def test_disabled(self):
        with patch.object(gold, "observe") as observe, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(gold.main([]), 0)
            observe.assert_not_called()

    def check_row(self, row):
        url = gold.HOST + gold.MARK_PATH
        response = MagicMock(status=200)
        response.geturl.return_value = url
        response.read.return_value = json.dumps(row).encode()
        with patch.object(gold.urllib.request, "build_opener") as opener, patch.object(gold.time, "time_ns", return_value=20_000_000_000):
            opener.return_value.open.return_value.__enter__.return_value = response
            result = gold.observe()
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual((request.full_url, request.get_method(), request.data, request.header_items()), (url, "GET", None, []))
            return result

    def test_demo_returns_mark_with_timestamps(self):
        row = self.check_row(dict(symbol="XAUUSDT", time=19000, markPrice="2900.10"))
        self.assertEqual((row["price"], row["exchange_ms"], row["received_ms"]), ("2900.10", 19000, 20000))

    def test_rejects_bad_symbol_price_and_time(self):
        for change in [dict(symbol="BTCUSDT"), dict(markPrice=None), dict(markPrice="NaN"),
                       dict(markPrice="0"), dict(time=None), dict(time=20001), dict(time=100)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.check_row(dict(symbol="XAUUSDT", time=19000, markPrice="2900") | change)
