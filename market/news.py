"""
market/news.py
================
Giám sát tin tức TẦN SUẤT CAO, ĐỘC LẬP với chu kỳ quét chính (mặc định 5
phút) — mục tiêu "chọn ra những đồng coin bị ảnh hưởng bởi tin tức rồi đưa
ra lệnh nhanh nhất có thể". Gồm 2 luồng phát hiện:

  1. TIN CRYPTO ĐẶC THÙ (per-coin): quét catalyst + so khớp trực tiếp với
     từng coin (ETF, hack, listing...) — xem _scan_catalysts.

  2. TIN VĨ MÔ MỸ (macro cascade): tin chính sách tiền tệ Fed (lãi suất,
     FOMC, phát biểu Fed) hiếm khi nhắc tên altcoin cụ thể, nhưng ảnh
     hưởng BTC và cả thị trường risk-asset rất mạnh. Thay vì cố so khớp
     tin đó với từng coin riêng lẻ (không hợp lý) hay cảnh báo dàn trải
     cho TẤT CẢ coin (spam, đúng thứ người dùng KHÔNG muốn — "chọn đồng
     có lợi nhất thay vì quét quá nhiều"), hệ thống tính TƯƠNG QUAN giữa
     BTC và các coin khác từ dữ liệu ĐÃ CÓ SẴN (tái sử dụng cache của
     ScannerCore, không fetch thêm — xem market/correlation.py), rồi chỉ
     chọn TOP-K coin tương quan cao nhất để cảnh báo.

Kiến trúc chung:
  - Poll RSS mỗi ~90s (config.NEWS_MONITOR.poll_interval_seconds), ĐỘC LẬP
    với cache RSS 10 phút của market/sentiment.py.
  - Theo dõi tiêu đề bài viết ĐÃ THẤY (hash set có giới hạn kích thước) để
    chỉ xử lý bài viết THỰC SỰ MỚI kể từ lần poll trước.
  - Cơ chế cooldown theo từng coin tránh spam nhiều cảnh báo liên tiếp cho
    cùng một sự kiện được nhiều nguồn đưa tin lại.
"""
import asyncio
import hashlib
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Deque, Dict, List, Optional, Set

import aiohttp
import pandas as pd

from config import (
    MACRO,
    MACRO_CATALYST_KEYWORDS_BEARISH,
    MACRO_CATALYST_KEYWORDS_BULLISH,
    MACRO_RSS_FEED_URLS,
    NEWS_MONITOR,
    RSS_FEED_URLS,
)
from data_collector import DataCollector, SymbolMarketData
from market.correlation import rank_by_btc_correlation
from predictor_model import TradePlan, build_smart_trade_plan
from market.sentiment import NewsArticle, _get_match_pattern, _parse_feed_titles, _scan_catalysts
from market.technical import TAResult, analyze_symbol
from utils.logger import get_logger

log = get_logger("news_monitor")


def _scan_macro_catalysts(title: str) -> tuple:
    """Giống _scan_catalysts nhưng dùng bộ từ khoá VĨ MÔ (config.MACRO_CATALYST_KEYWORDS_*)."""
    title_lower = title.lower()
    boost = 0.0
    tags: List[str] = []
    for keyword, weight in MACRO_CATALYST_KEYWORDS_BULLISH.items():
        if keyword in title_lower:
            boost += weight
            tags.append(keyword)
    for keyword, weight in MACRO_CATALYST_KEYWORDS_BEARISH.items():
        if keyword in title_lower:
            boost += weight
            tags.append(keyword)
    return boost, tags


@dataclass
class BreakingNewsAlert:
    symbol: str
    article_title: str
    source: str
    catalyst_tags: List[str]
    catalyst_boost: float
    suggested_side: str          # "LONG" | "SHORT"
    trend_agrees: bool           # xu hướng kỹ thuật có ủng hộ hướng catalyst không
    trade_plan: Optional[TradePlan]
    is_macro: bool = False               # True nếu đây là cảnh báo cascade từ tin vĩ mô (qua tương quan BTC)
    btc_correlation: Optional[float] = None  # hệ số tương quan với BTC (chỉ có khi is_macro=True)
    detected_at: float = field(default_factory=time.time)


