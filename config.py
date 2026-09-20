"""
config.py
=========
Nơi tập trung TOÀN BỘ cấu hình của hệ thống:
  - Thông tin xác thực (API keys) cho sàn giao dịch
  - Danh sách vũ trụ coin (Top-N USDT pairs)
  - Ngưỡng các chỉ báo kỹ thuật (RSI, MACD, BB, ATR, SuperTrend...)
  - Trọng số của mô hình Multi-Factor Scoring
  - Cấu hình quản trị rủi ro (ATR multiplier cho SL/TP)
  - Cấu hình hiệu năng (rate limit, số luồng đồng thời)

Toàn bộ giá trị có thể override qua biến môi trường (.env) mà không cần
sửa code -> tách biệt config khỏi logic, đúng chuẩn 12-factor app.
"""
import os
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

try:
    from dotenv import load_dotenv
except ImportError:  # status/DB inspection vẫn chạy được trước khi cài full requirements
    def load_dotenv(*_args, **_kwargs):
        return False

load_dotenv()  # nạp file .env nếu có (không bắt buộc khi deploy bằng env thật)


def _parse_leverage_overrides(raw: str) -> Dict[str, float]:
    """Đọc ``BTC=125,ETH=100`` thành map theo base coin.

    Đây là override có chủ đích cho trường hợp metadata public của sàn không
    công bố leverage bracket. Chuỗi lỗi bị bỏ qua từng phần thay vì làm bot
    ngừng chạy giữa thị trường.
    """
    parsed: Dict[str, float] = {}
    for item in str(raw or "").split(","):
        if "=" not in item:
            continue
        symbol, value = item.rsplit("=", 1)
        base = symbol.strip().upper().split("/", 1)[0].split(":", 1)[0]
        try:
            leverage = float(value)
        except (TypeError, ValueError):
            continue
        if base and leverage >= 1:
            parsed[base] = leverage
    return parsed


# =============================================================================
# 1. EXCHANGE / API CREDENTIALS
# =============================================================================
@dataclass(frozen=True)
class ExchangeConfig:
    """Kết nối tới sàn giao dịch (mặc định Binance Futures, có thể đổi sang Bybit)."""

    exchange_id: str = os.getenv("EXCHANGE_ID", "binance")
    api_key: str = os.getenv("EXCHANGE_API_KEY", "")
    api_secret: str = os.getenv("EXCHANGE_API_SECRET", "")
    testnet: bool = os.getenv("EXCHANGE_TESTNET", "false").lower() == "true"

    # Số request đồng thời tối đa gửi tới sàn -> tránh bị rate-limit/ban IP.
    # Con số này KHÔNG thay thế enableRateLimit của ccxt mà bổ sung thêm
    # một lớp throttle ở tầng ứng dụng (xem utils/rate_limiter.py).
    max_concurrent_requests: int = int(os.getenv("MAX_CONCURRENT_REQUESTS", "15"))
    request_timeout_ms: int = 10_000


@dataclass(frozen=True)
class SentimentAPIConfig:
    """
    Nguồn dữ liệu sentiment: RSS tin tức crypto (MIỄN PHÍ TUYỆT ĐỐI, KHÔNG
    cần API key/đăng ký) + Fear & Greed Index (vĩ mô).

    Trước đây dùng CryptoPanic (cần đăng ký lấy token). Giờ chuyển sang
    quét trực tiếp RSS công khai của các trang tin crypto lớn — các feed
    này tồn tại để mọi người đọc tin miễn phí, không giới hạn, không bao
    giờ cần "API key" (khác CryptoCompare/CCData vốn mới bắt đầu yêu cầu
    key từ giữa 2026). Toàn bộ feed được fetch 1 LẦN duy nhất mỗi chu kỳ
    quét (không phải 1 lần/coin như CryptoPanic trước đây) rồi lọc cục bộ
    theo từng coin -> vừa nhanh hơn, vừa scale tốt khi quét hàng trăm coin.
    """

    fear_greed_url: str = "https://api.alternative.me/fng/"
    # Cache RSS trong khoảng thời gian này trước khi fetch lại (giây).
    # Tin tức không cần refresh mỗi 5 phút -> giảm tải cho các trang nguồn.
    rss_cache_ttl_seconds: int = int(os.getenv("RSS_CACHE_TTL_SECONDS", "600"))
    rss_fetch_timeout_seconds: int = 8
    # Số bài viết tối đa lấy từ MỖI feed (tránh tải cả trăm bài không cần thiết)
    rss_max_items_per_feed: int = 25


# Danh sách RSS feed công khai, ổn định, không cần đăng ký. Có thể thêm/bớt
# tuỳ ý — hệ thống tự bỏ qua feed nào lỗi mà không ảnh hưởng feed khác.
RSS_FEED_URLS: Dict[str, str] = {
    "Cointelegraph": "https://cointelegraph.com/rss",
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "CryptoSlate": "https://cryptoslate.com/feed/",
    "NewsBTC": "https://www.newsbtc.com/feed/",
    "Decrypt": "https://decrypt.co/feed",
    "Bitcoin.com": "https://news.bitcoin.com/feed/",
}

# Nguồn tin VĨ MÔ Mỹ — trực tiếp từ Cục Dự trữ Liên bang (Fed), nguồn CHÍNH
# THỨC, ỔN ĐỊNH TUYỆT ĐỐI, KHÔNG bao giờ cần API key (khác các dịch vụ tin
# tức thương mại có thể đổi chính sách yêu cầu key bất cứ lúc nào). Đây là
# yếu tố vĩ mô ảnh hưởng MẠNH NHẤT tới BTC/toàn thị trường crypto: quyết
# định lãi suất (FOMC), phát biểu của Chủ tịch Fed và các Thống đốc.
MACRO_RSS_FEED_URLS: Dict[str, str] = {
    "Fed Monetary Policy": "https://www.federalreserve.gov/feeds/press_monetary.xml",
    "Fed Press Releases": "https://www.federalreserve.gov/feeds/press_all.xml",
    "Fed Speeches": "https://www.federalreserve.gov/feeds/speeches.xml",
}

# Từ khoá catalyst VĨ MÔ — khác với CATALYST_KEYWORDS_* (đặc thù riêng
# từng coin), nhóm này áp dụng cho TOÀN THỊ TRƯỜNG risk-asset (bao gồm
# crypto). Diễn giải theo hướng "tài sản rủi ro" kinh điển: lãi suất
# thấp/nới lỏng tiền tệ = tiền rẻ hơn, dòng tiền có xu hướng chảy vào tài
# sản rủi ro hơn (bullish); lãi suất cao/thắt chặt = ngược lại (bearish).
MACRO_CATALYST_KEYWORDS_BULLISH: Dict[str, float] = {
    "rate cut": 20.0, "cuts rates": 20.0, "cut interest rates": 20.0,
    "cuts interest rates": 20.0, "cut rates": 18.0,
    "lowers rates": 18.0, "lowers interest rates": 18.0, "rate decrease": 18.0,
    "dovish": 15.0, "pause rate": 12.0, "pauses rate": 12.0, "holds rates": 8.0,
    "quantitative easing": 15.0, "stimulus": 10.0,
}
MACRO_CATALYST_KEYWORDS_BEARISH: Dict[str, float] = {
    "rate hike": -20.0, "raises rates": -20.0, "hikes rates": -20.0,
    "raises interest rates": -20.0, "hikes interest rates": -20.0, "hike rates": -18.0,
    "hawkish": -15.0, "inflation surges": -15.0, "hot inflation": -15.0,
    "inflation rises": -12.0, "quantitative tightening": -15.0,
    "recession fears": -12.0, "recession risk": -12.0, "recession warning": -12.0,
}

# Bảng "bí danh" tên coin: ticker ngắn (vd "OP", "SUI") rất dễ trùng với từ
# tiếng Anh thông thường trong tiêu đề báo, nên với các coin phổ biến, ta
# ưu tiên so khớp theo TÊN ĐẦY ĐỦ (vd "optimism", "sui network") thay vì
# ticker trần để giảm khớp nhầm (false positive). Coin không có trong bảng
# này sẽ fallback về so khớp ticker (có word-boundary) — vẫn hoạt động,
# chỉ kém chính xác hơn với vài ticker ngắn/trùng từ thông dụng.
COIN_NAME_ALIASES: Dict[str, List[str]] = {
    "BTC": ["bitcoin", "btc"], "ETH": ["ethereum", "eth", "ether"],
    "BNB": ["bnb", "binance coin"], "SOL": ["solana", "sol"],
    "XRP": ["xrp", "ripple"], "ADA": ["cardano", "ada"],
    "DOGE": ["dogecoin", "doge"], "AVAX": ["avalanche", "avax"],
    "DOT": ["polkadot", "dot"], "LINK": ["chainlink", "link"],
    "TRX": ["tron", "trx"], "POL": ["polygon", "pol", "matic"],
    "LTC": ["litecoin", "ltc"], "BCH": ["bitcoin cash", "bch"],
    "ATOM": ["cosmos", "atom"], "UNI": ["uniswap", "uni"],
    "ETC": ["ethereum classic", "etc"], "XLM": ["stellar", "xlm"],
    "NEAR": ["near protocol", "near"], "APT": ["aptos", "apt"],
    "ARB": ["arbitrum", "arb"], "OP": ["optimism"],
    "FIL": ["filecoin", "fil"], "IMX": ["immutable", "imx"],
    "INJ": ["injective", "inj"], "SUI": ["sui network", "sui"],
    "TIA": ["celestia", "tia"], "SEI": ["sei network", "sei"],
    "RENDER": ["render token", "render network", "render", "rndr"],
    "S": ["sonic labs", "sonic chain", "fantom", "ftm"],
    "AAVE": ["aave"], "MKR": ["makerdao", "maker protocol"],
    "SNX": ["synthetix", "snx"], "GRT": ["the graph", "graph protocol"],
    "SAND": ["the sandbox", "sandbox game"], "MANA": ["decentraland", "mana"],
    "AXS": ["axie infinity", "axs"], "EGLD": ["multiversx", "elrond"],
    "THETA": ["theta network", "theta token"], "FLOW": ["flow blockchain"],
    "CHZ": ["chiliz", "chz"], "KAVA": ["kava"],
    "CRV": ["curve finance", "curve dao"], "COMP": ["compound finance"],
    "ZEC": ["zcash", "zec"], "ALGO": ["algorand", "algo"],
    "ICP": ["internet computer", "icp"], "HBAR": ["hedera", "hbar"],
    "VET": ["vechain", "vet"], "XMR": ["monero", "xmr"],
    "GALA": ["gala games"], "APE": ["apecoin"],
    "DYDX": ["dydx"], "GMX": ["gmx"],
    "PEPE": ["pepe coin", "pepecoin"], "WIF": ["dogwifhat"],
    "BONK": ["bonk"], "FLOKI": ["floki inu", "floki coin"],
    "ORDI": ["ordi", "ordinals"], "JTO": ["jito"],
    "PYTH": ["pyth network"], "STRK": ["starknet"],
    "ENA": ["ethena"], "ONDO": ["ondo finance"],
    "TAO": ["bittensor", "tao"], "FET": ["fetch.ai", "fetch ai"],
    "WLD": ["worldcoin"], "JUP": ["jupiter exchange", "jupiter dex"],
    "TON": ["toncoin", "the open network"], "SHIB": ["shiba inu"],
    "RUNE": ["thorchain"],
}


# =============================================================================
# TỪ KHÓA "CATALYST" — sự kiện tin tức có khả năng tạo ra một CON SÓNG giá
# =============================================================================
# Đây là danh sách từ khóa (tiếng Anh, vì tiêu đề RSS tin tức chủ yếu tiếng
# Anh) được quét trong tiêu đề bài viết để phát hiện SỚM các sự kiện thường
# đi kèm biến động giá mạnh, bổ sung thêm tín hiệu ngoài phân tích kỹ thuật
# thuần tuý. Mỗi từ khóa có trọng số ảnh hưởng riêng (điểm cộng/trừ vào
# Sentiment_Score), từ khóa càng "nặng" (vd hack, ETF approval) càng ảnh
# hưởng nhiều. Danh sách này có thể mở rộng tuỳ nhu cầu.
CATALYST_KEYWORDS_BULLISH: Dict[str, float] = {
    "etf approval": 25.0,
    "etf approved": 25.0,
    "spot etf": 15.0,
    "mainnet launch": 12.0,
    "partnership": 8.0,
    "integrat": 6.0,       # bắt "integration"/"integrates"
    "listing": 10.0,
    "listed on": 10.0,
    "upgrade": 6.0,
    "adoption": 8.0,
    "institutional": 8.0,
    "buyback": 8.0,
    "halving": 10.0,
    "acquisition": 6.0,
}
CATALYST_KEYWORDS_BEARISH: Dict[str, float] = {
    "hack": -25.0,
    "hacked": -25.0,
    "exploit": -22.0,
    "rug pull": -25.0,
    "lawsuit": -15.0,
    "sued": -15.0,
    "sec charges": -18.0,
    "ban": -15.0,
    "banned": -15.0,
    "delist": -15.0,
    "investigation": -12.0,
    "bankrupt": -20.0,
    "insolven": -20.0,     # bắt "insolvency"/"insolvent"
    "outage": -8.0,
    "vulnerability": -12.0,
}


# =============================================================================
# 2. COIN UNIVERSE (VŨ TRỤ COIN — KHÔNG CÒN GIỚI HẠN CỨNG 100)
# =============================================================================
# Đây CHỈ là danh sách "hạt giống" dự phòng (fallback), dùng khi không thể
# fetch động từ sàn (mất mạng, sàn lỗi API...). Trong vận hành thực tế,
# scanner_core gọi DataCollector.get_top_n_usdt_pairs() để lấy TẤT CẢ cặp
# USDT đạt ngưỡng thanh khoản tối thiểu (xem ScannerConfig.min_quote_volume_usdt
# bên dưới) — số lượng thực tế thường là 200-400+ coin tuỳ thời điểm thị
# trường, KHÔNG còn giới hạn cứng ở 100 nữa.
DEFAULT_FALLBACK_USDT_PAIRS: List[str] = [
    "BTC/USDT", "ETH/USDT", "BNB/USDT", "SOL/USDT", "XRP/USDT",
    "ADA/USDT", "DOGE/USDT", "AVAX/USDT", "DOT/USDT", "LINK/USDT",
    "TRX/USDT", "POL/USDT", "LTC/USDT", "BCH/USDT", "ATOM/USDT",
    "UNI/USDT", "ETC/USDT", "XLM/USDT", "NEAR/USDT", "APT/USDT",
    "ARB/USDT", "OP/USDT", "FIL/USDT", "IMX/USDT", "INJ/USDT",
    "SUI/USDT", "TIA/USDT", "SEI/USDT", "RENDER/USDT", "S/USDT",
    "AAVE/USDT", "MKR/USDT", "SNX/USDT", "GRT/USDT", "SAND/USDT",
    "MANA/USDT", "AXS/USDT", "EGLD/USDT", "THETA/USDT", "EOS/USDT",
    "XTZ/USDT", "FLOW/USDT", "CHZ/USDT", "KAVA/USDT", "CRV/USDT",
    "COMP/USDT", "ENJ/USDT", "ZEC/USDT", "DASH/USDT", "WAVES/USDT",
    "1INCH/USDT", "YFI/USDT", "ALGO/USDT", "ICP/USDT", "HBAR/USDT",
    "VET/USDT", "XMR/USDT", "KSM/USDT", "ZIL/USDT", "BAT/USDT",
    "ANKR/USDT", "CELO/USDT", "RVN/USDT", "QTUM/USDT", "LRC/USDT",
    "STORJ/USDT", "SKL/USDT", "CTSI/USDT", "ONT/USDT", "ICX/USDT",
    "ZRX/USDT", "BAND/USDT", "KNC/USDT", "REN/USDT", "NKN/USDT",
    "OGN/USDT", "DENT/USDT", "HOT/USDT", "SC/USDT", "IOST/USDT",
    "IOTA/USDT", "NEO/USDT", "GALA/USDT", "APE/USDT", "DYDX/USDT",
    "GMX/USDT", "PEPE/USDT", "WIF/USDT", "BONK/USDT", "FLOKI/USDT",
    "ORDI/USDT", "JTO/USDT", "PYTH/USDT", "STRK/USDT", "W/USDT",
    "ENA/USDT", "ONDO/USDT", "TAO/USDT", "FET/USDT", "WLD/USDT",
]


