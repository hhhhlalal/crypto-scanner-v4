import sys
import time
import types
import unittest
from unittest.mock import patch

import pandas as pd


def _install_import_fallbacks() -> None:
    """Cho phép chạy unit test thuần logic khi máy chưa cài requirements."""
    try:
        import dotenv  # noqa: F401
    except ImportError:
        sys.modules["dotenv"] = types.SimpleNamespace(load_dotenv=lambda: None)

    try:
        import loguru  # noqa: F401
    except ImportError:
        class _Logger:
            def bind(self, **_kwargs):
                return self

            def __getattr__(self, _name):
                return lambda *_args, **_kwargs: None

        sys.modules["loguru"] = types.SimpleNamespace(logger=_Logger())

    try:
        import aiohttp  # noqa: F401
    except ImportError:
        class _ClientSession:
            closed = False

        sys.modules["aiohttp"] = types.SimpleNamespace(
            ClientSession=_ClientSession,
            ClientTimeout=lambda **_kwargs: None,
        )

    try:
        import pandas_ta_classic  # noqa: F401
    except ImportError:
        sys.modules["pandas_ta_classic"] = types.ModuleType("pandas_ta_classic")


_install_import_fallbacks()

from market.liquidity import analyze_order_book  # noqa: E402
from data_collector import DataCollector  # noqa: E402
from notifier import NtfyNotifier  # noqa: E402
from predictor_model import (  # noqa: E402
    DerivativesSignal,
    MultiFactorScorer,
    ScoreResult,
    TradePlan,
    apply_funding_to_trade_plan,
    build_smart_trade_plan,
    enrich_trade_plan_with_liquidity,
    finalize_setup_score,
)
from scanner.core import ScannerCore  # noqa: E402
from market.technical import TAResult, TimeframeSignal, _score_timeframe_volume  # noqa: E402
from market.volume_profile import VolumeProfileResult  # noqa: E402
from market.sentiment import MarketNewsDigest  # noqa: E402


class VolumeFlowTests(unittest.TestCase):
    def test_volume_score_has_direction(self):
        bullish = TimeframeSignal(
            timeframe="1h",
            close=101,
            vwap=99,
            bb_mid=100,
            bb_bandwidth_pctile=95,
            relative_volume=2.0,
            buy_pressure_pct=88,
        )
        bearish = TimeframeSignal(
            timeframe="1h",
            close=99,
            vwap=101,
            bb_mid=100,
            bb_bandwidth_pctile=95,
            relative_volume=2.0,
            buy_pressure_pct=12,
        )
        self.assertGreater(_score_timeframe_volume(bullish), 70)
        self.assertLess(_score_timeframe_volume(bearish), 30)


class RealtimeCacheTests(unittest.TestCase):
    def test_closed_candle_cache_expires_only_when_next_candle_can_close(self):
        collector = DataCollector.__new__(DataCollector)
        last_open_ms = 1_700_000_000_000
        frame = pd.DataFrame(
            {"open": [1], "high": [2], "low": [0.5], "close": [1.5], "volume": [10]},
            index=pd.to_datetime([last_open_ms], unit="ms", utc=True),
        )
        collector._ohlcv_cache = {("TEST/USDT", "15m"): frame}
        collector._ohlcv_cache_hits = 0

        still_fresh_ms = last_open_ms + 15 * 60_000 + 30_000
        self.assertIs(
            collector._get_fresh_cached_ohlcv("TEST/USDT", "15m", still_fresh_ms),
            frame,
        )
        next_candle_closed_ms = last_open_ms + 2 * 15 * 60_000 + 2_001
        self.assertIsNone(
            collector._get_fresh_cached_ohlcv(
                "TEST/USDT", "15m", next_candle_closed_ms
            )
        )


