"""
market/capitalization.py
===============
Dữ liệu vốn hóa thị trường (Market Cap), Fully Diluted Valuation (FDV), và
nguồn cung lưu hành — dùng để phát hiện các RỦI RO CẤU TRÚC THỊ TRƯỜNG mà
phân tích kỹ thuật thuần tuý không thấy được:

  1. RỦI RO PHA LOÃNG (dilution risk): so sánh Market Cap (vốn hóa theo
     nguồn cung ĐANG lưu hành) với FDV (vốn hóa nếu TOÀN BỘ nguồn cung tối
     đa được lưu hành). Tỷ lệ Market Cap/FDV thấp nghĩa là phần lớn token
     vẫn đang bị khoá (đội ngũ, nhà đầu tư sớm, vesting...) — khi các đợt
     mở khoá này diễn ra trong tương lai, nguồn cung mới đổ vào thị trường
     tạo áp lực bán, thường khiến giá "bị đẩy lên cao rồi rớt" khi hết
     dòng tiền mua mới. Đây là một trong những red-flag kinh điển khi đánh
     giá altcoin, đặc biệt các token mới list có backing VC.

  2. RỦI RO "PUMP" (turnover bất thường): so sánh khối lượng giao dịch 24h
     với Market Cap. Coin bình thường có tỷ lệ này khoảng 2-15%/ngày; tỷ
     lệ cao bất thường (>50%) cho thấy hoạt động giao dịch không tương
     xứng với quy mô vốn hóa — dấu hiệu có thể đang bị "bơm" trong thời
     gian ngắn, rủi ro đảo chiều mạnh sau đó.

Nguồn: CoinGecko Public API (keyless, KHÔNG cần đăng ký/API key). Toàn bộ
dữ liệu được fetch 1 LẦN/chu kỳ qua endpoint /coins/markets (trả về TỐI ĐA
250 coin/request, sắp theo vốn hóa giảm dần) rồi dùng lại cho mọi coin
trong vũ trụ đang quét — cùng kiến trúc "fetch once, reuse for all" như
market/sentiment.py, vì CoinGecko keyless giới hạn rate khá thấp
(~10-30 request/phút).
"""
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import aiohttp

from config import MARKET_DATA
from utils.logger import get_logger

log = get_logger("market_data")


@dataclass
class MarketCapInfo:
    market_cap: Optional[float] = None
    fdv: Optional[float] = None
    circulating_supply: Optional[float] = None
    total_supply: Optional[float] = None
    volume_24h_usd: Optional[float] = None

    dilution_ratio: Optional[float] = None   # market_cap / fdv, None nếu thiếu dữ liệu
    turnover_ratio: Optional[float] = None   # volume_24h_usd / market_cap
    risk_flags: List[str] = field(default_factory=list)

    @property
    def has_data(self) -> bool:
        return self.market_cap is not None


def _compute_risk_flags(info: MarketCapInfo) -> None:
    """Tính dilution_ratio/turnover_ratio và gán risk_flags TẠI CHỖ (mutate info)."""
    if info.market_cap and info.fdv and info.fdv > 0:
        info.dilution_ratio = info.market_cap / info.fdv
        if info.dilution_ratio < MARKET_DATA.dilution_risk_threshold:
            info.risk_flags.append("dilution_risk")

    if info.market_cap and info.market_cap > 0 and info.volume_24h_usd is not None:
        info.turnover_ratio = info.volume_24h_usd / info.market_cap
        if info.turnover_ratio > MARKET_DATA.turnover_pump_threshold:
            info.risk_flags.append("pump_risk")


class MarketDataProvider:
    def __init__(self):
        self._session: Optional[aiohttp.ClientSession] = None
        self._cache: Dict[str, MarketCapInfo] = {}  # key = base currency UPPERCASE, vd "BTC"
        self._cache_ts: float = 0.0

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={"User-Agent": "Mozilla/5.0 (compatible; CryptoScanner/1.0)"}
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _fetch_page(self, session: aiohttp.ClientSession, page: int) -> List[dict]:
        params = {
            "vs_currency": "usd",
            "order": "market_cap_desc",
            "per_page": MARKET_DATA.per_page,
            "page": page,
            "sparkline": "false",
        }
        try:
            async with session.get(
                MARKET_DATA.coingecko_url,
                params=params,
                timeout=aiohttp.ClientTimeout(total=MARKET_DATA.fetch_timeout_seconds),
            ) as resp:
                if resp.status != 200:
                    log.warning(f"CoinGecko trả về status {resp.status} (trang {page})")
                    return []
                return await resp.json()
        except Exception as e:
            log.warning(f"Lỗi fetch CoinGecko trang {page}: {e}")
            return []

    async def _refresh_cache(self) -> None:
        if (time.time() - self._cache_ts) < MARKET_DATA.cache_ttl_seconds and self._cache:
            return

        session = await self._get_session()
        new_cache: Dict[str, MarketCapInfo] = {}

        for page in range(1, MARKET_DATA.pages_to_fetch + 1):
            entries = await self._fetch_page(session, page)
            if not entries:
                break  # hết dữ liệu hoặc lỗi -> dừng sớm, không cần thử trang sau
            for entry in entries:
                symbol = (entry.get("symbol") or "").upper()
                if not symbol or symbol in new_cache:
                    # Giữ bản ghi ĐẦU TIÊN gặp cho mỗi ticker (đã sắp theo vốn
                    # hóa giảm dần -> đây luôn là coin "chính" có ticker đó,
                    # tránh nhầm với các coin trùng ticker nhưng vốn hóa rất nhỏ).
                    continue
                info = MarketCapInfo(
                    market_cap=entry.get("market_cap"),
                    fdv=entry.get("fully_diluted_valuation"),
                    circulating_supply=entry.get("circulating_supply"),
                    total_supply=entry.get("total_supply"),
                    volume_24h_usd=entry.get("total_volume"),
                )
                _compute_risk_flags(info)
                new_cache[symbol] = info

        if new_cache:
            self._cache = new_cache
            self._cache_ts = time.time()
            log.info(f"Đã refresh market cap cache: {len(new_cache)} coin từ CoinGecko")
        else:
            log.warning("Không refresh được market cap cache (giữ cache cũ nếu có)")

    async def bulk_market_data(self, base_currencies: List[str]) -> Dict[str, MarketCapInfo]:
        await self._refresh_cache()
        return {cur: self._cache.get(cur, MarketCapInfo()) for cur in base_currencies}
