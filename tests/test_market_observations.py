import tempfile
import unittest
from unittest.mock import Mock

from learning.features.crowd_sentiment import CrowdSentimentAnalyzer
from learning.capture.market_observations import capture_observations, capture_observations_safely, read_observations
from learning.store import LearningStore
from market.technical import TAResult, TimeframeSignal


class MarketObservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = LearningStore(self.tmp.name + '/paper.db')
        self.now = 1900000000000

    def evaluate(self, **kwargs):
        return CrowdSentimentAnalyzer.evaluate(symbol='BTC/USDT', price=103, atr=1,
            ema20=100, ema50=99, ema200=98, as_of_ms=self.now, **kwargs)

    def test_missing_future_and_stale_timestamp_never_become_fresh_evidence(self):
        for stamp in (None, self.now + 1, self.now - 300001):
            with self.subTest(stamp=stamp):
                row = self.evaluate(snapshot_time_ms=stamp, funding_rate=.001)
                self.assertTrue(row.data_quality['is_stale'])
                self.assertEqual(row.market_regime_hypothesis, 'DATA_UNAVAILABLE')
                self.assertEqual(row.evidence_strength, 0)
        self.assertEqual(self.evaluate(snapshot_time_ms=self.now).data_quality['data_freshness_seconds'], 0)

    def test_missing_derivatives_stay_unknown_and_covering_requires_matched_price(self):
        row = self.evaluate(snapshot_time_ms=self.now)
        self.assertEqual(row.crowding['crowding_state'], 'UNKNOWN')
        self.assertIsNone(row.crowding['funding_rate_pct'])
        self.assertIsNone(row.crowding['taker_buy_sell_ratio'])
        row = self.evaluate(snapshot_time_ms=self.now, open_interest_change_24h_pct=-6)
        self.assertFalse(row.exhaustion_risk['short_covering_suspected'])
        matched = self.evaluate(snapshot_time_ms=self.now, open_interest_change_24h_pct=-6, price_change_24h_pct=2)
        self.assertTrue(matched.exhaustion_risk['short_covering_suspected'])

    def ta(self, stamp=None):
        signal = TimeframeSignal('5m', event_time_ms=self.now-300000 if stamp is None else stamp,
            close=101, atr=2, ema20=100, ema50=99, ema200=98, relative_volume=1.5)
        return TAResult('BTC/USDT', per_tf={'5m': signal}, as_of_ms=self.now)

    def test_closed_candle_snapshot_reages_on_read_without_changing_trades(self):
        with self.store._connect() as conn:
            before = conn.execute('SELECT COUNT(*) FROM paper_trades').fetchone()[0]
        result = capture_observations(self.store, {'BTC/USDT': self.ta()}, now_ms=self.now)
        self.assertEqual(len(result['rows']), 1)
        self.assertTrue(result['is_shadow_mode'])
        self.assertFalse(result['rows'][0]['data_quality']['is_stale'])
        old = read_observations(self.store, now_ms=self.now+300001)['rows'][0]
        self.assertTrue(old['data_quality']['is_stale'])
        self.assertEqual(old['market_regime_hypothesis'], 'DATA_UNAVAILABLE')
        with self.store._connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM paper_trades').fetchone()[0], before)

    def test_future_and_invalid_features_rejected_and_latest_snapshot_bounded(self):
        self.assertEqual(capture_observations(self.store, {'BTC': self.ta(self.now)}, now_ms=self.now)['rows'], [])
        invalid = self.ta()
        invalid.per_tf['5m'].ema20 = float('nan')
        self.assertEqual(capture_observations(self.store, {'BTC': invalid}, now_ms=self.now)['rows'], [])
        rows = {f'COIN{i:02d}': self.ta() for i in range(30)}
        self.assertEqual(len(capture_observations(self.store, rows, now_ms=self.now)['rows']), 20)
        self.assertEqual(capture_observations(self.store, {}, now_ms=self.now)['rows'], [])

    def test_shadow_storage_failure_is_logged_without_interrupting_caller(self):
        store = Mock()
        store.set_metadata.side_effect = OSError('disk unavailable')
        with self.assertLogs('learning.market_observations', level='ERROR'):
            self.assertIsNone(capture_observations_safely(store, {}))