class QualifiedSetupTests(unittest.TestCase):
    def test_qualified_signal_uses_live_ticker_and_builds_grade_b_candidate(self):
        signal = RetestPlanTests()._signal()
        ta_result = TAResult(
            symbol="TEST/USDT",
            per_tf={"1h": signal},
            trend_score=70,
            volume_score=70,
            volume_direction="BULLISH",
            volume_alignment_ratio=0.50,
            relative_volume=1.0,
            buy_pressure_pct=70,
            atr_primary=2.0,
            last_close=102.0,
            confluence_ratio=0.60,
        )
        scorer = MultiFactorScorer(ml_predictor=types.SimpleNamespace(is_ready=False))
        score = scorer.score_symbol(
            "TEST/USDT",
            ta_result,
            DerivativesSignal(),
            50.0,
            current_price=103.0,
        )
        self.assertEqual(score.verdict, "QUALIFIED_BULLISH")
        self.assertIsNotNone(score.trade_plan)
        self.assertEqual(score.trade_plan.current_price, 103.0)

        # Hạ volume dưới ngưỡng A nhưng vẫn giữ đủ setup score/gate B.
        score.volume_score = 61.0
        score.volume_direction = "BULLISH"
        score.volume_alignment_ratio = 0.50
        score.relative_volume = 1.0
        finalized = finalize_setup_score(score, None)
        self.assertTrue(finalized.actionable)
        self.assertEqual(finalized.setup_grade, "B")

    def test_qualified_short_signal_builds_grade_b_candidate(self):
        signal = TimeframeSignal(
            timeframe="1h",
            close=98,
            ema20=100.2,
            ema50=102.0,
            vwap=100.0,
            ichimoku_kijun=100.4,
            donchian_breakout=-1,
            breakout_level=99.8,
            volume_profile=VolumeProfileResult(
                poc_price=100.1,
                value_area_high=102.0,
                value_area_low=99.5,
                hvn_levels=[100.1, 104.0, 92.0, 88.0],
                lvn_levels=[97.0],
                price_min=86,
                price_max=108,
            ),
        )
        ta_result = TAResult(
            symbol="TEST/USDT",
            per_tf={"1h": signal},
            trend_score=30,
            volume_score=30,
            volume_direction="BEARISH",
            volume_alignment_ratio=0.50,
            relative_volume=1.0,
            buy_pressure_pct=30,
            atr_primary=2.0,
            last_close=98.0,
            confluence_ratio=0.60,
        )
        scorer = MultiFactorScorer(ml_predictor=types.SimpleNamespace(is_ready=False))
        score = scorer.score_symbol(
            "TEST/USDT",
            ta_result,
            DerivativesSignal(),
            50.0,
            current_price=97.0,
        )
        self.assertEqual(score.verdict, "QUALIFIED_BEARISH")
        self.assertEqual(score.trade_plan.side, "SHORT")
        self.assertEqual(score.trade_plan.current_price, 97.0)

        score.volume_score = 39.0
        finalized = finalize_setup_score(score, None)
        self.assertTrue(finalized.actionable)
        self.assertEqual(finalized.setup_grade, "B")


class DirectionBalanceTests(unittest.TestCase):
    def test_minority_long_is_not_pushed_out_by_stronger_shorts(self):
        ranked = [types.SimpleNamespace(side="SHORT", rank=i) for i in range(8)]
        ranked += [types.SimpleNamespace(side="LONG", rank=i) for i in range(8, 11)]
        selected = ScannerCore._take_direction_balanced(
            ranked, 4, side_getter=lambda item: item.side
        )
        self.assertEqual(len(selected), 4)
        self.assertIn("LONG", {item.side for item in selected})
        self.assertIn("SHORT", {item.side for item in selected})

    def test_one_sided_market_is_not_forced_to_create_other_side(self):
        ranked = [types.SimpleNamespace(side="SHORT", rank=i) for i in range(8)]
        selected = ScannerCore._take_direction_balanced(
            ranked, 4, side_getter=lambda item: item.side
        )
        self.assertEqual(len(selected), 4)
        self.assertEqual({item.side for item in selected}, {"SHORT"})


class LiquidityTests(unittest.TestCase):
    def test_order_book_is_clustered_and_directional(self):
        book = {
            "bids": [[99.9, 30], [99.8, 25], [99.0, 5]],
            "asks": [[100.1, 4], [100.2, 4], [101.0, 3]],
        }
        result = analyze_order_book("TEST/USDT", book, depth_range_pct=0.03, cluster_width_bps=20)
        self.assertIsNotNone(result)
        self.assertGreater(result.imbalance, 0)
        self.assertEqual(result.dominant_cluster.side, "BID")