# =============================================================================
# 3. NGƯỠNG CHỈ BÁO KỸ THUẬT
# =============================================================================
@dataclass(frozen=True)
class IndicatorThresholds:
    """Tham số cho toàn bộ chỉ báo kỹ thuật dùng trong ta_engine.py."""

    # --- RSI / Stochastic RSI ---
    rsi_period: int = 14
    rsi_overbought: float = 70.0
    rsi_oversold: float = 30.0
    stoch_rsi_period: int = 14
    stoch_k: int = 3
    stoch_d: int = 3
    stoch_overbought: float = 80.0
    stoch_oversold: float = 20.0

    # --- EMA Ribbon ---
    ema_fast: int = 20
    ema_mid: int = 50
    ema_slow: int = 200

    # --- MACD ---
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9

    # --- SuperTrend ---
    supertrend_period: int = 10
    supertrend_multiplier: float = 3.0

    # --- Bollinger Bands ---
    bb_period: int = 20
    bb_std: float = 2.0
    # Bandwidth percentile (rolling) dưới ngưỡng này = đang "squeeze" (nén biến động)
    bb_squeeze_percentile: float = 20.0

    # --- ATR (đo biến động, dùng để tính SL) ---
    atr_period: int = 14

    # --- Volume ---
    # Volume hiện tại >= trung bình 20 kỳ * hệ số này -> coi là "volume spike"
    volume_spike_multiplier: float = 1.5

    # --- ADX / DI (đo SỨC MẠNH xu hướng, không phải hướng) ---
    # ADX < 20 = thị trường đi ngang/nhiễu (choppy); ADX > 25 = xu hướng thực sự
    # đang hình thành -> dùng để lọc bỏ tín hiệu giả khi thị trường sideway.
    adx_period: int = 14
    adx_trend_threshold: float = 25.0

    # --- Donchian Channel Breakout ("đón sóng" / catch-the-wave) ---
    # Giá phá vỡ đỉnh/đáy N kỳ gần nhất = một con sóng xu hướng MỚI có thể
    # đang bắt đầu (nguyên lý kinh điển của trường phái Turtle Trading).
    donchian_period: int = 20

    # --- Ichimoku Cloud (xác nhận xu hướng đa đường, dùng vị trí giá so với mây) ---
    ichimoku_tenkan: int = 9
    ichimoku_kijun: int = 26
    ichimoku_senkou_b: int = 52

    # --- Rate of Change / Momentum (đo tốc độ thay đổi giá -> sóng đang mạnh
    # dần hay yếu dần) ---
    roc_period: int = 10


@dataclass(frozen=True)
class ConsensusConfig:
    """
    Gate đồng thuận giữa các family: trend structure, momentum oscillator,
    trend strength và breakout. Mỗi family có tối đa một vote có hướng;
    hoà là trung lập. Đây là nhóm theo công thức, không phải kiểm định
    tính độc lập thống kê hay xác suất lệnh thắng.
    """

    # 0.65 vẫn nhận 2/3 hoặc 3/4 family có hướng, loại 1/2. Sau trộn
    # trọng số timeframe tỷ lệ có nhiều mức hơn 0.5, 2/3, 0.75, 1.0.
    # Giữ default đến khi có đối chiếu grade trên bars thực tế trước merge.
    min_confluence_ratio: float = float(os.getenv("MIN_CONFLUENCE_RATIO", "0.65"))

    # Gate B dùng cùng phép đo family; không tự hạ ngưỡng để bù số setup.
    qualified_min_confluence_ratio: float = float(
        os.getenv("QUALIFIED_MIN_CONFLUENCE_RATIO", "0.58")
    )


@dataclass(frozen=True)
class ScalpConfig:
    """
    Cấu hình module SCALPING — áp dụng "Triple Screen Trading System" của
    Alexander Elder (trích từ "Trading for a Living"), một trong những
    phương pháp đa khung thời gian kinh điển và được kiểm chứng nhiều nhất
    trong giới trading chuyên nghiệp:

      - Màn hình 1 (TIDE / con nước — xu hướng lớn): dùng khung 1h (đã có
        sẵn từ ta_engine) để xác định hướng giao dịch CHỦ ĐẠO. Chỉ giao
        dịch THEO hướng con nước, không đánh ngược.
      - Màn hình 2 (WAVE / con sóng — thời điểm vào lệnh): dùng RSI trên
        khung 15m và 5m để tìm thời điểm giá đang "chỉnh" (pullback) NGƯỢC
        hướng con nước tạm thời — đây chính là cơ hội "hứng đợt chỉnh giá"
        để vào lệnh THEO con nước với giá tốt hơn.
      - Màn hình 3 (RIPPLE / gợn sóng — kích hoạt lệnh): dùng RSI khung 1m
        làm tín hiệu xác nhận cuối cùng, tinh chỉnh điểm vào lệnh.

    Kèm theo đó là một biến thể RSI cực ngắn kiểu Larry Connors (RSI-2,
    từ "Short Term Trading Strategies That Work") để bắt các điểm đảo
    chiều cực đoan trên khung 1m — nơi RSI chuẩn (14) phản ứng quá chậm.
    """

    enabled: bool = os.getenv("SCALP_ENABLED", "true").lower() == "true"

    # Khung thời gian riêng cho scalp — KHÔNG dùng chung với TIMEFRAMES
    # (swing) để tránh làm nhiễu Trend_Score/confluence chính bằng dữ liệu
    # quá ngắn hạn. 1h được lấy lại từ dữ liệu ta_engine đã có sẵn (không
    # fetch thêm); chỉ 1m/5m/15m là fetch mới, và 15m cũng có thể tái dùng
    # từ dữ liệu swing nếu đã fetch.
    fine_timeframes: List[str] = field(default_factory=lambda: ["1m", "5m", "15m"])
    tide_timeframe: str = "1h"

    rsi_period: int = 14           # RSI chuẩn cho khung 15m/5m (Màn hình 2)
    rsi_fast_period: int = 2       # RSI-2 kiểu Larry Connors cho khung 1m (Màn hình 3)

    oversold_threshold: float = 30.0   # RSI(14) dưới mức này = quá bán (dip trong xu hướng tăng)
    overbought_threshold: float = 70.0  # RSI(14) trên mức này = quá mua (bounce trong xu hướng giảm)
    rsi2_extreme_low: float = 10.0      # RSI-2 dưới mức này = cực đoan quá bán (chuẩn Connors)
    rsi2_extreme_high: float = 90.0     # RSI-2 trên mức này = cực đoan quá mua

    # Ngưỡng để xác định "con nước" (tide) rõ ràng trên khung 1h — dùng
    # trend_sub_score sẵn có từ ta_engine (0-100).
    tide_bullish_threshold: float = 60.0
    tide_bearish_threshold: float = 40.0
    # Confluence tối thiểu của khung 1h để coi con nước là đáng tin (lọc
    # bớt trường hợp 1h chỉ "tình cờ" lệch hướng mà không có sự đồng thuận
    # kỹ thuật thật sự phía sau).
    min_tide_confluence: float = 0.55

    # Cần tối thiểu bao nhiêu trong số khung 15m/5m xác nhận quá mua/bán
    # (Màn hình 2) thì mới coi là có "con sóng" hợp lệ để hứng.
    min_wave_screens_agree: int = 1

    # Chỉ fetch thêm dữ liệu 1m/5m cho tối đa N coin có "con nước" rõ nhất
    # mỗi chu kỳ (thay vì toàn bộ vũ trụ coin) — vừa tiết kiệm rate-limit
    # vừa đúng tinh thần Triple Screen (chỉ tìm thời điểm vào lệnh SAU KHI
    # đã xác định được xu hướng lớn đáng tin, không phải với mọi coin).
    max_tide_candidates: int = 30

    # Sizing riêng cho scalp — SIẾT CHẶT hơn nhiều so với swing trade, đúng
    # phong cách scalping thật (nhiều lệnh nhỏ, R:R khiêm tốn, thắng nhanh).
    atr_sl_multiplier: float = 0.8
    tp_rr: float = 1.2

    top_signals_count: int = 5


@dataclass(frozen=True)
class MarketDataConfig:
    """
    Dữ liệu vốn hóa thị trường: CoinGecko Public API (keyless, KHÔNG cần
    đăng ký/API key). Dùng endpoint /coins/markets — trả về market_cap,
    fully_diluted_valuation (FDV), circulating_supply, total_supply cho
    TỐI ĐA 250 coin/request, sắp theo vốn hóa giảm dần. Cũng giống RSS,
    fetch 1 LẦN/chu kỳ (bulk), dùng lại cho mọi coin — không gọi riêng
    từng coin để tránh vượt rate-limit (API keyless giới hạn thấp hơn
    nhiều so với bản có key, ~10-30 request/phút).
    """

    coingecko_url: str = "https://api.coingecko.com/api/v3/coins/markets"
    cache_ttl_seconds: int = int(os.getenv("MARKET_DATA_CACHE_TTL_SECONDS", "600"))
    fetch_timeout_seconds: int = 15
    pages_to_fetch: int = 2   # 2 trang x 250 coin = 500 coin, phủ gần hết USDT pairs đang giao dịch
    per_page: int = 250

    # --- Ngưỡng cảnh báo rủi ro cấu trúc thị trường ---
    # Market Cap / FDV thấp = phần lớn nguồn cung CHƯA lưu hành (đang khoá/
    # vesting) -> rủi ro pha loãng cao khi mở khoá trong tương lai, giá dễ
    # bị "đẩy lên cao rồi rớt" khi cung mới đổ ra thị trường.
    dilution_risk_threshold: float = 0.40   # MC/FDV < 40% -> cảnh báo
    # Volume 24h / Market Cap quá cao so với bình thường (~2-15%/ngày) là
    # dấu hiệu giao dịch bất thường/khả năng bị "bơm" (pump) trong thời gian ngắn.
    turnover_pump_threshold: float = 0.50   # Volume/MC > 50% -> cảnh báo


@dataclass(frozen=True)
class NewsMonitorConfig:
    """
    Giám sát tin tức TẦN SUẤT CAO, ĐỘC LẬP với chu kỳ quét chính (mặc định
    60 giây) — mục tiêu "đưa ra lệnh nhanh nhất có thể" khi có tin breaking,
    thay vì phải đợi chu kỳ quét tiếp theo.
    """

    enabled: bool = os.getenv("NEWS_MONITOR_ENABLED", "true").lower() == "true"
    poll_interval_seconds: int = int(os.getenv("NEWS_POLL_INTERVAL_SECONDS", "90"))
    # |catalyst_boost| của MỘT bài viết phải đạt mức này mới coi là "breaking"
    # đủ mạnh để cảnh báo ngay (tránh spam với tin tức nhỏ nhặt).
    breaking_catalyst_threshold: float = 15.0
    # Không cảnh báo lại cùng 1 coin trong khoảng thời gian này, kể cả khi
    # có thêm bài viết mới về cùng sự kiện (tránh spam nhiều tin trùng lặp).
    cooldown_seconds: int = 1800
    # Giới hạn bộ nhớ theo dõi tiêu đề đã thấy (tránh phình bộ nhớ vô hạn
    # khi chạy nền dài hạn).
    seen_titles_max: int = 1500
    # Danh sách coin theo dõi được refresh theo chu kỳ riêng (độc lập với
    # vòng quét chính) để module này tự chạy được mà không phụ thuộc timing
    # của ScannerCore.
    universe_refresh_seconds: int = 600


@dataclass(frozen=True)
class MacroConfig:
    """
    Cấu hình phát hiện tin tức VĨ MÔ (Fed/lãi suất) và cơ chế "chọn đồng
    có lợi nhất" thay vì cảnh báo dàn trải: khi tin vĩ mô ảnh hưởng BTC,
    hệ thống KHÔNG cố so khớp tin đó với từng coin riêng lẻ (tin vĩ mô
    hiếm khi nhắc tên altcoin cụ thể) — thay vào đó tính TƯƠNG QUAN giữa
    BTC và các coin khác từ dữ liệu ĐÃ CÓ SẴN (không fetch thêm), rồi chỉ
    chọn ra TOP-K coin tương quan cao nhất (nhiều khả năng bị ảnh hưởng
    CÙNG HƯỚNG với BTC nhất) để cảnh báo — vừa nhanh, vừa đúng trọng tâm.
    """

    enabled: bool = os.getenv("MACRO_MONITOR_ENABLED", "true").lower() == "true"
    # Ngưỡng thấp hơn catalyst crypto thông thường vì tin chính sách tiền
    # tệ của Fed luôn có tầm ảnh hưởng lớn, kể cả khi từ ngữ không "giật gân".
    breaking_threshold: float = 12.0
    # Số nến 1h gần nhất dùng để tính tương quan (tái sử dụng dữ liệu đã
    # fetch từ chu kỳ quét chính gần nhất — KHÔNG fetch thêm).
    correlation_lookback_periods: int = 50
    min_correlation: float = 0.5    # chỉ xét coin có |correlation| >= mức này
    top_k: int = 5                  # tối đa 5 coin "hưởng lợi nhất" mỗi sự kiện vĩ mô


