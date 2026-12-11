"""
liquidity_engine.py
===================
Phân tích thanh khoản LIVE từ order book công khai của sàn.

Volume Profile cho biết nơi khối lượng ĐÃ khớp trong quá khứ; order book
cho biết nơi lệnh chờ ĐANG tập trung. Hai khái niệm không giống nhau và
không được gọi nhầm là "liquidation heatmap". Module này gom các mức giá
gần nhau thành cụm để một lệnh lớn bị chia nhỏ không làm sai kết quả.
"""
import time
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence

from config import LIQUIDITY


@dataclass
class LiquidityCluster:
    side: str                    # "BID" | "ASK"
    price: float
    notional: float              # quy đổi quote currency (USDT)
    distance_pct: float          # khoảng cách tới mid, có dấu
    share_of_side: float         # tỷ trọng trong tổng bid hoặc ask đang xét


@dataclass
class OrderBookLiquidity:
    symbol: str
    mid_price: float
    best_bid: float
    best_ask: float
    spread_bps: float
    observed_at_ms: int
    bid_notional: float
    ask_notional: float
    imbalance: float             # [-1, 1], dương = bid dày hơn
    bid_clusters: List[LiquidityCluster] = field(default_factory=list)
    ask_clusters: List[LiquidityCluster] = field(default_factory=list)
    dominant_cluster: Optional[LiquidityCluster] = None
    persistence: Dict[str, object] = field(default_factory=dict)
    # ``imbalance`` cũ so tổng notional mỗi phía trong cửa sổ cố định, nhưng
    # snapshot giới hạn số mức giá nên một phía có thể phủ xa hơn phía kia.
    # Hai trường dưới chỉ so phần giá mà CẢ HAI phía đều phủ tới. Giữ nguyên
    # ``imbalance`` để không đổi nghĩa feature của model đã train.
    common_range_bps: Optional[float] = None
    imbalance_common_range: Optional[float] = None
    depth_ladder: Dict[str, object] = field(default_factory=dict)

    @property
    def directional_score(self) -> float:
        """Quy imbalance thành [0,100]; chỉ dùng như yếu tố phụ vì wall có thể bị rút."""
        return max(0.0, min(100.0, 50.0 + self.imbalance * 50.0))


def _safe_levels(levels: Iterable[Sequence[float]]) -> List[tuple]:
    out: List[tuple] = []
    for level in levels or []:
        if len(level) < 2:
            continue
        try:
            price, amount = float(level[0]), float(level[1])
        except (TypeError, ValueError):
            continue
        if price > 0 and amount > 0:
            out.append((price, amount))
    return out


def _cluster_side(
    levels: List[tuple], side: str, mid: float, bin_width: float, side_total: float
) -> List[LiquidityCluster]:
    buckets: Dict[int, Dict[str, float]] = {}
    for price, amount in levels:
        key = int(round(price / bin_width))
        notional = price * amount
        bucket = buckets.setdefault(key, {"notional": 0.0, "weighted_price": 0.0})
        bucket["notional"] += notional
        bucket["weighted_price"] += price * notional

    clusters: List[LiquidityCluster] = []
    for bucket in buckets.values():
        notional = bucket["notional"]
        if notional <= 0:
            continue
        price = bucket["weighted_price"] / notional
        clusters.append(
            LiquidityCluster(
                side=side,
                price=price,
                notional=notional,
                distance_pct=(price / mid - 1.0) * 100.0,
                share_of_side=(notional / side_total) if side_total > 0 else 0.0,
            )
        )
    clusters.sort(key=lambda c: c.notional, reverse=True)
    return clusters[:8]


DEPTH_LADDER_VERSION = 1
DEPTH_LADDER_BANDS_BPS = (5.0, 10.0, 25.0, 50.0, 100.0)
DEPTH_LADDER_TOP_LEVELS = 20


def build_depth_ladder(
    bids: Iterable[Sequence[float]],
    asks: Iterable[Sequence[float]],
    *,
    bands_bps: Sequence[float] = DEPTH_LADDER_BANDS_BPS,
    top_levels: int = DEPTH_LADDER_TOP_LEVELS,
) -> Dict[str, object]:
    """Notional cộng dồn theo khoảng cách bps từ touch của mỗi phía.

    Kèm ``top_levels`` mức giá gần nhất mỗi phía để paper fill có thể đi qua
    sổ lệnh lúc tín hiệu khi không lấy được snapshot mới. ``*_reach_bps`` là
    khoảng xa nhất snapshot phủ tới; band vượt quá reach chỉ là cận dưới.
    """
    bid_levels = sorted(_safe_levels(bids), key=lambda level: level[0], reverse=True)
    ask_levels = sorted(_safe_levels(asks), key=lambda level: level[0])
    if not bid_levels or not ask_levels:
        return {}
    best_bid, best_ask = bid_levels[0][0], ask_levels[0][0]
    if best_ask <= best_bid:
        return {}
    bands = [float(band) for band in bands_bps]

    def _cumulative(levels: List[tuple], touch: float, direction: int) -> List[float]:
        totals = []
        for band in bands:
            limit = touch * (1.0 + direction * band / 10_000.0)
            totals.append(float(sum(
                price * amount for price, amount in levels
                if direction * (price - limit) <= touch * 1e-12
            )))
        return totals

    return {
        "version": DEPTH_LADDER_VERSION,
        "best_bid": best_bid,
        "best_ask": best_ask,
        "bands_bps": bands,
        "bid_cum_notional": _cumulative(bid_levels, best_bid, -1),
        "ask_cum_notional": _cumulative(ask_levels, best_ask, 1),
        "bid_reach_bps": (best_bid - bid_levels[-1][0]) / best_bid * 10_000.0,
        "ask_reach_bps": (ask_levels[-1][0] - best_ask) / best_ask * 10_000.0,
        "bid_levels": [[price, amount] for price, amount in bid_levels[:max(0, int(top_levels))]],
        "ask_levels": [[price, amount] for price, amount in ask_levels[:max(0, int(top_levels))]],
    }