class RetestPlanTests(unittest.TestCase):
    def _signal(self) -> TimeframeSignal:
        return TimeframeSignal(
            timeframe="1h",
            close=102,
            ema20=99.2,
            ema50=97.5,
            vwap=99.0,
            ichimoku_kijun=98.8,
            donchian_breakout=1,
            breakout_level=99.4,
            volume_profile=VolumeProfileResult(
                poc_price=99.1,
                value_area_high=100.0,
                value_area_low=97.8,
                hvn_levels=[99.1, 95.0, 106.0, 110.0],
                lvn_levels=[101.0],
                price_min=90,
                price_max=112,
            ),
        )

    def test_entry_is_retest_zone_not_current_market_price(self):
        plan = build_smart_trade_plan("LONG", 102.0, 2.0, {"1h": self._signal()})
        self.assertIsNotNone(plan)
        self.assertLess(plan.entry, plan.current_price)
        self.assertLessEqual(plan.entry_high, plan.current_price + 0.06)
        self.assertEqual(plan.entry_status, "WAIT_RETEST")
        self.assertLess(plan.stop_loss, plan.entry_low)
        self.assertGreater(plan.take_profit_1, plan.entry_high)

    def test_short_entry_waits_for_bounce_retest(self):
        signal = TimeframeSignal(
            timeframe="1h",
            close=98,
            ema20=100.2,
            ema50=102.0,
            vwap=100.0,
            ichimoku_kijun=100.4,
            donchian_breakout=-1,
            breakout_level=99.8,
            volume_profile=VolumeProfileResult(
                poc_price=100.1,
                value_area_high=102.0,
                value_area_low=99.5,
                hvn_levels=[100.1, 104.0, 92.0, 88.0],
                lvn_levels=[97.0],
                price_min=86,
                price_max=108,
            ),
        )
        plan = build_smart_trade_plan("SHORT", 98.0, 2.0, {"1h": signal})
        self.assertIsNotNone(plan)
        self.assertGreater(plan.entry, plan.current_price)
        self.assertEqual(plan.entry_status, "WAIT_RETEST")
        self.assertGreater(plan.stop_loss, plan.entry_high)
        self.assertLess(plan.take_profit_1, plan.entry_low)

    def test_live_liquidity_enriches_entry_and_target(self):
        plan = build_smart_trade_plan("LONG", 102.0, 2.0, {"1h": self._signal()})
        original_entry = plan.entry
        book = {
            "bids": [[99.25, 80], [99.1, 50], [98.5, 5]],
            "asks": [[102.1, 5], [104.0, 70], [106.0, 20]],
        }
        liquidity = analyze_order_book("TEST/USDT", book, depth_range_pct=0.08, cluster_width_bps=20)
        enriched = enrich_trade_plan_with_liquidity(plan, liquidity)
        self.assertAlmostEqual(enriched.entry, original_entry)
        self.assertNotIn("persistent visible-depth wall", enriched.entry_basis)
        self.assertIsNotNone(enriched.liquidity_target)
        self.assertGreater(enriched.entry_score, 0)

    def test_only_persistent_visible_wall_can_adjust_entry_or_target(self):
        plan = build_smart_trade_plan("LONG", 102.0, 2.0, {"1h": self._signal()})
        book = {
            "bids": [[99.25, 80], [99.1, 50], [98.5, 5]],
            "asks": [[102.1, 5], [104.0, 70], [106.0, 20]],
        }
        liquidity = analyze_order_book(
            "TEST/USDT", book, depth_range_pct=0.08, cluster_width_bps=20
        )
        liquidity.persistence = {
            "bid": {"confirmed": True, "matching_observations": 3},
            "ask": {"confirmed": True, "matching_observations": 3},
        }
        enriched = enrich_trade_plan_with_liquidity(plan, liquidity)
        self.assertIn("persistent visible-depth wall", enriched.entry_basis)
        self.assertTrue(enriched.liquidity_persistence_confirmed)
        self.assertTrue(enriched.liquidity_price_adjustment_applied)
        self.assertEqual(enriched.liquidity_persistence_observations, 3)

    def test_actionable_setup_keeps_volume_as_main_factor(self):
        plan = build_smart_trade_plan("LONG", 102.0, 2.0, {"1h": self._signal()})
        score = ScoreResult(
            symbol="TEST/USDT",
            trend_score=78,
            volume_score=84,
            derivatives_score=55,
            sentiment_score=50,
            total_score=76,
            ml_probability=None,
            verdict="STRONG_BULLISH",
            trade_plan=plan,
            confluence_ratio=0.8,
            volume_direction="BULLISH",
            volume_alignment_ratio=0.8,
            relative_volume=1.7,
            buy_pressure_pct=82,
        )
        book = {
            "bids": [[101.95, 100], [98.5, 10]],
            "asks": [[102.05, 10], [104.2, 45], [106.0, 20]],
        }
        liquidity = analyze_order_book("TEST/USDT", book, depth_range_pct=0.08)
        finalized = finalize_setup_score(score, liquidity)
        self.assertGreaterEqual(finalized.setup_score, 68)
        self.assertTrue(finalized.actionable)
        self.assertEqual(finalized.setup_grade, "A")

    def test_real_taker_flow_can_block_proxy_volume_conflict(self):
        plan = build_smart_trade_plan("LONG", 102.0, 2.0, {"1h": self._signal()})
        score = ScoreResult(
            symbol="TEST/USDT",
            trend_score=82,
            volume_score=88,
            derivatives_score=55,
            sentiment_score=50,
            total_score=80,
            ml_probability=None,
            verdict="STRONG_BULLISH",
            trade_plan=plan,
            confluence_ratio=0.85,
            volume_direction="BULLISH",
            volume_alignment_ratio=0.85,
            relative_volume=1.9,
            buy_pressure_pct=86,
        )
        opposing_taker = types.SimpleNamespace(buy_pressure_pct=30.0, buy_sell_ratio=0.43)
        finalized = finalize_setup_score(score, None, opposing_taker)
        self.assertFalse(finalized.actionable)
        self.assertEqual(finalized.taker_buy_pressure_pct, 30.0)


