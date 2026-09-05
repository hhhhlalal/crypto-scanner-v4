"""
sentiment_analyzer.py
======================
Thu thập và chấm điểm sentiment (tâm lý thị trường) cho từng coin, kết hợp
2 nguồn HOÀN TOÀN MIỄN PHÍ, KHÔNG cần đăng ký API key:

  1. RSS tin tức crypto công khai (config.RSS_FEED_URLS) — Cointelegraph,
     CoinDesk, CryptoSlate, NewsBTC, Decrypt, Bitcoin.com... Các feed này
     tồn tại để độc giả đọc miễn phí, không giới hạn, không cần key (khác
     CryptoPanic trước đây, và khác CryptoCompare/CCData vốn mới bắt đầu
     yêu cầu key từ giữa 2026).
  2. Fear & Greed Index (alternative.me) — chỉ số tâm lý VĨ MÔ toàn thị
     trường, làm baseline cho mọi coin.

KIẾN TRÚC QUAN TRỌNG — fetch 1 LẦN, dùng cho MỌI coin: khác với CryptoPanic
trước đây (phải gọi API riêng cho từng coin -> không scale khi quét hàng
trăm coin), ở đây toàn bộ feed RSS được tải 1 LẦN DUY NHẤT mỗi chu kỳ quét,
cache lại trong bộ nhớ, rồi lọc CỤC BỘ (không gọi mạng) theo từng coin bằng
so khớp tên/ticker. Điều này giúp hệ thống scale tốt lên hàng trăm coin mà
không tăng số lượng request mạng.

Mỗi bài viết được quét tìm từ khoá "catalyst" (config.CATALYST_KEYWORDS_*)
để phát hiện sự kiện có khả năng tạo sóng giá (ETF, hack, listing...).
"""
import asyncio
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import aiohttp

from config import (
    CATALYST_KEYWORDS_BEARISH,
    CATALYST_KEYWORDS_BULLISH,
    COIN_NAME_ALIASES,
    MACRO_CATALYST_KEYWORDS_BEARISH,
    MACRO_CATALYST_KEYWORDS_BULLISH,
    RSS_FEED_URLS,
    SENTIMENT_API,
)
from utils.logger import get_logger

log = get_logger("sentiment_analyzer")

_ATOM_NS = "{http://www.w3.org/2005/Atom}"


@dataclass
class NewsArticle:
    title: str
    source: str


@dataclass
class NewsSentiment:
    symbol: str
    matched_articles: int = 0
    catalyst_boost: float = 0.0       # điểm cộng/trừ dồn từ các catalyst phát hiện được
    catalyst_tags: List[str] = field(default_factory=list)  # tên các catalyst đã khớp


@dataclass
class SentimentSummary:
    """Kết quả sentiment cuối cùng cho một base currency, dùng bởi scanner_core/predictor_model."""

    base_currency: str
    score_0_100: float
    catalyst_tags: List[str] = field(default_factory=list)


@dataclass
class MarketSentiment:
    fear_greed_index: Optional[int] = None
    fear_greed_label: str = "Neutral"
    fetched_at: float = field(default_factory=time.time)


@dataclass
class MarketNewsHighlight:
    title: str
    source: str
    impact: str = "NEUTRAL"       # "BULLISH" | "BEARISH" | "NEUTRAL"
    tags: List[str] = field(default_factory=list)
    relevance_score: float = 0.0


@dataclass
class MarketNewsDigest:
    fear_greed_index: Optional[int] = None
    fear_greed_label: str = "Neutral"
    highlights: List[MarketNewsHighlight] = field(default_factory=list)
    fetched_at: float = field(default_factory=time.time)


# =============================================================================
# QUÉT CATALYST TRONG TIÊU ĐỀ BÀI VIẾT
# =============================================================================
def _scan_catalysts(title: str) -> tuple:
    """
    Quét tiêu đề bài viết để tìm các từ khoá "catalyst" (sự kiện có khả
    năng tạo sóng giá) đã cấu hình trong config.CATALYST_KEYWORDS_*.
    Trả về (điểm cộng/trừ dồn, danh sách tên catalyst khớp được).
    """
    title_lower = title.lower()
    boost = 0.0
    tags: List[str] = []
    for keyword, weight in CATALYST_KEYWORDS_BULLISH.items():
        if keyword in title_lower:
            boost += weight
            tags.append(keyword)
    for keyword, weight in CATALYST_KEYWORDS_BEARISH.items():
        if keyword in title_lower:
            boost += weight  # weight đã âm sẵn trong config
            tags.append(keyword)
    return boost, tags