def common_range_imbalance(
    bids: List[tuple], asks: List[tuple], mid: float
) -> tuple:
    """Imbalance chỉ trên khoảng giá cả hai phía đều phủ tới quanh mid.

    Trả ``(range_bps, imbalance)``; ``(None, None)`` nếu không tính được.
    """
    if not bids or not asks or mid <= 0:
        return None, None
    bid_reach = mid - min(price for price, _ in bids)
    ask_reach = max(price for price, _ in asks) - mid
    reach = min(bid_reach, ask_reach)
    if reach <= 0:
        return None, None
    bid_total = sum(p * q for p, q in bids if mid - p <= reach * (1 + 1e-12))
    ask_total = sum(p * q for p, q in asks if p - mid <= reach * (1 + 1e-12))
    total = bid_total + ask_total
    if total <= 0:
        return None, None
    return reach / mid * 10_000.0, (bid_total - ask_total) / total


def analyze_order_book(
    symbol: str,
    order_book: Dict,
    depth_range_pct: float = LIQUIDITY.depth_range_pct,
    cluster_width_bps: float = LIQUIDITY.cluster_width_bps,
) -> Optional[OrderBookLiquidity]:
    """Tạo bản đồ cụm bid/ask trong phạm vi cấu hình quanh mid price."""
    bids = _safe_levels(order_book.get("bids", []))
    asks = _safe_levels(order_book.get("asks", []))
    if not bids or not asks:
        return None

    best_bid = max(p for p, _ in bids)
    best_ask = min(p for p, _ in asks)
    if best_ask <= best_bid or best_bid <= 0:
        return None
    mid = (best_bid + best_ask) / 2.0

    low_bound = mid * (1.0 - depth_range_pct)
    high_bound = mid * (1.0 + depth_range_pct)
    bids = [(p, q) for p, q in bids if low_bound <= p <= mid]
    asks = [(p, q) for p, q in asks if mid <= p <= high_bound]
    if not bids or not asks:
        return None

    bid_total = sum(p * q for p, q in bids)
    ask_total = sum(p * q for p, q in asks)
    total = bid_total + ask_total
    if total <= 0:
        return None

    common_bps, common_imbalance = common_range_imbalance(bids, asks, mid)
    ladder = build_depth_ladder(
        order_book.get("bids", []), order_book.get("asks", [])
    )

    bin_width = max(mid * cluster_width_bps / 10_000.0, mid * 1e-8)
    bid_clusters = _cluster_side(bids, "BID", mid, bin_width, bid_total)
    ask_clusters = _cluster_side(asks, "ASK", mid, bin_width, ask_total)
    all_clusters = bid_clusters + ask_clusters
    dominant = max(all_clusters, key=lambda c: c.notional) if all_clusters else None

    return OrderBookLiquidity(
        symbol=symbol,
        mid_price=mid,
        best_bid=best_bid,
        best_ask=best_ask,
        spread_bps=(best_ask - best_bid) / mid * 10_000.0,
        observed_at_ms=int(order_book.get("timestamp") or time.time() * 1000),
        bid_notional=bid_total,
        ask_notional=ask_total,
        imbalance=(bid_total - ask_total) / total,
        bid_clusters=bid_clusters,
        ask_clusters=ask_clusters,
        dominant_cluster=dominant,
        common_range_bps=common_bps,
        imbalance_common_range=common_imbalance,
        depth_ladder=ladder,
    )


def strongest_cluster_near(
    clusters: List[LiquidityCluster],
    reference: float,
    max_distance: float,
) -> Optional[LiquidityCluster]:
    """Cụm lớn nhất nằm trong khoảng giá tuyệt đối quanh reference."""
    candidates = [c for c in clusters if abs(c.price - reference) <= max_distance]
    return max(candidates, key=lambda c: c.notional) if candidates else None


def best_target_cluster(
    liquidity: OrderBookLiquidity,
    side: str,
    entry: float,
    min_distance: float,
) -> Optional[LiquidityCluster]:
    """Cụm đối ứng theo hướng có lời: ASK phía trên cho LONG, BID phía dưới cho SHORT."""
    if side == "LONG":
        candidates = [c for c in liquidity.ask_clusters if c.price >= entry + min_distance]
    else:
        candidates = [c for c in liquidity.bid_clusters if c.price <= entry - min_distance]
    return max(candidates, key=lambda c: c.notional) if candidates else None
