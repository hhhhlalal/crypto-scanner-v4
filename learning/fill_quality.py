"""Nhãn chất lượng dữ liệu cho từng lần khớp PAPER (P1.1, fill-quality-v1).

Mỗi lần khớp vào, chốt một phần hay thoát được gắn một nhãn cho biết giá
khớp dựa trên dữ liệu nào:

``within_touch``
    Khối lượng nằm trong khối lượng ở giá tốt nhất của báo giá dùng để khớp.
``book_walk_fresh``
    Đi qua các mức sâu hơn của sổ lệnh đã lưu, và sổ đó không cũ hơn
    ``fresh_ladder_age_ms``.
``book_walk_stale``
    Đi qua sổ lệnh cũ hơn ngưỡng đó. Giá là ước lượng.
``beyond_touch_unpriced``
    Khối lượng lớn hơn khối lượng ở giá tốt nhất nhưng không có sổ nhiều mức
    hợp lệ, nên toàn bộ được tính ở giá tốt nhất. Đây là giả định lạc quan.
``touch_quantity_missing``
    Báo giá không có khối lượng, không biết khối lượng có vừa hay không.
``unfunded``
    Không có vị thế được cấp vốn, nên không có khối lượng để so.

Ba nhãn ``book_walk_stale``, ``beyond_touch_unpriced`` và
``touch_quantity_missing`` là dữ liệu xấp xỉ. Lệnh không có nhãn (ghi trước
phiên bản này) được tính là chưa rõ, cũng là xấp xỉ. Module chỉ đọc và ghi
nhãn, không đổi giá hay khối lượng khớp.
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, Iterable, List, Optional

FILL_QUALITY_VERSION = "fill-quality-v1"

WITHIN_TOUCH = "within_touch"
BOOK_WALK_FRESH = "book_walk_fresh"
BOOK_WALK_STALE = "book_walk_stale"
BEYOND_TOUCH = "beyond_touch_unpriced"
QUANTITY_MISSING = "touch_quantity_missing"
UNFUNDED = "unfunded"
UNLABELED = "unlabeled"

APPROXIMATE = frozenset({BOOK_WALK_STALE, BEYOND_TOUCH, QUANTITY_MISSING, UNLABELED})
EXIT_EVENTS = ("PARTIAL_TP", "TP1", "SL", "SL_AFTER_PARTIAL", "BREAKEVEN",
               "BREAKEVEN_AFTER_PARTIAL", "TIME_STOP", "TIME_STOP_AFTER_PARTIAL",
               "OPEN_EXPIRED", "OPEN_EXPIRED_PARTIAL")
# Ngưỡng mặc định để chặn xét duyệt khi quá nhiều lần khớp dựa trên dữ liệu
# xấp xỉ. Là ngưỡng chính sách đã đăng ký, không chỉnh theo kết quả.
DEFAULT_MAX_APPROXIMATE_SHARE = 0.05


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _json(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def ladder_age_ms(trade: Any, now_ms: int) -> Optional[int]:
    """Tuổi của sổ nhiều mức lúc tín hiệu so với ``now_ms``; None nếu thiếu."""
    keys = trade.keys() if hasattr(trade, "keys") else ()
    if "order_book_observed_at_ms" not in keys:
        return None
    observed = _number(trade["order_book_observed_at_ms"])
    if observed is None:
        return None
    return int(now_ms - observed)


def classify_touch(quantity: Optional[float], touch_quantity: Optional[float]) -> str:
    """Nhãn cho lần khớp toàn bộ ở giá tốt nhất (vào không đi sổ, hoặc thoát)."""
    quantity, touch = _number(quantity), _number(touch_quantity)
    if quantity is None or quantity <= 0:
        return UNFUNDED
    if touch is None or touch < 0:
        return QUANTITY_MISSING
    return WITHIN_TOUCH if quantity <= touch * (1.0 + 1e-9) else BEYOND_TOUCH


def classify_entry(plan: Dict[str, Any], age_ms: Optional[int], fresh_age_ms: int) -> str:
    """Nhãn cho kết quả ``plan_book_walk_entry``."""
    status = plan.get("status")
    if status == "BOOK_WALK":
        fresh = age_ms is not None and 0 <= age_ms <= fresh_age_ms
        return BOOK_WALK_FRESH if fresh else BOOK_WALK_STALE
    if status == "TOUCH":
        return WITHIN_TOUCH
    if plan.get("reason") == "missing_touch_quantity":
        return QUANTITY_MISSING
    if status == "NO_DEPTH":
        return BEYOND_TOUCH
    return classify_touch(plan.get("requested_quantity"), plan.get("touch_quantity"))


def open_base_quantity(conn: Any, account_id: Any, trade_id: str) -> Optional[float]:
    """Khối lượng (đơn vị coin) của vị thế đang mở, hoặc None."""
    row = conn.execute(
        """SELECT quantity FROM paper_portfolio_positions
           WHERE account_id=? AND paper_trade_id=? AND allocation_status='OPEN'""",
        (account_id, trade_id),
    ).fetchone()
    return _number(row["quantity"]) if row is not None else None


def exit_label(quantity: Optional[float], touch_quantity: Optional[float]) -> Dict[str, Any]:
    """Nhãn ghi vào metadata của sự kiện chốt một phần hoặc thoát."""
    return label(classify_touch(quantity, touch_quantity), exit_quantity_base=_number(quantity),
                 touch_quantity=_number(touch_quantity))


def record_touch_entry(conn: Any, account_id: Any, trade_id: str,
                       touch_quantity: Optional[float]) -> Dict[str, Any]:
    """Ghi nhãn cho lần vào khớp toàn bộ ở giá tốt nhất (không đi sổ)."""
    quantity = open_base_quantity(conn, account_id, trade_id)
    row = conn.execute("SELECT entry_fill_json FROM paper_trades WHERE paper_trade_id=?",
                       (trade_id,)).fetchone()
    current = _json(row["entry_fill_json"]) if row is not None else {}
    tagged = {**current, **label(classify_touch(quantity, touch_quantity),
                                 entry_quantity_base=quantity,
                                 touch_quantity=_number(touch_quantity))}
    conn.execute("UPDATE paper_trades SET entry_fill_json=? WHERE paper_trade_id=?",
                 (json.dumps(tagged, sort_keys=True, separators=(",", ":")), trade_id))
    return tagged


def label(quality: str, **fields: Any) -> Dict[str, Any]:
    return {"fill_quality": quality, "fill_quality_version": FILL_QUALITY_VERSION,
            "approximate": quality in APPROXIMATE, **fields}


def _rows(conn: Any, sql: str, params: Iterable[Any] = ()) -> List[Dict[str, Any]]:
    return [dict(row) for row in conn.execute(sql, tuple(params))]


def collect(conn: Any, account_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Một dòng cho mỗi lần khớp vào/ra của vị thế được cấp vốn."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"paper_trades", "paper_portfolio_positions"} <= tables:
        return []
    where, params = "", []
    if account_id is not None:
        where, params = " AND p.account_id=?", [account_id]
    funded = _rows(conn, """SELECT t.paper_trade_id, t.strategy_type, t.strategy_version,
            t.entry_fill_json, p.account_id FROM paper_trades t
            JOIN paper_portfolio_positions p USING(paper_trade_id)
            WHERE p.opened_at_ms IS NOT NULL AND p.allocation_status IN ('OPEN','CLOSED')""" + where,
                   params)
    out: List[Dict[str, Any]] = []
    marks = ",".join("?" for _ in EXIT_EVENTS)
    for trade in funded:
        entry = _json(trade["entry_fill_json"]).get("fill_quality") or UNLABELED
        base = {"paper_trade_id": trade["paper_trade_id"], "account_id": trade["account_id"],
                "strategy_type": trade["strategy_type"], "strategy_version": trade["strategy_version"]}
        out.append({**base, "leg": "entry", "fill_quality": entry})
        events = _rows(conn, f"""SELECT event_type, metadata_json FROM paper_trade_events
            WHERE paper_trade_id=? AND event_type IN ({marks}) ORDER BY event_time_ms, event_id""",
                       [trade["paper_trade_id"], *EXIT_EVENTS])
        for event in events:
            quality = _json(event["metadata_json"]).get("fill_quality") or UNLABELED
            leg = "partial" if event["event_type"] == "PARTIAL_TP" else "exit"
            out.append({**base, "leg": leg, "fill_quality": quality})
    return out


def summary(conn: Any, account_id: Optional[str] = None,
            max_approximate_share: float = DEFAULT_MAX_APPROXIMATE_SHARE) -> Dict[str, Any]:
    """Tỷ trọng lần khớp dùng dữ liệu xấp xỉ và mức tin cậy cho xét duyệt.

    ``confidence``: ``full`` khi không có lần khớp xấp xỉ nào, ``reduced`` khi
    tỷ trọng không vượt ngưỡng, ``blocked`` khi vượt ngưỡng, ``no_fills`` khi
    chưa có lần khớp được cấp vốn.
    """
    rows = collect(conn, account_id)
    groups: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        key = f"{row['strategy_type']}|{row['strategy_version']}|{row['leg']}"
        group = groups.setdefault(key, {"strategy_type": row["strategy_type"],
                                        "strategy_version": row["strategy_version"],
                                        "leg": row["leg"], "fills": 0, "approximate": 0,
                                        "by_quality": {}})
        group["fills"] += 1
        group["approximate"] += row["fill_quality"] in APPROXIMATE
        group["by_quality"][row["fill_quality"]] = group["by_quality"].get(row["fill_quality"], 0) + 1
    total = len(rows)
    approximate = sum(row["fill_quality"] in APPROXIMATE for row in rows)
    share = approximate / total if total else None
    if not total:
        confidence = "no_fills"
    elif approximate == 0:
        confidence = "full"
    elif share <= max_approximate_share:
        confidence = "reduced"
    else:
        confidence = "blocked"
    for group in groups.values():
        group["approximate_share"] = group["approximate"] / group["fills"]
    return {"version": FILL_QUALITY_VERSION, "fills": total, "approximate_fills": approximate,
            "approximate_share": share, "max_approximate_share": max_approximate_share,
            "confidence": confidence, "groups": sorted(groups.values(), key=lambda g: (
                str(g["strategy_type"]), str(g["strategy_version"]), g["leg"]))}
