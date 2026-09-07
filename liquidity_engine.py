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