class NewsMonitor:
    def __init__(
        self,
        collector: DataCollector,
        get_last_universe: Optional[Callable[[], Dict[str, SymbolMarketData]]] = None,
        get_last_ta_by_symbol: Optional[Callable[[], Dict[str, TAResult]]] = None,
    ):
        # CHIA SẺ collector với ScannerCore chính (dùng chung AsyncRateLimiter)
        # để không vô tình vượt rate-limit tổng của sàn khi 2 vòng lặp cùng
        # gọi request song song.
        self.collector = collector
        # Getter tới cache của ScannerCore (universe/TAResult của chu kỳ
        # quét chính GẦN NHẤT) — dùng cho cascade tương quan BTC mà KHÔNG
        # cần fetch/tính toán lại (xem _handle_macro_catalyst).
        self._get_last_universe = get_last_universe or (lambda: {})
        self._get_last_ta_by_symbol = get_last_ta_by_symbol or (lambda: {})

        self._session: Optional[aiohttp.ClientSession] = None

        self._seen_hashes: Set[str] = set()
        self._seen_order: Deque[str] = deque()

        self._last_alert_ts: Dict[str, float] = {}  # base_currency -> timestamp cảnh báo gần nhất

        self._active_bases: List[str] = []
        self._universe_ts: float = 0.0
        self._warmed_up: bool = False

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={"User-Agent": "Mozilla/5.0 (compatible; CryptoScanner/1.0)"}
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    # ------------------------------------------------------------------
    def _mark_seen(self, title_hash: str) -> bool:
        """Trả về True nếu ĐÂY LÀ LẦN ĐẦU thấy title_hash này (bài thực sự mới)."""
        if title_hash in self._seen_hashes:
            return False
        self._seen_hashes.add(title_hash)
        self._seen_order.append(title_hash)
        if len(self._seen_order) > NEWS_MONITOR.seen_titles_max:
            oldest = self._seen_order.popleft()
            self._seen_hashes.discard(oldest)
        return True

    # ------------------------------------------------------------------
    async def _fetch_one_feed(self, source: str, url: str) -> List[NewsArticle]:
        try:
            session = await self._get_session()
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                if resp.status != 200:
                    return []
                xml_text = await resp.text()
            # Chỉ lấy vài bài MỚI NHẤT (không cần nhiều như sentiment_analyzer
            # vì poll thường xuyên, bài cũ đã được xử lý ở lần poll trước).
            titles = _parse_feed_titles(xml_text, max_items=15)
            return [NewsArticle(title=t, source=source) for t in titles]
        except Exception as e:
            log.debug(f"[{source}] Lỗi fetch RSS (news_monitor): {e}")
            return []

    async def _fetch_all_feeds(self) -> List[NewsArticle]:
        """Fetch CẢ tin crypto lẫn tin vĩ mô Mỹ (Fed) cùng lúc, song song."""
        all_feeds = {**RSS_FEED_URLS, **(MACRO_RSS_FEED_URLS if MACRO.enabled else {})}
        results = await asyncio.gather(*[self._fetch_one_feed(name, url) for name, url in all_feeds.items()])
        return [a for feed_articles in results for a in feed_articles]

    # ------------------------------------------------------------------
    async def _refresh_universe(self) -> None:
        if (time.time() - self._universe_ts) < NEWS_MONITOR.universe_refresh_seconds and self._active_bases:
            return

        # Ưu tiên tái sử dụng danh sách coin ĐÃ CÓ từ cache của ScannerCore
        # (nếu vòng quét chính đã hoàn tất ít nhất 1 chu kỳ) — tránh gọi
        # get_top_n_usdt_pairs() TRÙNG LẶP với vòng quét chính (vốn cũng
        # gọi hàm này ngay khi khởi động), lãng phí request không cần thiết.
        last_universe = self._get_last_universe()
        if last_universe:
            self._active_bases = sorted({s.split("/")[0] for s in last_universe.keys()})
            self._universe_ts = time.time()
            log.debug(f"News monitor: tái sử dụng vũ trụ coin từ cache ScannerCore, {len(self._active_bases)} coin")
            return

        # Cache CHƯA CÓ (vd chu kỳ quét chính đầu tiên chưa chạy xong) ->
        # tự fetch riêng để news monitor vẫn hoạt động độc lập ngay từ đầu.
        try:
            symbols = await self.collector.get_top_n_usdt_pairs()
            self._active_bases = sorted({s.split("/")[0] for s in symbols})
            self._universe_ts = time.time()
            log.debug(f"News monitor: đã refresh vũ trụ coin theo dõi (fetch riêng), {len(self._active_bases)} coin")
        except Exception as e:
            log.warning(f"News monitor: lỗi refresh vũ trụ coin: {e}")

    # ------------------------------------------------------------------
    async def _quick_analyze(self, symbol: str) -> Optional[TAResult]:
        """Phân tích NHẸ chỉ 1h+15m — đủ để xác nhận hướng nhanh, không cần
        đầy đủ 4 khung như vòng quét swing chính (ưu tiên TỐC ĐỘ)."""
        fine = await self.collector.fetch_fine_timeframes(symbol, ["1h", "15m"])
        if not fine:
            return None
        return analyze_symbol(symbol, fine)

    def _symbol_for_base(self, base: str) -> str:
        """Giữ đúng unified symbol ccxt từ cycle (vd BTC/USDT:USDT)."""
        for symbol in self._get_last_universe().keys():
            if symbol.split("/", 1)[0] == base:
                return symbol
        return f"{base}/USDT"

    # ------------------------------------------------------------------
    async def _handle_macro_catalyst(self, article: NewsArticle, boost: float, tags: List[str]) -> List[BreakingNewsAlert]:
        """
        Tin VĨ MÔ ảnh hưởng BTC/toàn thị trường — KHÔNG so khớp trực tiếp
        với từng coin (tin Fed không nhắc tên altcoin), mà "chọn đồng có
        lợi nhất" bằng cách:

          1. Lấy dữ liệu 1h của BTC + toàn bộ vũ trụ coin từ CACHE của
             ScannerCore (chu kỳ quét chính gần nhất) — KHÔNG fetch thêm.
          2. Xếp hạng các coin theo TƯƠNG QUAN với BTC (market/correlation.py).
          3. Chỉ lấy TOP-K coin tương quan cao nhất (mặc định 5) — "chọn
             lọc thay vì quét quá nhiều" đúng yêu cầu.
          4. BTC luôn được đưa vào cảnh báo (vì tin ảnh hưởng trực tiếp).

        Nếu cache CHƯA CÓ (vd chu kỳ quét chính đầu tiên chưa chạy xong)
        -> chỉ cảnh báo cho BTC (fetch nhẹ 1h+15m riêng), bỏ qua cascade
        cho tới khi có cache.
        """
        now = time.time()
        alerts: List[BreakingNewsAlert] = []
        macro_side = "LONG" if boost > 0 else "SHORT"

        last_universe = self._get_last_universe()
        last_ta = self._get_last_ta_by_symbol()

        # ---- BTC luôn được xét đầu tiên ----
        btc_symbol = self._symbol_for_base("BTC")
        btc_last_alert = self._last_alert_ts.get("BTC", 0.0)
        if (now - btc_last_alert) >= NEWS_MONITOR.cooldown_seconds:
            btc_ta = last_ta.get(btc_symbol)
            if btc_ta is None or not btc_ta.per_tf:
                btc_ta = await self._quick_analyze(btc_symbol)
            if btc_ta and btc_ta.per_tf and btc_ta.last_close > 0 and btc_ta.atr_primary > 0:
                trend_agrees = (btc_ta.trend_score > 50) if boost > 0 else (btc_ta.trend_score < 50)
                trade_plan = build_smart_trade_plan(macro_side, btc_ta.last_close, btc_ta.atr_primary, btc_ta.per_tf)
                alerts.append(
                    BreakingNewsAlert(
                        symbol=btc_symbol, article_title=article.title, source=article.source,
                        catalyst_tags=tags, catalyst_boost=boost, suggested_side=macro_side,
                        trend_agrees=trend_agrees, trade_plan=trade_plan, is_macro=True, btc_correlation=1.0,
                    )
                )
                self._last_alert_ts["BTC"] = now
                log.info(f"🚨 Tin vĩ mô ảnh hưởng BTC: {macro_side} | catalyst={tags} boost={boost:.1f}")

        # ---- Cascade sang altcoin tương quan cao (CHỈ khi có cache) ----
        btc_bundle = last_universe.get(btc_symbol)
        if not btc_bundle or "1h" not in btc_bundle.ohlcv:
            log.debug("News monitor: chưa có cache chu kỳ quét chính -> bỏ qua cascade tương quan BTC")
            return alerts

        btc_close: pd.Series = btc_bundle.ohlcv["1h"]["close"]
        universe_closes: Dict[str, pd.Series] = {
            sym: bundle.ohlcv["1h"]["close"]
            for sym, bundle in last_universe.items()
            if sym != btc_symbol and "1h" in bundle.ohlcv
        }

        ranked = rank_by_btc_correlation(
            btc_close, universe_closes,
            lookback=MACRO.correlation_lookback_periods, top_k=MACRO.top_k, min_correlation=MACRO.min_correlation,
        )

        for result in ranked:
            base = result.symbol.split("/")[0]
            last_alert = self._last_alert_ts.get(base, 0.0)
            if (now - last_alert) < NEWS_MONITOR.cooldown_seconds:
                continue

            # Coin tương quan ÂM với BTC (hiếm) -> hướng khuyến nghị bị ĐẢO
            # NGƯỢC so với BTC, vì coin đó lịch sử di chuyển ngược BTC.
            coin_side = macro_side if result.correlation > 0 else ("SHORT" if macro_side == "LONG" else "LONG")

            ta_result = last_ta.get(result.symbol)
            if ta_result is None or not ta_result.per_tf:
                try:
                    ta_result = await self._quick_analyze(result.symbol)
                except Exception as e:  # noqa: BLE001
                    log.debug(f"[{result.symbol}] Lỗi quick_analyze trong macro cascade: {e}")
                    continue
            if ta_result is None or not ta_result.per_tf or ta_result.last_close <= 0 or ta_result.atr_primary <= 0:
                continue

            trend_agrees = (ta_result.trend_score > 50) if coin_side == "LONG" else (ta_result.trend_score < 50)
            trade_plan = build_smart_trade_plan(coin_side, ta_result.last_close, ta_result.atr_primary, ta_result.per_tf)

            alerts.append(
                BreakingNewsAlert(
                    symbol=result.symbol, article_title=article.title, source=article.source,
                    catalyst_tags=tags, catalyst_boost=boost, suggested_side=coin_side,
                    trend_agrees=trend_agrees, trade_plan=trade_plan,
                    is_macro=True, btc_correlation=result.correlation,
                )
            )
            self._last_alert_ts[base] = now
            log.info(
                f"🚨 Cascade tương quan BTC: {result.symbol} | {coin_side} | "
                f"correlation={result.correlation:.2f} | trend_agrees={trend_agrees}"
            )

        return alerts

    # ------------------------------------------------------------------
    async def poll_once(self) -> List[BreakingNewsAlert]:
        """
        Một lượt kiểm tra: fetch RSS mới nhất (crypto + vĩ mô Mỹ), tìm bài
        THỰC SỰ MỚI, quét catalyst (cả 2 loại) + so khớp/cascade, trả về
        danh sách cảnh báo breaking (nếu có). Không raise exception ra
        ngoài — lỗi từng bước được cô lập để một lần poll lỗi không làm
        chết cả vòng lặp giám sát.
        """
        await self._refresh_universe()
        if not self._active_bases:
            return []

        try:
            articles = await self._fetch_all_feeds()
        except Exception as e:  # noqa: BLE001
            log.warning(f"News monitor: lỗi fetch RSS: {e}")
            return []

        # Lần poll đầu chỉ tạo baseline. Nếu không, mọi headline còn nằm
        # trong RSS lúc app vừa bật sẽ bị hiểu nhầm là breaking "vừa xảy ra".
        if not self._warmed_up:
            for article in articles:
                title_hash = hashlib.sha1(article.title.encode("utf-8")).hexdigest()
                self._mark_seen(title_hash)
            self._warmed_up = True
            log.info(f"News monitor warm-up: ghi nhận {len(articles)} headline hiện có, chưa gửi cảnh báo")
            return []

        alerts: List[BreakingNewsAlert] = []
        now = time.time()

        for article in articles:
            title_hash = hashlib.sha1(article.title.encode("utf-8")).hexdigest()
            if not self._mark_seen(title_hash):
                continue  # đã xử lý bài này ở lần poll trước

            # ---- Luồng 1: catalyst ĐẶC THÙ CRYPTO, so khớp trực tiếp từng coin ----
            boost, tags = _scan_catalysts(article.title)
            if abs(boost) >= NEWS_MONITOR.breaking_catalyst_threshold:
                for base in self._active_bases:
                    pattern = _get_match_pattern(base)
                    if not pattern.search(article.title):
                        continue

                    last_alert = self._last_alert_ts.get(base, 0.0)
                    if (now - last_alert) < NEWS_MONITOR.cooldown_seconds:
                        continue  # coin này vừa được cảnh báo gần đây, bỏ qua để tránh spam

                    symbol = self._symbol_for_base(base)
                    try:
                        ta_result = await self._quick_analyze(symbol)
                    except Exception as e:  # noqa: BLE001
                        log.debug(f"[{symbol}] Lỗi quick_analyze: {e}")
                        continue
                    if ta_result is None or not ta_result.per_tf:
                        continue

                    suggested_side = "LONG" if boost > 0 else "SHORT"
                    trend_agrees = (ta_result.trend_score > 50) if boost > 0 else (ta_result.trend_score < 50)

                    trade_plan = None
                    if ta_result.last_close > 0 and ta_result.atr_primary > 0:
                        trade_plan = build_smart_trade_plan(
                            suggested_side, ta_result.last_close, ta_result.atr_primary, ta_result.per_tf
                        )

                    alerts.append(
                        BreakingNewsAlert(
                            symbol=symbol, article_title=article.title, source=article.source,
                            catalyst_tags=tags, catalyst_boost=boost, suggested_side=suggested_side,
                            trend_agrees=trend_agrees, trade_plan=trade_plan,
                        )
                    )
                    self._last_alert_ts[base] = now
                    log.info(
                        f"🚨 Breaking news: {symbol} | {suggested_side} | "
                        f"catalyst={tags} boost={boost:.1f} | trend_agrees={trend_agrees}"
                    )

            # ---- Luồng 2: catalyst VĨ MÔ (Fed/lãi suất) -> cascade tương quan BTC ----
            if MACRO.enabled:
                macro_boost, macro_tags = _scan_macro_catalysts(article.title)
                if abs(macro_boost) >= MACRO.breaking_threshold:
                    try:
                        macro_alerts = await self._handle_macro_catalyst(article, macro_boost, macro_tags)
                        alerts.extend(macro_alerts)
                    except Exception as e:  # noqa: BLE001
                        log.warning(f"News monitor: lỗi xử lý catalyst vĩ mô: {e}")

        return alerts