# =============================================================================
# PARSE RSS/ATOM — không cần thư viện ngoài, dùng xml.etree chuẩn của Python
# =============================================================================
def _parse_feed_titles(xml_text: str, max_items: int) -> List[str]:
    """
    Hỗ trợ cả 2 định dạng phổ biến: RSS 2.0 (<item><title>) và Atom
    (<entry><title>). Nếu XML lỗi hoặc không khớp định dạng nào -> trả về
    danh sách rỗng thay vì raise, để một feed lỗi không làm hỏng cả chu kỳ.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    titles: List[str] = []
    for item in root.iter("item"):  # RSS 2.0
        t = item.findtext("title")
        if t and t.strip():
            titles.append(t.strip())
        if len(titles) >= max_items:
            return titles

    if not titles:
        for entry in root.iter(f"{_ATOM_NS}entry"):  # Atom
            t = entry.findtext(f"{_ATOM_NS}title")
            if t and t.strip():
                titles.append(t.strip())
            if len(titles) >= max_items:
                return titles

    return titles


# =============================================================================
# SO KHỚP TIÊU ĐỀ <-> COIN (dùng bảng bí danh + word-boundary regex)
# =============================================================================
_pattern_cache: Dict[str, "re.Pattern"] = {}


def _get_match_pattern(base_currency: str) -> "re.Pattern":
    """
    Coin có trong COIN_NAME_ALIASES -> so khớp theo tên đầy đủ (chính xác
    hơn nhiều so với ticker ngắn dễ trùng từ thường, vd "SUI" trùng chữ
    "suit"). Coin KHÔNG có trong bảng -> fallback so khớp ticker trần,
    vẫn dùng word-boundary để giảm bớt khớp nhầm.
    """
    if base_currency in _pattern_cache:
        return _pattern_cache[base_currency]
    terms = COIN_NAME_ALIASES.get(base_currency, [base_currency.lower()])
    escaped = [re.escape(t) for t in terms]
    pattern = re.compile(r"\b(" + "|".join(escaped) + r")\b", re.IGNORECASE)
    _pattern_cache[base_currency] = pattern
    return pattern


class SentimentAnalyzer:
    def __init__(self):
        self._session: Optional[aiohttp.ClientSession] = None
        self._fng_cache: Optional[MarketSentiment] = None
        self._fng_cache_ttl_seconds = 900

        # Cache RSS: toàn bộ tiêu đề bài viết fetch được trong chu kỳ gần
        # nhất, tái sử dụng cho MỌI coin trong cùng chu kỳ đó (xem docstring
        # module ở trên — đây là điểm mấu chốt để scale lên hàng trăm coin).
        self._articles_cache: List[NewsArticle] = []
        self._articles_cache_ts: float = 0.0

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
    async def fetch_fear_greed_index(self) -> MarketSentiment:
        if self._fng_cache and (time.time() - self._fng_cache.fetched_at) < self._fng_cache_ttl_seconds:
            return self._fng_cache
        try:
            session = await self._get_session()
            async with session.get(
                SENTIMENT_API.fear_greed_url, timeout=aiohttp.ClientTimeout(total=8)
            ) as resp:
                payload = await resp.json()
            entry = payload["data"][0]
            result = MarketSentiment(
                fear_greed_index=int(entry["value"]),
                fear_greed_label=entry.get("value_classification", "Neutral"),
            )
            self._fng_cache = result
            return result
        except Exception as e:
            log.warning(f"Lỗi fetch Fear & Greed Index: {e}")
            return self._fng_cache or MarketSentiment(fear_greed_index=50, fear_greed_label="Neutral")

    # ------------------------------------------------------------------
    async def _fetch_one_feed(self, source: str, url: str) -> List[NewsArticle]:
        try:
            session = await self._get_session()
            async with session.get(
                url, timeout=aiohttp.ClientTimeout(total=SENTIMENT_API.rss_fetch_timeout_seconds)
            ) as resp:
                if resp.status != 200:
                    log.debug(f"[{source}] RSS trả về status {resp.status}")
                    return []
                xml_text = await resp.text()
            titles = _parse_feed_titles(xml_text, SENTIMENT_API.rss_max_items_per_feed)
            return [NewsArticle(title=t, source=source) for t in titles]
        except Exception as e:
            log.debug(f"[{source}] Lỗi fetch RSS: {e}")
            return []

    async def _refresh_articles_cache(self) -> None:
        """Fetch TOÀN BỘ feed RSS song song, 1 lần duy nhất, cache lại theo TTL."""
        if (time.time() - self._articles_cache_ts) < SENTIMENT_API.rss_cache_ttl_seconds and self._articles_cache:
            return
        results = await asyncio.gather(
            *[self._fetch_one_feed(name, url) for name, url in RSS_FEED_URLS.items()]
        )
        all_articles = [a for feed_articles in results for a in feed_articles]
        self._articles_cache = all_articles
        self._articles_cache_ts = time.time()
        ok_feeds = sum(1 for r in results if r)
        log.info(
            f"Đã refresh RSS cache: {len(all_articles)} bài viết từ "
            f"{ok_feeds}/{len(RSS_FEED_URLS)} nguồn"
        )

    # ------------------------------------------------------------------
    def _match_news_sentiment(self, base_currency: str) -> NewsSentiment:
        """
        So khớp CỤC BỘ (không gọi mạng) các bài viết trong cache với
        base_currency, rồi quét catalyst trên các bài khớp được.
        """
        result = NewsSentiment(symbol=base_currency)
        pattern = _get_match_pattern(base_currency)

        matched = [a for a in self._articles_cache if pattern.search(a.title)]
        if not matched:
            return result

        boost_total = 0.0
        tags: List[str] = []
        for article in matched:
            boost, article_tags = _scan_catalysts(article.title)
            if boost != 0.0:
                boost_total += boost
                tags.extend(t for t in article_tags if t not in tags)

        result.matched_articles = len(matched)
        # Giới hạn +-30 điểm để không có coin nào bị một cụm tin đơn lẻ
        # áp đảo hoàn toàn điểm sentiment tổng thể.
        result.catalyst_boost = max(-30.0, min(30.0, boost_total))
        result.catalyst_tags = tags
        return result

    # ------------------------------------------------------------------
    def _combined_score(self, base_currency: str, market: MarketSentiment) -> SentimentSummary:
        news = self._match_news_sentiment(base_currency)
        fng = market.fear_greed_index if market.fear_greed_index is not None else 50

        # Không còn vote cộng đồng (CryptoPanic) như trước, nên baseline
        # sentiment của MỌI coin giờ là Fear & Greed Index (tâm lý chung thị
        # trường), rồi các catalyst tin tức RIÊNG của từng coin điều chỉnh
        # lên/xuống từ baseline đó — coin không có tin gì đặc biệt vẫn phản
        # ánh đúng "tâm trạng" chung của thị trường thay vì mặc định 50 cứng.
        score = max(0.0, min(100.0, fng + news.catalyst_boost))
        return SentimentSummary(base_currency=base_currency, score_0_100=score, catalyst_tags=news.catalyst_tags)

    async def bulk_sentiment(self, base_currencies: List[str]) -> Dict[str, SentimentSummary]:
        """
        Fetch RSS + Fear&Greed MỘT LẦN cho toàn bộ chu kỳ quét, sau đó tính
        điểm CỤC BỘ (không gọi mạng thêm) cho từng coin — dù quét 100 hay
        1000 coin thì số lượng request mạng vẫn không đổi.
        """
        market = await self.fetch_fear_greed_index()
        await self._refresh_articles_cache()
        return {cur: self._combined_score(cur, market) for cur in base_currencies}

    def market_news_digest(self, limit: int = 6) -> MarketNewsDigest:
        """Chọn các headline nổi bật cho thông báo ĐẦU TIÊN của mỗi chu kỳ.

        RSS không phải feed nào cũng cung cấp timestamp nhất quán, nên thứ
        tự được chấm theo mức ảnh hưởng/catalyst trước, sau đó mới theo vị
        trí bài trong cache. Không suy diễn nội dung ngoài tiêu đề.
        """
        generic_weights = {
            "bitcoin": 8.0, "ethereum": 6.0, "crypto market": 8.0,
            "etf": 8.0, "fed": 8.0, "fomc": 9.0, "interest rate": 8.0,
            "inflation": 7.0, "sec": 6.0, "regulation": 5.0,
            "hack": 9.0, "exploit": 9.0, "liquidation": 7.0,
        }
        seen = set()
        ranked = []
        for order, article in enumerate(self._articles_cache):
            key = re.sub(r"\s+", " ", article.title.strip().lower())
            if key in seen:
                continue
            seen.add(key)
            crypto_boost, crypto_tags = _scan_catalysts(article.title)
            lower = article.title.lower()
            macro_boost = 0.0
            macro_tags: List[str] = []
            for keyword, weight in MACRO_CATALYST_KEYWORDS_BULLISH.items():
                if keyword in lower:
                    macro_boost += weight
                    macro_tags.append(keyword)
            for keyword, weight in MACRO_CATALYST_KEYWORDS_BEARISH.items():
                if keyword in lower:
                    macro_boost += weight
                    macro_tags.append(keyword)
            net = crypto_boost + macro_boost
            relevance = abs(net) + sum(weight for term, weight in generic_weights.items() if term in lower)
            # Vẫn cho các headline mới nhất một baseline để digest không trống
            # khi thị trường không có catalyst lớn.
            relevance += max(0.0, 4.0 - order * 0.02)
            impact = "BULLISH" if net > 0 else ("BEARISH" if net < 0 else "NEUTRAL")
            ranked.append(
                MarketNewsHighlight(
                    title=article.title,
                    source=article.source,
                    impact=impact,
                    tags=list(dict.fromkeys(crypto_tags + macro_tags)),
                    relevance_score=relevance,
                )
            )

        ranked.sort(key=lambda item: item.relevance_score, reverse=True)
        chosen: List[MarketNewsHighlight] = []
        per_source: Dict[str, int] = {}
        for item in ranked:
            if per_source.get(item.source, 0) >= 2:
                continue
            chosen.append(item)
            per_source[item.source] = per_source.get(item.source, 0) + 1
            if len(chosen) >= limit:
                break
        market = self._fng_cache or MarketSentiment(fear_greed_index=50, fear_greed_label="Neutral")
        return MarketNewsDigest(
            fear_greed_index=market.fear_greed_index,
            fear_greed_label=market.fear_greed_label,
            highlights=chosen,
        )
