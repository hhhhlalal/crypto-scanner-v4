import unittest
from learning.features.crowd_sentiment import CrowdSentimentAnalyzer, CrowdSentimentHypothesis

class CrowdSentimentTest(unittest.TestCase):
    def test_trend_supported_bullish_hypothesis(self):
        hypo = CrowdSentimentAnalyzer.evaluate(
            symbol="BTC/USDT",
            price=101.0,
            as_of_ms=1000000, snapshot_time_ms=1000000,
            atr=2.0,
            ema20=100.0,
            ema50=96.0,
            ema200=90.0,
            funding_rate=0.01 / 100,  # 0.01%
            open_interest=1000.0,
            open_interest_change_24h_pct=5.0,
            taker_buy_sell_ratio=1.2,
            relative_volume=1.5,
            candle_body=1.8,
        )
        self.assertEqual(hypo.market_regime_hypothesis, "TREND_SUPPORTED_BULLISH")
        self.assertTrue(hypo.is_shadow_mode)
        self.assertTrue(hypo.trend_strength["near_ema20_retest"])
        self.assertEqual(hypo.crowding["crowding_state"], "NEUTRAL")
        self.assertEqual(hypo.exhaustion_risk["exhaustion_level"], "LOW")
        self.assertGreaterEqual(hypo.evidence_strength, 0.70)

    def test_overextended_crowded_chase_hypothesis(self):
        # Price is 112, EMA20 is 100, ATR is 2 -> distance is (112-100)/2 = 6 ATR!
        # Funding rate is 0.06% (extremely elevated)
        hypo = CrowdSentimentAnalyzer.evaluate(
            symbol="BTC/USDT",
            price=112.0,
            as_of_ms=1000000, snapshot_time_ms=1000000,
            atr=2.0,
            ema20=100.0,
            ema50=95.0,
            ema200=90.0,
            funding_rate=0.06 / 100,
            open_interest=1000.0,
            open_interest_change_24h_pct=15.0,
            taker_buy_sell_ratio=2.0,
            relative_volume=2.5,
            candle_body=3.0,
        )
        self.assertEqual(hypo.market_regime_hypothesis, "CROWDED_CHASE_LONG")
        self.assertTrue(hypo.exhaustion_risk["is_overextended_from_ema"])
        self.assertIn("Price extended", hypo.opposing_factors[0])

    def test_short_covering_rally_hypothesis(self):
        # Price rising above EMA20 but OI contracting -6.0%
        hypo = CrowdSentimentAnalyzer.evaluate(
            symbol="ETH/USDT",
            price=2050.0,
            as_of_ms=1000000, snapshot_time_ms=1000000,
            price_change_24h_pct=2.5,
            atr=30.0,
            ema20=2000.0,
            ema50=1950.0,
            ema200=1900.0,
            funding_rate=0.01 / 100,
            open_interest=5000.0,
            open_interest_change_24h_pct=-6.5,
            taker_buy_sell_ratio=1.1,
            relative_volume=1.2,
            candle_body=25.0,
        )
        self.assertEqual(hypo.market_regime_hypothesis, "SHORT_COVERING_RALLY")
        self.assertTrue(hypo.exhaustion_risk["short_covering_suspected"])

    def test_absorption_consolidation_hypothesis(self):
        # Volume high (RVOL 2.2) but candle body is tiny (0.2 ATR)
        hypo = CrowdSentimentAnalyzer.evaluate(
            symbol="SOL/USDT",
            price=150.0,
            as_of_ms=1000000, snapshot_time_ms=1000000,
            atr=5.0,
            ema20=150.0,
            ema50=148.0,
            ema200=140.0,
            funding_rate=0.01 / 100,
            open_interest=2000.0,
            open_interest_change_24h_pct=1.0,
            taker_buy_sell_ratio=1.0,
            relative_volume=2.4,
            candle_body=0.8,  # < 0.45 * ATR = 2.25
        )
        self.assertEqual(hypo.market_regime_hypothesis, "ABSORPTION_CONSOLIDATION")
        self.assertTrue(hypo.exhaustion_risk["absorption_suspected"])

    def test_missing_data_quality_penalizes_evidence(self):
        # Missing funding and OI
        hypo = CrowdSentimentAnalyzer.evaluate(
            symbol="NEW/USDT",
            price=10.0,
            as_of_ms=1000000, snapshot_time_ms=1000000,
            atr=0.5,
            ema20=9.8,
            ema50=9.5,
            ema200=9.0,
            funding_rate=None,
            open_interest=None,
            open_interest_change_24h_pct=None,
            taker_buy_sell_ratio=None,
            relative_volume=1.0,
            candle_body=0.2,
        )
        self.assertLessEqual(hypo.evidence_strength, 0.50)
        self.assertLessEqual(hypo.data_quality["completeness_ratio"], 0.40)
        self.assertIn("funding_rate", hypo.data_quality["missing_fields"])

if __name__ == "__main__":
    unittest.main()