@dataclass(frozen=True)
class TimeframeConfig:
    """Đa khung thời gian phân tích + trọng số đóng góp vào Trend_Score tổng hợp."""

    timeframes: List[str] = field(default_factory=lambda: ["15m", "1h", "4h", "1d"])
    ohlcv_limit: int = 250  # đủ nến để tính EMA200 ổn định

    # Khung lớn hơn phản ánh xu hướng bền vững hơn -> trọng số cao hơn.
    # Tổng các trọng số PHẢI = 1.0 (được validate() kiểm tra ở dưới).
    timeframe_weights: Dict[str, float] = field(
        default_factory=lambda: {"15m": 0.15, "1h": 0.25, "4h": 0.30, "1d": 0.30}
    )
    # Volume dùng để ra timing nên khung ngắn phải nặng hơn. Chỉ nến đã đóng
    # được đưa vào, và 15m/1h vẫn cần phản ứng nhanh hơn 4h/1D trước một
    # volume impulse mới.
    volume_timeframe_weights: Dict[str, float] = field(
        default_factory=lambda: {"15m": 0.35, "1h": 0.35, "4h": 0.20, "1d": 0.10}
    )

    def validate(self) -> None:
        total = sum(self.timeframe_weights.get(tf, 0.0) for tf in self.timeframes)
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"timeframe_weights phải có tổng = 1.0, hiện tại = {total}")
        volume_total = sum(self.volume_timeframe_weights.get(tf, 0.0) for tf in self.timeframes)
        if abs(volume_total - 1.0) > 1e-6:
            raise ValueError(
                f"volume_timeframe_weights phải có tổng = 1.0, hiện tại = {volume_total}"
            )


# =============================================================================
# 4. TRỌNG SỐ MÔ HÌNH MULTI-FACTOR SCORING
# =============================================================================
@dataclass(frozen=True)
class ModelWeights:
    """
    Trọng số cho công thức tổng hợp điểm:

        Total_Score = w_trend * Trend_Score
                    + w_vol   * Volume_Score
                    + w_deriv * Derivatives_Score
                    + w_sent  * Sentiment_Score

    Mỗi Score con nằm trong [0, 100]; Total_Score cũng nằm trong [0, 100].
    Tổng 4 trọng số PHẢI = 1.0 để giữ thang điểm không bị lệch.
    """

    # Volume/dòng tiền là trục chính. Trend chỉ cho biết bối cảnh; nếu dòng
    # tiền thực tế đi ngược thì hệ thống không cố chấp bám theo chỉ báo giá.
    w_trend: float = 0.30
    w_vol: float = 0.45
    w_deriv: float = 0.15
    w_sent: float = 0.10

    def validate(self) -> None:
        total = self.w_trend + self.w_vol + self.w_deriv + self.w_sent
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"Model weights phải có tổng = 1.0, hiện tại = {total}")


# =============================================================================
# 5. QUẢN TRỊ RỦI RO (RISK MANAGEMENT)
# =============================================================================
@dataclass(frozen=True)
class RiskConfig:
    """Tham số dùng để build Entry/SL/TP dựa trên ATR và ngưỡng phân loại tín hiệu."""

    atr_sl_multiplier: float = 1.5    # SL = Entry -/+ ATR * hệ số này
    tp1_rr: float = 1.5               # TP1 = risk:reward 1.5R
    tp2_rr: float = 3.0               # TP2 = risk:reward 3.0R
    max_risk_per_trade_pct: float = 1.0  # % vốn rủi ro tối đa mỗi lệnh (tham khảo)

    strong_bullish_threshold: float = float(os.getenv("STRONG_BULLISH_THRESHOLD", "70"))
    strong_bearish_threshold: float = float(os.getenv("STRONG_BEARISH_THRESHOLD", "30"))

    # Dải QUALIFIED tạo setup hạng B sớm hơn khi volume/trend đã cùng phe,
    # sau đó vẫn phải qua taker flow, thanh khoản và R:R ở vòng cuối.
    qualified_bullish_threshold: float = float(
        os.getenv("QUALIFIED_BULLISH_THRESHOLD", "64")
    )
    qualified_bearish_threshold: float = float(
        os.getenv("QUALIFIED_BEARISH_THRESHOLD", "36")
    )
    qualified_bullish_trend: float = float(os.getenv("QUALIFIED_BULLISH_TREND", "53"))
    qualified_bearish_trend: float = float(os.getenv("QUALIFIED_BEARISH_TREND", "47"))


@dataclass(frozen=True)
class VolumeFlowConfig:
    """Ngưỡng xác nhận hướng đi bằng dòng tiền/khối lượng thực tế."""

    lookback_periods: int = 20
    bullish_score_threshold: float = float(os.getenv("VOLUME_BULLISH_SCORE", "62"))
    bearish_score_threshold: float = float(os.getenv("VOLUME_BEARISH_SCORE", "38"))
    min_relative_volume: float = float(os.getenv("MIN_RELATIVE_VOLUME", "1.05"))
    min_timeframe_alignment: float = float(os.getenv("MIN_VOLUME_ALIGNMENT", "0.55"))

    # Sàn tối thiểu cho hạng B. Hướng volume vẫn bắt buộc rõ và cùng phe;
    # chỉ nới vừa đủ để phát hiện giai đoạn đầu của một nhịp tăng/giảm.
    qualified_bullish_score_threshold: float = float(
        os.getenv("QUALIFIED_VOLUME_BULLISH_SCORE", "60")
    )
    qualified_bearish_score_threshold: float = float(
        os.getenv("QUALIFIED_VOLUME_BEARISH_SCORE", "40")
    )
    qualified_min_relative_volume: float = float(
        os.getenv("QUALIFIED_MIN_RELATIVE_VOLUME", "1.00")
    )
    qualified_min_timeframe_alignment: float = float(
        os.getenv("QUALIFIED_MIN_VOLUME_ALIGNMENT", "0.50")
    )


@dataclass(frozen=True)
class MoverConfig:
    """Phát hiện coin đang được đẩy/sập mạnh cho thông báo số 2."""

    min_price_change_24h_pct: float = float(os.getenv("MOVER_MIN_CHANGE_24H_PCT", "5"))
    min_relative_volume: float = float(os.getenv("MOVER_MIN_RELATIVE_VOLUME", "1.35"))
    max_per_side: int = int(os.getenv("MOVER_MAX_PER_SIDE", "5"))


@dataclass(frozen=True)
class LiquidityConfig:
    """Sổ lệnh live + vùng retest và bộ lọc chất lượng setup."""

    order_book_limit: int = int(os.getenv("ORDER_BOOK_LIMIT", "100"))
    max_candidates: int = int(os.getenv("LIQUIDITY_MAX_CANDIDATES", "24"))
    depth_range_pct: float = float(os.getenv("ORDER_BOOK_DEPTH_RANGE_PCT", "5")) / 100.0
    cluster_width_bps: float = float(os.getenv("LIQUIDITY_CLUSTER_BPS", "20"))
    taker_flow_period: str = os.getenv("TAKER_FLOW_PERIOD", "15m")
    taker_flow_limit: int = int(os.getenv("TAKER_FLOW_LIMIT", "4"))
    max_entry_distance_atr: float = float(os.getenv("MAX_ENTRY_DISTANCE_ATR", "3"))
    entry_zone_half_width_atr: float = float(os.getenv("ENTRY_ZONE_HALF_WIDTH_ATR", "0.15"))
    min_setup_score: float = float(os.getenv("MIN_SETUP_SCORE", "68"))
    min_qualified_setup_score: float = float(os.getenv("MIN_QUALIFIED_SETUP_SCORE", "62"))
    min_qualified_risk_reward: float = float(os.getenv("MIN_QUALIFIED_RR", "1.20"))
    top_setups_count: int = int(os.getenv("TOP_SETUPS_COUNT", "10"))
    # Resting wall có thể bị rút/spoof. Chỉ cho phép nó dịch entry/TP sau khi
    # xuất hiện ổn định qua nhiều snapshot độc lập trong một cửa sổ ngắn.
    persistence_min_observations: int = max(
        2, int(os.getenv("LIQUIDITY_PERSISTENCE_MIN_OBSERVATIONS", "3"))
    )
    persistence_tolerance_bps: float = max(
        1.0, float(os.getenv("LIQUIDITY_PERSISTENCE_TOLERANCE_BPS", "35"))
    )
    persistence_max_age_seconds: int = max(
        60, int(os.getenv("LIQUIDITY_PERSISTENCE_MAX_AGE_SECONDS", "600"))
    )
    persistent_wall_price_adjustment_enabled: bool = os.getenv(
        "LIQUIDITY_PERSISTENT_WALL_PRICE_ADJUSTMENT", "true"
    ).lower() == "true"


# =============================================================================
# 6. FUNDING / BASIS / CHI PHÍ GIỮ LỆNH
# =============================================================================
@dataclass(frozen=True)
class FundingConfig:
    """Funding-aware setup cho hợp đồng perpetual.

    Funding là khoản chuyển giao giữa LONG và SHORT tại đúng thời điểm
    thanh toán, không phải tín hiệu đảo chiều độc lập. Bot dùng nó theo ba
    lớp: đo crowding cùng OI/basis, điều chỉnh giá limit trong vùng retest,
    và loại setup có R:R sau funding không còn đủ tốt.
    """

    # Horizon dùng để ước tính kinh tế của setup. 12h khớp mặc định 48 nến
    # 15m của learning label; có thể chỉnh theo phong cách giữ lệnh thực tế.
    expected_holding_hours: float = max(
        0.25, float(os.getenv("FUNDING_EXPECTED_HOLD_HOURS", "12"))
    )
    history_limit: int = max(2, int(os.getenv("FUNDING_HISTORY_LIMIT", "6")))
    refresh_seconds: int = max(15, int(os.getenv("FUNDING_REFRESH_SECONDS", "60")))
    default_interval_hours: float = max(
        1.0, float(os.getenv("FUNDING_DEFAULT_INTERVAL_HOURS", "8"))
    )
    # 0.30%/kỳ đã là vùng crowding rất mạnh với đa số perpetual. Cap/floor
    # động của từng contract vẫn được lấy trực tiếp từ sàn.
    extreme_rate_pct: float = max(
        0.01, float(os.getenv("FUNDING_EXTREME_RATE_PCT", "0.30"))
    )
    basis_extreme_pct: float = max(
        0.01, float(os.getenv("FUNDING_BASIS_EXTREME_PCT", "0.20"))
    )
    # Funding không được kéo entry ra khỏi vùng cấu trúc; midpoint chỉ dịch
    # về mép có lợi tối đa phần ATR này.
    max_entry_adjustment_atr: float = max(
        0.0, float(os.getenv("FUNDING_MAX_ENTRY_ADJUSTMENT_ATR", "0.15"))
    )
    setup_score_adjustment_cap: float = max(
        0.0, float(os.getenv("FUNDING_SETUP_SCORE_CAP", "6"))
    )
    notify_delta_bps: float = max(
        0.0, float(os.getenv("SETUP_NOTIFY_FUNDING_DELTA_BPS", "5"))
    )


# =============================================================================
# 7. CHẤT LƯỢNG DỮ LIỆU / POINT-IN-TIME
# =============================================================================
@dataclass(frozen=True)
class DataQualityConfig:
    """Quality gate dùng chung cho mọi coin trong cùng một scan cutoff."""

    candle_close_grace_ms: int = max(
        0, int(os.getenv("DATA_CANDLE_CLOSE_GRACE_MS", "2000"))
    )
    stale_after_intervals: int = max(
        1, int(os.getenv("DATA_STALE_AFTER_INTERVALS", "3"))
    )
    # Futures thanh khoản cao phải liên tục trong cửa sổ indicator live.
    # Historical collector vẫn lưu series có gap, nhưng bootstrap sẽ loại
    # riêng sample nào có gap trong đúng lookback point-in-time của nó.
    max_missing_ratio: float = max(
        0.0, min(1.0, float(os.getenv("DATA_MAX_MISSING_RATIO", "0")))
    )
    max_gap_intervals: int = max(
        0, int(os.getenv("DATA_MAX_GAP_INTERVALS", "0"))
    )
    alignment_tolerance_ms: int = max(
        0, int(os.getenv("DATA_ALIGNMENT_TOLERANCE_MS", "1"))
    )
    server_time_refresh_seconds: int = max(
        30, int(os.getenv("DATA_SERVER_TIME_REFRESH_SECONDS", "300"))
    )
    clock_skew_warn_ms: int = max(
        250, int(os.getenv("DATA_CLOCK_SKEW_WARN_MS", "2000"))
    )


# =============================================================================
# 8. VÒNG ĐỜI SETUP RETEST / QUẢN LÝ LỆNH PAPER
# =============================================================================
@dataclass(frozen=True)
class TradeLifecycleConfig:
    """Policy causal để đánh giá setup; chưa bao giờ tự gửi lệnh thật."""

    policy_version: str = os.getenv(
        "PLAN_POLICY_VERSION", "confirmed-partial-v1"
    ).strip()
    require_retest_confirmation: bool = (
        os.getenv("PLAN_REQUIRE_RETEST_CONFIRMATION", "true").lower() == "true"
    )
    entry_expiry_bars: int = max(1, int(os.getenv("PLAN_ENTRY_EXPIRY_BARS", "8")))
    confirmation_max_bars: int = max(
        1, int(os.getenv("PLAN_CONFIRMATION_MAX_BARS", "2"))
    )
    partial_tp_r: float = max(0.0, float(os.getenv("PLAN_PARTIAL_TP_R", "0.8")))
    partial_tp_fraction: float = max(
        0.0, min(1.0, float(os.getenv("PLAN_PARTIAL_TP_FRACTION", "0.5")))
    )
    break_even_trigger_r: float = max(
        0.0, float(os.getenv("PLAN_BREAK_EVEN_TRIGGER_R", "1.0"))
    )
    time_stop_bars: int = max(1, int(os.getenv("PLAN_TIME_STOP_BARS", "12")))
    time_stop_min_mfe_r: float = max(
        0.0, float(os.getenv("PLAN_TIME_STOP_MIN_MFE_R", "0.3"))
    )
    outcome_minimum_sample: int = max(
        20, int(os.getenv("OUTCOME_MINIMUM_SAMPLE", "100"))
    )
    # Meta-label chỉ học câu hỏi "có nên nhận setup này không" từ outcome
    # đã fill, tách biệt hoàn toàn với model dự đoán hướng hiện tại.
    meta_min_samples: int = max(
        100, int(os.getenv("META_LABEL_MIN_SAMPLES", "300"))
    )
    meta_auto_train: bool = (
        os.getenv("META_LABEL_AUTO_TRAIN", "true").lower() == "true"
    )
    meta_probability_threshold: float = max(
        0.50, min(0.95, float(os.getenv("META_LABEL_THRESHOLD", "0.60")))
    )


