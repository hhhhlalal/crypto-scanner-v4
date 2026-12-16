"""Giá sau khớp theo chiều lệnh, để đo việc hay được khớp ngay trước khi giá
chạy bất lợi (P1.1, markout-v1).

Với mỗi lần khớp PAPER (vào, chốt một phần, thoát), lấy giá giữa của báo giá
đầu tiên tới lúc hoặc sau ``fill_time + h`` cho từng mốc h = 1/5/30/60 giây:

    markout_bps = hướng_lệnh × (giá_giữa − giá_khớp) / giá_khớp × 10 000

``hướng_lệnh`` là +1 cho lệnh mua (vào LONG, thoát SHORT) và −1 cho lệnh bán.
Số dương nghĩa là giá sau đó đi theo hướng có lợi cho lệnh vừa khớp; số âm
là bị khớp ngay trước khi giá chạy ngược. Giá giữa không gồm chênh lệch, nên
một lệnh mua ở giá bán tốt nhất bắt đầu ở khoảng −spread/2.

Báo giá đầu tiên sau mốc mà đến trễ hơn ``max_gap_ms`` thì ghi ``late_quote``
(mất kết nối, tin đến muộn); không có báo giá nào trước khi hết hạn thì ghi
``missing``. Hai trạng thái này không có số markout và không được tính vào
trung bình. Chỉ đọc báo giá, không đổi giá khớp hay tiền.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Tuple

MARKOUT_VERSION = "markout-v1"
HORIZONS_MS = (1_000, 5_000, 30_000, 60_000)
DEFAULT_MAX_GAP_MS = 2_000
EXIT_EVENTS = frozenset({"PARTIAL_TP", "TP1", "SL", "SL_AFTER_PARTIAL", "BREAKEVEN",
                         "BREAKEVEN_AFTER_PARTIAL", "TIME_STOP", "TIME_STOP_AFTER_PARTIAL",
                         "OPEN_EXPIRED", "OPEN_EXPIRED_PARTIAL"})
FILL_EVENTS = frozenset({"ENTRY_FILLED"}) | EXIT_EVENTS
OK, LATE, MISSING = "ok", "late_quote", "missing"

SCHEMA = """CREATE TABLE IF NOT EXISTS paper_fill_markouts (
    paper_trade_id TEXT NOT NULL,
    leg TEXT NOT NULL,
    fill_time_ms INTEGER NOT NULL,
    horizon_ms INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    order_direction INTEGER NOT NULL,
    fill_price REAL NOT NULL,
    quote_time_ms INTEGER,
    mid_price REAL,
    markout_bps REAL,
    status TEXT NOT NULL,
    version TEXT NOT NULL,
    PRIMARY KEY (paper_trade_id, leg, fill_time_ms, horizon_ms)
)"""


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def leg_of(event_type: str) -> Optional[str]:
    if event_type == "ENTRY_FILLED":
        return "entry"
    if event_type == "PARTIAL_TP":
        return "partial"
    return "exit" if event_type in EXIT_EVENTS else None


def order_direction(side: str, leg: str) -> int:
    """+1 cho lệnh mua, −1 cho lệnh bán."""
    long = str(side).upper() == "LONG"
    buying = long if leg == "entry" else not long
    return 1 if buying else -1


def fill_from_transition(transition: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Một lần khớp từ transition của ``update_with_live_prices``, hoặc None."""
    leg = leg_of(str(transition.get("event_type")))
    price = _number(transition.get("price"))
    stamp = transition.get("event_time_ms")
    side = transition.get("side")
    if leg is None or price is None or price <= 0 or stamp is None or side is None:
        return None
    return {"paper_trade_id": str(transition["paper_trade_id"]), "leg": leg,
            "fill_time_ms": int(stamp), "symbol": str(transition["symbol"]),
            "side": str(side).upper(), "fill_price": price}


def market_key(symbol: Any) -> str:
    """Một khóa chung cho mã của lệnh (BTC/USDT) và của báo giá (BTCUSDT)."""
    from market.live_prices import contract_id
    text = str(symbol or "").strip().upper()
    return contract_id("binance", text) or text.split(":", 1)[0]


def _mid(quote: Dict[str, Any]) -> Optional[float]:
    bid, ask = _number(quote.get("bid")), _number(quote.get("ask"))
    if bid is None or ask is None or bid <= 0 or ask < bid:
        return None
    return (bid + ask) / 2