class FundingAwareSetupTests(unittest.TestCase):
    @staticmethod
    def _plan(side: str) -> TradePlan:
        if side == "LONG":
            return TradePlan(
                side="LONG", entry=100.0, stop_loss=97.0,
                take_profit_1=104.5, take_profit_2=109.0,
                risk_reward_1=1.5, risk_reward_2=3.0, atr=1.0,
                current_price=101.0, entry_low=99.5, entry_high=100.5,
            )
        return TradePlan(
            side="SHORT", entry=100.0, stop_loss=103.0,
            take_profit_1=95.5, take_profit_2=91.0,
            risk_reward_1=1.5, risk_reward_2=3.0, atr=1.0,
            current_price=99.0, entry_low=99.5, entry_high=100.5,
        )

    @staticmethod
    def _score(side: str, now_ms: int) -> ScoreResult:
        return ScoreResult(
            symbol="T/USDT", trend_score=70 if side == "LONG" else 30,
            volume_score=80 if side == "LONG" else 20,
            derivatives_score=50, sentiment_score=50, total_score=75,
            ml_probability=None,
            verdict="STRONG_BULLISH" if side == "LONG" else "STRONG_BEARISH",
            trade_plan=FundingAwareSetupTests._plan(side),
            volume_direction="BULLISH" if side == "LONG" else "BEARISH",
            funding_rate=-0.01125,
            funding_rate_mean=-0.01125,
            funding_interval_hours=8.0,
            next_funding_time_ms=now_ms + 3_600_000,
            open_interest_change_pct=5.0,
        )

    def test_negative_extreme_funding_penalizes_short_and_improves_limit(self):
        now_ms = 1_700_000_000_000
        score = apply_funding_to_trade_plan(self._score("SHORT", now_ms), now_ms=now_ms)
        plan = score.trade_plan
        self.assertAlmostEqual(plan.funding_cost_pct, 2.25, places=6)
        self.assertGreater(plan.entry, 100.0)
        self.assertLess(plan.funding_adjusted_rr1, plan.risk_reward_1)
        self.assertLess(score.funding_score_adjustment, 0)
        self.assertEqual(score.funding_payer, "SHORT")

    def test_negative_extreme_funding_does_not_make_long_chase_price(self):
        now_ms = 1_700_000_000_000
        score = apply_funding_to_trade_plan(self._score("LONG", now_ms), now_ms=now_ms)
        plan = score.trade_plan
        self.assertAlmostEqual(plan.funding_cost_pct, -2.25, places=6)
        self.assertEqual(plan.entry, 100.0)
        self.assertGreater(plan.funding_adjusted_rr1, plan.risk_reward_1)
        self.assertEqual(score.funding_regime, "SHORT_CROWDED_SQUEEZE_CONFIRMED")

    def test_extreme_funding_can_reject_otherwise_valid_paying_side(self):
        score = self._score("SHORT", int(time.time() * 1000))
        score.confluence_ratio = 0.8
        score.volume_alignment_ratio = 0.8
        score.relative_volume = 1.8
        finalized = finalize_setup_score(score, None)
        self.assertFalse(finalized.actionable)
        self.assertLess(finalized.trade_plan.funding_adjusted_rr1, 1.0)