@dataclass(frozen=True)
class ExitPolicyLabConfig:
    """Research-only gate cho các biến thể thoát lệnh.

    Lab chỉ replay policy trên dữ liệu point-in-time và ghi báo cáo candidate.
    Nó không sửa ``TRADE_LIFECYCLE`` và không được quyền tự áp dụng policy.
    """

    enabled: bool = os.getenv("EXIT_POLICY_LAB_ENABLED", "true").lower() == "true"
    lab_version: str = os.getenv("EXIT_POLICY_LAB_VERSION", "exit-lab-v1").strip()
    research_fraction: float = float(
        os.getenv("EXIT_POLICY_LAB_RESEARCH_FRACTION", "0.70")
    )
    min_total_filled: int = max(
        20, int(os.getenv("EXIT_POLICY_LAB_MIN_TOTAL_FILLED", "100"))
    )
    min_research_filled: int = max(
        10, int(os.getenv("EXIT_POLICY_LAB_MIN_RESEARCH_FILLED", "60"))
    )
    min_holdout_filled: int = max(
        10, int(os.getenv("EXIT_POLICY_LAB_MIN_HOLDOUT_FILLED", "30"))
    )
    min_holdout_improvement_r: float = float(
        os.getenv("EXIT_POLICY_LAB_MIN_HOLDOUT_IMPROVEMENT_R", "0.05")
    )
    min_holdout_profit_factor: float = float(
        os.getenv("EXIT_POLICY_LAB_MIN_HOLDOUT_PROFIT_FACTOR", "1.0")
    )
    max_drawdown_worsening_r: float = max(
        0.0, float(os.getenv("EXIT_POLICY_LAB_MAX_DRAWDOWN_WORSENING_R", "0.50"))
    )

    def validate(self) -> None:
        if not self.lab_version:
            raise ValueError("EXIT_POLICY_LAB_VERSION không được để trống")
        if not 0.5 <= self.research_fraction <= 0.9:
            raise ValueError(
                "EXIT_POLICY_LAB_RESEARCH_FRACTION phải nằm trong [0.5, 0.9]"
            )
        if self.min_holdout_profit_factor < 0:
            raise ValueError("EXIT_POLICY_LAB_MIN_HOLDOUT_PROFIT_FACTOR phải >= 0")


@dataclass(frozen=True)
class EntryPolicyLabConfig:
    """Research-only gate cho các biến thể xác nhận entry.

    Candidate chỉ được chọn trên research và kiểm tra đúng một lần trên
    holdout có purge gap. Lab không sửa ``TRADE_LIFECYCLE``, không đổi setup
    live và không được quyền cấp vốn/đặt lệnh.
    """

    enabled: bool = os.getenv("ENTRY_POLICY_LAB_ENABLED", "true").lower() == "true"
    lab_version: str = os.getenv(
        "ENTRY_POLICY_LAB_VERSION", "entry-lab-v1"
    ).strip()
    research_fraction: float = float(
        os.getenv("ENTRY_POLICY_LAB_RESEARCH_FRACTION", "0.70")
    )
    min_total_terminal: int = max(
        100, int(os.getenv("ENTRY_POLICY_LAB_MIN_TOTAL_TERMINAL", "300"))
    )
    min_observation_days: float = max(
        7.0, float(os.getenv("ENTRY_POLICY_LAB_MIN_OBSERVATION_DAYS", "30"))
    )
    # Tầng preview chỉ tạo giả thuyết trên RESEARCH và tuyệt đối không mở
    # holdout. Nhờ vậy bot bắt đầu so sánh policy sớm mà không hạ cổng OOS
    # 300 outcome / 30 ngày dùng cho kết luận cuối.
    preview_enabled: bool = os.getenv(
        "ENTRY_POLICY_LAB_PREVIEW_ENABLED", "true"
    ).lower() == "true"
    preview_min_total_terminal: int = max(
        60, int(os.getenv("ENTRY_POLICY_LAB_PREVIEW_MIN_TOTAL_TERMINAL", "120"))
    )
    preview_min_observation_days: float = max(
        1.0,
        float(os.getenv("ENTRY_POLICY_LAB_PREVIEW_MIN_OBSERVATION_DAYS", "2")),
    )
    preview_min_research_terminal: int = max(
        30,
        int(os.getenv("ENTRY_POLICY_LAB_PREVIEW_MIN_RESEARCH_TERMINAL", "50")),
    )
    preview_min_research_filled: int = max(
        5,
        int(os.getenv("ENTRY_POLICY_LAB_PREVIEW_MIN_RESEARCH_FILLED", "10")),
    )
    min_research_terminal: int = max(
        50, int(os.getenv("ENTRY_POLICY_LAB_MIN_RESEARCH_TERMINAL", "120"))
    )
    min_holdout_terminal: int = max(
        25, int(os.getenv("ENTRY_POLICY_LAB_MIN_HOLDOUT_TERMINAL", "60"))
    )
    min_research_filled: int = max(
        20, int(os.getenv("ENTRY_POLICY_LAB_MIN_RESEARCH_FILLED", "40"))
    )
    min_holdout_filled: int = max(
        10, int(os.getenv("ENTRY_POLICY_LAB_MIN_HOLDOUT_FILLED", "20"))
    )
    min_holdout_fill_rate_lift: float = float(
        os.getenv("ENTRY_POLICY_LAB_MIN_HOLDOUT_FILL_RATE_LIFT", "0.02")
    )
    min_holdout_utility_improvement_r: float = float(
        os.getenv("ENTRY_POLICY_LAB_MIN_HOLDOUT_UTILITY_IMPROVEMENT_R", "0.01")
    )
    max_holdout_filled_expectancy_degradation_r: float = max(
        0.0,
        float(
            os.getenv(
                "ENTRY_POLICY_LAB_MAX_FILLED_EXPECTANCY_DEGRADATION_R", "0.05"
            )
        ),
    )
    min_holdout_profit_factor: float = float(
        os.getenv("ENTRY_POLICY_LAB_MIN_HOLDOUT_PROFIT_FACTOR", "1.0")
    )
    max_drawdown_worsening_r: float = max(
        0.0,
        float(os.getenv("ENTRY_POLICY_LAB_MAX_DRAWDOWN_WORSENING_R", "0.50")),
    )

    def validate(self) -> None:
        if not self.lab_version:
            raise ValueError("ENTRY_POLICY_LAB_VERSION không được để trống")
        if not 0.5 <= self.research_fraction <= 0.9:
            raise ValueError(
                "ENTRY_POLICY_LAB_RESEARCH_FRACTION phải nằm trong [0.5, 0.9]"
            )
        if self.min_holdout_profit_factor < 0:
            raise ValueError("ENTRY_POLICY_LAB_MIN_HOLDOUT_PROFIT_FACTOR phải >= 0")
        if self.preview_min_total_terminal > self.min_total_terminal:
            raise ValueError(
                "ENTRY_POLICY_LAB_PREVIEW_MIN_TOTAL_TERMINAL không được lớn hơn cổng chính"
            )
        if self.preview_min_observation_days > self.min_observation_days:
            raise ValueError(
                "ENTRY_POLICY_LAB_PREVIEW_MIN_OBSERVATION_DAYS không được lớn hơn cổng chính"
            )
        if self.preview_min_research_terminal > self.min_research_terminal:
            raise ValueError(
                "ENTRY_POLICY_LAB_PREVIEW_MIN_RESEARCH_TERMINAL không được lớn hơn cổng chính"
            )
        if self.preview_min_research_filled > self.min_research_filled:
            raise ValueError(
                "ENTRY_POLICY_LAB_PREVIEW_MIN_RESEARCH_FILLED không được lớn hơn cổng chính"
            )


# =============================================================================
# 9. CẤU HÌNH SCANNER (HIỆU NĂNG / VÒNG QUÉT)
# =============================================================================
@dataclass(frozen=True)
class ScannerConfig:
    # None = KHÔNG giới hạn số lượng theo thứ hạng — quét TẤT CẢ cặp USDT
    # đạt ngưỡng thanh khoản min_quote_volume_usdt bên dưới (thường ra
    # 200-400+ coin tuỳ thời điểm). Đặt một số nguyên (vd 150) nếu muốn
    # giới hạn lại cho nhanh hơn/đỡ tốn rate-limit.
    top_n_symbols: Optional[int] = (
        int(os.getenv("TOP_N_SYMBOLS")) if os.getenv("TOP_N_SYMBOLS") else None
    )
    # Ngưỡng thanh khoản tối thiểu (khối lượng giao dịch quy đổi USDT trong
    # 24h) để một coin được đưa vào quét. Đây là "bộ lọc chất lượng" thật sự
    # khi không còn giới hạn cứng theo số lượng: coin thanh khoản quá thấp
    # thường trượt giá mạnh khi vào/ra lệnh -> không phải "cơ hội" thực sự,
    # dù điểm kỹ thuật có đẹp tới đâu.
    min_quote_volume_usdt: float = float(os.getenv("MIN_QUOTE_VOLUME_USDT", "300000"))
    # Chu kỳ được tính theo thời điểm BẮT ĐẦU (không cộng thêm thời gian
    # quét). Không cho dưới 30s để tránh tự gây HTTP 429 khi cấu hình nhầm.
    scan_interval_seconds: int = max(30, int(os.getenv("SCAN_INTERVAL_SECONDS", "60")))
    top_signals_count: int = int(os.getenv("TOP_SIGNALS_COUNT", "10"))
    request_semaphore_limit: int = int(os.getenv("MAX_CONCURRENT_REQUESTS", "15"))
    per_request_delay_ms: int = int(os.getenv("PER_REQUEST_DELAY_MS", "50"))

    # Cache theo đúng nhịp đóng nến: quét nhanh hơn không đồng nghĩa tải lại
    # 1h/4h/1d khi chưa thể có cây nến mới. Universe cũng chỉ cần xếp hạng lại
    # định kỳ, còn ticker live vẫn được refresh riêng ở mỗi chu kỳ.
    universe_refresh_seconds: int = int(os.getenv("UNIVERSE_REFRESH_SECONDS", "600"))
    ticker_cache_seconds: int = int(os.getenv("TICKER_CACHE_SECONDS", "20"))
    derivatives_cache_seconds: int = int(os.getenv("DERIVATIVES_CACHE_SECONDS", "300"))
    derivatives_max_candidates: int = int(os.getenv("DERIVATIVES_MAX_CANDIDATES", "50"))
    # Nếu CẢ HAI phía đều có ứng viên đạt gate, giữ tối thiểu tỷ lệ slot
    # này cho mỗi phía để LONG không bị một rổ SHORT mạnh hơn chen hết
    # shortlist (và ngược lại). Không có tín hiệu đạt chuẩn thì không ép đủ.
    direction_reserve_ratio: float = max(
        0.0, min(0.5, float(os.getenv("DIRECTION_RESERVE_RATIO", "0.35")))
    )


# =============================================================================
# 10. DATASET / BACKTEST / ADAPTIVE LEARNING
# =============================================================================
@dataclass(frozen=True)
class LearningConfig:
    """Cấu hình vòng lặp học có kiểm soát từ dữ liệu point-in-time.

    ``paper`` là mặc định: scanner được phép ghi dữ liệu, train candidate và
    tự thăng hạng model tốt hơn. Nếu sau này thêm execution tiền thật, hãy đặt
    ``LEARNING_MODE=live``; auto-promotion sẽ bị khóa trong code để một model
    mới không tự ý chạm vào vốn thật.
    """

    enabled: bool = os.getenv("LEARNING_ENABLED", "true").lower() == "true"
    mode: str = os.getenv("LEARNING_MODE", "paper").strip().lower()
    database_path: str = os.getenv("LEARNING_DB_PATH", "data/learning.db")
    strategy_version: str = os.getenv("STRATEGY_VERSION", "volume-first-retest-v2")

    # Recorder live chỉ ghi vài nến cuối; INSERT OR IGNORE chống trùng. Backfill
    # lịch sử đầy đủ được thực hiện bằng learning_cli.py collect.
    live_bar_tail: int = int(os.getenv("LEARNING_LIVE_BAR_TAIL", "3"))
    # Feature được chụp mỗi 4 nến 15m (= 1 giờ), nhưng outcome đọc đường đi
    # 15m để không bỏ lỡ TP/SL nằm giữa hai cây 1h.
    label_timeframe: str = os.getenv("LEARNING_LABEL_TIMEFRAME", "15m")
    label_horizon_bars: int = int(os.getenv("LEARNING_LABEL_HORIZON_BARS", "48"))
    label_barrier_atr: float = float(os.getenv("LEARNING_LABEL_BARRIER_ATR", "1.5"))
    sample_stride_bars: int = int(os.getenv("LEARNING_SAMPLE_STRIDE_BARS", "4"))
    # Chỉ resolve một batch sample LIVE mỗi chu kỳ scanner. Outcome lịch sử
    # do Outcome Factory xử lý ở daily job riêng, tránh backlog research làm
    # vòng quét thị trường giữ SQLite/CPU quá lâu.
    live_resolve_batch_size: int = max(
        25, int(os.getenv("LEARNING_LIVE_RESOLVE_BATCH_SIZE", "250"))
    )

    # Chi phí dùng cho backtest. Đây là round-trip model theo từng phía;
    # người dùng có thể chỉnh đúng tier phí tài khoản/sàn của mình qua .env.
    fee_bps_per_side: float = float(os.getenv("BACKTEST_FEE_BPS_PER_SIDE", "4"))
    slippage_bps_per_side: float = float(os.getenv("BACKTEST_SLIPPAGE_BPS_PER_SIDE", "2"))
    funding_bps_per_8h: float = float(os.getenv("BACKTEST_FUNDING_BPS_PER_8H", "1"))
    probability_long_threshold: float = float(os.getenv("ML_LONG_THRESHOLD", "0.58"))
    probability_short_threshold: float = float(os.getenv("ML_SHORT_THRESHOLD", "0.42"))

    auto_train: bool = os.getenv("LEARNING_AUTO_TRAIN", "true").lower() == "true"
    auto_promote: bool = os.getenv("LEARNING_AUTO_PROMOTE", "true").lower() == "true"
    min_training_samples: int = int(os.getenv("LEARNING_MIN_SAMPLES", "500"))
    min_training_days: int = int(os.getenv("LEARNING_MIN_TRAINING_DAYS", "30"))
    min_new_labels: int = int(os.getenv("LEARNING_MIN_NEW_LABELS", "100"))
    retrain_interval_hours: int = int(os.getenv("LEARNING_RETRAIN_HOURS", "24"))
    # Một job audit/nghiên cứu mỗi ngày. Job vẫn tôn trọng min sample,
    # min labels mới, cooldown và toàn bộ promotion gate của trainer.
    daily_maintenance_enabled: bool = os.getenv(
        "LEARNING_DAILY_MAINTENANCE", "true"
    ).lower() == "true"
    daily_maintenance_hour_utc: int = int(
        os.getenv("LEARNING_DAILY_HOUR_UTC", "0")
    )
    daily_maintenance_minute_utc: int = int(
        os.getenv("LEARNING_DAILY_MINUTE_UTC", "15")
    )
    maintenance_stale_hours: int = max(
        1, int(os.getenv("LEARNING_MAINTENANCE_STALE_HOURS", "2"))
    )
    active_model_path: str = os.getenv(
        "LEARNING_ACTIVE_MODEL_PATH", "models/lgbm_trend_predictor.txt"
    )
    candidate_dir: str = os.getenv("LEARNING_CANDIDATE_DIR", "models/candidates")

    # Promotion gate: model phải tốt về xác suất lẫn hiệu quả kinh tế ngoài mẫu.
    min_candidate_auc: float = float(os.getenv("LEARNING_MIN_AUC", "0.53"))
    max_candidate_brier: float = float(os.getenv("LEARNING_MAX_BRIER", "0.25"))
    min_auc_improvement: float = float(os.getenv("LEARNING_MIN_AUC_IMPROVEMENT", "0.005"))
    brier_tolerance: float = float(os.getenv("LEARNING_BRIER_TOLERANCE", "0.005"))

    def validate(self) -> None:
        if self.mode not in {"research", "paper", "live"}:
            raise ValueError("LEARNING_MODE phải là research, paper hoặc live")
        if not 0.5 < self.probability_long_threshold < 1.0:
            raise ValueError("ML_LONG_THRESHOLD phải nằm trong (0.5, 1)")
        if not 0.0 < self.probability_short_threshold < 0.5:
            raise ValueError("ML_SHORT_THRESHOLD phải nằm trong (0, 0.5)")
        if self.label_horizon_bars < 1 or self.label_barrier_atr <= 0 or self.sample_stride_bars < 1:
            raise ValueError("Cấu hình label horizon/barrier không hợp lệ")
        if not 0 <= self.daily_maintenance_hour_utc <= 23:
            raise ValueError("LEARNING_DAILY_HOUR_UTC phải nằm trong [0, 23]")
        if not 0 <= self.daily_maintenance_minute_utc <= 59:
            raise ValueError("LEARNING_DAILY_MINUTE_UTC phải nằm trong [0, 59]")