class MarkoutTracker:
    """Giữ các lần khớp đang chờ mốc và ghi kết quả khi báo giá tới.

    Báo giá phải được đưa vào theo thứ tự nhận. Báo giá của một mã chỉ tính
    cho lần khớp cùng mã; báo giá có ``event_ms`` trước mốc không bao giờ
    được dùng cho mốc đó.
    """

    def __init__(self, horizons_ms: Tuple[int, ...] = HORIZONS_MS,
                 max_gap_ms: int = DEFAULT_MAX_GAP_MS, max_pending: int = 4096):
        self.horizons_ms = tuple(sorted(int(h) for h in horizons_ms))
        self.max_gap_ms = int(max_gap_ms)
        self.max_pending = int(max_pending)
        self.pending: List[Dict[str, Any]] = []
        self.dropped = 0

    def register(self, fill: Optional[Dict[str, Any]]) -> None:
        if fill is None:
            return
        if len(self.pending) >= self.max_pending:
            self.dropped += 1
            return
        self.pending.append({**fill, "order_direction": order_direction(fill["side"], fill["leg"]),
                             "key": market_key(fill["symbol"]), "next": 0})

    def _row(self, fill: Dict[str, Any], horizon: int, status: str,
             quote_time: Optional[int] = None, mid: Optional[float] = None) -> Dict[str, Any]:
        markout = None
        if status == OK and mid is not None:
            markout = fill["order_direction"] * (mid - fill["fill_price"]) / fill["fill_price"] * 10_000
        return {key: fill[key] for key in ("paper_trade_id", "leg", "fill_time_ms", "symbol", "side",
                                           "order_direction", "fill_price")} | {
            "horizon_ms": horizon, "quote_time_ms": quote_time, "mid_price": mid,
            "markout_bps": markout, "status": status, "version": MARKOUT_VERSION}

    def observe(self, symbol: str, quote: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Đưa một báo giá vào; trả các mốc vừa hoàn tất."""
        stamp = quote.get("event_ms")
        mid = _mid(quote)
        if stamp is None or mid is None:
            return []
        stamp, key = int(stamp), market_key(symbol)
        done: List[Dict[str, Any]] = []
        for fill in self.pending:
            if fill["key"] != key:
                continue
            while fill["next"] < len(self.horizons_ms):
                horizon = self.horizons_ms[fill["next"]]
                due = fill["fill_time_ms"] + horizon
                if stamp < due:
                    break
                late = stamp - due > self.max_gap_ms
                done.append(self._row(fill, horizon, LATE if late else OK, stamp,
                                      None if late else mid))
                fill["next"] += 1
        self.pending = [f for f in self.pending if f["next"] < len(self.horizons_ms)]
        return done

    def expire(self, now_ms: int) -> List[Dict[str, Any]]:
        """Mốc đã quá hạn cộng ``max_gap_ms`` mà chưa có báo giá: ``missing``."""
        done: List[Dict[str, Any]] = []
        for fill in self.pending:
            while fill["next"] < len(self.horizons_ms):
                horizon = self.horizons_ms[fill["next"]]
                if now_ms - (fill["fill_time_ms"] + horizon) <= self.max_gap_ms:
                    break
                done.append(self._row(fill, horizon, MISSING))
                fill["next"] += 1
        self.pending = [f for f in self.pending if f["next"] < len(self.horizons_ms)]
        return done


def ensure_schema(conn: Any) -> None:
    conn.execute(SCHEMA)


def store(conn: Any, rows: Iterable[Dict[str, Any]]) -> int:
    """Ghi các mốc; một mốc đã ghi không bao giờ bị ghi đè."""
    ensure_schema(conn)
    written = 0
    for row in rows:
        cursor = conn.execute(
            """INSERT OR IGNORE INTO paper_fill_markouts (paper_trade_id, leg, fill_time_ms,
               horizon_ms, symbol, side, order_direction, fill_price, quote_time_ms, mid_price,
               markout_bps, status, version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (row["paper_trade_id"], row["leg"], row["fill_time_ms"], row["horizon_ms"],
             row["symbol"], row["side"], row["order_direction"], row["fill_price"],
             row["quote_time_ms"], row["mid_price"], row["markout_bps"], row["status"],
             row["version"]))
        written += cursor.rowcount
    return written


def fills_from_events(conn: Any) -> List[Dict[str, Any]]:
    """Các lần khớp đã ghi trong ``paper_trade_events``, theo thời gian."""
    marks = ",".join("?" for _ in FILL_EVENTS)
    rows = conn.execute(
        f"""SELECT e.paper_trade_id, e.event_type, e.event_time_ms, e.price, t.symbol, t.side
            FROM paper_trade_events e JOIN paper_trades t USING(paper_trade_id)
            WHERE e.event_type IN ({marks}) ORDER BY e.event_time_ms, e.event_id""",
        tuple(sorted(FILL_EVENTS))).fetchall()
    fills = []
    for row in rows:
        fill = fill_from_transition({"paper_trade_id": row["paper_trade_id"],
                                     "event_type": row["event_type"], "price": row["price"],
                                     "event_time_ms": row["event_time_ms"],
                                     "symbol": row["symbol"], "side": row["side"]})
        if fill is not None:
            fills.append(fill)
    return fills


def markouts_for(fills: List[Dict[str, Any]], quotes: Iterable[Tuple[str, Dict[str, Any]]],
                 *, horizons_ms: Tuple[int, ...] = HORIZONS_MS,
                 max_gap_ms: int = DEFAULT_MAX_GAP_MS) -> List[Dict[str, Any]]:
    """Markout ngoại tuyến từ các lần khớp và chuỗi báo giá theo thứ tự nhận.

    Mỗi lần khớp chỉ bắt đầu nhận báo giá có ``event_ms`` sau thời điểm khớp,
    nên thứ tự đưa vào giữ đúng như lúc chạy trực tiếp.
    """
    tracker = MarkoutTracker(horizons_ms, max_gap_ms, max_pending=max(1, len(fills)))
    ordered = sorted(fills, key=lambda f: f["fill_time_ms"])
    index, rows, last = 0, [], None
    for symbol, quote in quotes:
        stamp = quote.get("event_ms")
        if stamp is None:
            continue
        while index < len(ordered) and ordered[index]["fill_time_ms"] <= int(stamp):
            tracker.register(ordered[index])
            index += 1
        rows.extend(tracker.observe(symbol, quote))
        last = int(stamp)
    for fill in ordered[index:]:
        tracker.register(fill)
    rows.extend(tracker.expire(math.inf if last is None else last + 10 ** 12))
    return rows


def quotes_from_tape(session: Any) -> Iterable[Tuple[str, Dict[str, Any]]]:
    """Báo giá đã ghi trong một execution tape, theo thứ tự nhận."""
    from learning.execution.execution_tape import read_tape
    for event in read_tape(session):
        if event.get("kind") != "input":
            continue
        for symbol, quote in (event.get("quotes") or {}).items():
            yield quote.get("contract") or symbol, quote


def summary(conn: Any) -> Dict[str, Any]:
    """Trung bình và trung vị markout theo chiến lược, chân lệnh và mốc."""
    ensure_schema(conn)
    rows = conn.execute(
        """SELECT m.leg, m.horizon_ms, m.status, m.markout_bps, t.strategy_type, t.strategy_version
           FROM paper_fill_markouts m JOIN paper_trades t USING(paper_trade_id)""").fetchall()
    groups: Dict[Tuple, Dict[str, Any]] = {}
    for row in rows:
        key = (row["strategy_type"], row["strategy_version"], row["leg"], row["horizon_ms"])
        group = groups.setdefault(key, {"strategy_type": key[0], "strategy_version": key[1],
                                        "leg": key[2], "horizon_ms": key[3], "values": [],
                                        OK: 0, LATE: 0, MISSING: 0})
        group[row["status"]] = group.get(row["status"], 0) + 1
        if row["status"] == OK and row["markout_bps"] is not None:
            group["values"].append(float(row["markout_bps"]))
    out = []
    for group in groups.values():
        values = sorted(group.pop("values"))
        count = len(values)
        group["mean_bps"] = sum(values) / count if count else None
        group["p50_bps"] = values[(count - 1) // 2] if count else None
        group["adverse_share"] = sum(v < 0 for v in values) / count if count else None
        out.append(group)
    out.sort(key=lambda g: (str(g["strategy_type"]), str(g["strategy_version"]), g["leg"],
                            g["horizon_ms"]))
    return {"version": MARKOUT_VERSION, "horizons_ms": list(HORIZONS_MS), "groups": out}