class NotificationOrderTests(unittest.IsolatedAsyncioTestCase):
    async def test_ntfy_is_opt_in_and_disabled_mode_never_sends(self):
        with patch.dict(
            "os.environ",
            {"NTFY_ENABLED": "false", "NTFY_TOPIC": "saved-old-topic"},
        ):
            notifier = NtfyNotifier()

        calls = []

        async def fake_send(*_args, **_kwargs):
            calls.append(True)
            return True

        notifier._send_text = fake_send
        cycle = types.SimpleNamespace(trade_setups=[], paper_events=[])
        self.assertFalse(notifier.enabled)
        self.assertTrue(await notifier.send_report(cycle))
        self.assertEqual(await notifier.send_setup_updates(cycle), 0)
        self.assertEqual(await notifier.send_paper_updates(cycle), 0)
        self.assertEqual(calls, [])

    async def test_explicit_topic_remains_an_intentional_test_opt_in(self):
        notifier = NtfyNotifier(topic="unit-test-topic")
        self.assertTrue(notifier.enabled)

    async def test_cycle_messages_are_sent_news_then_movers_then_setups(self):
        plan = RetestPlanTests()._signal()
        trade_plan = build_smart_trade_plan("LONG", 102.0, 2.0, {"1h": plan})
        score = ScoreResult(
            symbol="TEST/USDT",
            trend_score=75,
            volume_score=80,
            derivatives_score=50,
            sentiment_score=50,
            total_score=74,
            ml_probability=None,
            verdict="STRONG_BULLISH",
            trade_plan=trade_plan,
            setup_score=78,
            volume_direction="BULLISH",
            volume_alignment_ratio=0.8,
            relative_volume=1.6,
            buy_pressure_pct=80,
            setup_grade="A",
            actionable=True,
        )
        cycle = types.SimpleNamespace(
            market_news=MarketNewsDigest(),
            pump_movers=[],
            dump_movers=[],
            trade_setups=[score],
            symbols_scanned=25,
            symbols_failed=0,
            duration_seconds=1.0,
        )
        notifier = NtfyNotifier(topic="unit-test-topic")
        titles = []

        async def fake_send(_text, base_title, priority, tags):
            titles.append(base_title)
            return True

        notifier._send_text = fake_send
        await notifier.send_report(cycle)
        self.assertEqual(
            titles,
            [
                "1 • Tin tức thị trường",
                "2 • Coins đẩy / sập mạnh",
                "3 • TEST/USDT LONG • CHỜ ENTRY",
            ],
        )

        # Vòng 2 không được lặp setup vừa gửi ở báo cáo đầu.
        self.assertEqual(await notifier.send_setup_updates(cycle), 0)
        self.assertEqual(len(titles), 3)

        # Chỉ thay đổi đủ lớn mới phát một thông báo setup cập nhật.
        score.setup_score += 6
        self.assertEqual(await notifier.send_setup_updates(cycle), 1)
        self.assertEqual(len(titles), 4)
        self.assertTrue(titles[-1].startswith("Setup cập nhật • TEST/USDT LONG"))

        # Mất gate rồi xuất hiện lại được coi là một cơ hội mới.
        empty_cycle = types.SimpleNamespace(trade_setups=[])
        self.assertEqual(await notifier.send_setup_updates(empty_cycle), 0)
        self.assertEqual(await notifier.send_setup_updates(cycle), 1)
        self.assertTrue(titles[-1].startswith("Setup mới • TEST/USDT LONG"))

        paper_cycle = types.SimpleNamespace(paper_events=[{
            "paper_trade_id": "paper-1",
            "event_type": "ENTRY_FILLED",
            "event_time_ms": 1_700_000_000_000,
            "symbol": "TEST/USDT:USDT",
            "side": "LONG",
            "actual_entry_price": 100.0,
            "price": 100.0,
            "status": "OPEN",
            "net_r": -0.05,
        }])
        self.assertEqual(await notifier.send_paper_updates(paper_cycle), 1)
        self.assertIn("ENTRY ĐÃ KHỚP", titles[-1])
        # Gọi lại cùng event không được tạo push trùng.
        self.assertEqual(await notifier.send_paper_updates(paper_cycle), 0)


if __name__ == "__main__":
    unittest.main()