# =============================================================================
# 11. OUTCOME FACTORY — REPLAY LỊCH SỬ CÓ NGÂN SÁCH, RESEARCH-ONLY
# =============================================================================
@dataclass(frozen=True)
class OutcomeFactoryConfig:
    """Tạo outcome lịch sử bổ sung mà không tranh tài nguyên với scanner.

    Factory chỉ đọc OHLCV đã lưu trong SQLite, chạy theo batch/cursor và mọi
    sample sinh ra đều ``research_only``. Không có đường code đặt lệnh, đổi
    policy live, rerank setup hoặc tác động tài khoản paper.
    """

    enabled: bool = os.getenv("OUTCOME_FACTORY_ENABLED", "true").lower() == "true"
    auto_run_daily: bool = os.getenv(
        "OUTCOME_FACTORY_AUTO_DAILY", "true"
    ).lower() == "true"
    factory_version: str = os.getenv(
        "OUTCOME_FACTORY_VERSION", "outcome-factory-v1"
    ).strip()
    sample_source: str = os.getenv(
        "OUTCOME_FACTORY_SAMPLE_SOURCE", "historical_ohlcv_proxy"
    ).strip()
    max_symbols_per_run: int = max(
        1, int(os.getenv("OUTCOME_FACTORY_MAX_SYMBOLS_PER_RUN", "2"))
    )
    samples_per_symbol: int = max(
        8, int(os.getenv("OUTCOME_FACTORY_SAMPLES_PER_SYMBOL", "64"))
    )
    max_runtime_seconds: int = max(
        10, int(os.getenv("OUTCOME_FACTORY_MAX_RUNTIME_SECONDS", "45"))
    )
    resolve_batch_size: int = max(
        16, int(os.getenv("OUTCOME_FACTORY_RESOLVE_BATCH_SIZE", "256"))
    )
    replay_batch_size: int = max(
        16, int(os.getenv("OUTCOME_FACTORY_REPLAY_BATCH_SIZE", "256"))
    )

    def validate(self) -> None:
        if not self.factory_version:
            raise ValueError("OUTCOME_FACTORY_VERSION không được để trống")
        if not self.sample_source or self.sample_source == "live_scanner":
            raise ValueError(
                "OUTCOME_FACTORY_SAMPLE_SOURCE phải là nguồn research riêng"
            )


# =============================================================================
# 12. REGIME-AWARE EVALUATION — PHÂN TÍCH CAUSAL, KHÔNG ĐỔI POLICY
# =============================================================================
@dataclass(frozen=True)
class RegimeEvaluationConfig:
    """Phân nhóm outcome bằng feature đã chụp tại signal-time.

    Regime chỉ là lát cắt đánh giá. Nó không được dùng để lọc setup, rerank,
    đổi entry/exit hoặc cấp vốn. ``effective version`` trong module regime sẽ
    hash cả các ngưỡng bên dưới để một thay đổi cấu hình không thể âm thầm
    diễn giải lại tag cũ như thể chúng cùng một classifier.
    """

    enabled: bool = os.getenv("REGIME_EVALUATION_ENABLED", "true").lower() == "true"
    auto_run_daily: bool = os.getenv(
        "REGIME_EVALUATION_AUTO_DAILY", "true"
    ).lower() == "true"
    classifier_version: str = os.getenv(
        "REGIME_CLASSIFIER_VERSION", "regime-snapshot-v1"
    ).strip()
    trend_adx_min: float = float(os.getenv("REGIME_TREND_ADX_MIN", "25"))
    range_adx_max: float = float(os.getenv("REGIME_RANGE_ADX_MAX", "20"))
    bullish_trend_score_min: float = float(
        os.getenv("REGIME_BULLISH_TREND_SCORE_MIN", "55")
    )
    bearish_trend_score_max: float = float(
        os.getenv("REGIME_BEARISH_TREND_SCORE_MAX", "45")
    )
    range_trend_score_band: float = float(
        os.getenv("REGIME_RANGE_TREND_SCORE_BAND", "7.5")
    )
    high_vol_percentile_min: float = float(
        os.getenv("REGIME_HIGH_VOL_PERCENTILE_MIN", "75")
    )
    low_vol_percentile_max: float = float(
        os.getenv("REGIME_LOW_VOL_PERCENTILE_MAX", "25")
    )
    min_segment_terminal: int = max(
        10, int(os.getenv("REGIME_MIN_SEGMENT_TERMINAL", "30"))
    )
    min_segment_filled: int = max(
        3, int(os.getenv("REGIME_MIN_SEGMENT_FILLED", "10"))
    )
    max_outcomes_per_source: int = max(
        100, int(os.getenv("REGIME_MAX_OUTCOMES_PER_SOURCE", "5000"))
    )
    backfill_batch_size: int = max(
        0, int(os.getenv("REGIME_BACKFILL_BATCH_SIZE", "500"))
    )

    def validate(self) -> None:
        if not self.classifier_version:
            raise ValueError("REGIME_CLASSIFIER_VERSION không được để trống")
        if not 0 <= self.range_adx_max < self.trend_adx_min <= 100:
            raise ValueError(
                "Regime ADX cần thỏa 0 <= RANGE_ADX_MAX < TREND_ADX_MIN <= 100"
            )
        if not (
            0 <= self.bearish_trend_score_max < 50
            < self.bullish_trend_score_min <= 100
        ):
            raise ValueError("Ngưỡng trend score regime không hợp lệ")
        if not 0 <= self.range_trend_score_band <= 25:
            raise ValueError("REGIME_RANGE_TREND_SCORE_BAND phải nằm trong [0, 25]")
        if not (
            0 <= self.low_vol_percentile_max
            < self.high_vol_percentile_min <= 100
        ):
            raise ValueError("Ngưỡng percentile volatility regime không hợp lệ")
        if self.min_segment_filled > self.min_segment_terminal:
            raise ValueError(
                "REGIME_MIN_SEGMENT_FILLED không được lớn hơn terminal gate"
            )


# =============================================================================
# 13. ECONOMIC LEARNING — HỌC KHẢ NĂNG FILL VÀ NET-R, SHADOW-ONLY
# =============================================================================
@dataclass(frozen=True)
class EconomicLearningConfig:
    """Model hai tầng đánh giá chất lượng setup sau khi hướng đã được chọn.

    Alpha.6 chỉ cho phép ``disabled`` hoặc ``shadow``. Model được phép học,
    promote vào đường dẫn shadow và ghi dự đoán để forward-test, nhưng không
    được quyền loại/rerank setup hay tác động tới tài khoản paper.
    """

    enabled: bool = os.getenv("ECONOMIC_LEARNING_ENABLED", "true").lower() == "true"
    mode: str = os.getenv("ECONOMIC_LEARNING_MODE", "shadow").strip().lower()
    target_version: str = os.getenv(
        "ECONOMIC_TARGET_VERSION", "two-stage-fill-net-r-v1"
    ).strip()
    auto_train: bool = os.getenv("ECONOMIC_AUTO_TRAIN", "true").lower() == "true"
    auto_promote_shadow: bool = (
        os.getenv("ECONOMIC_AUTO_PROMOTE_SHADOW", "true").lower() == "true"
    )
    min_terminal_samples: int = max(
        100, int(os.getenv("ECONOMIC_MIN_TERMINAL_SAMPLES", "300"))
    )
    min_filled_samples: int = max(
        80, int(os.getenv("ECONOMIC_MIN_FILLED_SAMPLES", "200"))
    )
    min_training_days: int = max(
        1, int(os.getenv("ECONOMIC_MIN_TRAINING_DAYS", "30"))
    )
    min_new_outcomes: int = max(
        1, int(os.getenv("ECONOMIC_MIN_NEW_OUTCOMES", "100"))
    )
    retrain_interval_hours: int = max(
        1, int(os.getenv("ECONOMIC_RETRAIN_HOURS", "24"))
    )

    min_fill_probability: float = float(
        os.getenv("ECONOMIC_MIN_FILL_PROBABILITY", "0.35")
    )
    min_profit_probability: float = float(
        os.getenv("ECONOMIC_MIN_PROFIT_PROBABILITY", "0.55")
    )
    min_expected_net_r: float = float(
        os.getenv("ECONOMIC_MIN_EXPECTED_NET_R", "0.05")
    )
    min_fill_auc: float = float(os.getenv("ECONOMIC_MIN_FILL_AUC", "0.52"))
    min_profit_auc: float = float(os.getenv("ECONOMIC_MIN_PROFIT_AUC", "0.52"))
    max_fill_brier: float = float(os.getenv("ECONOMIC_MAX_FILL_BRIER", "0.26"))
    max_profit_brier: float = float(os.getenv("ECONOMIC_MAX_PROFIT_BRIER", "0.26"))
    min_oos_selected: int = max(
        10, int(os.getenv("ECONOMIC_MIN_OOS_SELECTED", "20"))
    )
    min_paper_holdout_samples: int = int(os.getenv("ECONOMIC_MIN_PAPER_HOLDOUT_SAMPLES", "60"))
    min_paper_holdout_filled: int = int(os.getenv("ECONOMIC_MIN_PAPER_HOLDOUT_FILLED", "20"))
    min_paper_holdout_days: float = float(os.getenv("ECONOMIC_MIN_PAPER_HOLDOUT_DAYS", "7"))
    payoff_enabled: bool = os.getenv("ECONOMIC_PAYOFF_ENABLED", "true").lower() == "true"
    payoff_min_per_head: int = int(os.getenv("ECONOMIC_PAYOFF_MIN_PER_HEAD", "40"))
    payoff_ridge_alpha: float = float(os.getenv("ECONOMIC_PAYOFF_RIDGE_ALPHA", "20"))
    payoff_prior_strength: float = float(os.getenv("ECONOMIC_PAYOFF_PRIOR_STRENGTH", "40"))
    payoff_min_interval_samples: int = int(os.getenv("ECONOMIC_PAYOFF_MIN_INTERVAL_SAMPLES", "30"))
    payoff_interval_level: float = float(os.getenv("ECONOMIC_PAYOFF_INTERVAL_LEVEL", "0.80"))
    payoff_coverage_tolerance: float = float(os.getenv("ECONOMIC_PAYOFF_COVERAGE_TOLERANCE", "0.15"))
    min_oos_profit_factor: float = float(
        os.getenv("ECONOMIC_MIN_OOS_PROFIT_FACTOR", "1.05")
    )
    min_oos_average_utility_r: float = float(
        os.getenv("ECONOMIC_MIN_OOS_AVERAGE_UTILITY_R", "0.02")
    )
    min_oos_coverage: float = float(
        os.getenv("ECONOMIC_MIN_OOS_COVERAGE", "0.05")
    )
    max_oos_coverage: float = float(
        os.getenv("ECONOMIC_MAX_OOS_COVERAGE", "0.60")
    )

    active_fill_model_path: str = os.getenv(
        "ECONOMIC_ACTIVE_FILL_MODEL_PATH", "models/economic_fill_shadow.txt"
    )
    active_profit_model_path: str = os.getenv(
        "ECONOMIC_ACTIVE_PROFIT_MODEL_PATH", "models/economic_profit_shadow.txt"
    )

    def validate(self) -> None:
        if self.mode not in {"disabled", "shadow"}:
            raise ValueError(
                "ECONOMIC_LEARNING_MODE alpha.6 chỉ hỗ trợ disabled hoặc shadow"
            )
        if not self.target_version:
            raise ValueError("ECONOMIC_TARGET_VERSION không được để trống")
        probabilities = (
            self.min_fill_probability,
            self.min_profit_probability,
            self.min_oos_coverage,
            self.max_oos_coverage,
        )
        if any(value < 0.0 or value > 1.0 for value in probabilities):
            raise ValueError("Các ngưỡng xác suất/coverage economic phải nằm trong [0, 1]")
        if self.min_oos_coverage > self.max_oos_coverage:
            raise ValueError("ECONOMIC_MIN_OOS_COVERAGE không được lớn hơn MAX")
        if (not 10 <= self.min_paper_holdout_filled <= self.min_paper_holdout_samples
                or self.min_paper_holdout_samples < 30
                or not math.isfinite(self.min_paper_holdout_days) or self.min_paper_holdout_days < 1):
            raise ValueError("Invalid paper holdout evidence thresholds")
        if (self.payoff_min_per_head < 20 or self.payoff_min_interval_samples < 20
                or not 0.5 <= self.payoff_interval_level <= 0.95
                or not 0 <= self.payoff_coverage_tolerance <= 0.2
                or not all(math.isfinite(v) and v > 0 for v in
                           (self.payoff_ridge_alpha, self.payoff_prior_strength))):
            raise ValueError("Invalid conditional payoff thresholds")


