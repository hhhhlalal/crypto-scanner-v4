"""Định dạng bảng theo dõi paper trade cho terminal.

Module này chỉ trình bày dữ liệu đã được ``PaperTradeTracker`` tính toán. Nó
không truy cập sàn, không thay đổi trạng thái lệnh và không dùng giá intrabar
để kết luận TP/SL.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def format_price(value: Any) -> str:
    """Hiển thị giá đủ chi tiết cho cả BTC lẫn coin giá rất nhỏ."""
    number = _number(value)
    if number is None:
        return "--"
    absolute = abs(number)
    if absolute >= 1_000:
        return f"{number:,.2f}"
    if absolute >= 1:
        return f"{number:.4f}".rstrip("0").rstrip(".")
    if absolute >= 0.01:
        return f"{number:.6f}".rstrip("0").rstrip(".")
    return f"{number:.8f}".rstrip("0").rstrip(".")


def _signed(value: Any, suffix: str = "%", digits: int = 2) -> str:
    number = _number(value)
    return "--" if number is None else f"{number:+.{digits}f}{suffix}"


def _unsigned(value: Any, suffix: str = "%", digits: int = 2) -> str:
    number = _number(value)
    return "--" if number is None else f"{number:.{digits}f}{suffix}"


def _money(value: Any, *, signed: bool = False) -> str:
    number = _number(value)
    if number is None:
        return "--"
    return f"{number:+,.2f} USDT" if signed else f"{number:,.2f} USDT"


def _time_utc(value: Any) -> str:
    number = _number(value)
    if number is None:
        return "--"
    return datetime.fromtimestamp(number / 1000.0, tz=timezone.utc).strftime(
        "%Y-%m-%d %H:%M UTC"
    )


def _mark_note(item: Dict[str, Any]) -> str:
    source = {
        "futures_mark": "mark live",
        "ticker_last": "last live",
        "intrabar_kline": "kline intrabar live",
        "last_closed_candle": "nến đóng",
        "signal_price": "giá tín hiệu",
        "planned_entry": "entry kế hoạch",
    }.get(str(item.get("mark_source") or ""), str(item.get("mark_source") or "giá"))
    if item.get("mark_stale"):
        age = item.get("mark_age_seconds")
        if age is not None:
            return f"{source}, cũ {max(0, int(age)) // 60}m"
        return f"{source}, cũ"
    return source


def _age_text(seconds: Any) -> str:
    value = _number(seconds)
    if value is None:
        return ""
    value = max(0, int(value))
    if value < 60:
        return f"{value}s trước"
    if value < 3_600:
        return f"{value // 60}m trước"
    if value < 86_400:
        return f"{value // 3_600}h trước"
    return f"{value // 86_400}d trước"


def paper_event_label(event_type: Any) -> str:
    event = str(event_type or "UNKNOWN").upper()
    if event == "SIGNAL_CREATED":
        return "🆕 SETUP ĐÃ GHI NHẬN → CHỜ ENTRY"
    if event == "ENTRY_TOUCHED":
        return "🟡 ĐÃ CHẠM ENTRY → CHỜ NẾN XÁC NHẬN"
    if event == "ENTRY_FILLED":
        return "✅ ENTRY ĐÃ KHỚP"
    if event == "FILL_EXECUTION_AUDITED":
        return "🔎 ĐÃ AUDIT THANH KHOẢN SAU XÁC NHẬN ENTRY"
    if event == "INTRABAR_TP1_TOUCH":
        return "⚡ TP1 ĐÃ CHẠM INTRABAR · TẠM THỜI"
    if event == "INTRABAR_STOP_TOUCH":
        return "⚠️ STOP ĐÃ CHẠM INTRABAR · TẠM THỜI"
    if event == "INTRABAR_BOTH_TOUCH":
        return "🚨 TP1 VÀ STOP CÙNG CHẠM · CHƯA RÕ THỨ TỰ"
    if event == "POSITION_BLOCKED_CORRELATION":
        return "🧱 TÀI KHOẢN TỪ CHỐI CẤP VỐN · TRÙNG CỤM"
    if event == "POSITION_BLOCKED_PORTFOLIO_RISK":
        return "🧱 TÀI KHOẢN TỪ CHỐI CẤP VỐN · HẾT RISK BUDGET"
    if event == "POSITION_BLOCKED_CIRCUIT_BREAKER":
        return "🚨 TÀI KHOẢN TỪ CHỐI CẤP VỐN · CIRCUIT BREAKER"
    if event == "POSITION_BLOCKED_STRESS_LOSS":
        return "🚨 TÀI KHOẢN TỪ CHỐI CẤP VỐN · THỬ LỖ KHI ĐÓNG NGAY HOẶC STOP BỊ XUYÊN"
    if event == "POSITION_REJECTED_EXCHANGE_RULES":
        return "📏 TÀI KHOẢN KHÔNG CẤP VỐN · KHÔNG ĐẠT RULE SÀN"
    if event == "DATA_REPAIR_PENDING":
        return "🛠️ THIẾU NẾN · GIỮ LỆNH VÀ CHỜ BACKFILL"
    if event == "DATA_REPAIR_RECOVERED":
        return "✅ ĐÃ BÙ ĐỦ NẾN · TRACKER TIẾP TỤC"
    if event == "PARTIAL_TP":
        return "💰 ĐÃ CHỐT MỘT PHẦN"
    if event == "TP1":
        return "🎯 ĐÃ ĐẠT TP1"
    if event in {"SL", "SL_CONSERVATIVE", "SL_AFTER_PARTIAL"}:
        return "🛑 ĐÃ CHẠM SL"
    if event in {"BREAKEVEN", "BREAKEVEN_AFTER_PARTIAL"}:
        return "🛡️ ĐÃ ĐÓNG HÒA VỐN"
    if event in {"TIME_STOP", "TIME_STOP_AFTER_PARTIAL", "OPEN_EXPIRED", "OPEN_EXPIRED_PARTIAL"}:
        return "⏱️ ĐÃ ĐÓNG DO HẾT THỜI GIAN"
    if event in {"NO_FILL_EXPIRED", "NO_CONFIRMATION_EXPIRED"}:
        return "⌛ SETUP HẾT HẠN, KHÔNG KHỚP"
    if event == "DATA_GAP":
        return "⚠️ DỮ LIỆU ĐỨT QUÃNG (LEGACY)"
    if event == "STATUS_CHANGED":
        return "🔄 TRẠNG THÁI ĐÃ THAY ĐỔI"
    return event.replace("_", " ")


def format_paper_event_line(event: Dict[str, Any]) -> str:
    """Một dòng lifecycle dùng chung cho board và log nổi bật."""
    symbol = str(event.get("symbol") or "--").split(":", 1)[0]
    side = str(event.get("side") or "--")
    event_type = str(event.get("event_type") or "UNKNOWN")
    label = paper_event_label(event_type)
    price = event.get("price")
    if price is None and event_type == "ENTRY_FILLED":
        price = event.get("actual_entry_price")
    details: List[str] = []
    if event_type == "SIGNAL_CREATED":
        low, high = event.get("entry_low"), event.get("entry_high")
        if low is not None and high is not None:
            details.append(f"vùng {format_price(low)}–{format_price(high)}")
    elif price is not None:
        details.append(f"giá {format_price(price)}")
    if event_type.startswith("INTRABAR_"):
        if event.get("high") is not None and event.get("low") is not None:
            details.append(
                f"H/L {format_price(event.get('high'))}/{format_price(event.get('low'))}"
            )
        details.append("PROVISIONAL — chờ nến đóng")
    net_r = event.get("net_r")
    if net_r is None:
        net_r = event.get("r_multiple")
    if net_r is not None:
        details.append(f"net {_signed(net_r, 'R')}")
    account_pnl = event.get("account_net_pnl_usdt")
    if account_pnl is not None:
        details.append(f"PnL tài khoản {_money(account_pnl, signed=True)}")
    elif event_type == "ENTRY_FILLED" and event.get("account_margin_usdt") is not None:
        details.append(
            f"margin {_money(event.get('account_margin_usdt'))} "
            f"@{_unsigned(event.get('account_max_leverage'), 'x', 1)}"
        )
    elif event_type == "ENTRY_FILLED" and event.get("account_allocation_status"):
        details.append(f"account {event['account_allocation_status']}")
    previous = event.get("previous_status")
    status = event.get("status")
    if event_type == "STATUS_CHANGED" and previous and status:
        details.append(f"{previous} → {status}")
    age = _age_text(event.get("event_age_seconds"))
    if age:
        details.append(age)
    suffix = f" | {' | '.join(details)}" if details else ""
    return f"  {label} | {symbol} {side}{suffix}"


def format_paper_transition_lines(events: List[Dict[str, Any]]) -> List[str]:
    """Khối cảnh báo nổi bật chỉ xuất hiện khi lifecycle thật sự đổi."""
    if not events:
        return []
    return [
        "!" * 100,
        f"PAPER TRADE CÓ {len(events)} THAY ĐỔI MỚI",
        *(format_paper_event_line(event) for event in events),
        "!" * 100,
    ]


def _rr_line(item: Dict[str, Any]) -> List[str]:
    view = item.get("reward_risk_shadow")
    if not view:
        return []
    estimate = _number(view.get("net_rr"))
    if estimate is None:
        return ["        R:R ròng ước tính (shadow) · thiếu dữ liệu"]
    planned = _number(view.get("planned_net_rr"))
    stage = "kế hoạch"
    if view.get("stage") == "fill":
        stage = f"kế hoạch {planned:.3f} → lúc khớp" if planned is not None else "lúc khớp"
    label = "đạt" if view["verdict"] == "meets_floor" else "dưới"
    return [f"        R:R ròng ước tính (shadow) · {stage} {estimate:.3f} · {label} {view['minimum_net_rr']:.2f}"]


def _waiting_lines(item: Dict[str, Any]) -> List[str]:
    state = str(item.get("entry_stage_label") or {
        "WAIT_ENTRY": "CHỜ ENTRY",
        "WAIT_CONFIRMATION": "ĐÃ CHẠM · CHỜ XÁC NHẬN",
    }.get(str(item.get("status")), str(item.get("status") or "CHỜ")))
    remaining = item.get("entry_bars_remaining")
    remaining_text = "--" if remaining is None else str(max(0, int(remaining)))
    lines = [
        (
            f"  {str(item.get('side') or '--'):<5} {str(item.get('symbol') or '--'):<18} "
            f"{state} | giá {format_price(item.get('mark_price'))} ({_mark_note(item)})"
        ),
        (
            f"        vùng entry {format_price(item.get('entry_low'))}–"
            f"{format_price(item.get('entry_high'))} | cách {_unsigned(item.get('entry_distance_pct'))} "
            f"| còn {remaining_text} nến"
        ),
    ]
    lines.extend(_rr_line(item))
    if item.get("entry_stage_detail"):
        lines.append(f"        ↳ {item['entry_stage_detail']}")
    if item.get("economic_prediction_mode") == "shadow":
        lines.append(
            "        ECONOMIC SHADOW "
            f"P(fill) {_unsigned((_number(item.get('economic_fill_probability')) or 0) * 100)} "
            f"| P(lãi|fill) {_unsigned((_number(item.get('economic_profit_probability')) or 0) * 100)} "
            f"| EV {_signed(item.get('economic_expected_net_r'), 'R')} "
            "| không điều khiển setup"
        )
    return lines


def _position_lines(item: Dict[str, Any]) -> List[str]:
    pnl = _number(item.get("pnl_pct"))
    result = "LÃI" if pnl is not None and pnl > 0 else "LỖ" if pnl is not None and pnl < 0 else "HÒA"
    partial = " | ĐÃ CHỐT 1 PHẦN" if item.get("status") == "PARTIAL_OPEN" else ""
    funding = _signed(item.get("funding_cashflow_next_pct"), "%", 4)
    repair = item.get("data_integrity_status") == "DATA_REPAIR_PENDING"
    lines = [
        (
            f"  {'🛠️' if repair else '✅'} PAPER ĐÃ KHỚP · {str(item.get('side') or '--')} · "
            f"{str(item.get('symbol') or '--')} · {str(item.get('status') or 'OPEN')}"
        ),
        (
            f"        {result:<3} "
            f"| entry {format_price(item.get('entry_price'))} → mark {format_price(item.get('mark_price'))} "
            f"| PnL {_signed(item.get('pnl_pct'))} ({_signed(item.get('gross_r_live'), 'R')}) "
            f"| net~ {_signed(item.get('net_r_estimate'), 'R')}{partial}"
        ),
        (
            f"        TP1 còn {_signed(item.get('distance_to_tp1_pct'))} "
            f"| SL cách {_signed(item.get('distance_to_stop_pct'))} "
            f"| funding kỳ tới~ {funding} | {int(item.get('holding_bars') or 0)} nến "
            f"| {_mark_note(item)}"
        ),
    ]
    lines.extend(_rr_line(item))
    if repair:
        lines.append(
            "        DỮ LIỆU TẠM DỪNG KẾT LUẬN "
            f"| thiếu từ {_time_utc(item.get('data_gap_expected_ms'))} "
            f"| số lần kiểm tra còn thiếu nến {int(item.get('data_gap_repair_attempts') or 0)} lần"
        )
    if item.get("account_margin_usdt") is not None:
        lines.append(
            "        TÀI KHOẢN "
            f"PnL~ {_money(item.get('account_unrealized_pnl_usdt'), signed=True)} "
            f"| notional {_money(item.get('account_notional_usdt'))} "
            f"| margin {_money(item.get('account_margin_usdt'))} "
            f"@{_unsigned(item.get('account_max_leverage'), 'x', 1)} "
            f"| risk tại SL {_money(item.get('account_risk_usdt'))}"
        )
        if item.get("account_execution_status"):
            lines.append(
                "        EXECUTION "
                f"{item.get('account_execution_status')} "
                f"| fill {_unsigned((_number(item.get('account_execution_fill_fraction')) or 0) * 100)}"
            )
    else:
        lines.append(
            "        TÀI KHOẢN "
            f"{str(item.get('account_allocation_label') or 'chưa cấp vốn')}"
        )
    if item.get("economic_prediction_mode") == "shadow":
        lines.append(
            "        ECONOMIC SHADOW "
            f"P(fill) {_unsigned((_number(item.get('economic_fill_probability')) or 0) * 100)} "
            f"| P(lãi|fill) {_unsigned((_number(item.get('economic_profit_probability')) or 0) * 100)} "
            f"| EV {_signed(item.get('economic_expected_net_r'), 'R')} "
            "| không tác động vốn"
        )
    if item.get("fill_audit_status"):
        audit_execution = item.get("fill_audit_execution") or {}
        lines.append(
            "        FILL AUDIT "
            f"{item.get('fill_audit_status')} "
            f"| trễ {_unsigned((_number(item.get('fill_audit_latency_ms')) or 0) / 1000, 's', 1)} "
            f"| spread {_unsigned(item.get('fill_audit_spread_bps'), ' bps', 2)} "
            f"| fill~ {_unsigned((_number(audit_execution.get('fill_fraction')) or 0) * 100)}"
        )
    alert = item.get("latest_intrabar_alert") or {}
    if alert:
        lines.append(
            "        CẢNH BÁO SỚM "
            f"{paper_event_label(alert.get('event_type'))} | trạng thái "
            f"{alert.get('state') or 'PROVISIONAL'}"
        )
    return lines


def format_paper_account_lines(account: Optional[Dict[str, Any]]) -> List[str]:
    """Khối balance/equity giả định dùng chung cho board và CLI riêng."""
    if not account:
        return ["[TÀI KHOẢN GIẢ ĐỊNH] chưa có snapshot"]
    if not account.get("enabled", True):
        return ["[TÀI KHOẢN GIẢ ĐỊNH] đang tắt"]
    if account.get("error"):
        return [f"[TÀI KHOẢN GIẢ ĐỊNH] lỗi: {account['error']}"]
    return [
        "[TÀI KHOẢN GIẢ ĐỊNH — PAPER, KHÔNG PHẢI TIỀN THẬT]",
        (
            f"  Vốn đầu {_money(account.get('initial_balance_usdt'))} "
            f"| Balance {_money(account.get('realized_balance_usdt'))} "
            f"| Equity~ {_money(account.get('equity_usdt'))} "
            f"| Risk-equity {_money(account.get('risk_equity_usdt'))} "
            f"| Tổng PnL {_money(account.get('total_pnl_usdt'), signed=True)} "
            f"({_signed(account.get('total_return_pct'))})"
        ),
        (
            f"  Đã chốt {_money(account.get('realized_pnl_usdt'), signed=True)} "
            f"| Đang chạy {_money(account.get('unrealized_pnl_usdt'), signed=True)} "
            f"| Drawdown {_signed(account.get('current_drawdown_pct'))}"
        ),
        (
            f"  Margin dùng {_money(account.get('reserved_margin_usdt'))} "
            f"| Khả dụng {_money(account.get('free_balance_usdt'))} "
            f"| Mở/Đóng {int(account.get('open_positions') or 0)}/"
            f"{int(account.get('closed_positions') or 0)} "
            f"| Thắng/Thua {int(account.get('winning_positions') or 0)}/"
            f"{int(account.get('losing_positions') or 0)}"
        ),
        (
            f"  Kỷ luật sizing: dùng min(balance, equity live) "
            f"| risk tại SL ≤ {_unsigned(account.get('risk_per_trade_pct'))} "
            f"| margin/lệnh ≤ {_unsigned(account.get('max_margin_per_trade_pct'))}"
        ),
        (
            f"  Risk đang mở {_money(account.get('open_risk_usdt'))}/"
            f"{_money(account.get('max_total_open_risk_usdt'))} "
            f"({_unsigned(account.get('open_risk_pct'))}) "
            f"| trần tổng {_unsigned(account.get('max_total_open_risk_pct'))} "
            f"| trần cùng hướng {_unsigned(account.get('max_same_side_open_risk_pct'))} "
            f"| LONG/SHORT {_money(account.get('long_open_risk_usdt'))}/"
            f"{_money(account.get('short_open_risk_usdt'))}"
        ),
        (
            f"  Portfolio risk gate: thu nhỏ "
            f"{int(account.get('portfolio_risk_scaled_positions') or 0)} "
            f"| chặn {int(account.get('portfolio_risk_blocked_positions') or 0)}"
        ),
        (
            f"  Trần tương quan: tối đa {int(account.get('max_correlated_positions') or 0)} vị thế/cụm "
            f"(|corr PnL| ≥ {_unsigned((account.get('correlation_threshold') or 0) * 100)}) "
            f"| đã chặn {int(account.get('correlation_blocked_positions') or 0)}"
            if account.get("correlation_limit_enabled")
            else "  Trần tương quan: đang tắt"
        ),
        (
            "  Circuit breaker: "
            + (
                "SẴN SÀNG"
                if (account.get("circuit_breaker") or {}).get("allowed", True)
                else "ĐANG CHẶN · "
                + ", ".join((account.get("circuit_breaker") or {}).get("reasons") or [])
            )
        ),
    ]


def format_paper_board_lines(
    board: Optional[Dict[str, Any]],
    *,
    title: str = "PAPER POSITION BOARD",
) -> List[str]:
    """Chuyển snapshot thành các dòng ngắn, dễ đọc trên PowerShell/terminal."""
    if not board:
        return [f"{title} | chưa có dữ liệu"]
    if board.get("error"):
        return [f"{title} | lỗi: {board['error']}"]
    if not board.get("enabled", True):
        return [f"{title} | Paper Tracker đang tắt"]

    waiting_total = int(board.get("waiting_total") or 0)
    long_total = int(board.get("long_open_total") or 0)
    short_total = int(board.get("short_open_total") or 0)
    profitable = int(board.get("profitable_open") or 0)
    losing = int(board.get("losing_open") or 0)
    live_touch = int(board.get("waiting_live_touch_total") or 0)
    confirmation = int(board.get("waiting_confirmation_total") or 0)
    lines = [
        "=" * 100,
        (
            f"{title} | CHỜ KHỚP={waiting_total} | LONG MỞ={long_total} "
            f"| SHORT MỞ={short_total} | LIVE CHẠM/CHỜ XÁC NHẬN="
            f"{live_touch}/{confirmation} | ĐANG LÃI/LỖ={profitable}/{losing}"
        ),
    ]
    lines.extend(format_paper_account_lines(board.get("portfolio")))

    waiting = list(board.get("waiting") or [])
    if waiting_total:
        lines.append("[SETUP ĐANG CHỜ KHỚP ENTRY / XÁC NHẬN]")
        for item in waiting:
            lines.extend(_waiting_lines(item))
        omitted = int(board.get("waiting_omitted") or 0)
        if omitted:
            lines.append(f"  ... còn {omitted} setup; tăng PAPER_BOARD_WAITING_LIMIT để xem thêm")

    open_positions = list(
        board.get("positions")
        or [
            *list(board.get("long_positions") or []),
            *list(board.get("short_positions") or []),
        ]
    )
    if long_total + short_total:
        lines.append(
            "[VỊ THẾ PAPER ĐÃ XÁC NHẬN KHỚP / ĐANG CHẠY — LONG & SHORT]"
        )
        for item in open_positions:
            lines.extend(_position_lines(item))
        omitted = int(board.get("long_open_omitted") or 0) + int(
            board.get("short_open_omitted") or 0
        )
        if omitted:
            lines.append(
                f"  ... còn {omitted} vị thế; tăng PAPER_BOARD_POSITION_LIMIT để xem thêm"
            )

    recent_events = list(board.get("recent_events") or [])
    if recent_events:
        lines.append("[SỰ KIỆN PAPER GẦN NHẤT — MỚI NHẤT Ở TRÊN]")
        lines.extend(format_paper_event_line(event) for event in recent_events)

    if not waiting_total and not long_total and not short_total:
        lines.append("Chưa có setup đang chờ hoặc vị thế paper đang mở.")
    elif long_total + short_total:
        lines.append(
            "TỔNG QUAN MỞ (mỗi lệnh cùng trọng số) | "
            f"PnL giá TB {_signed(board.get('average_pnl_pct'))} "
            f"| net-R TB~ {_signed(board.get('average_net_r_estimate'), 'R')}"
        )
    lines.append(
        "Ghi chú: PnL giá chưa nhân đòn bẩy; PnL tài khoản dùng notional đã có leverage "
        "và không nhân leverage lần hai. '~' là ước tính đã trừ chi phí. "
        "TP/SL chỉ chốt bằng nến đã đóng; cảnh báo intrabar chỉ tạm thời và không dùng làm outcome training."
    )
    lines.append(
        "Funding + = vị thế dự kiến nhận, - = dự kiến trả; khoảng cách TP/SL âm = giá live đã vượt mức nhưng còn chờ xác nhận."
    )
    lines.append("=" * 100)
    return lines
