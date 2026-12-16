import copy
import unittest
from dataclasses import replace
from unittest.mock import patch

from predictor_model import DerivativesSignal, MultiFactorScorer, build_ml_features
from scanner.scalp_engine import determine_tide
from market.technical import (
    CONFLUENCE_FAMILIES, TAResult, TimeframeSignal, _aggregate_family_votes,
    _compute_confluence, _compute_raw_confluence, _score_from_votes, analyze_symbol,
)


class FamilyConfluenceTests(unittest.TestCase):
    def test_correlated_raw_majority_cannot_outvote_two_opposing_families(self):
        votes = {method: 1 for methods in CONFLUENCE_FAMILIES.values() for method in methods}
        votes.update(adx_di=-1, donchian_breakout=-1)
        original = dict(votes)
        self.assertAlmostEqual(_compute_raw_confluence(votes), 9 / 11)
        self.assertEqual(_compute_confluence(votes), .5)
        self.assertEqual(_aggregate_family_votes(votes), {
            'trend_structure': 1, 'momentum_oscillator': 1,
            'trend_strength_filter': -1, 'breakout': -1,
        })
        self.assertAlmostEqual(_score_from_votes(votes), 50 + 7 * 100 / 22)
        self.assertEqual(votes, original)

    def test_genuine_agreement_across_all_families_stays_one(self):
        for side in (-1, 1):
            with self.subTest(side=side):
                votes = {method: side for methods in CONFLUENCE_FAMILIES.values() for method in methods}
                self.assertEqual(_compute_confluence(votes), 1.0)
                self.assertEqual(set(_aggregate_family_votes(votes).values()), {side})
                self.assertEqual(_score_from_votes(votes), 100.0 if side == 1 else 0.0)

    def test_ties_neutrals_and_unknown_methods_have_separate_groups(self):
        votes = dict(ema_ribbon=1, price_vs_ema200=1, supertrend=-1, ichimoku_cloud=-1,
                     rsi=1, stoch_rsi=-1, adx_di=0, trend_structure=1, new_signal=-1)
        groups = _aggregate_family_votes(votes)
        self.assertEqual(groups['trend_structure'], 0)
        self.assertEqual(groups['momentum_oscillator'], 0)
        self.assertEqual(groups['trend_strength_filter'], 0)
        self.assertEqual(groups['method:trend_structure'], 1)
        self.assertEqual(groups['method:new_signal'], -1)
        self.assertEqual(_compute_confluence(votes), .5)
        self.assertEqual(_compute_confluence({}), .5)
        self.assertEqual(_compute_confluence({'adx_di': 0}), .5)
        # Neutral families still abstain; 1.0 is not a count of confirming families.
        self.assertEqual(_compute_confluence({'adx_di': 0, 'rsi': 1}), 1.0)


class ConfluenceScoreCompatibilityTests(unittest.TestCase):
    def test_scalp_tide_keeps_its_existing_measurement_and_direction(self):
        for side, expected in ((1, 'BULLISH'), (-1, 'BEARISH')):
            with self.subTest(side=side):
                votes = {method: side for methods in CONFLUENCE_FAMILIES.values() for method in methods}
                votes.update(adx_di=-side, donchian_breakout=-side)
                before = TimeframeSignal('1h', votes=votes, trend_sub_score=_score_from_votes(votes),
                                         confluence_ratio=_compute_raw_confluence(votes))
                after = replace(before, confluence_ratio=_compute_confluence(votes))
                self.assertEqual(determine_tide(TAResult('TEST/USDT', per_tf={'1h': before})), expected)
                self.assertEqual(determine_tide(TAResult('TEST/USDT', per_tf={'1h': after})), expected)

    def test_timeframe_weights_preserve_raw_feature_and_trend_scores(self):
        votes = {method: 1 for methods in CONFLUENCE_FAMILIES.values() for method in methods}
        votes.update(adx_di=-1, donchian_breakout=-1)
        first = TimeframeSignal('1h', close=100, atr=2, votes=votes,
                                trend_sub_score=_score_from_votes(votes),
                                confluence_ratio=_compute_confluence(votes))
        second = TimeframeSignal('4h', close=100, atr=2, votes={'rsi': -1},
                                 trend_sub_score=0, confluence_ratio=1)
        with patch('market.technical.compute_timeframe_signal', side_effect=[first, second]):
            result = analyze_symbol('TEST/USDT', {'1h': None, '4h': None})
        self.assertAlmostEqual(result.confluence_ratio, (.25 * .5 + .30) / .55)
        self.assertAlmostEqual(result.legacy_confluence_ratio, (.25 * 9 / 11 + .30) / .55)
        self.assertAlmostEqual(result.trend_score, .25 * _score_from_votes(votes) / .55)
        self.assertEqual(build_ml_features(result)['confluence_ratio'], result.legacy_confluence_ratio)

    def test_existing_ml_input_probability_total_and_direction_do_not_change(self):
        class ConfluenceSensitiveModel:
            is_ready = True

            def predict_proba(self, features):
                return .1 + .8 * features['confluence_ratio']

        old = TAResult('TEST/USDT', trend_score=80, volume_score=80, confluence_ratio=9/11,
                       legacy_confluence_ratio=9/11, last_close=100, atr_primary=2)
        new = replace(old, confluence_ratio=.5)
        scorer = MultiFactorScorer(ConfluenceSensitiveModel())
        before = scorer.score_symbol(old.symbol, copy.deepcopy(old), DerivativesSignal(), 50)
        after = scorer.score_symbol(new.symbol, copy.deepcopy(new), DerivativesSignal(), 50)
        self.assertEqual(before.ml_features, after.ml_features)
        self.assertEqual(before.ml_probability, after.ml_probability)
        self.assertEqual(before.total_score, after.total_score)
        self.assertEqual(before.total_score > 50, after.total_score > 50)
        legacy_caller = TAResult('TEST/USDT', confluence_ratio=.7)
        self.assertEqual(build_ml_features(legacy_caller)['confluence_ratio'], .7)


if __name__ == '__main__':
    unittest.main()