# =============================================================================
# 14. PAPER TRADE TRACKER — THEO DÕI SETUP THẬT, KHÔNG GỬI LỆNH
# =============================================================================
@dataclass(frozen=True)
class PaperTrackerConfig:
    """Ghi nhận vòng đời mọi setup đã qua gate để đo fill/TP/SL thực tế."""

    enabled: bool = os.getenv("PAPER_TRACKER_ENABLED", "true").lower() == "true"
    timeframe: str = os.getenv("PAPER_TRACKER_TIMEFRAME", "15m").strip().lower()
    horizon_bars: int = max(1, int(os.getenv("PAPER_TRACKER_HORIZON_BARS", "48")))
    max_active_per_symbol: int = max(
        1, int(os.getenv("PAPER_TRACKER_MAX_ACTIVE_PER_SYMBOL", "1"))
    )
    board_waiting_limit: int = max(
        1, int(os.getenv("PAPER_BOARD_WAITING_LIMIT", "15"))
    )
    board_position_limit: int = max(
        1, int(os.getenv("PAPER_BOARD_POSITION_LIMIT", "20"))
    )
    board_recent_events_limit: int = max(
        1, int(os.getenv("PAPER_BOARD_RECENT_EVENTS_LIMIT", "10"))
    )
    board_mark_stale_seconds: int = max(
        30, int(os.getenv("PAPER_BOARD_MARK_STALE_SECONDS", "900"))
    )
    # Vòng REST nhẹ chỉ đọc high/low của nến ĐANG chạy cho các trade đã OPEN.
    # Nó chỉ tạo cảnh báo tạm thời; outcome/training vẫn chờ nến đóng.
    intrabar_alert_enabled: bool = os.getenv(
        "PAPER_INTRABAR_ALERT_ENABLED", "true"
    ).lower() == "true"
    intrabar_alert_interval_seconds: int = max(
        30, int(os.getenv("PAPER_INTRABAR_ALERT_INTERVAL_SECONDS", "45"))
    )
    intrabar_alert_max_symbols: int = max(
        1, int(os.getenv("PAPER_INTRABAR_ALERT_MAX_SYMBOLS", "100"))
    )
    # Snapshot order book ngay sau khi nến đóng xác nhận entry. Đây chỉ là
    # audit hậu xác nhận, không được hồi tố execution/PnL của tài khoản paper.
    fill_execution_audit_enabled: bool = os.getenv(
        "PAPER_FILL_EXECUTION_AUDIT_ENABLED", "true"
    ).lower() == "true"
    fill_execution_audit_max_symbols: int = max(
        1, int(os.getenv("PAPER_FILL_EXECUTION_AUDIT_MAX_SYMBOLS", "30"))
    )
    fill_execution_audit_max_age_seconds: int = max(
        60, int(os.getenv("PAPER_FILL_EXECUTION_AUDIT_MAX_AGE_SECONDS", "21600"))
    )
    fill_execution_audit_max_attempts: int = max(
        1, int(os.getenv("PAPER_FILL_EXECUTION_AUDIT_MAX_ATTEMPTS", "3"))
    )

    # Backfill cửa sổ cho symbol đang có lệnh active. 0 (mặc định) = ghi lại
    # TOÀN BỘ nến đã fetch mỗi vòng, nhờ đó mọi lỗ hổng còn nằm trong cửa sổ
    # OHLCV của scanner đều được bù. Đặt >0 để giới hạn số nến cuối ghi lại.
    backfill_tail_bars: int = max(
        0, int(os.getenv("PAPER_BACKFILL_TAIL_BARS", "0"))
    )
    # Số nến tối đa cho một request lịch sử từ nến thiếu (since).
    # 0 = TIMEFRAMES.ohlcv_limit; nến cũ vẫn được thử lấy, không tự gán outcome.
    repair_refetch_bars: int = max(
        0, int(os.getenv("PAPER_REPAIR_REFETCH_BARS", "0"))
    )
    repair_enabled: bool = os.getenv("PAPER_REPAIR_ENABLED", "true").lower() == "true"
    repair_max_requests: int = int(os.getenv("PAPER_REPAIR_MAX_REQUESTS", "8"))
    repair_retry_seconds: int = int(os.getenv("PAPER_REPAIR_RETRY_SECONDS", "300"))

    def validate(self) -> None:
        # Đồng thời fail-fast nếu người dùng gõ nhầm timeframe trong .env.
        from learning.data_quality import timeframe_to_milliseconds

        timeframe_to_milliseconds(self.timeframe)
        if self.timeframe not in TIMEFRAMES.timeframes:
            raise ValueError(
                "PAPER_TRACKER_TIMEFRAME phải nằm trong TIMEFRAMES được scanner fetch"
            )
        if self.horizon_bars < TRADE_LIFECYCLE.entry_expiry_bars:
            raise ValueError(
                "PAPER_TRACKER_HORIZON_BARS phải >= PLAN_ENTRY_EXPIRY_BARS"
            )
        if self.backfill_tail_bars and self.backfill_tail_bars < self.horizon_bars:
            raise ValueError(
                "PAPER_BACKFILL_TAIL_BARS phải >= PAPER_TRACKER_HORIZON_BARS khi bật"
            )
        if self.repair_refetch_bars and self.repair_refetch_bars < self.horizon_bars:
            raise ValueError(
                "PAPER_REPAIR_REFETCH_BARS phải >= PAPER_TRACKER_HORIZON_BARS khi bật"
            )
        if (not 1 <= self.repair_max_requests <= 20
                or not 30 <= self.repair_retry_seconds <= 3600
                or self.repair_refetch_bars > 1000):
            raise ValueError("Invalid paper recovery request/retry budget")


# =============================================================================
# 15. PAPER PORTFOLIO — TÀI SẢN GIẢ ĐỊNH, KHÔNG ĐẶT LỆNH THẬT
# =============================================================================
@dataclass(frozen=True)
class PaperPortfolioConfig:
    """Sổ vốn giả định gắn 1-1 với kết quả của PaperTradeTracker."""

    enabled: bool = os.getenv("PAPER_ACCOUNT_ENABLED", "true").lower() == "true"
    account_id: str = os.getenv("PAPER_ACCOUNT_ID", "default-usdt").strip()
    initial_balance_usdt: float = float(
        os.getenv("PAPER_ACCOUNT_INITIAL_BALANCE_USDT", "100")
    )
    # Cả rủi ro tại SL và margin khóa cho một lệnh đều có trần riêng. Mặc
    # định cùng 1%, nên leverage không thể làm lỗ tại SL vượt 1% balance.
    risk_per_trade_pct: float = float(
        os.getenv("PAPER_ACCOUNT_RISK_PER_TRADE_PCT", "1")
    )
    max_margin_per_trade_pct: float = float(
        os.getenv("PAPER_ACCOUNT_MAX_MARGIN_PER_TRADE_PCT", "1")
    )
    # Trần loss-at-stop của toàn bộ vị thế đang mở. Nếu phần ngân sách còn
    # lại nhỏ hơn 1%/lệnh, position mới được thu nhỏ thay vì vượt trần.
    max_total_open_risk_pct: float = float(
        os.getenv("PAPER_ACCOUNT_MAX_TOTAL_OPEN_RISK_PCT", "4")
    )
    max_same_side_open_risk_pct: float = float(
        os.getenv("PAPER_ACCOUNT_MAX_SAME_SIDE_OPEN_RISK_PCT", "3")
    )
    fallback_max_leverage: float = float(
        os.getenv("PAPER_ACCOUNT_FALLBACK_MAX_LEVERAGE", "20")
    )
    hard_max_leverage: float = float(
        os.getenv("PAPER_ACCOUNT_HARD_MAX_LEVERAGE", "125")
    )
    # Không cho một paper fill giả định ăn quá phần này của tổng depth phía
    # đối ứng đã quan sát ở signal snapshot. 1.0 nghĩa tối đa 1% visible depth.
    max_depth_participation_pct: float = float(
        os.getenv("PAPER_ACCOUNT_MAX_DEPTH_PARTICIPATION_PCT", "1")
    )
    # Circuit breakers của tài khoản PAPER. Các ngưỡng chặn cấp vốn mới nhưng
    # tracker vẫn tiếp tục ghi outcome để dataset không bị selection bias.
    circuit_breakers_enabled: bool = os.getenv(
        "PAPER_ACCOUNT_CIRCUIT_BREAKERS_ENABLED", "true"
    ).lower() == "true"
    max_daily_realized_loss_pct: float = float(
        os.getenv("PAPER_ACCOUNT_MAX_DAILY_LOSS_PCT", "3")
    )
    max_equity_drawdown_pct: float = float(
        os.getenv("PAPER_ACCOUNT_MAX_DRAWDOWN_PCT", "10")
    )
    max_consecutive_losses: int = max(
        1, int(os.getenv("PAPER_ACCOUNT_MAX_CONSECUTIVE_LOSSES", "4"))
    )
    leverage_overrides: Dict[str, float] = field(
        default_factory=lambda: _parse_leverage_overrides(
            os.getenv("PAPER_ACCOUNT_LEVERAGE_OVERRIDES", "")
        )
    )
    # False: account mới không hồi tố các lệnh đã đóng trước lúc cài module.
    # Các vị thế còn OPEN vẫn được nhận nuôi ở lần sync kế tiếp.
    include_existing_closed_trades: bool = os.getenv(
        "PAPER_ACCOUNT_INCLUDE_EXISTING_CLOSED", "false"
    ).lower() == "true"
    # Trần exposure theo cụm tương quan, tính trên return của nến đã đóng tại
    # đúng thời điểm fill. Tracker vẫn theo dõi outcome để học; chỉ tài khoản
    # giả định từ chối cấp vốn nếu cụm đã đủ vị thế.
    correlation_limit_enabled: bool = os.getenv(
        "PAPER_ACCOUNT_CORRELATION_LIMIT_ENABLED", "true"
    ).lower() == "true"
    max_correlated_positions: int = max(
        1, int(os.getenv("PAPER_ACCOUNT_MAX_CORRELATED_POSITIONS", "3"))
    )
    correlation_threshold: float = float(
        os.getenv("PAPER_ACCOUNT_CORRELATION_THRESHOLD", "0.75")
    )
    correlation_timeframe: str = os.getenv(
        "PAPER_ACCOUNT_CORRELATION_TIMEFRAME", "1h"
    ).strip().lower()
    correlation_lookback_bars: int = max(
        10, int(os.getenv("PAPER_ACCOUNT_CORRELATION_LOOKBACK_BARS", "72"))
    )
    correlation_min_observations: int = max(
        5, int(os.getenv("PAPER_ACCOUNT_CORRELATION_MIN_OBSERVATIONS", "24"))
    )
    correlation_fail_closed: bool = os.getenv(
        "PAPER_ACCOUNT_CORRELATION_FAIL_CLOSED", "true"
    ).lower() == "true"

    def max_leverage_for(self, symbol: str, exchange_snapshot=None) -> tuple[float, str]:
        base = str(symbol or "").upper().split("/", 1)[0].split(":", 1)[0]
        if base in self.leverage_overrides:
            raw, source = self.leverage_overrides[base], "env_override"
        else:
            try:
                raw = float(exchange_snapshot)
            except (TypeError, ValueError):
                raw = self.fallback_max_leverage
                source = "safe_fallback"
            else:
                source = "exchange_metadata" if raw >= 1 else "safe_fallback"
                if raw < 1:
                    raw = self.fallback_max_leverage
        return max(1.0, min(float(raw), self.hard_max_leverage)), source

    def validate(self) -> None:
        if not self.account_id:
            raise ValueError("PAPER_ACCOUNT_ID không được để trống")
        if self.initial_balance_usdt <= 0:
            raise ValueError("PAPER_ACCOUNT_INITIAL_BALANCE_USDT phải > 0")
        if not 0 < self.risk_per_trade_pct <= 100:
            raise ValueError("PAPER_ACCOUNT_RISK_PER_TRADE_PCT phải nằm trong (0, 100]")
        if not 0 < self.max_margin_per_trade_pct <= 100:
            raise ValueError(
                "PAPER_ACCOUNT_MAX_MARGIN_PER_TRADE_PCT phải nằm trong (0, 100]"
            )
        if not 0 < self.max_total_open_risk_pct <= 100:
            raise ValueError(
                "PAPER_ACCOUNT_MAX_TOTAL_OPEN_RISK_PCT phải nằm trong (0, 100]"
            )
        if not 0 < self.max_same_side_open_risk_pct <= 100:
            raise ValueError(
                "PAPER_ACCOUNT_MAX_SAME_SIDE_OPEN_RISK_PCT phải nằm trong (0, 100]"
            )
        if self.max_same_side_open_risk_pct > self.max_total_open_risk_pct:
            raise ValueError(
                "PAPER_ACCOUNT_MAX_SAME_SIDE_OPEN_RISK_PCT không được vượt trần tổng"
            )
        if self.fallback_max_leverage < 1 or self.hard_max_leverage < 1:
            raise ValueError("Leverage paper account phải >= 1")
        if not 0 < self.max_depth_participation_pct <= 100:
            raise ValueError(
                "PAPER_ACCOUNT_MAX_DEPTH_PARTICIPATION_PCT phải nằm trong (0, 100]"
            )
        if not 0 < self.max_daily_realized_loss_pct <= 100:
            raise ValueError("PAPER_ACCOUNT_MAX_DAILY_LOSS_PCT phải nằm trong (0, 100]")
        if not 0 < self.max_equity_drawdown_pct <= 100:
            raise ValueError("PAPER_ACCOUNT_MAX_DRAWDOWN_PCT phải nằm trong (0, 100]")
        if not 0 < self.correlation_threshold <= 1:
            raise ValueError("PAPER_ACCOUNT_CORRELATION_THRESHOLD phải nằm trong (0, 1]")
        if self.correlation_min_observations > self.correlation_lookback_bars:
            raise ValueError(
                "PAPER_ACCOUNT_CORRELATION_MIN_OBSERVATIONS không được lớn hơn lookback"
            )
        from learning.data_quality import timeframe_to_milliseconds

        timeframe_to_milliseconds(self.correlation_timeframe)


# =============================================================================
# 16. TRAINING APP — DASHBOARD LOCAL, KHÔNG ĐẶT LỆNH
# =============================================================================
@dataclass(frozen=True)
class TrainingAppConfig:
    """Cấu hình dashboard local đọc cùng SQLite với scanner."""

    # Chỉ bind loopback theo mặc định để dữ liệu paper không lộ ra mạng LAN.
    host: str = os.getenv("TRAINING_APP_HOST", "127.0.0.1").strip()
    port: int = int(os.getenv("TRAINING_APP_PORT", "8765"))
    refresh_seconds: float = float(os.getenv("TRAINING_APP_REFRESH_SECONDS", "5"))
    cache_seconds: float = float(os.getenv("TRAINING_APP_CACHE_SECONDS", "2"))

    def validate(self) -> None:
        if not self.host:
            raise ValueError("TRAINING_APP_HOST không được để trống")
        if not 1 <= self.port <= 65_535:
            raise ValueError("TRAINING_APP_PORT phải nằm trong 1..65535")
        if not 1 <= self.refresh_seconds <= 300:
            raise ValueError("TRAINING_APP_REFRESH_SECONDS phải nằm trong [1, 300]")
        if not 0 <= self.cache_seconds <= self.refresh_seconds:
            raise ValueError(
                "TRAINING_APP_CACHE_SECONDS phải nằm trong [0, refresh_seconds]"
            )


# =============================================================================
# ALPHA.11 — BOUNDED EXECUTION RESEARCH
# =============================================================================
@dataclass(frozen=True)
class ExecutionLabConfig:
    enabled: bool = os.getenv("EXECUTION_LAB_ENABLED", "true").lower() == "true"
    auto_run_daily: bool = os.getenv("EXECUTION_LAB_AUTO_DAILY", "true").lower() == "true"
    max_plans: int = int(os.getenv("EXECUTION_LAB_MAX_PLANS", "300"))
    requested_notional_usdt: float = float(os.getenv("EXECUTION_LAB_NOTIONAL_USDT", "100"))
    max_snapshot_age_ms: int = int(os.getenv("EXECUTION_LAB_MAX_SNAPSHOT_AGE_MS", "300000"))

    def validate(self) -> None:
        import math
        if not 1 <= self.max_plans <= 2000:
            raise ValueError("EXECUTION_LAB_MAX_PLANS phải nằm trong [1, 2000]")
        if not math.isfinite(self.requested_notional_usdt) or not 0 < self.requested_notional_usdt <= 1_000_000:
            raise ValueError("EXECUTION_LAB_NOTIONAL_USDT phải nằm trong (0, 1000000]")
        if not 0 < self.max_snapshot_age_ms <= 3_600_000:
            raise ValueError("EXECUTION_LAB_MAX_SNAPSHOT_AGE_MS phải nằm trong (0, 3600000]")


