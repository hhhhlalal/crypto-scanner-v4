"""
scanner/core.py
================
Bộ ĐIỀU PHỐI TRUNG TÂM (orchestrator) của toàn hệ thống. Một "chu kỳ quét"
(scan cycle) gồm các bước:

  1. Xác định vũ trụ coin (Top-N theo khối lượng, động hoặc danh sách chỉ định)
  2. Thu thập OHLCV + bulk ticker SONG SONG; cache theo thời điểm đóng nến.
  3. Tính chỉ báo kỹ thuật (CPU-bound, pandas_ta) — dàn trải qua một
     ThreadPoolExecutor để KHÔNG block event loop và tận dụng đa nhân CPU
     (đúng yêu cầu "Multi-threading / Asyncio TaskPool" của đề bài).
  4. Thu thập sentiment + vốn hóa đồng thời với market data.
  5. Chấm sơ bộ, chỉ enrich derivatives cho shortlist volume-first.
  6. Tách market movers và setup hạng A/B.
  7. Fetch order book/taker flow cho shortlist, chấm retest và scalp.

Mỗi bước đều fail-isolated: một symbol lỗi không làm crash toàn bộ chu kỳ.
"""
import asyncio
import copy
import hashlib
import os
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from config import (
    CONSENSUS,
    EXCHANGE,
    KRONOS_FEATURES,
    LEARNING,
    LIQUIDITY,
    MOVERS,
    RISK,
    SCALP,
    SCANNER,
    VOLUME_FLOW,
)
from data_collector import DataCollector, SymbolMarketData
from market.liquidity import analyze_order_book
from learning.economic_learning import EconomicSetupPredictor
from market.capitalization import MarketDataProvider
from predictor_model import (
    DerivativesSignal,
    MLTrendPredictor,
    MultiFactorScorer,
    ScoreResult,
    finalize_setup_score,
)
from scanner.scalp_refresh import refresh_shortlist
from learning.capture import paper_observer
from scoring.entry_direction import entry_rank
from scanner.scalp_engine import ScalpSignal, determine_tide, evaluate_scalp_signal, prepare_scalp, scalp_priority
from market.sentiment import MarketNewsDigest, SentimentAnalyzer
from market.technical import TAResult, analyze_symbol
from utils.logger import get_logger
from config.execution import EXECUTION
from config.performance import PERFORMANCE

log = get_logger("scanner_core")


def ta_signature(bundle):
    """Include closed-bar corrections, including repairs inside the window."""
    import numpy as np
    rows = []
    for timeframe, frame in sorted(bundle.ohlcv.items()):
        if frame is None or frame.empty:
            continue
        digest = hashlib.blake2b(digest_size=16)
        digest.update(np.ascontiguousarray(frame.index.asi8))
        digest.update(np.ascontiguousarray(frame.to_numpy(dtype="float64")))
        rows.append((timeframe, tuple(frame.columns), len(frame), digest.digest()))
    return tuple(rows)


@dataclass
class MarketMover:
    symbol: str
    direction: str                # "PUMP" | "DUMP"
    price_change_pct_24h: float
    quote_volume_24h: float
    relative_volume: float
    buy_pressure_pct: float
    volume_delta_ratio: float
    open_interest_change_pct: Optional[float] = None
    strength_score: float = 0.0


@dataclass
class ScanCycleResult:
    scores: Dict[str, ScoreResult] = field(default_factory=dict)
    top_bullish: List[ScoreResult] = field(default_factory=list)
    top_bearish: List[ScoreResult] = field(default_factory=list)
    scalp_signals: List[ScalpSignal] = field(default_factory=list)
    market_news: MarketNewsDigest = field(default_factory=MarketNewsDigest)
    pump_movers: List[MarketMover] = field(default_factory=list)
    dump_movers: List[MarketMover] = field(default_factory=list)
    trade_setups: List[ScoreResult] = field(default_factory=list)
    symbols_scanned: int = 0
    symbols_failed: int = 0
    duration_seconds: float = 0.0
    started_at: float = field(default_factory=time.time)
    as_of_ms: Optional[int] = None
    clock_skew_ms: Optional[int] = None
    learning_summary: Dict[str, object] = field(default_factory=dict)
    paper_board: Dict[str, object] = field(default_factory=dict)
    paper_events: List[Dict[str, object]] = field(default_factory=list)
    phase_ms: Dict[str, float] = field(default_factory=dict)
    rate_limit_pauses: Dict[str, int] = field(default_factory=dict)