# =============================================================================
# ALPHA.12 — PROSPECTIVE SHADOW POLICY GOVERNANCE
# =============================================================================
@dataclass(frozen=True)
class PolicyGovernanceConfig:
    enabled: bool = os.getenv("POLICY_GOVERNANCE_ENABLED", "true").lower() == "true"
    auto_run_daily: bool = os.getenv("POLICY_GOVERNANCE_AUTO_DAILY", "true").lower() == "true"
    max_plans_per_run: int = int(os.getenv("POLICY_GOVERNANCE_MAX_PLANS", "200"))
    # Gates are frozen in the registry at initialization. No force bypass.
    min_shadow_pairs: int = 60
    min_canary_pairs: int = 30
    min_filled: int = 20
    min_signal_times: int = 20
    min_days: float = 7.0
    min_coverage: float = 0.95
    min_utility_lift_r: float = 0.02
    max_drawdown_r: float = 5.0
    max_regime_degradation_r: float = 0.10
    min_regime_pairs: int = 10
    min_regime_coverage: float = 0.80
    canary_percent: int = 10
    rollback_min_pairs: int = 20
    rollback_window: int = 60
    rollback_degradation_r: float = 0.15
    max_stale_days: float = 3.0

    def validate(self) -> None:
        import math
        from dataclasses import asdict
        if not 1 <= self.max_plans_per_run <= 1000:
            raise ValueError("POLICY_GOVERNANCE_MAX_PLANS phải nằm trong [1, 1000]")
        for key, value in asdict(self).items():
            if not math.isfinite(float(value)) or value < 0:
                raise ValueError(f"Invalid governance gate {key}")
        if (not 1 <= self.canary_percent <= 50 or not 0 < self.min_coverage <= 1
                or not 0 < self.min_regime_coverage <= 1
                or min(self.min_shadow_pairs, self.min_canary_pairs, self.min_filled,
                       self.min_signal_times, self.min_days, self.max_stale_days,
                       self.rollback_min_pairs, self.min_regime_pairs, self.max_drawdown_r) <= 0
                or self.rollback_window < self.rollback_min_pairs):
            raise ValueError("Invalid governance gates")


# =============================================================================
# ALPHA.13 — CAUSAL FEEDBACK, BOUNDED SHADOW OBSERVATIONS
# =============================================================================
@dataclass(frozen=True)
class FeedbackConfig:
    enabled: bool = os.getenv("FEEDBACK_ENABLED", "true").lower() == "true"
    max_capture_per_cycle: int = int(os.getenv("FEEDBACK_MAX_CAPTURE", "50"))
    max_rejected_per_cycle: int = int(os.getenv("FEEDBACK_MAX_REJECTED", "3"))
    max_active_rejected: int = int(os.getenv("FEEDBACK_MAX_ACTIVE_REJECTED", "100"))
    resolve_batch_size: int = int(os.getenv("FEEDBACK_RESOLVE_BATCH", "100"))
    rejected_resolve_batch: int = int(os.getenv("FEEDBACK_REJECTED_RESOLVE_BATCH", "20"))
    max_runtime_seconds: float = float(os.getenv("FEEDBACK_MAX_RUNTIME_SECONDS", "1.5"))
    min_poll_seconds: int = int(os.getenv("FEEDBACK_MIN_POLL_SECONDS", "60"))
    gap_grace_hours: int = int(os.getenv("FEEDBACK_GAP_GRACE_HOURS", "24"))
    stats_batch_size: int = int(os.getenv("FEEDBACK_STATS_BATCH", "500"))
    report_max_predictions: int = int(os.getenv("FEEDBACK_REPORT_MAX_PREDICTIONS", "2000"))
    min_report_labels: int = int(os.getenv("FEEDBACK_MIN_REPORT_LABELS", "30"))

    def validate(self) -> None:
        for name in ("max_capture_per_cycle", "max_active_rejected", "resolve_batch_size",
                     "rejected_resolve_batch", "stats_batch_size", "report_max_predictions",
                     "min_report_labels"):
            if not 1 <= getattr(self, name) <= 5000:
                raise ValueError(f"Invalid feedback budget {name}")
        if (not 0 <= self.max_rejected_per_cycle <= min(20, self.max_capture_per_cycle)
                or self.resolve_batch_size < 2
                or not math.isfinite(self.max_runtime_seconds)
                or not 0 < self.max_runtime_seconds <= 30
                or not 1 <= self.min_poll_seconds <= 3600
                or not 1 <= self.gap_grace_hours <= 168):
            raise ValueError("Invalid feedback runtime/gap budget")


# =============================================================================
# ALPHA.18 — FROZEN PROSPECTIVE PAPER TRIAL
# =============================================================================
@dataclass(frozen=True)
class LivePricesConfig:
    enabled: bool = os.getenv('LIVE_PRICES_ENABLED', 'true').lower() == 'true'
    max_symbols: int = int(os.getenv('LIVE_PRICES_MAX_SYMBOLS', '100'))
    stale_seconds: int = 15
    rest_seconds: int = 5

    def validate(self):
        if not 1 <= self.max_symbols <= 500:
            raise ValueError('Live price symbol budget must be between 1 and 500')


@dataclass(frozen=True)
class ForwardTrialConfig:
    enabled: bool = os.getenv("FORWARD_TRIAL_ENABLED", "true").lower() == "true"
    enrollment_days: int = 14
    max_samples: int = 5000
    max_capture_per_cycle: int = 50

    def validate(self) -> None:
        if (not 8 <= self.enrollment_days <= 30 or not 60 <= self.max_samples <= 5000
                or not 1 <= self.max_capture_per_cycle <= 50):
            raise ValueError("Invalid forward trial window or work budget")


# =============================================================================
# ALPHA.17 — MATCHED LEARNING EFFICACY CHECK
# =============================================================================
@dataclass(frozen=True)
class LearningEfficacyConfig:
    enabled: bool = os.getenv("LEARNING_EFFICACY_ENABLED", "true").lower() == "true"
    max_training_rows: int = int(os.getenv("LEARNING_EFFICACY_MAX_TRAINING_ROWS", "50000"))
    max_holdout_rows: int = int(os.getenv("LEARNING_EFFICACY_MAX_HOLDOUT_ROWS", "5000"))
    # Fixed, versioned research gates; never tuned from the current holdout.
    min_signal_times: int = 20
    min_joint_brier_gain: float = 0.002
    dispersion_multiplier: float = 1.64
    max_head_brier_increase: float = 0.005
    max_utility_mae_increase_r: float = 0.02
    max_opportunity_utility_decline_r: float = 0.02

    def validate(self) -> None:
        if (not 300 <= self.max_training_rows <= 100000
                or not 60 <= self.max_holdout_rows <= 10000
                or not 20 <= self.min_signal_times <= self.max_holdout_rows
                or not 0.002 <= self.min_joint_brier_gain <= 0.1
                or not 1.64 <= self.dispersion_multiplier <= 3
                or not 0 <= self.max_head_brier_increase <= 0.005
                or not 0 <= self.max_utility_mae_increase_r <= 0.02
                or not 0 <= self.max_opportunity_utility_decline_r <= 0.02):
            raise ValueError("Invalid learning efficacy budget or evidence gates")


# =============================================================================
# ALPHA.16 — BOUNDED ACTIVE PAPER LEARNING
# =============================================================================
@dataclass(frozen=True)
class ActiveLearningConfig:
    enabled: bool = os.getenv("ACTIVE_LEARNING_ENABLED", "true").lower() == "true"
    max_candidates: int = int(os.getenv("ACTIVE_LEARNING_MAX_CANDIDATES", "200"))
    coverage_window: int = int(os.getenv("ACTIVE_LEARNING_COVERAGE_WINDOW", "500"))
    exploration_slots: int = int(os.getenv("ACTIVE_LEARNING_EXPLORATION_SLOTS", "1"))
    training_enabled: bool = os.getenv("ACTIVE_LEARNING_TRAINING_ENABLED", "true").lower() == "true"
    training_max_samples: int = int(os.getenv("ACTIVE_LEARNING_TRAINING_MAX_SAMPLES", "1000"))
    training_max_fraction: float = float(os.getenv("ACTIVE_LEARNING_TRAINING_MAX_FRACTION", "0.25"))
    sample_weight: float = float(os.getenv("ACTIVE_LEARNING_SAMPLE_WEIGHT", "0.25"))

    def validate(self) -> None:
        if (not 20 <= self.max_candidates <= 1000 or not 50 <= self.coverage_window <= 2000
                or not 1 <= self.exploration_slots <= 20
                or not 1 <= self.training_max_samples <= 5000
                or not 0 < self.training_max_fraction <= 0.25
                or not 0 < self.sample_weight <= 0.25):
            raise ValueError("Invalid active learning budget or proxy weight")


# =============================================================================
# ALPHA.15 — DRIFT AND CONTROLLED SHADOW REFRESH
# =============================================================================
@dataclass(frozen=True)
class DriftConfig:
    enabled: bool = os.getenv("DRIFT_ENABLED", "true").lower() == "true"
    auto_refresh: bool = os.getenv("DRIFT_AUTO_REFRESH", "true").lower() == "true"
    window_predictions: int = int(os.getenv("DRIFT_WINDOW_PREDICTIONS", "120"))
    min_samples: int = int(os.getenv("DRIFT_MIN_SAMPLES", "60"))
    min_filled: int = int(os.getenv("DRIFT_MIN_FILLED", "20"))
    min_signal_times: int = int(os.getenv("DRIFT_MIN_SIGNAL_TIMES", "20"))
    min_signal_days: int = int(os.getenv("DRIFT_MIN_SIGNAL_DAYS", "3"))
    max_age_hours: int = int(os.getenv("DRIFT_MAX_AGE_HOURS", "72"))
    feature_ks_threshold: float = float(os.getenv("DRIFT_FEATURE_KS_THRESHOLD", "0.25"))
    mae_increase_r: float = float(os.getenv("DRIFT_MAE_INCREASE_R", "0.25"))
    mae_relative_increase: float = float(os.getenv("DRIFT_MAE_RELATIVE_INCREASE", "0.25"))
    brier_increase: float = float(os.getenv("DRIFT_BRIER_INCREASE", "0.05"))
    confirmations: int = int(os.getenv("DRIFT_CONFIRMATIONS", "2"))
    min_new_labels: int = int(os.getenv("DRIFT_MIN_NEW_LABELS", "30"))
    refresh_cooldown_hours: int = int(os.getenv("DRIFT_REFRESH_COOLDOWN_HOURS", "24"))

    def validate(self) -> None:
        if (not 30 <= self.min_samples <= self.window_predictions <= 2000
                or not 10 <= self.min_filled <= self.min_samples
                or not 5 <= self.min_signal_times <= self.min_samples
                or not 2 <= self.min_signal_days <= 30
                or not 1 <= self.max_age_hours <= 168
                or not 2 <= self.confirmations <= 5
                or not 30 <= self.min_new_labels <= self.window_predictions
                or not 24 <= self.refresh_cooldown_hours <= 720):
            raise ValueError("Invalid drift sample, freshness or refresh budget")
        if (not 0.1 <= self.feature_ks_threshold <= 1
                or not 0.01 <= self.brier_increase <= 1
                or not all(math.isfinite(v) and 0 < v <= 10 for v in
                           (self.mae_increase_r, self.mae_relative_increase))):
            raise ValueError("Invalid drift diagnostic thresholds")


# =============================================================================
# 9b. MACRO CORRELATION (do tuong quan BTC/coin voi dau/vang/DXY - shadow-only)
# =============================================================================
# Truoc ban nay, macro_correlation.py hardcode COINS/nguong mau toi thieu/
# lookback ngay trong module - khac voi convention moi lab khac (deu co
# dataclass config + validate() de doi duoc qua .env). Gop y nay CHI dua cac
# nguong da co san (khong doi cong thuc/gia tri mac dinh) vao config; SOURCES
# (dinh nghia provider Stooq/Yahoo) CO CHU Y giu lai o macro_correlation.py
# vi la du lieu cau truc long nhau (URL, ma ticker...), khong phai nguong so -
# ep vao bien .env phang se roi hon la ro rang hon.
@dataclass(frozen=True)
class MacroCorrelationConfig:
    coins: Tuple[str, ...] = tuple(
        symbol.strip()
        for symbol in os.getenv(
            "MACRO_CORRELATION_COINS", "BTC/USDT,ETH/USDT,BNB/USDT,SOL/USDT,XRP/USDT"
        ).split(",")
        if symbol.strip()
    )
    assets: Tuple[str, ...] = tuple(a.strip() for a in os.getenv(
        "MACRO_CORRELATION_ASSETS", "XAUUSD,WTI,DXY").split(",") if a.strip())
    short_window_days: int = int(os.getenv("MACRO_CORRELATION_SHORT_WINDOW_DAYS", "30"))
    long_window_days: int = int(os.getenv("MACRO_CORRELATION_LONG_WINDOW_DAYS", "90"))
    # Gia tri mac dinh 20/60 tuong duong ty le bao phu ~66% cho ca 2 cua so -
    # giu dung 2 con so hardcode cu (20 cho window=30, 60 cho window=90),
    # KHONG doi cong thuc, chi dua ra config.
    short_window_min_pairs: int = int(os.getenv("MACRO_CORRELATION_SHORT_WINDOW_MIN_PAIRS", "20"))
    long_window_min_pairs: int = int(os.getenv("MACRO_CORRELATION_LONG_WINDOW_MIN_PAIRS", "60"))
    lookback_days: int = int(os.getenv("MACRO_CORRELATION_LOOKBACK_DAYS", "740"))
    stale_after_days: int = int(os.getenv("MACRO_CORRELATION_STALE_AFTER_DAYS", "7"))
    min_periods_for_stability: int = int(
        os.getenv("MACRO_CORRELATION_MIN_PERIODS_FOR_STABILITY", "3")
    )
    provider_timeout_seconds: int = int(os.getenv("MACRO_CORRELATION_PROVIDER_TIMEOUT_SECONDS", "15"))

    def validate(self) -> None:
        integer_fields = (self.short_window_days, self.long_window_days, self.short_window_min_pairs,
                          self.long_window_min_pairs, self.lookback_days, self.stale_after_days,
                          self.min_periods_for_stability, self.provider_timeout_seconds)
        if any(type(v) is not int for v in integer_fields):
            raise ValueError("Macro windows and limits must be integers")
        if (not self.assets or len(set(self.assets)) != len(self.assets)
                or any(a not in ('XAUUSD', 'WTI', 'DXY') for a in self.assets)):
            raise ValueError("MACRO_CORRELATION_ASSETS must be a unique subset of XAUUSD,WTI,DXY")
        if (self.short_window_min_pairs > self.short_window_days
                or self.long_window_min_pairs > self.long_window_days):
            raise ValueError("Macro minimum pairs cannot exceed calendar window days")
        if not self.coins:
            raise ValueError("MACRO_CORRELATION_COINS không được rỗng")
        if len(self.coins) > 5:
            raise ValueError(
                "MACRO_CORRELATION_COINS tối đa 5 coin (giới hạn hiện có của MacroCorrelation.run())"
            )
        if len(set(self.coins)) != len(self.coins):
            raise ValueError("MACRO_CORRELATION_COINS có coin trùng lặp")
        if self.short_window_days <= 0 or self.long_window_days <= 0:
            raise ValueError("MACRO_CORRELATION_*_WINDOW_DAYS phải > 0")
        if self.short_window_days >= self.long_window_days:
            raise ValueError(
                "MACRO_CORRELATION_SHORT_WINDOW_DAYS phải nhỏ hơn LONG_WINDOW_DAYS"
            )
        if self.short_window_min_pairs < 2 or self.long_window_min_pairs < 2:
            raise ValueError("MACRO_CORRELATION_*_MIN_PAIRS phải >= 2 để tính được correlation")
        if self.lookback_days < self.long_window_days:
            raise ValueError("MACRO_CORRELATION_LOOKBACK_DAYS phải >= LONG_WINDOW_DAYS")
        if self.stale_after_days <= 0:
            raise ValueError("MACRO_CORRELATION_STALE_AFTER_DAYS phải > 0")
        if self.min_periods_for_stability < 1:
            raise ValueError("MACRO_CORRELATION_MIN_PERIODS_FOR_STABILITY phải >= 1")
        if self.provider_timeout_seconds <= 0:
            raise ValueError("MACRO_CORRELATION_PROVIDER_TIMEOUT_SECONDS phải > 0")


# =============================================================================
# 9c. SESSION BREAKOUT LAB (gia thuyet ORB 15 phut + Fibonacci retracement)
# =============================================================================
# Cung ly do/pattern voi MacroCorrelationConfig o tren. CO CHU Y KHONG dua
# vao day (day la DINH NGHIA cua phuong phap dang kiem chung, doi so la doi
# hang muc thu nghiem chu khong phai "tune" no):
#   - Fibonacci midpoint .5; band bounds are configurable and frozen at selection.
#   - Random seed co dinh cua bootstrap trong paired_evidence() - CO CHU Y
#     khong cho doi qua .env, de khong ai "quay lai" toi khi ra ket qua
#     "significant" (p-hacking qua seed)
#   - Muc alpha .025 (da gan voi cach giai thich Bonferroni in thang trong
#     report - doi so se lam sai chu thich do)
#   - Danh sach khung thoi gian ORB thu (15m/5m/1m) va tap gia tri
#     bar_interval_ms cho phep trong orb_filter() - gan chat hai cho voi
#     nhau trong code, tach ra config de rong hon rui ro hon la ro rang hon
#   - Cong thuc lay mau "<=8 snapshot/ngay" nhung trong SQL (_load_plans) -
#     thay doi con so nay dai hoi sinh lai cong thuc ceiling-division trong
#     chuoi SQL, rui ro cao hon loi ich cho 1 lan don gian hoa
#
# Moi nguong MAU TOI THIEU deu dung max(NGUONG_HIEN_TAI, os.getenv(...)):
# floor = CHINH gia tri hardcode cu (khong phai so moi tu suy doan), de
# operator CHI co the siet chat hon qua .env, khong bao gio vo tinh lam yeu
# bang chung thong ke can thiet so voi thiet ke ban dau.
@dataclass(frozen=True)
class SessionBreakoutLabConfig:
    fib_low: float = float(os.getenv("SESSION_BREAKOUT_LAB_FIB_LOW", "0.382"))
    fib_high: float = float(os.getenv("SESSION_BREAKOUT_LAB_FIB_HIGH", "0.618"))
    bootstrap_draws: int = max(500, int(os.getenv("SESSION_BREAKOUT_LAB_BOOTSTRAP_DRAWS", "2000")))
    min_block_days: int = max(7, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_BLOCK_DAYS", "7")))
    min_time_blocks: int = max(8, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_TIME_BLOCKS", "8")))
    min_paired_setups: int = max(60, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_PAIRED_SETUPS", "60")))
    min_research_terminal: int = max(120, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_RESEARCH_TERMINAL", "120")))
    min_research_filled: int = max(40, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_RESEARCH_FILLED", "40")))
    min_holdout_terminal: int = max(60, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_HOLDOUT_TERMINAL", "60")))
    min_holdout_filled: int = max(20, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_HOLDOUT_FILLED", "20")))
    min_paired_coverage: float = max(0.95, float(os.getenv("SESSION_BREAKOUT_LAB_MIN_PAIRED_COVERAGE", "0.95")))
    min_known_regimes: int = max(2, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_KNOWN_REGIMES", "2")))
    min_mature_plans_for_research: int = max(
        180, int(os.getenv("SESSION_BREAKOUT_LAB_MIN_MATURE_PLANS", "180"))
    )
    max_mature_plans: int = int(os.getenv("SESSION_BREAKOUT_LAB_MAX_MATURE_PLANS", "2000"))
    history_lookback_days: int = int(os.getenv("SESSION_BREAKOUT_LAB_HISTORY_LOOKBACK_DAYS", "366"))
    historical_snapshot_query_limit: int = int(
        os.getenv("SESSION_BREAKOUT_LAB_HISTORICAL_SNAPSHOT_QUERY_LIMIT", "10000")
    )

    def validate(self) -> None:
        integer_fields = (self.bootstrap_draws, self.min_block_days, self.min_time_blocks,
                          self.min_paired_setups, self.min_research_terminal, self.min_research_filled,
                          self.min_holdout_terminal, self.min_holdout_filled, self.min_known_regimes,
                          self.min_mature_plans_for_research, self.max_mature_plans,
                          self.history_lookback_days, self.historical_snapshot_query_limit)
        if any(type(v) is not int for v in integer_fields):
            raise ValueError("Session lab sample and bootstrap limits must be integers")
        if not 0 < self.fib_low < .5 < self.fib_high < 1:
            raise ValueError("Fibonacci band must satisfy 0 < low < .5 < high < 1")
        if (self.min_research_filled > self.min_research_terminal
                or self.min_holdout_filled > self.min_holdout_terminal
                or self.min_mature_plans_for_research < self.min_research_terminal + self.min_holdout_terminal):
            raise ValueError("Session lab filled/split gates cannot exceed available sample gates")
        # Actual block is max(min_block_days, ceil(label horizon / DAY) + 1).
        # Mixed timeframe plans therefore always get blocks longer than their horizon.
        if self.bootstrap_draws < 500:
            raise ValueError("SESSION_BREAKOUT_LAB_BOOTSTRAP_DRAWS phải >= 500")
        if self.min_block_days < 7:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_BLOCK_DAYS phải >= 7")
        if self.min_time_blocks < 8:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_TIME_BLOCKS phải >= 8")
        if self.min_paired_setups < 60:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_PAIRED_SETUPS phải >= 60")
        if self.min_research_terminal < 120:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_RESEARCH_TERMINAL phải >= 120")
        if self.min_research_filled < 40:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_RESEARCH_FILLED phải >= 40")
        if self.min_holdout_terminal < 60:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_HOLDOUT_TERMINAL phải >= 60")
        if self.min_holdout_filled < 20:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_HOLDOUT_FILLED phải >= 20")
        if not (0.95 <= self.min_paired_coverage <= 1.0):
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_PAIRED_COVERAGE phải trong [0.95, 1.0]")
        if self.min_known_regimes < 2:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_KNOWN_REGIMES phải >= 2")
        if self.min_mature_plans_for_research < 180:
            raise ValueError("SESSION_BREAKOUT_LAB_MIN_MATURE_PLANS phải >= 180")
        if self.max_mature_plans < self.min_mature_plans_for_research:
            raise ValueError(
                "SESSION_BREAKOUT_LAB_MAX_MATURE_PLANS phải >= MIN_MATURE_PLANS"
            )
        if self.history_lookback_days < 30:
            raise ValueError("SESSION_BREAKOUT_LAB_HISTORY_LOOKBACK_DAYS phải >= 30")
        if self.historical_snapshot_query_limit < self.max_mature_plans:
            raise ValueError(
                "SESSION_BREAKOUT_LAB_HISTORICAL_SNAPSHOT_QUERY_LIMIT phải >= MAX_MATURE_PLANS "
                "(nếu không, mẫu bị cắt trước khi kịp lấy đủ MAX_MATURE_PLANS)"
            )


# =============================================================================
# 10. SUC KHOE VAN HANH SCANNER (health-check / heartbeat)
# =============================================================================
# Khac voi moi config o tren (chat luong tin hieu), day la theo doi tien
# trinh scanner chinh (main.py:run_forever) con song/hoat dong binh thuong
# hay khong. Neu scanner loi lien tiep nhieu chu ky, bi rate-limit/chan IP
# keo dai, hoac gui thong bao that bai lien tiep, truoc day he thong chi
# ghi log - khong ai duoc bao chu dong. Xem scanner_health.py.
@dataclass(frozen=True)
class ScannerHealthConfig:
    enabled: bool = os.getenv("SCANNER_HEALTH_ENABLED", "true").lower() == "true"
    # So chu ky loi LIEN TIEP (hoac so lan gui ntfy that bai lien tiep)
    # truoc khi coi la can canh bao chu dong.
    max_consecutive_failures: int = int(
        os.getenv("SCANNER_HEALTH_MAX_CONSECUTIVE_FAILURES", "3")
    )
    # Khong gui lap lai cung 1 loai canh bao trong khoang thoi gian nay,
    # tranh spam khi loi keo dai nhieu gio/ngay.
    failure_alert_cooldown_seconds: int = int(
        os.getenv("SCANNER_HEALTH_FAILURE_ALERT_COOLDOWN_SECONDS", "1800")
    )
    # Heartbeat DINH KY, doc lap voi viec co setup/tin tuc moi hay khong -
    # de phan biet "im lang vi thi truong khong co gi" voi "im lang vi
    # scanner da chet". Mac dinh 1 gio; dat rat lon (vd 86400) neu chi muon
    # nhan canh bao loi, khong muon heartbeat dinh ky.
    heartbeat_interval_seconds: int = int(
        os.getenv("SCANNER_HEALTH_HEARTBEAT_INTERVAL_SECONDS", "3600")
    )

    rate_limit_after_seconds: float = float(os.getenv("SCANNER_HEALTH_RATE_LIMIT_SECONDS", "300"))
    rate_limit_quiet_seconds: float = float(os.getenv("SCANNER_HEALTH_RATE_QUIET_SECONDS", "180"))
    report_failure_after_seconds: float = float(os.getenv("SCANNER_HEALTH_REPORT_FAILURE_SECONDS", "600"))
    stale_after_seconds: float = float(os.getenv("SCANNER_HEALTH_STALE_SECONDS", "900"))
    check_interval_seconds: float = float(os.getenv("SCANNER_HEALTH_CHECK_SECONDS", "10"))
    notification_timeout_seconds: float = float(os.getenv("SCANNER_HEALTH_SEND_TIMEOUT_SECONDS", "30"))

    def validate(self) -> None:
        if self.max_consecutive_failures < 1:
            raise ValueError("SCANNER_HEALTH_MAX_CONSECUTIVE_FAILURES phai >= 1")
        if self.failure_alert_cooldown_seconds < 60:
            raise ValueError(
                "SCANNER_HEALTH_FAILURE_ALERT_COOLDOWN_SECONDS phai >= 60 giay"
            )
        if self.heartbeat_interval_seconds < 300:
            raise ValueError(
                "SCANNER_HEALTH_HEARTBEAT_INTERVAL_SECONDS phai >= 300 giay"
            )

        windows = (self.rate_limit_after_seconds, self.rate_limit_quiet_seconds,
                   self.report_failure_after_seconds, self.stale_after_seconds,
                   self.heartbeat_interval_seconds, self.failure_alert_cooldown_seconds)
        if any(not math.isfinite(v) or v <= 0 for v in (*windows, self.check_interval_seconds,
                                                       self.notification_timeout_seconds)):
            raise ValueError("Scanner health durations must be finite and positive")
        if self.check_interval_seconds > min(windows):
            raise ValueError("Health polling must not exceed the shortest diagnostic window")
        if self.notification_timeout_seconds > self.failure_alert_cooldown_seconds:
            raise ValueError("Health notification timeout must not exceed alert cooldown")


# =============================================================================
# SINGLETON INSTANCES — import trực tiếp các biến này ở nơi khác
# =============================================================================
EXCHANGE = ExchangeConfig()
SENTIMENT_API = SentimentAPIConfig()
INDICATORS = IndicatorThresholds()
CONSENSUS = ConsensusConfig()
SCALP = ScalpConfig()
MARKET_DATA = MarketDataConfig()
NEWS_MONITOR = NewsMonitorConfig()
MACRO = MacroConfig()
TIMEFRAMES = TimeframeConfig()
WEIGHTS = ModelWeights()
RISK = RiskConfig()
VOLUME_FLOW = VolumeFlowConfig()
MOVERS = MoverConfig()
LIQUIDITY = LiquidityConfig()
FUNDING = FundingConfig()
DATA_QUALITY = DataQualityConfig()
TRADE_LIFECYCLE = TradeLifecycleConfig()
EXIT_POLICY_LAB = ExitPolicyLabConfig()
ENTRY_POLICY_LAB = EntryPolicyLabConfig()
SCANNER = ScannerConfig()
LEARNING = LearningConfig()
OUTCOME_FACTORY = OutcomeFactoryConfig()
REGIME_EVALUATION = RegimeEvaluationConfig()
EXECUTION_LAB = ExecutionLabConfig()
POLICY_GOVERNANCE = PolicyGovernanceConfig()
FEEDBACK = FeedbackConfig()
ACTIVE_LEARNING = ActiveLearningConfig()
LEARNING_EFFICACY = LearningEfficacyConfig()
FORWARD_TRIAL = ForwardTrialConfig()
LIVE_PRICES = LivePricesConfig()
DRIFT = DriftConfig()
ECONOMIC_LEARNING = EconomicLearningConfig()
PAPER_TRACKER = PaperTrackerConfig()
PAPER_PORTFOLIO = PaperPortfolioConfig()
TRAINING_APP = TrainingAppConfig()
MACRO_CORRELATION = MacroCorrelationConfig()
SESSION_BREAKOUT_LAB = SessionBreakoutLabConfig()
SCANNER_HEALTH = ScannerHealthConfig()

# Validate ngay khi import để fail-fast nếu ai đó chỉnh sai trọng số trong .env/code
TIMEFRAMES.validate()
WEIGHTS.validate()
LEARNING.validate()
OUTCOME_FACTORY.validate()
REGIME_EVALUATION.validate()
EXECUTION_LAB.validate()
POLICY_GOVERNANCE.validate()
FEEDBACK.validate()
ACTIVE_LEARNING.validate()
LEARNING_EFFICACY.validate()
FORWARD_TRIAL.validate()
DRIFT.validate()
ECONOMIC_LEARNING.validate()
EXIT_POLICY_LAB.validate()
ENTRY_POLICY_LAB.validate()
PAPER_TRACKER.validate()
PAPER_PORTFOLIO.validate()
TRAINING_APP.validate()
MACRO_CORRELATION.validate()
SESSION_BREAKOUT_LAB.validate()
SCANNER_HEALTH.validate()