class ScannerCore:
    def __init__(self, *, learning_config=LEARNING):
        self.collector = DataCollector(public_only=True)
        self.sentiment = SentimentAnalyzer()
        self.market_data = MarketDataProvider()
        self.scorer = MultiFactorScorer(
            ml_predictor=MLTrendPredictor(
                model_path=learning_config.active_model_path,
                expected_strategy_version=learning_config.strategy_version,
            )
        )
        self.economic_predictor = EconomicSetupPredictor(
            expected_strategy_version=learning_config.strategy_version,
        )
        self.learning = None
        if learning_config.enabled:
            try:
                from learning.pipeline import AdaptiveLearningCoordinator

                self.learning = AdaptiveLearningCoordinator(
                    self.scorer, config=learning_config, economic_predictor=self.economic_predictor
                )
            except Exception as e:  # recorder lỗi không được chặn scanner chính
                log.warning(f"Không khởi tạo được adaptive learning: {e}")
        # ThreadPoolExecutor riêng cho tính toán TA (CPU-bound), tách khỏi
        # event loop chính đang bận I/O (network requests).
        self._executor = ThreadPoolExecutor(
            max_workers=PERFORMANCE.ta_workers, thread_name_prefix="ta-worker"
        )

        # Cache dữ liệu chu kỳ quét GẦN NHẤT — cho phép các module khác
        # (vd market/news.py khi cascade theo tương quan BTC) TÁI SỬ DỤNG
        # dữ liệu 1h đã fetch thay vì gọi mạng lại, đúng tinh thần "chọn
        # lọc dựa trên dữ liệu đang có thay vì quét thêm".
        self.last_universe: Dict[str, SymbolMarketData] = {}
        self.last_ta_by_symbol: Dict[str, TAResult] = {}
        self._ta_cache: Dict[str, tuple] = {}

        # SAFE-004: Tích hợp AIBrain (lazy init, fail-open)
        self.ai_brain = None
        if os.getenv("AI_BRAIN_ENABLED", "true").lower() == "true":
            try:
                from ai.brain import AIBrain
                self.ai_brain = AIBrain(auto_subscribe=False)
            except Exception as e:
                log.warning(f"Không khởi tạo được AIBrain: {e}")

    async def close(self) -> None:
        router_task = getattr(self, '_router_observation_task', None)
        if router_task is not None:
            router_task.cancel()
            await asyncio.gather(router_task, return_exceptions=True)
        router_writer = getattr(self, '_router_capture_task', None)
        if router_writer is not None:
            await asyncio.gather(router_writer, return_exceptions=True)
        flow_task = getattr(self, '_scalp_flow_task', None)
        if flow_task is not None:
            flow_task.cancel()
            await asyncio.gather(flow_task, return_exceptions=True)
        shadow = getattr(self, '_shadow_review', None)
        if shadow is not None:
            await shadow.close()
        await self.collector.close()
        await self.sentiment.close()
        await self.market_data.close()
        self._executor.shutdown(wait=False)
        close_learning = getattr(self.learning, "close", None)
        if callable(close_learning):
            # R8: kết nối đang dùng ở luồng khác được đóng khi transaction của nó xong.
            close_learning()

    def _schedule_router_shadow(self, ta_by_symbol, universe, *, record_learning=True):
        from config.router import ROUTER
        if not ROUTER.enabled or ROUTER.mode != 'shadow' or not record_learning or self.learning is None:
            return
        previous = getattr(self, '_router_observation_task', None)
        writer = getattr(self, '_router_capture_task', None)
        if any(task is not None and not task.done() for task in (previous, writer)):
            return
        from learning.capture.market_producers import select_observation_symbols
        symbols = select_observation_symbols(ta_by_symbol, universe, limit=ROUTER.max_symbols)
        bundles = {symbol: copy.deepcopy(universe[symbol]) for symbol in symbols}
        features = {symbol: copy.deepcopy(ta_by_symbol[symbol]) for symbol in symbols}

        async def observe():
            try:
                from learning.capture.market_router import ShadowRecorder, observe_market, prepare_evidence_cells, route
                cutoff = await self.collector.get_server_time_ms()
                fine, flows = await asyncio.gather(
                    asyncio.gather(*(self.collector.fetch_fine_timeframes(symbol, ['5m'], as_of_ms=cutoff)
                                     for symbol in symbols)),
                    self.collector.fetch_taker_volume_flows(symbols))
                received = int(time.time()*1000)
                signal_ms = await self.collector.get_server_time_ms()
                observations = []
                for symbol, history in zip(symbols, fine):
                    bundles[symbol].ohlcv.update(history)
                    flow = flows.get(symbol)
                    payload = None if flow is None else {
                        'source': 'exchange_taker', 'window_end_ms': flow.window_end_ms,
                        'observed_at_ms': received, 'imbalance': flow.taker_imbalance_ratio}
                    observations.extend(observe_market(symbol, bundles[symbol], features[symbol], signal_ms,
                        flow=payload, exchange=EXCHANGE.exchange_id, config=ROUTER))
                def capture():
                    recorder = getattr(self, '_router_shadow_recorder', None)
                    if recorder is None:
                        recorder = self._router_shadow_recorder = ShadowRecorder(self.learning.store, config=ROUTER)
                    decision = route(observations, prepare_evidence_cells([]), config=ROUTER)
                    return recorder.capture(observations, decision, source='prospective_capture')
                # Recording is separate from the execution worker's executor.
                writer = self._router_capture_task = asyncio.create_task(asyncio.to_thread(capture))
                self._router_shadow_status = await asyncio.shield(writer)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._router_shadow_status = {'status': 'capture_failed', 'reason': type(exc).__name__}
                log.warning('Market router shadow capture failed: %s', type(exc).__name__)
        self._router_observation_task = asyncio.create_task(observe())

    def paper_board(self) -> Dict[str, object]:
        """Đọc nhanh bảng paper hiện tại, kể cả trước chu kỳ quét đầu tiên."""
        if self.learning is None:
            return {"enabled": False}
        try:
            return self.learning.paper_tracker.active_board(
                universe=self.last_universe or None
            )
        except Exception as e:  # bảng lỗi không được làm scanner ngừng chạy
            log.warning(f"Không đọc được Paper Position Board: {e}")
            return {"enabled": True, "error": str(e)}

    async def _audit_new_paper_fills(self) -> Dict[str, object]:
        """Chụp order book nhẹ sau fill-confirmation, chỉ để audit execution."""
        if self.learning is None:
            return {"enabled": False, "requested": 0, "audited": 0}
        requests = await asyncio.to_thread(
            self.learning.paper_tracker.pending_fill_execution_audits
        )
        if not requests:
            return {"enabled": True, "requested": 0, "audited": 0, "audit_only": True}
        symbols = list(dict.fromkeys(str(item["symbol"]) for item in requests))
        books = await self.collector.fetch_order_books(
            symbols, limit=LIQUIDITY.order_book_limit
        )
        liquidity_by_symbol = {
            symbol: liquidity
            for symbol, book in books.items()
            if (liquidity := analyze_order_book(symbol, book)) is not None
        }
        return await asyncio.to_thread(
            self.learning.paper_tracker.record_fill_execution_audits,
            requests,
            liquidity_by_symbol,
        )

    # ------------------------------------------------------------------
    async def _compute_ta_pool(self, universe: Dict[str, SymbolMarketData]) -> Dict[str, TAResult]:
        """Tính TA cho series đổi nến; tái dùng kết quả còn nguyên signature."""
        loop = asyncio.get_running_loop()

        def _job(symbol: str, bundle: SymbolMarketData) -> TAResult:
            return analyze_symbol(symbol, bundle.ohlcv)

        ready: Dict[str, TAResult] = {}
        signatures = await asyncio.to_thread(
            lambda: {s: ta_signature(b) for s, b in universe.items() if b.is_valid})
        jobs = []
        job_symbols: List[str] = []
        for symbol, bundle in universe.items():
            if not bundle.is_valid:
                continue
            signature = signatures[symbol]
            cached = self._ta_cache.get(symbol)
            if cached and cached[0] == signature:
                ready[symbol] = cached[1]
                continue
            jobs.append(loop.run_in_executor(self._executor, _job, symbol, bundle))
            job_symbols.append(symbol)

        if jobs:
            computed = await asyncio.gather(*jobs)
            for symbol, ta_result in zip(job_symbols, computed):
                signature = signatures[symbol]
                self._ta_cache[symbol] = (signature, ta_result)
                ready[symbol] = ta_result

        # Universe động có thể đổi; không giữ TA vô hạn cho coin đã rời danh sách.
        active = set(universe)
        self._ta_cache = {symbol: item for symbol, item in self._ta_cache.items() if symbol in active}
        reused = len(ready) - len(jobs)
        self._paper_ta = dict(reused=reused, total=len(ready))
        if reused:
            log.info(f"TA cache: tái sử dụng {reused}/{len(ready)} coin chưa có nến đóng mới")
        return ready

    # ------------------------------------------------------------------
    async def _run_scalp_pass(
        self,
        ta_by_symbol: Dict[str, TAResult],
        universe: Dict[str, SymbolMarketData],
        *,
        as_of_ms: Optional[int] = None,
    ) -> List[ScalpSignal]:
        """
        VÒNG QUÉT THỨ 2 — chỉ chạy cho coin đã có "con nước" (tide) rõ ràng
        từ dữ liệu 1h ĐÃ CÓ SẴN (không tính lại), đúng tinh thần Triple
        Screen: chỉ tìm thời điểm vào lệnh SAU KHI đã xác định xu hướng lớn
        đáng tin. Giới hạn số coin fetch thêm 1m/5m (SCALP.max_tide_candidates)
        để không tốn rate-limit vô ích khi vũ trụ coin đã mở rộng lên hàng trăm.
        """
        self.last_scalp_ranked_out = []
        self.last_scalp_funnel = funnel = Counter()
        sides = {}
        if not SCALP.enabled:
            return []

        # Lọc coin có tide rõ ràng, ưu tiên những coin có trend_sub_score
        # lệch xa mốc 50 nhất (con nước "mạnh" nhất) khi cần cắt bớt số lượng.
        candidates: List[tuple] = []
        for symbol, ta_result in ta_by_symbol.items():
            tide = determine_tide(ta_result)
            if tide is None:
                funnel["no_tide"] += 1
                continue
            sides[symbol] = {"BULLISH": "LONG", "BEARISH": "SHORT"}.get(tide, "unknown")
            funnel[sides[symbol]+".tide"] += 1
            sig_1h = ta_result.per_tf.get(SCALP.tide_timeframe)
            strength = abs(sig_1h.trend_sub_score - 50.0) if sig_1h else 0.0
            candidates.append((strength, symbol, ta_result))

        candidates.sort(key=lambda x: x[0], reverse=True)
        candidates = candidates[: SCALP.max_tide_candidates]

        if not candidates:
            return []

        # Optional research feed: one bounded background batch, never awaited by
        # matching or this scan. Only observations known BEFORE a later signal
        # may enter its frozen research snapshot.
        task = getattr(self, '_scalp_flow_task', None)
        if os.getenv('SCALP_RESEARCH_TAKER_FLOW', 'false').lower() == 'true' and (task is None or task.done()):
            async def collect_flow():
                try:
                    flows = await self.collector.fetch_taker_volume_flows([s for _,s,_ in candidates])
                    observed = int(time.time()*1000)
                    self._scalp_flow_snapshots = {symbol: {'source':'exchange_taker',
                        'window_end_ms':flow.window_end_ms, 'observed_at_ms':observed,
                        'imbalance':flow.taker_imbalance_ratio}
                        for symbol,flow in flows.items() if flow is not None and flow.quality == 'complete_closed_intervals'}
                except Exception as exc:
                    log.debug('Scalp research flow unavailable: {}', type(exc).__name__)
            self._scalp_flow_task = asyncio.create_task(collect_flow())

        log.info(f"Scalp pass: {len(candidates)} coin có con nước rõ ràng, đang fetch thêm 1m/5m...")

        async def _one(symbol: str, ta_result: TAResult) -> Optional[ScalpSignal]:
            try:
                side = sides[symbol]
                funnel[side+".scanned"] += 1
                fine = await self.collector.fetch_fine_timeframes(
                    symbol, SCALP.fine_timeframes, as_of_ms=as_of_ms
                )
                bundle = universe.get(symbol)
                if bundle is not None:
                    bundle.ohlcv.update(fine)
                # Tái dùng dữ liệu 1h ĐÃ CÓ SẴN từ vòng quét chính (không fetch lại)
                ohlcv_by_tf = dict(fine)
                if bundle and SCALP.tide_timeframe in bundle.ohlcv:
                    ohlcv_by_tf[SCALP.tide_timeframe] = bundle.ohlcv[SCALP.tide_timeframe]
                signal = evaluate_scalp_signal(symbol, ta_result, ohlcv_by_tf)
                if signal is None:
                    funnel[side+".no_signal"] += 1
                elif not signal.ripple_confirmed:
                    funnel[side+".no_ripple"] += 1
                else:
                    funnel[side+".confirmed"] += 1
                    prepare_scalp(signal, fine.get("5m"), bundle, as_of_ms)
                    evidence = getattr(signal, "entry_evidence", None)
                    if evidence:
                        if not evidence.get("feasible"):
                            funnel[side+".infeasible"] += 1
                        if evidence.get("reclaim"):
                            funnel[side+".reclaimed"] += 1
                if signal is not None and as_of_ms is not None:
                    signal.data_as_of_ms = int(as_of_ms)
                return signal
            except Exception as e:  # noqa: BLE001
                funnel[side+".error"] += 1
                log.debug(f"[{symbol}] Lỗi scalp pass: {e}")
                return None

        results = await asyncio.gather(*[_one(sym, ta) for _, sym, ta in candidates])
        signals = [s for s in results if s is not None]

        # Ưu tiên tín hiệu đã xác nhận đủ cả 3 màn hình (ripple_confirmed=True)
        # và có nhiều khung Wave đồng thuận hơn lên đầu danh sách.
        signals.sort(key=scalp_priority, reverse=True)
        # P0.7: giữ lại tín hiệu bị cắt khỏi top N cùng thứ hạng, để nhật ký
        # quyết định ghi được cả cơ hội không được đăng ký.
        keep = SCALP.top_signals_count
        self.last_scalp_ranked_out = [(rank, len(signals), sig)
                                      for rank, sig in enumerate(signals, 1) if rank > keep]
        return signals[:keep]

    # ------------------------------------------------------------------
    @staticmethod
    def _build_movers(
        universe: Dict[str, SymbolMarketData], ta_by_symbol: Dict[str, TAResult]
    ) -> tuple:
        """Tách coin đang được đẩy/sập thật: giá phải đi cùng dòng volume."""
        pumps: List[MarketMover] = []
        dumps: List[MarketMover] = []
        for symbol, bundle in universe.items():
            ta_result = ta_by_symbol.get(symbol)
            change = bundle.price_change_pct_24h
            if ta_result is None or change is None:
                continue
            try:
                change = float(change)
                quote_volume = float(bundle.quote_volume_24h or 0.0)
            except (TypeError, ValueError):
                continue

            rvol = ta_result.relative_volume
            delta = ta_result.volume_delta_ratio
            pressure = ta_result.buy_pressure_pct
            direction_aligned = (change > 0 and delta > 0.05) or (change < 0 and delta < -0.05)
            unusually_fast = abs(change) >= MOVERS.min_price_change_24h_pct * 1.8
            if abs(change) < MOVERS.min_price_change_24h_pct:
                continue
            if not direction_aligned and not unusually_fast:
                continue
            if rvol < MOVERS.min_relative_volume and not unusually_fast:
                continue

            strength = min(
                100.0,
                abs(change) * 4.0
                + min(rvol, 3.0) * 12.0
                + abs(delta) * 25.0,
            )
            mover = MarketMover(
                symbol=symbol,
                direction="PUMP" if change > 0 else "DUMP",
                price_change_pct_24h=change,
                quote_volume_24h=quote_volume,
                relative_volume=rvol,
                buy_pressure_pct=pressure,
                volume_delta_ratio=delta,
                open_interest_change_pct=bundle.open_interest_change_pct,
                strength_score=strength,
            )
            (pumps if change > 0 else dumps).append(mover)

        pumps.sort(key=lambda x: x.strength_score, reverse=True)
        dumps.sort(key=lambda x: x.strength_score, reverse=True)
        return pumps[: MOVERS.max_per_side], dumps[: MOVERS.max_per_side]

    # ------------------------------------------------------------------
    @staticmethod
    def _take_direction_balanced(items: List, limit: int, side_getter) -> List:
        """Giới hạn danh sách nhưng giữ chỗ cho cả LONG và SHORT nếu có.

        ``items`` phải được xếp hạng chất lượng trước. Hàm chỉ bảo vệ phía
        thiểu số khỏi bị cap toàn cục loại sạch; không thêm item và không
        hạ bất kỳ gate chất lượng nào.
        """
        ranked = list(items)
        if limit <= 0:
            return []
        if len(ranked) <= limit or limit < 2 or SCANNER.direction_reserve_ratio <= 0:
            return ranked[:limit]

        long_indices = [i for i, item in enumerate(ranked) if side_getter(item) == "LONG"]
        short_indices = [i for i, item in enumerate(ranked) if side_getter(item) == "SHORT"]
        if not long_indices or not short_indices:
            return ranked[:limit]

        reserve = max(1, int(limit * SCANNER.direction_reserve_ratio))
        reserve = min(reserve, limit // 2)
        selected_indices = set(long_indices[:reserve] + short_indices[:reserve])
        for index in range(len(ranked)):
            if len(selected_indices) >= limit:
                break
            selected_indices.add(index)
        return [ranked[index] for index in sorted(selected_indices)]

    # ------------------------------------------------------------------
    async def _finalize_trade_setups(self, scores: Dict[str, ScoreResult], *, record_learning=True) -> List[ScoreResult]:
        """Shortlist trước, sau đó mới fetch depth live và chấm setup cuối."""
        candidates = [
            score for score in scores.values()
            if score.trade_plan is not None
            and score.verdict in {
                "STRONG_BULLISH",
                "QUALIFIED_BULLISH",
                "STRONG_BEARISH",
                "QUALIFIED_BEARISH",
            }
        ]
        candidates.sort(
            key=lambda s: (
                s.volume_score if s.trade_plan and s.trade_plan.side == "LONG" else 100.0 - s.volume_score,
                abs(s.total_score - 50.0),
            ),
            reverse=True,
        )
        self.last_book_funnel = book_funnel = Counter()
        if record_learning and paper_observer.enabled():
            for rank, score in enumerate(candidates, 1):
                score._paper_book_rank = rank
        eligible_before_cap = len(candidates)
        eligible_long = sum(score.trade_plan.side == "LONG" for score in candidates)
        eligible_short = sum(score.trade_plan.side == "SHORT" for score in candidates)
        candidates = self._take_direction_balanced(
            candidates,
            LIQUIDITY.max_candidates,
            side_getter=lambda score: score.trade_plan.side,
        )
        if not candidates:
            log.info("Setup funnel: 0 coin qua gate Total/volume/trend/confluence")
            return []

        symbols = [score.symbol for score in candidates]
        books, taker_flows = await asyncio.gather(
            self.collector.fetch_order_books(symbols, limit=LIQUIDITY.order_book_limit),
            self.collector.fetch_taker_volume_flows(symbols),
        )
        finalized: List[ScoreResult] = []
        for score in candidates:
            liquidity = analyze_order_book(score.symbol, books[score.symbol]) if score.symbol in books else None
            if record_learning and liquidity is not None and self.learning is not None:
                try:
                    liquidity.persistence = await asyncio.to_thread(self.learning.store.record_liquidity_snapshot,
                        EXCHANGE.exchange_id,
                        liquidity,
                        min_observations=LIQUIDITY.persistence_min_observations,
                        tolerance_bps=LIQUIDITY.persistence_tolerance_bps,
                        max_age_seconds=LIQUIDITY.persistence_max_age_seconds,
                    )
                except Exception as exc:  # persistence lỗi chỉ vô hiệu hóa price influence
                    log.debug(f"[{score.symbol}] Không lưu được liquidity snapshot: {exc}")
            finalized_score = finalize_setup_score(score, liquidity, taker_flows.get(score.symbol))
            finalized_score = await asyncio.to_thread(self.economic_predictor.annotate, finalized_score)
            finalized_score.feedback_eligible = True
            if finalized_score.actionable:
                finalized.append(finalized_score)
                book_funnel[score.trade_plan.side+".actionable"] += 1
            else:
                reasons = getattr(finalized_score, "setup_rejection_reasons", None) or ["other"]
                book_funnel[score.trade_plan.side+"."+str(reasons[0])] += 1

        finalized.sort(key=entry_rank, reverse=True)
        if record_learning and paper_observer.enabled():
            for rank, score in enumerate(finalized, 1):
                score._paper_rank = rank
        selected = self._take_direction_balanced(
            finalized,
            LIQUIDITY.top_setups_count,
            side_getter=lambda score: score.trade_plan.side,
        )
        grade_a = sum(score.setup_grade == "A" for score in selected)
        selected_symbols = {score.symbol for score in selected}
        for score in finalized:
            if score.symbol not in selected_symbols:
                score.setup_rejection_reasons = ["top_setups_cap"]
        
        # Shadow review records observations; opt-in veto can only remove setups.
        if getattr(self, "ai_brain", None) is not None and selected:
            from ai.scanner_review import candidate_board, review_setup
            candidates = tuple((s.symbol, s.trade_plan.side) for s in selected)
            portfolio = getattr(getattr(self.learning, "paper_tracker", None), "portfolio", None)

            def review_board():
                return candidate_board(self.paper_board(), portfolio, candidates,
                                       EXCHANGE.exchange_id, int(time.time() * 1000))
            mode = os.getenv("AI_REVIEW_MODE", "shadow").lower()
            if mode == 'shadow':
                from ai.shadow_review import ShadowReviewWorker
                if getattr(self, '_shadow_review', None) is None:
                    self._shadow_review = ShadowReviewWorker()
                self._shadow_review.submit(self.ai_brain, selected, review_board,
                    self.learning.store if self.learning is not None and record_learning else None)
            else:
                # Veto is a synchronous safety decision; invalid modes fail closed too.
                board = await asyncio.to_thread(review_board)
                audits = await asyncio.gather(*(review_setup(self.ai_brain, score, board, mode=mode)
                                               for score in selected))
                if self.learning is not None and record_learning:
                    import json
                    try:
                        await asyncio.to_thread(self.learning.store.set_metadata, 'ai_scanner_review_v1',
                            json.dumps({score.symbol: audit for score, audit in zip(selected, audits)}, allow_nan=False))
                    except Exception as exc:
                        log.warning(f"Cannot persist AI review: {exc}")
                selected = [score for score in selected if score.actionable]
        grade_a = sum(score.setup_grade == "A" for score in selected)
        grade_b = sum(score.setup_grade == "B" for score in selected)
        selected_long = sum(score.trade_plan.side == "LONG" for score in selected)
        selected_short = sum(score.trade_plan.side == "SHORT" for score in selected)
        log.info(
            f"Setup funnel: {eligible_before_cap} ứng viên sơ bộ "
            f"(LONG={eligible_long}, SHORT={eligible_short}) -> "
            f"{len(candidates)} kiểm tra order book/taker -> "
            f"{len(selected)} hợp lệ (LONG={selected_long}, SHORT={selected_short}, "
            f"A={grade_a}, B={grade_b})"
        )
        return selected

    @staticmethod
    def _select_derivatives_candidates(scores: Dict[str, ScoreResult]) -> List[str]:
        """Giữ coin gần/đã qua gate để enrich phái sinh thay vì gọi toàn sàn."""
        candidates = []
        # Derivatives chiếm 15%; biên 8 điểm đủ phủ trường hợp score phái
        # sinh đi từ trung lập 50 tới một cực trị, kể cả trước/sau ML blend.
        margin = 8.0
        for score in scores.values():
            direction = score.volume_direction
            common_ok = (
                score.confluence_ratio >= CONSENSUS.qualified_min_confluence_ratio
                and score.volume_alignment_ratio
                >= VOLUME_FLOW.qualified_min_timeframe_alignment
                and score.relative_volume >= VOLUME_FLOW.qualified_min_relative_volume
            )
            long_ok = (
                direction == "BULLISH"
                and score.volume_score >= VOLUME_FLOW.qualified_bullish_score_threshold
                and score.trend_score >= RISK.qualified_bullish_trend
                and score.total_score >= RISK.qualified_bullish_threshold - margin
            )
            short_ok = (
                direction == "BEARISH"
                and score.volume_score <= VOLUME_FLOW.qualified_bearish_score_threshold
                and score.trend_score <= RISK.qualified_bearish_trend
                and score.total_score <= RISK.qualified_bearish_threshold + margin
            )
            if not common_ok or not (long_ok or short_ok):
                continue
            volume_strength = (
                score.volume_score if long_ok else 100.0 - score.volume_score
            )
            candidates.append(
                (
                    score.trade_plan is not None,
                    volume_strength,
                    abs(score.total_score - 50.0),
                    float(score.quote_volume_24h or 0.0),
                    "LONG" if long_ok else "SHORT",
                    score.symbol,
                )
            )
        candidates.sort(reverse=True)
        candidates = ScannerCore._take_direction_balanced(
            candidates,
            SCANNER.derivatives_max_candidates,
            side_getter=lambda row: row[-2],
        )
        return [row[-1] for row in candidates]

    # ------------------------------------------------------------------
    async def run_cycle(self, symbols: Optional[List[str]] = None, *, record_learning=True) -> ScanCycleResult:
        cycle_start = last_phase = time.perf_counter()
        result = ScanCycleResult()
        pauses = getattr(getattr(self.collector, "_limiter", None), "pause_counts", {})
        pauses = pauses if isinstance(pauses, dict) else {}
        before = pauses.copy()
        wait_before = getattr(getattr(self.collector, "_limiter", None), "wait_ms", 0)
        self._paper_phases, self._paper_ta = {}, None
        self.last_book_funnel = self.last_scalp_funnel = {}
        wave_before, wave_after, mirror_before, mirror_after = {}, {}, {}, {}
        clock_sample = None

        def gate_counts(field="wave_gate"):
            return dict(Counter(getattr(s, field, "") or "unknown" for s in result.scores.values()))

        def phase(name):
            nonlocal last_phase
            end = time.perf_counter()
            result.phase_ms[name] = round((end-last_phase)*1000, 3)
            last_phase = end

        def finish():
            phase("finalize")
            result.duration_seconds = last_phase - cycle_start
            result.rate_limit_pauses = {k: v-before.get(k, 0) for k, v in pauses.items()
                                        if v > before.get(k, 0)}
            if record_learning and paper_observer.measure():
                paper_observer.cycle(result, self, wait_before)
            paper = result.learning_summary.get("paper_tracker") or {}
            update = paper.get("update") or {}
            recovery = paper.get("recovery") or {}
            warnings = (paper.get("registration") or {}).get("shadow_health_blocks")
            if warnings:
                log.warning("WAVE shadow health blocks={}", warnings)
            if wave_after:
                from scoring.wave_direction import first_empty
                log.info("WAVE first_empty={} mirror_before={} mirror_after={}",
                         {side: first_empty(wave_after, side) for side in ("LONG", "SHORT")},
                         mirror_before, mirror_after)
            log.info("Cutoff={} phase_ms={} limiter_pauses={} gaps={} deferred_tail={} "
                     "repair_requests={} repair_results={} gap_detail={} server_time_sample={} "
                     "registered_bar_status={} wave_before={} wave_after={} books={} scalp={}",
                     result.as_of_ms, result.phase_ms, result.rate_limit_pauses, update.get("data_gap"),
                     update.get("deferred_tail"), recovery.get("requested"), recovery.get("results"),
                     update.get("gap_detail"), clock_sample,
                     (paper.get("registration") or {}).get("registered_bar_status"),
                     wave_before, wave_after, dict(self.last_book_funnel), dict(self.last_scalp_funnel))

        if EXECUTION.trading_mode == "SCALP_ONLY":
            focused = symbols or await self.collector.get_top_n_usdt_pairs(EXECUTION.max_scalp_symbols)
            focused = list(dict.fromkeys(focused))[:EXECUTION.max_scalp_symbols]
            result.as_of_ms = await self.collector.get_server_time_ms()
            clock_sample = getattr(self.collector, "_server_time_sample", None)
            phase("universe")
            universe = await self.collector.fetch_universe(focused, include_derivatives=False, as_of_ms=result.as_of_ms)
            phase("collect")
            ta = await self._compute_ta_pool(universe)
            self.last_universe, self.last_ta_by_symbol = universe, ta
            phase("ta")
            result.scalp_signals = await self._run_scalp_pass(ta, universe, as_of_ms=result.as_of_ms)
            phase("scalp")
            result.symbols_scanned = len(ta)
            if record_learning and self.learning is not None:
                from learning.capture.market_observations import capture_observations_safely
                await asyncio.to_thread(capture_observations_safely, self.learning.store, ta)
                phase("capture")
                result.scalp_signals, fresh_ta, fresh_bundles, refresh = await refresh_shortlist(
                    self.collector, result.scalp_signals, ta, universe)
                phase("scalp_refresh")
                registration = await asyncio.to_thread(self.learning.paper_tracker.register_scalp_setups,
                    exchange=EXCHANGE.exchange_id, scalp_signals=result.scalp_signals, ta_by_symbol=fresh_ta,
                    universe=fresh_bundles, flow_snapshots=getattr(self, '_scalp_flow_snapshots', {}),
                    ranked_out=getattr(self, 'last_scalp_ranked_out', []))
                result.learning_summary = {"scalp_registration": registration, "scalp_refresh": refresh}
                result.paper_events = registration.get("new_setups", [])
                result.paper_board = await asyncio.to_thread(self.learning.paper_tracker.active_board)
            phase("learning")
            self._schedule_router_shadow(ta, universe, record_learning=record_learning)
            finish()
            return result

        # 1. Vũ trụ coin
        if symbols is None:
            symbols = await self.collector.get_top_n_usdt_pairs(SCANNER.top_n_symbols)
        result.as_of_ms = await self.collector.get_server_time_ms()
        result.clock_skew_ms = self.collector.clock_skew_ms
        clock_sample = getattr(self.collector, "_server_time_sample", None)
        log.info(f"Bắt đầu chu kỳ quét cho {len(symbols)} symbol")

        phase("universe")
        # 2. Market data, sentiment và OHLCV chạy đồng thời. Vòng đầu chỉ
        # lấy OHLCV + bulk ticker; derivatives được trì hoãn tới shortlist.
        base_currencies = sorted({s.split("/")[0] for s in symbols})
        universe, sentiment_by_base, market_by_base = await asyncio.gather(
            self.collector.fetch_universe(
                symbols,
                include_derivatives=False,
                as_of_ms=result.as_of_ms,
            ),
            self.sentiment.bulk_sentiment(base_currencies),
            self.market_data.bulk_market_data(base_currencies),
        )
        result.market_news = self.sentiment.market_news_digest()

        phase("collect")
        # 3. Tính TA song song (CPU-bound); cache bỏ qua coin chưa có nến đóng mới.
        ta_by_symbol = await self._compute_ta_pool(universe)

        phase("ta")
        kronos = None
        if KRONOS_FEATURES.enabled:
            from learning.features.kronos import kronos_features_for, shared_forecaster

            kronos = shared_forecaster()
            kronos.begin_cycle(KRONOS_FEATURES.live_max_new_per_cycle)

        def _score_one(symbol: str) -> ScoreResult:
            bundle = universe[symbol]
            ta_result = ta_by_symbol[symbol]
            extra_features = None
            if kronos is not None:
                extra_features = kronos_features_for(
                    bundle.ohlcv,
                    int(result.as_of_ms or ta_result.as_of_ms),
                    symbol=symbol,
                    forecaster=kronos,
                )
            base = symbol.split("/")[0]
            deriv = DerivativesSignal(
                funding_rate=bundle.funding_rate,
                funding_rate_previous=bundle.funding_rate_previous,
                funding_rate_mean=bundle.funding_rate_mean,
                funding_interval_hours=bundle.funding_interval_hours,
                next_funding_time_ms=bundle.next_funding_time_ms,
                funding_cap_rate=bundle.funding_cap_rate,
                funding_floor_rate=bundle.funding_floor_rate,
                mark_price=bundle.mark_price,
                index_price=bundle.index_price,
                mark_index_basis_pct=bundle.mark_index_basis_pct,
                open_interest_change_pct=bundle.open_interest_change_pct,
                long_short_ratio=bundle.long_short_ratio,
            )
            sentiment_summary = sentiment_by_base.get(base)
            sentiment_score = sentiment_summary.score_0_100 if sentiment_summary else 50.0
            catalyst_tags = sentiment_summary.catalyst_tags if sentiment_summary else []
            return self.scorer.score_symbol(
                symbol,
                ta_result,
                deriv,
                sentiment_score,
                catalyst_tags=catalyst_tags,
                market_info=market_by_base.get(base),
                price_change_pct_24h=bundle.price_change_pct_24h,
                quote_volume_24h=bundle.quote_volume_24h,
                current_price=bundle.last_price,
                extra_features=extra_features,
            )

        # 4. Chấm sơ bộ với derivatives trung lập để tìm đúng nhóm đáng enrich.
        scoring_jobs = []
        scoring_symbols: List[str] = []
        for symbol in symbols:
            bundle = universe.get(symbol)
            ta_result = ta_by_symbol.get(symbol)
            if bundle is None or ta_result is None or not ta_result.per_tf:
                result.symbols_failed += 1
                continue
            scoring_jobs.append(asyncio.to_thread(_score_one, symbol))
            scoring_symbols.append(symbol)

        if scoring_jobs:
            scored = await asyncio.gather(*scoring_jobs, return_exceptions=True)
            for symbol, outcome in zip(scoring_symbols, scored):
                if isinstance(outcome, Exception):
                    log.error(f"[{symbol}] Lỗi khi chấm điểm: {outcome}")
                    result.symbols_failed += 1
                else:
                    result.scores[symbol] = outcome
                    result.symbols_scanned += 1

        wave_before = gate_counts()
        mirror_before = gate_counts("shadow_wave_gate")
        phase("score")
        # 5. Chỉ nhóm gần/đã qua gate mới tải funding, OI và long/short;
        # sau đó chấm lại đúng những coin này bằng dữ liệu đã enrich.
        derivative_symbols = self._select_derivatives_candidates(result.scores)
        if derivative_symbols:
            try:
                derivative_data = await self.collector.fetch_derivatives(derivative_symbols)
                for symbol, payload in derivative_data.items():
                    bundle = universe.get(symbol)
                    if bundle is None:
                        continue
                    bundle.funding_rate = payload.get("funding_rate")
                    bundle.funding_rate_previous = payload.get("funding_rate_previous")
                    bundle.funding_rate_mean = payload.get("funding_rate_mean")
                    bundle.funding_interval_hours = payload.get("funding_interval_hours")
                    bundle.next_funding_time_ms = payload.get("next_funding_time_ms")
                    bundle.funding_cap_rate = payload.get("funding_cap_rate")
                    bundle.funding_floor_rate = payload.get("funding_floor_rate")
                    bundle.mark_price = payload.get("mark_price")
                    bundle.mark_price_source_ms = payload.get("funding_rate_source_ms")
                    bundle.index_price = payload.get("index_price")
                    bundle.mark_index_basis_pct = payload.get("mark_index_basis_pct")
                    bundle.funding_history = list(payload.get("funding_history") or [])
                    bundle.open_interest = payload.get("open_interest")
                    bundle.open_interest_change_pct = payload.get("open_interest_change_pct")
                    bundle.long_short_ratio = payload.get("long_short_ratio")
                
                # Re-score concurrently
                rescore_jobs = [asyncio.to_thread(_score_one, symbol) for symbol in derivative_data.keys() if universe.get(symbol) is not None]
                if rescore_jobs:
                    rescored_results = await asyncio.gather(*rescore_jobs, return_exceptions=True)
                    for symbol, outcome in zip([sym for sym in derivative_data.keys() if universe.get(sym) is not None], rescored_results):
                        if not isinstance(outcome, Exception):
                            result.scores[symbol] = outcome
                        else:
                            log.error(f"[{symbol}] Lỗi khi re-score sau derivatives: {outcome}")

                log.info(
                    f"Derivatives shortlist: enrich {len(derivative_data)}/"
                    f"{len(derivative_symbols)} coin tiềm năng"
                )
            except Exception as e:  # fail-open: giữ score sơ bộ trung lập
                log.warning(f"Không enrich được derivatives shortlist: {e}")

        wave_after = gate_counts()
        mirror_after = gate_counts("shadow_wave_gate")
        phase("derivatives")
        # 6. Xếp hạng sơ bộ hai phía trước vòng xác nhận order book
        ranked_desc = sorted(result.scores.values(), key=lambda s: s.total_score, reverse=True)
        ranked_asc = list(reversed(ranked_desc))

        result.top_bullish = [
            s for s in ranked_desc
            if s.verdict in {"STRONG_BULLISH", "QUALIFIED_BULLISH"}
        ][
            : SCANNER.top_signals_count
        ]
        result.top_bearish = [
            s for s in ranked_asc
            if s.verdict in {"STRONG_BEARISH", "QUALIFIED_BEARISH"}
        ][
            : SCANNER.top_signals_count
        ]

        # Không backfill tín hiệu yếu: thiếu setup thì báo "chờ", không bịa
        # một lệnh chỉ để danh sách trông đầy.

        # 6b. Movers dùng giá 24h + volume có hướng; không lẫn với setup vào lệnh.
        result.pump_movers, result.dump_movers = self._build_movers(universe, ta_by_symbol)

        phase("ranking")
        # 6c. Fetch order book CHỈ cho shortlist rồi hoàn thiện entry/liquidity.
        try:
            result.trade_setups = await self._finalize_trade_setups(
                result.scores, **({"record_learning": False} if not record_learning else {}))
        except Exception as e:  # noqa: BLE001
            log.error(f"Không thể hoàn thiện setup bằng order book: {e}")
            result.trade_setups = []

        phase("books")
        # 7. Vòng quét scalp (Triple Screen) — CHỈ cho coin đã qua vòng lọc
        # con nước, xem docstring _run_scalp_pass.
        try:
            result.scalp_signals = [] if EXECUTION.trading_mode == "SWING_ONLY" else await self._run_scalp_pass(
                ta_by_symbol, universe, as_of_ms=result.as_of_ms
            )
        except Exception as e:  # noqa: BLE001
            log.error(f"Scalp pass thất bại toàn bộ (không ảnh hưởng kết quả swing chính): {e}")
            result.scalp_signals = []

        phase("scalp")
        # P0.7: khi tắt HYBRID_REGISTER_SCALP, tín hiệu scalp ở HYBRID chỉ để
        # hiển thị, không được đăng ký vào paper_trades. Ghi chúng vào nhật ký
        # quyết định để phễu theo chế độ thấy được phần này thay vì coi là thiếu
        # tín hiệu. Khi bật (mặc định), chúng được đăng ký sau bước swing ở dưới.
        hybrid_registers = bool(getattr(EXECUTION, "hybrid_registers_scalp", False))
        if record_learning and self.learning is not None and EXECUTION.trading_mode != "SWING_ONLY" \
                and not hybrid_registers and (
                result.scalp_signals or getattr(self, 'last_scalp_ranked_out', [])):
            try:
                tracker = self.learning.paper_tracker
                ranked = [(rank, len(result.scalp_signals) + len(self.last_scalp_ranked_out), sig)
                          for rank, sig in enumerate(result.scalp_signals, 1)]
                await asyncio.to_thread(tracker.log_scalp_decisions,
                    exchange=EXCHANGE.exchange_id, signals=ranked, ta_by_symbol=ta_by_symbol,
                    outcome="not_registered", reason="scalp_not_registered_in_" + EXECUTION.trading_mode.lower(),
                    source="scanner")
                await asyncio.to_thread(tracker.log_scalp_decisions,
                    exchange=EXCHANGE.exchange_id, signals=list(self.last_scalp_ranked_out),
                    ta_by_symbol=ta_by_symbol, outcome="ranked_out",
                    reason="cut_before_registration", source="scanner")
            except Exception as e:  # noqa: BLE001
                log.debug(f"Không ghi được nhật ký quyết định scalp: {e}")

        # Cập nhật cache cho các module khác tái sử dụng (xem docstring __init__)
        self.last_universe = universe
        self.last_ta_by_symbol = ta_by_symbol

        # Ghi point-in-time snapshot sau khi setup đã được finalize. Chạy ở
        # thread riêng để SQLite không block event loop/network scanner.
        swing_failed = False
        if record_learning and self.learning is not None:
            try:
                from learning.capture.market_observations import capture_observations_safely
                await asyncio.to_thread(capture_observations_safely, self.learning.store, ta_by_symbol)
                phase("capture")
                recovery = getattr(self.learning, "paper_recovery", None)
                repair_result = {}
                if recovery is not None:
                    try:
                        repair_result = await recovery.run(self.collector, universe, now_ms=result.as_of_ms)
                    except Exception as exc:
                        log.exception(f"Paper recovery lỗi: {exc}")
                        repair_result = {"status": "error", "reason": type(exc).__name__}
                phase("recovery")
                result.learning_summary = await asyncio.to_thread(
                    self.learning.record_cycle,
                    universe=universe,
                    scores=result.scores,
                    ta_by_symbol=ta_by_symbol,
                    trade_setups=result.trade_setups,
                    collection_cutoff_ms=result.as_of_ms,
                    server_clock=clock_sample,
                )
                phase("learning")
                if isinstance(getattr(self.learning, "paper_phases", None), dict):
                    self._paper_phases.update(self.learning.paper_phases)
                paper_summary = dict(
                    result.learning_summary.get("paper_tracker") or {}
                )
                paper_summary["recovery"] = repair_result
                try:
                    fill_audit = await self._audit_new_paper_fills()
                except Exception as audit_exc:  # audit không được chặn scanner
                    log.warning(f"Không ghi được fill execution audit: {audit_exc}")
                    fill_audit = {
                        "enabled": True,
                        "requested": 0,
                        "audited": 0,
                        "error": str(audit_exc),
                        "audit_only": True,
                    }
                phase("fill_audit")
                paper_summary["fill_execution_audit"] = fill_audit
                if int(fill_audit.get("audited") or 0) > 0:
                    paper_summary["board"] = await asyncio.to_thread(
                        self.learning.paper_tracker.active_board,
                        universe=universe,
                    )
                result.learning_summary["paper_tracker"] = paper_summary
                result.paper_board = dict(paper_summary.get("board") or {})
                registration = dict(paper_summary.get("registration") or {})
                update = dict(paper_summary.get("update") or {})
                result.paper_events = [
                    *list(registration.get("new_setups") or []),
                    *list(update.get("transitions") or []),
                ]
            except Exception as e:  # learning fail-open; cảnh báo vẫn phải tới người dùng
                log.warning(f"Không ghi được learning dataset trong chu kỳ này: {e}")
                swing_failed = True

            if hybrid_registers and EXECUTION.trading_mode == "HYBRID":
                await self._register_hybrid_scalp(result, ta_by_symbol, universe,
                                                  swing_failed=swing_failed)

        shadow = getattr(self, '_shadow_review', None)
        if shadow is not None:
            result.learning_summary['ai_shadow'] = shadow.status()
        if record_learning:
            try:
                from scoring.direction_shadow import summarize_direction_shadow
                summary = await asyncio.to_thread(summarize_direction_shadow, result.scores,
                                                  ta_by_symbol, result.trade_setups)
                log.info("WAVE_DIRECTION_SHADOW {}", summary)
            except Exception as exc:
                log.warning("Direction shadow unavailable: {}", type(exc).__name__)
            phase("direction_shadow")
        self._schedule_router_shadow(ta_by_symbol, universe, record_learning=record_learning)
        result.learning_summary['market_router_shadow'] = getattr(self, '_router_shadow_status', {'status': 'not_started'})
        finish()
        log.info(
            f"Hoàn tất chu kỳ quét: {result.symbols_scanned} coin đã chấm điểm, "
            f"{result.symbols_failed} lỗi, {len(result.trade_setups)} setup hợp lệ, "
            f"{len(result.scalp_signals)} tín hiệu scalp, "
            f"thời gian {result.duration_seconds:.2f}s"
        )
        return result

    async def _register_hybrid_scalp(self, result: ScanCycleResult, ta_by_symbol, universe,
                                     swing_failed: bool = False) -> None:
        """hybrid-scalp-registration-v1: đăng ký tín hiệu scalp ở HYBRID.

        Chạy sau ``record_cycle`` để setup swing cùng chu kỳ giữ ưu tiên với
        giới hạn vị thế mỗi coin, giống thứ tự trước đây. Tín hiệu bị cắt khỏi
        top N vẫn chỉ được ghi ``ranked_out``. Lỗi ở đây không chặn vòng quét.

        R5: nếu bước swing của chu kỳ lỗi, không biết setup swing đã được ghi hay
        chưa. Scalp trên coin có setup swing trong chu kỳ đó không được đăng ký
        (ghi ``not_registered`` với lý do), để không chiếm chỗ của swing; chu kỳ
        sau thử lại theo thứ tự bình thường. Coin khác vẫn đăng ký.
        """
        ranked_out = list(getattr(self, 'last_scalp_ranked_out', []) or [])
        if not result.scalp_signals and not ranked_out:
            return
        signals = list(result.scalp_signals)
        held: List[ScalpSignal] = []
        if swing_failed:
            swing_symbols = {str(getattr(s, "symbol", "") or "").upper()
                             for s in (result.trade_setups or [])}
            held = [s for s in signals if str(getattr(s, "symbol", "") or "").upper() in swing_symbols]
            signals = [s for s in signals if s not in held]
        try:
            tracker = self.learning.paper_tracker
            if held:
                await asyncio.to_thread(tracker.log_scalp_decisions,
                    exchange=EXCHANGE.exchange_id, signals=held, ta_by_symbol=ta_by_symbol,
                    outcome="not_registered", reason="swing_cycle_failed_same_symbol",
                    source="scanner")
            start = time.perf_counter()
            signals, ta_by_symbol, universe, refresh = await refresh_shortlist(
                self.collector, signals, ta_by_symbol, universe)
            timing = getattr(self, "_paper_phases", {})
            timing["scalp_refresh"] = (time.perf_counter() - start)*1000
            start = time.perf_counter()
            result.learning_summary["scalp_refresh"] = refresh
            result.scalp_signals = signals + held
            registration = await asyncio.to_thread(tracker.register_scalp_setups,
                exchange=EXCHANGE.exchange_id, scalp_signals=signals,
                ta_by_symbol=ta_by_symbol, universe=universe,
                flow_snapshots=getattr(self, '_scalp_flow_snapshots', {}), ranked_out=ranked_out)
        except Exception as e:  # noqa: BLE001
            log.warning(f"Không đăng ký được tín hiệu scalp ở HYBRID: {e}")
            result.learning_summary["scalp_registration"] = {"status": "error", "error": str(e)}
            return
        timing["scalp_registration"] = (time.perf_counter()-start)*1000
        if held:
            registration = {**registration,
                            "held_for_swing": sorted({str(s.symbol).upper() for s in held})}
        result.learning_summary["scalp_registration"] = registration
        new_setups = list(registration.get("new_setups") or [])
        result.paper_events = [*list(result.paper_events or []), *new_setups]
        if new_setups:
            try:
                result.paper_board = await asyncio.to_thread(tracker.active_board, universe=universe)
            except Exception as e:  # noqa: BLE001
                log.debug(f"Không làm mới được bảng paper sau đăng ký scalp: {e}")

    async def run_learning_maintenance(self) -> Dict[str, object]:
        """Chạy daily learning job nền sau khi thông báo đã gửi."""
        if EXECUTION.trading_mode == "SCALP_ONLY":
            return {"status": "separate_scalp_forward_evaluation"}
        if self.learning is None:
            return {"status": "disabled"}
        try:
            result = await asyncio.to_thread(self.learning.scheduled_maintenance)
            job = dict(result.get("job") or {})
            job_result = dict(job.get("result") or {})
            if job_result.get("status") == "trained":
                log.info(
                    f"Adaptive learning: run={job_result.get('run_id')} "
                    f"promoted={job_result.get('promoted')} "
                    f"({job_result.get('decision_reason')})"
                )
            return result
        except Exception as e:
            log.warning(f"Adaptive learning maintenance thất bại: {e}")
            return {"status": "error", "error": str(e)}
