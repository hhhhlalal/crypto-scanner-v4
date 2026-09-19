"""
notifier.py
============
Định dạng và gửi kết quả quét qua ntfy (HTTP push notification, tùy chọn).

Luồng:
    Scanner -> build_report_text() -> NtfyNotifier -> HTTPS POST -> ntfy.sh/app/phone

Không cần dựng web server riêng. ntfy cung cấp endpoint HTTPS và web/mobile app;
scanner chỉ cần POST nội dung vào topic đã cấu hình trong .env.
"""
import asyncio
import time
from contextvars import ContextVar
from functools import wraps
from dataclasses import dataclass
from typing import TYPE_CHECKING, List, Optional

import aiohttp

from config import FUNDING, LEARNING, TRADE_LIFECYCLE
from learning.paper_dashboard import format_paper_event_line, paper_event_label
from predictor_model import ScoreResult
from scalp_engine import ScalpSignal
from utils.logger import get_logger

if TYPE_CHECKING:
    from news_monitor import BreakingNewsAlert
    from scanner_core import ScanCycleResult

log = get_logger("notifier")


# =============================================================================
# ĐỊNH DẠNG BÁO CÁO
# =============================================================================
def _fmt_price(p: float) -> str:
    if p == 0:
        return "-"
    if p >= 1:
        return f"{p:,.4f}"
    return f"{p:.8f}".rstrip("0").rstrip(".")


def _display_symbol(symbol: str) -> str:
    """BTC/USDT:USDT (ccxt futures) -> BTC/USDT cho thông báo dễ đọc."""
    return symbol.split(":", 1)[0]


def _verdict_label(verdict: str) -> str:
    return {
        "STRONG_BULLISH": "🟢 STRONG LONG",
        "QUALIFIED_BULLISH": "🟩 QUALIFIED LONG",
        "WEAK_BULLISH": "🟡 weak long (chỉ báo chưa đồng thuận)",
        "STRONG_BEARISH": "🔴 STRONG SHORT",
        "QUALIFIED_BEARISH": "🟥 QUALIFIED SHORT",
        "WEAK_BEARISH": "🟠 weak short (chỉ báo chưa đồng thuận)",
        "NEUTRAL": "⚪ Neutral",
    }.get(verdict, verdict)


def _fmt_large_number(n: Optional[float]) -> str:
    if n is None:
        return "-"
    abs_n = abs(n)
    if abs_n >= 1e12:
        return f"${n/1e12:.2f}T"
    if abs_n >= 1e9:
        return f"${n/1e9:.2f}B"
    if abs_n >= 1e6:
        return f"${n/1e6:.2f}M"
    if abs_n >= 1e3:
        return f"${n/1e3:.1f}K"
    return f"${n:.0f}"


def _fmt_funding_countdown(next_time_ms: Optional[int]) -> str:
    if next_time_ms is None:
        return "không rõ countdown"
    remaining = max(0, int(next_time_ms) - int(time.time() * 1000))
    minutes = remaining // 60_000
    hours, minute = divmod(minutes, 60)
    return f"còn {hours}h{minute:02d}m" if hours else f"còn {minute} phút"


def _funding_regime_text(regime: str) -> str:
    labels = {
        "NORMAL": "bình thường",
        "LONG_CROWDED": "LONG quá đông — đề phòng long squeeze",
        "LONG_CROWDED_CONFIRMED": "LONG quá đông, OI/basis xác nhận",
        "LONG_CROWDED_SQUEEZE_CONFIRMED": "LONG quá đông + volume xác nhận nhịp ép LONG",
        "SHORT_CROWDED": "SHORT quá đông — đề phòng short squeeze",
        "SHORT_CROWDED_CONFIRMED": "SHORT quá đông, OI/basis xác nhận",
        "SHORT_CROWDED_SQUEEZE_CONFIRMED": "SHORT quá đông + volume xác nhận short squeeze",
    }
    return labels.get(regime, regime.lower().replace("_", " "))


def _format_signal_line(rank: int, s: ScoreResult) -> str:
    line = f"{rank}. {s.symbol} — Score: {s.total_score:.1f}/100 | {_verdict_label(s.verdict)}\n"
    line += (
        f"   Trend {s.trend_score:.0f} | Vol {s.volume_score:.0f} | "
        f"Deriv {s.derivatives_score:.0f} | Sent {s.sentiment_score:.0f}\n"
    )
    # Đồng thuận đa phương pháp (trộn trọng số qua 4 khung thời gian, mỗi
    # khung có 11 phương pháp độc lập biểu quyết) + xu hướng ngắn/trung hạn
    line += (
        f"   Confidence: {s.confluence_ratio*100:.0f}% đồng thuận đa phương pháp | "
        f"Ngắn hạn {s.short_term_score:.0f} vs Trung hạn {s.medium_term_score:.0f}\n"
    )
    # Cấu trúc thị trường: vốn hóa, long/short, rủi ro pha loãng/pump
    if s.market_cap is not None or s.long_short_ratio is not None:
        parts = []
        if s.market_cap is not None:
            parts.append(f"MC {_fmt_large_number(s.market_cap)}")
        if s.dilution_ratio is not None:
            warn = "⚠️" if "dilution_risk" in s.market_risk_flags else ""
            parts.append(f"MC/FDV {s.dilution_ratio*100:.0f}%{warn}")
        if s.turnover_ratio is not None:
            warn = "⚠️" if "pump_risk" in s.market_risk_flags else ""
            parts.append(f"Turnover {s.turnover_ratio*100:.0f}%{warn}")
        if s.long_short_ratio is not None:
            lean = "nghiêng Long" if s.long_short_ratio > 1.1 else ("nghiêng Short" if s.long_short_ratio < 0.9 else "cân bằng")
            parts.append(f"L/S {s.long_short_ratio:.2f} ({lean})")
        if parts:
            line += f"   {' | '.join(parts)}\n"
    # \"Đón sóng\": breakout Donchian mới phát hiện
    if s.wave_signal == "BREAKOUT_BULLISH":
        line += "   🌊 Breakout tăng vừa xảy ra (giá phá đỉnh N-kỳ)\n"
    elif s.wave_signal == "BREAKOUT_BEARISH":
        line += "   🌊 Breakout giảm vừa xảy ra (giá phá đáy N-kỳ)\n"
    # Catalyst tin tức phát hiện được (nếu có)
    if s.catalyst_tags:
        line += f"   🔥 Catalyst tin tức: {', '.join(s.catalyst_tags[:4])}\n"
    if s.trade_plan:
        tp = s.trade_plan
        basis_icon = {"volume_profile": "🎯", "atr": "📏"}
        line += (
            f"   Entry: {_fmt_price(tp.entry)} | "
            f"SL: {_fmt_price(tp.stop_loss)}{basis_icon.get(tp.sl_basis, '')} | "
            f"TP1({tp.risk_reward_1:.1f}R): {_fmt_price(tp.take_profit_1)}{basis_icon.get(tp.tp1_basis, '')} | "
            f"TP2({tp.risk_reward_2:.1f}R): {_fmt_price(tp.take_profit_2)}{basis_icon.get(tp.tp2_basis, '')}\n"
        )
        # Dự đoán "giá có thể chạy xa tới đâu" (Measured Move + Fib Extension)
        # — chỉ hiện khi ĐÃ có trade_plan (tín hiệu đủ tin cậy), làm bối cảnh
        # bổ sung ngoài TP1/TP2 vốn đã tính theo Volume Profile/ATR.
        pp = s.price_projection
        if pp:
            conf_icon = {"cao": "🔥", "trung bình": "➖", "thấp": "🐌"}.get(pp.momentum_confidence, "")
            line += (
                f"   📐 Dự đoán xa hơn: Đo sóng {_fmt_price(pp.measured_move_target)} | "
                f"Fib 162% {_fmt_price(pp.fib_targets.get('162%', 0))} | "
                f"Fib 262% {_fmt_price(pp.fib_targets.get('262%', 0))} | "
                f"Độ tin cậy: {pp.momentum_confidence} {conf_icon}\n"
            )
    return line


def _rsi_str(val: Optional[float]) -> str:
    return f"{val:.0f}" if val is not None else "-"


def _format_scalp_line(rank: int, s: ScalpSignal) -> str:
    icon = "🟢" if s.tide == "BULLISH" else "🔴"
    side = "LONG" if s.tide == "BULLISH" else "SHORT"
    ripple = "✅" if s.ripple_confirmed else "⏳"
    line = f"{rank}. {icon} {s.symbol} — Scalp {side} | Con nước: {s.tide} | Ripple 1m: {ripple}\n"
    line += (
        f"   RSI: 1m={_rsi_str(s.rsi.rsi_1m)}(RSI-2) 5m={_rsi_str(s.rsi.rsi_5m)} "
        f"15m={_rsi_str(s.rsi.rsi_15m)} 1h={_rsi_str(s.rsi.rsi_1h)}\n"
    )
    line += f"   Sóng xác nhận: {', '.join(s.wave_screens_confirmed) or '-'}\n"
    if s.trade_plan:
        tp = s.trade_plan
        basis_icon = "🎯" if tp.basis == "volume_profile" else "📏"
        line += (
            f"   Entry: {_fmt_price(tp.entry)} | SL: {_fmt_price(tp.stop_loss)}{basis_icon} | "
            f"TP: {_fmt_price(tp.take_profit)} | R:R {tp.risk_reward:.1f}\n"
        )
    return line


def build_market_news_text(cycle: "ScanCycleResult") -> str:
    digest = cycle.market_news
    fng = digest.fear_greed_index if digest.fear_greed_index is not None else "-"
    lines = [
        "📰 TIN TỨC THỊ TRƯỜNG NỔI BẬT",
        f"Fear & Greed: {fng} — {digest.fear_greed_label}",
        "",
    ]
    icons = {"BULLISH": "🟢", "BEARISH": "🔴", "NEUTRAL": "⚪"}
    if not digest.highlights:
        lines.append("Chưa lấy được headline mới từ RSS; điểm tin tức trong chu kỳ này ở trạng thái trung lập.")
    else:
        for index, item in enumerate(digest.highlights, start=1):
            tag_text = f" | Catalyst: {', '.join(item.tags[:3])}" if item.tags else ""
            lines.append(f"{index}. {icons.get(item.impact, '⚪')} {item.title}")
            lines.append(f"   Nguồn: {item.source}{tag_text}")
    lines.append("")
    lines.append("Headline là bối cảnh; lệnh chỉ được tạo khi volume và cấu trúc giá cùng xác nhận.")
    return "\n".join(lines)


def _format_mover_line(rank: int, mover) -> str:
    oi = ""
    if mover.open_interest_change_pct is not None:
        oi = f" | OI {mover.open_interest_change_pct:+.1f}%"
    return (
        f"{rank}. {_display_symbol(mover.symbol)} {mover.price_change_pct_24h:+.2f}%"
        f" | Vol24h {_fmt_large_number(mover.quote_volume_24h)}"
        f" | RVOL {mover.relative_volume:.2f}x"
        f" | Buy pressure {mover.buy_pressure_pct:.0f}%{oi}"
    )


def build_movers_text(cycle: "ScanCycleResult") -> str:
    lines = ["🔥 COINS ĐANG ĐƯỢC ĐẨY / SẬP MẠNH", ""]
    lines.append("🚀 ĐƯỢC ĐẨY (giá tăng + dòng volume mua đồng hướng)")
    if cycle.pump_movers:
        lines.extend(_format_mover_line(i, mover) for i, mover in enumerate(cycle.pump_movers, 1))
    else:
        lines.append("Chưa có coin vượt ngưỡng pump kèm volume xác nhận.")
    lines.extend(["", "💥 ĐANG SẬP (giá giảm + dòng volume bán đồng hướng)"])
    if cycle.dump_movers:
        lines.extend(_format_mover_line(i, mover) for i, mover in enumerate(cycle.dump_movers, 1))
    else:
        lines.append("Chưa có coin vượt ngưỡng dump kèm volume xác nhận.")
    lines.extend(["", "Mover chỉ mô tả biến động; không đồng nghĩa nên đuổi theo giá hiện tại."])
    return "\n".join(lines)


def build_setup_text(rank: int, score: ScoreResult) -> str:
    plan = score.trade_plan
    if plan is None:
        return ""
    side_icon = "🟢" if plan.side == "LONG" else "🔴"
    status = "CÓ THỂ KÍCH HOẠT TRONG VÙNG" if plan.entry_status == "READY" else "CHỜ GIÁ RETEST"
    lines = [
        f"{side_icon} SETUP #{rank} — {_display_symbol(score.symbol)} {plan.side}",
        (
            f"Hạng {score.setup_grade or '-'} | Setup score {score.setup_score:.0f}/100 | "
            f"Entry score {plan.entry_score:.0f}/100 | {status}"
        ),
        "📋 PAPER: ĐÃ GHI NHẬN — CHỜ GIÁ CHẠM ENTRY VÀ NẾN XÁC NHẬN",
        "",
        f"Giá hiện tại: {_fmt_price(plan.current_price)}",
        f"Vùng Entry: {_fmt_price(plan.entry_low)} → {_fmt_price(plan.entry_high)} (mid {_fmt_price(plan.entry)})",
        f"Cơ sở entry: {plan.entry_reason or plan.entry_basis}",
        (
            "Điều kiện kích hoạt: giá chạm vùng, sau đó nến đóng lại trong vùng "
            f"theo hướng {plan.side}; hết hiệu lực sau "
            f"{TRADE_LIFECYCLE.entry_expiry_bars} nến {LEARNING.label_timeframe}."
        ),
        "",
        (
            f"📊 Volume: {score.volume_direction} | RVOL {score.relative_volume:.2f}x | "
            f"Buy pressure {score.buy_pressure_pct:.0f}% | "
            f"đồng thuận đa khung {score.volume_alignment_ratio*100:.0f}%"
        ),
        f"📈 Trend {score.trend_score:.0f}/100 | Tổng hợp {score.total_score:.1f}/100 | Confluence {score.confluence_ratio*100:.0f}%",
    ]
    if score.taker_buy_pressure_pct is not None:
        lines.append(
            f"⚔️ Taker flow thật: Buy {score.taker_buy_pressure_pct:.0f}% / "
            f"Sell {100.0-score.taker_buy_pressure_pct:.0f}% | "
            f"B/S {score.taker_buy_sell_ratio:.2f}"
        )
    if score.funding_rate is not None:
        interval = score.funding_interval_hours or FUNDING.default_interval_hours
        payer = "LONG trả SHORT" if score.funding_rate > 0 else (
            "SHORT trả LONG" if score.funding_rate < 0 else "không chuyển phí"
        )
        funding_line = (
            f"💸 Funding live {score.funding_rate*100:+.4f}%/{interval:g}h | "
            f"{payer} | {_fmt_funding_countdown(score.next_funding_time_ms)}"
        )
        lines.append(funding_line)
        context = []
        if score.funding_rate_mean is not None:
            context.append(f"TB lịch sử gần {score.funding_rate_mean*100:+.4f}%")
        if score.mark_index_basis_pct is not None:
            context.append(f"basis Mark/Index {score.mark_index_basis_pct:+.3f}%")
        if score.funding_cap_rate is not None and score.funding_floor_rate is not None:
            context.append(
                f"trần/sàn {score.funding_cap_rate*100:+.3f}%/"
                f"{score.funding_floor_rate*100:+.3f}%"
            )
        if context:
            lines.append("   " + " | ".join(context))
        if plan.funding_payments > 0:
            funding_action = "trả" if plan.funding_cost_pct > 0 else (
                "nhận" if plan.funding_cost_pct < 0 else "không đổi"
            )
            payment_count = (
                f"{int(plan.funding_payments)}"
                if float(plan.funding_payments).is_integer()
                else f"{plan.funding_payments:.2f} kỳ vọng"
            )
            adjusted = plan.funding_adjusted_rr1
            adjusted_text = f"{adjusted:.2f}R" if adjusted is not None else "-"
            lines.append(
                f"   Nếu khớp trước kỳ kế tiếp, giữ {plan.funding_expected_holding_hours:g}h/"
                f"{payment_count} kỳ: "
                f"{plan.side} {funding_action} {abs(plan.funding_cost_pct):.3f}% | "
                f"~${abs(plan.funding_cost_pct)*10:.2f}/$1,000 notional | "
                f"R:R TP1 sau funding {adjusted_text} (thô {plan.risk_reward_1:.2f}R)"
            )
        if score.funding_is_extreme:
            lines.append(f"⚠️ Funding cực đoan: {_funding_regime_text(score.funding_regime)}; không dùng funding một mình để bắt đảo chiều.")
    if score.setup_grade == "B":
        lines.append(
            "🟨 Setup sớm hạng B: chỉ kích hoạt nếu retest và volume/taker "
            "vẫn giữ cùng hướng; giảm size so với hạng A."
        )
    if (
        getattr(score, "economic_prediction_mode", None) == "shadow"
        and getattr(score, "economic_fill_probability", None) is not None
        and getattr(score, "economic_profit_probability", None) is not None
    ):
        expected_r = getattr(score, "economic_expected_net_r", None)
        expected_text = f"{expected_r:+.2f}R" if expected_r is not None else "-"
        lines.append(
            "🧪 Economic ML SHADOW: "
            f"P(fill) {score.economic_fill_probability*100:.0f}% | "
            f"P(lãi | fill) {score.economic_profit_probability*100:.0f}% | "
            f"EV {expected_text} — chỉ quan sát, không lọc setup."
        )
    if score.liquidity:
        liq = score.liquidity
        dominant = liq.dominant_cluster
        lines.append(f"💧 Order book imbalance: {liq.imbalance*100:+.1f}% (dương = bid dày hơn)")
        if dominant:
            lines.append(
                f"Cụm live lớn nhất: {dominant.side} {_fmt_price(dominant.price)} "
                f"~ {_fmt_large_number(dominant.notional)}"
            )
    else:
        lines.append("💧 Order book live tạm thiếu; setup đang dùng Volume Profile lịch sử.")
    if plan.liquidity_target is not None:
        lines.append(
            f"🎯 Nam châm thanh khoản theo hướng lệnh: {_fmt_price(plan.liquidity_target)}"
            f" ~ {_fmt_large_number(plan.liquidity_target_notional)}"
        )

    basis_icon = {"volume_profile": "VP", "order_book_liquidity": "OB", "atr": "ATR"}
    lines.extend(
        [
            "",
            f"SL: {_fmt_price(plan.stop_loss)} [{basis_icon.get(plan.sl_basis, plan.sl_basis)}]",
            f"TP1: {_fmt_price(plan.take_profit_1)} ({plan.risk_reward_1:.1f}R) [{basis_icon.get(plan.tp1_basis, plan.tp1_basis)}]",
            f"TP2: {_fmt_price(plan.take_profit_2)} ({plan.risk_reward_2:.1f}R) [{basis_icon.get(plan.tp2_basis, plan.tp2_basis)}]",
            "",
            "⏳ Không market-chase và không vào chỉ vì vừa chạm vùng; chờ nến xác nhận cùng volume/taker flow.",
            (
                f"🛡️ Paper plan: chốt {TRADE_LIFECYCLE.partial_tp_fraction*100:.0f}% "
                f"tại {TRADE_LIFECYCLE.partial_tp_r:.1f}R; BE từ "
                f"{TRADE_LIFECYCLE.break_even_trigger_r:.1f}R; time-stop sau "
                f"{TRADE_LIFECYCLE.time_stop_bars} nến nếu MFE chưa đạt "
                f"{TRADE_LIFECYCLE.time_stop_min_mfe_r:.1f}R."
            ),
            "⚠️ Wall order book có thể bị rút/spoof; rủi ro mỗi lệnh tối đa theo cấu hình của bạn.",
        ]
    )
    return "\n".join(lines)


def build_no_setup_text(cycle: "ScanCycleResult") -> str:
    return (
        "⏸️ CHƯA CÓ SETUP ĐỦ CHUẨN\n\n"
        "Không coin nào đồng thời đạt: volume có hướng + đa khung đồng thuận + "
        "vùng retest hợp lệ + R:R tối thiểu. Hệ thống chủ động chờ, không backfill "
        "một lệnh yếu chỉ để đủ số lượng.\n\n"
        f"Đã quét {cycle.symbols_scanned} coin ({cycle.symbols_failed} lỗi) trong "
        f"{cycle.duration_seconds:.1f}s."
    )


def build_paper_events_text(events: List[dict]) -> str:
    lines = ["📌 PAPER TRADE — TRẠNG THÁI VỪA THAY ĐỔI", ""]
    lines.extend(format_paper_event_line(event).strip() for event in events)
    lines.extend([
        "",
        "Đây là paper tracking; bot không gửi lệnh tiền thật. TP/SL chỉ được kết luận bằng nến đã đóng.",
    ])
    return "\n".join(lines)


def build_intrabar_alerts_text(alerts: List[dict]) -> str:
    lines = ["⚡ PAPER INTRABAR — CẢNH BÁO SỚM, CHƯA CHỐT OUTCOME", ""]
    lines.extend(format_paper_event_line(alert).strip() for alert in alerts)
    lines.extend(
        [
            "",
            "High/low lấy từ nến đang chạy. Bot không đổi entry, không đóng paper trade và không dùng cảnh báo này để train.",
            "Outcome chính thức sẽ được đối chiếu lại bằng nến đã đóng trong trade_lifecycle.py.",
        ]
    )
    return "\n".join(lines)


def build_report_text(cycle: "ScanCycleResult") -> str:
    sections = [build_market_news_text(cycle), build_movers_text(cycle)]
    if cycle.trade_setups:
        sections.extend(build_setup_text(i, score) for i, score in enumerate(cycle.trade_setups, 1))
    else:
        sections.append(build_no_setup_text(cycle))
    return "\n\n".join(sections)


def build_breaking_news_text(alert: "BreakingNewsAlert") -> str:
    """Định dạng cảnh báo tin BREAKING — gửi ngay khi phát hiện, không đợi
    chu kỳ quét định kỳ. Ngắn gọn, đi thẳng vào hành động cần cân nhắc."""
    catalyst_kind = "🟢 TÍCH CỰC" if alert.catalyst_boost > 0 else "🔴 TIÊU CỰC"
    agree_note = (
        "✅ Xu hướng kỹ thuật hiện tại ỦNG HỘ hướng tin này"
        if alert.trend_agrees
        else "⚠️ Xu hướng kỹ thuật hiện tại ĐANG NGƯỢC với tin này — cân nhắc kỹ hơn"
    )

    if alert.is_macro:
        title_prefix = "🚨 TIN VĨ MÔ MỸ" + (f" — {alert.symbol}" if alert.symbol != "BTC/USDT" else " — Ảnh hưởng BTC")
        cascade_note = (
            f"\n(Chọn tự động qua tương quan với BTC: r={alert.btc_correlation:.2f})\n"
            if alert.symbol != "BTC/USDT" and alert.btc_correlation is not None
            else "\n(Tin ảnh hưởng trực tiếp BTC — nguồn gốc mọi cascade sang altcoin khác)\n"
        )
    else:
        title_prefix = f"🚨 TIN BREAKING — {alert.symbol}"
        cascade_note = ""

    text = (
        f"{title_prefix}\n\n"
        f"Nguồn: {alert.source}\n"
        f'"{alert.article_title}"\n'
        f"{cascade_note}\n"
        f"Đánh giá: {catalyst_kind} ({', '.join(alert.catalyst_tags) or 'catalyst mạnh'})\n"
        f"Đề xuất: {alert.suggested_side}\n"
        f"{agree_note}\n"
    )
    if alert.trade_plan:
        tp = alert.trade_plan
        basis_icon = {"volume_profile": "🎯", "atr": "📏"}
        text += (
            f"\nVùng Entry retest: {_fmt_price(tp.entry_low)} → {_fmt_price(tp.entry_high)} "
            f"(mid {_fmt_price(tp.entry)}) | "
            f"SL: {_fmt_price(tp.stop_loss)}{basis_icon.get(tp.sl_basis, '')} | "
            f"TP1({tp.risk_reward_1:.1f}R): {_fmt_price(tp.take_profit_1)}{basis_icon.get(tp.tp1_basis, '')} | "
            f"TP2({tp.risk_reward_2:.1f}R): {_fmt_price(tp.take_profit_2)}{basis_icon.get(tp.tp2_basis, '')}\n"
        )
    else:
        text += "\n(Chưa đủ dữ liệu ATR/giá để tính Entry/SL/TP — tự kiểm tra biểu đồ trước khi vào lệnh)\n"

    text += "\n⚠️ Tin breaking = phản ứng nhanh, RỦI RO CAO hơn tín hiệu swing thường. Tự quản trị rủi ro."
    return text


def _chunk_text(text: str, max_bytes: int = 3900) -> List[str]:
    """Tách message theo số byte UTF-8 để nằm dưới giới hạn của ntfy."""
    if len(text.encode("utf-8")) <= max_bytes:
        return [text]

    chunks: List[str] = []
    current: List[str] = []
    current_bytes = 0

    for line in text.splitlines(keepends=True):
        line_bytes = len(line.encode("utf-8"))
        if current and current_bytes + line_bytes > max_bytes:
            chunks.append("".join(current))
            current = []
            current_bytes = 0
        current.append(line)
        current_bytes += line_bytes

    if current:
        chunks.append("".join(current))
    return chunks


# =============================================================================
# NTFY NOTIFIER
# =============================================================================
@dataclass(frozen=True)
class _SetupSnapshot:
    side: str
    grade: str
    entry_status: str
    setup_score: float
    entry: float
    entry_low: float
    entry_high: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float
    atr: float
    funding_rate: Optional[float] = None
    funding_cost_pct: float = 0.0
    next_funding_time_ms: Optional[int] = None


_delivery_batch = ContextVar("scanner_delivery_batch", default=None)


def _observe_delivery(kind):
    """Observe complete notification batches; silent updates are not successes."""
    def decorate(method):
        @wraps(method)
        async def wrapped(self, *args, **kwargs):
            monitor = getattr(self, "health_monitor", None)
            if monitor is None or not monitor.enabled or not self.enabled:
                return await method(self, *args, **kwargs)
            batch = {'owner': self, 'kind': kind, 'token': None, 'failed': False}
            context = _delivery_batch.set(batch)
            try:
                return await method(self, *args, **kwargs)
            except asyncio.CancelledError:
                batch['failed'] = True
                raise
            except Exception:
                batch['failed'] = True
                if batch['token'] is None:
                    batch['token'] = monitor.delivery_started(kind)
                raise
            finally:
                _delivery_batch.reset(context)
                if batch['token'] is not None:
                    monitor.delivery_finished(kind, batch['token'], not batch['failed'])
        return wrapped
    return decorate


class NtfyNotifier:
    """Gửi push notification qua ntfy.sh hoặc một ntfy server tự host.

    Cấu hình qua biến môi trường:
      NTFY_ENABLED       mặc định: false; phải bật rõ ràng mới gửi HTTP
      NTFY_BASE_URL      mặc định: https://ntfy.sh
      NTFY_TOPIC         topic bí mật, nên dùng chuỗi khó đoán
      NTFY_ACCESS_TOKEN  tùy chọn nếu server/topic yêu cầu xác thực
      NTFY_TIMEOUT_SEC   timeout mỗi request, mặc định 10s
      NTFY_RETRIES       số lần retry sau lần đầu, mặc định 3
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        topic: Optional[str] = None,
        access_token: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        retries: Optional[int] = None,
        enabled: Optional[bool] = None,
    ):
        import os

        self.base_url = (base_url or os.getenv("NTFY_BASE_URL", "https://ntfy.sh")).rstrip("/")
        # Truyền ``topic=...`` trực tiếp là một opt-in có chủ đích (hữu ích
        # cho test/integration). Luồng production gọi constructor không đối
        # số và chỉ được gửi khi NTFY_ENABLED=true. Vì vậy file .env cũ có
        # topic nhưng chưa có công tắc mới cũng tự chuyển sang trạng thái tắt.
        explicit_topic = topic is not None
        self.topic = (topic if explicit_topic else os.getenv("NTFY_TOPIC", "")).strip()
        self.access_token = access_token or os.getenv("NTFY_ACCESS_TOKEN", "")
        self.timeout_seconds = float(timeout_seconds or os.getenv("NTFY_TIMEOUT_SEC", "10"))
        self.retries = max(0, int(retries if retries is not None else os.getenv("NTFY_RETRIES", "3")))
        if enabled is None:
            self._enabled = (
                bool(self.topic)
                if explicit_topic
                else os.getenv("NTFY_ENABLED", "false").strip().lower()
                in {"1", "true", "yes", "on"}
            )
        else:
            self._enabled = bool(enabled)
        self.url = (
            f"{self.base_url}/{self.topic}"
            if self._enabled and self.topic
            else ""
        )
        # Giữ nguyên cả chuỗi 1 -> 2 -> 3+; breaking news không được chen
        # giữa các message của cùng một báo cáo định kỳ.
        self._send_lock = asyncio.Lock()
        # Lưu snapshot ĐÃ THÔNG BÁO, không phải snapshot vừa quét. Nhờ vậy
        # các thay đổi nhỏ có thể tích lũy tới ngưỡng rồi mới gửi cập nhật.
        self._setup_state: dict[str, _SetupSnapshot] = {}
        self._paper_event_state: set[tuple] = set()
        self._setup_score_delta = float(os.getenv("SETUP_NOTIFY_SCORE_DELTA", "5"))
        self._setup_price_delta_atr = float(
            os.getenv("SETUP_NOTIFY_PRICE_DELTA_ATR", "0.25")
        )
        self._setup_funding_delta = float(
            os.getenv("SETUP_NOTIFY_FUNDING_DELTA_BPS", "5")
        ) / 10_000.0

        if not self._enabled:
            log.info(
                "Thông báo ntfy đang TẮT (NTFY_ENABLED=false); "
                "scanner/paper/training vẫn hoạt động"
            )
        elif not self.topic:
            log.warning("NTFY_TOPIC chưa được cấu hình -> ntfy notifier đang tắt")

    @property
    def enabled(self) -> bool:
        return self._enabled and bool(self.url)

    @staticmethod
    def _snapshot(score: ScoreResult) -> Optional[_SetupSnapshot]:
        plan = score.trade_plan
        if plan is None:
            return None
        return _SetupSnapshot(
            side=plan.side,
            grade=score.setup_grade,
            entry_status=plan.entry_status,
            setup_score=float(score.setup_score),
            entry=float(plan.entry),
            entry_low=float(plan.entry_low),
            entry_high=float(plan.entry_high),
            stop_loss=float(plan.stop_loss),
            take_profit_1=float(plan.take_profit_1),
            take_profit_2=float(plan.take_profit_2),
            atr=max(float(plan.atr), 0.0),
            funding_rate=(float(score.funding_rate) if score.funding_rate is not None else None),
            funding_cost_pct=float(plan.funding_cost_pct),
            next_funding_time_ms=score.next_funding_time_ms,
        )

    def _materially_changed(
        self, previous: _SetupSnapshot, current: _SetupSnapshot
    ) -> bool:
        if previous.side != current.side or previous.grade != current.grade:
            return True
        if previous.entry_status != current.entry_status:
            return True
        if abs(previous.setup_score - current.setup_score) >= self._setup_score_delta:
            return True
        if (previous.funding_rate is None) != (current.funding_rate is None):
            return True
        if previous.funding_rate is not None and current.funding_rate is not None:
            if previous.funding_rate * current.funding_rate < 0:
                return True
            if abs(previous.funding_rate - current.funding_rate) >= self._setup_funding_delta:
                return True
        # Qua một kỳ settlement là thay đổi kinh tế thật, dù entry chưa đổi.
        if previous.next_funding_time_ms != current.next_funding_time_ms:
            return True
        if abs(previous.funding_cost_pct - current.funding_cost_pct) >= (
            self._setup_funding_delta * 100.0
        ):
            return True
        atr = max(previous.atr, current.atr, abs(current.entry) * 1e-6)
        price_threshold = self._setup_price_delta_atr * atr
        return any(
            abs(old - new) >= price_threshold
            for old, new in (
                (previous.entry, current.entry),
                (previous.entry_low, current.entry_low),
                (previous.entry_high, current.entry_high),
                (previous.stop_loss, current.stop_loss),
                (previous.take_profit_1, current.take_profit_1),
                (previous.take_profit_2, current.take_profit_2),
            )
        )

    @_observe_delivery("report")
    async def send_report(self, cycle: "ScanCycleResult") -> bool:
        """Báo cáo đầy đủ 1→2→3+, chỉ dùng cho chu kỳ khởi động/--once."""
        if not self.enabled:
            return True
        async with self._send_lock:
            self._setup_state.clear()
            # Thứ tự này là giao kèo đầu ra, không phụ thuộc chunk tự động.
            sent = await self._send_text(
                build_market_news_text(cycle),
                base_title="1 • Tin tức thị trường",
                priority="3",
                tags="newspaper,globe_with_meridians",
            )
            if not sent:
                return False
            sent = await self._send_text(
                build_movers_text(cycle),
                base_title="2 • Coins đẩy / sập mạnh",
                priority="4",
                tags="fire,chart_with_upwards_trend",
            )
            if not sent:
                return False
            if cycle.trade_setups:
                for index, score in enumerate(cycle.trade_setups, start=1):
                    plan = score.trade_plan
                    side = plan.side if plan else "SETUP"
                    sent = await self._send_text(
                        build_setup_text(index, score),
                        base_title=(
                            f"{index + 2} • {_display_symbol(score.symbol)} {side} "
                            "• CHỜ ENTRY"
                        ),
                        priority="4",
                        tags="dart,magnet",
                    )
                    if not sent:
                        return False
                    snapshot = self._snapshot(score)
                    if snapshot is not None:
                        self._setup_state[score.symbol] = snapshot
            else:
                sent = await self._send_text(
                    build_no_setup_text(cycle),
                    base_title="3 • Chờ setup chuẩn",
                    priority="3",
                    tags="hourglass_flowing_sand,shield",
                )
                if not sent:
                    return False
        return True

    @_observe_delivery("setup_updates")
    async def send_setup_updates(self, cycle: "ScanCycleResult") -> int:
        """Từ vòng 2: chỉ gửi setup mới/đổi đáng kể; im lặng nếu không có."""
        if not self.enabled:
            return 0
        async with self._send_lock:
            current = {
                score.symbol: score
                for score in cycle.trade_setups
                if score.trade_plan is not None and score.actionable
            }

            # Khi setup mất điều kiện, quên snapshot. Nếu nó đủ chuẩn trở lại
            # ở chu kỳ sau, đó là một cơ hội mới và phải được thông báo.
            for symbol in set(self._setup_state) - set(current):
                self._setup_state.pop(symbol, None)

            sent_count = 0
            for score in current.values():
                snapshot = self._snapshot(score)
                if snapshot is None:
                    continue
                previous = self._setup_state.get(score.symbol)
                if previous is not None and not self._materially_changed(previous, snapshot):
                    continue

                kind = "Setup mới" if previous is None else "Setup cập nhật"
                plan = score.trade_plan
                sent = await self._send_text(
                    build_setup_text(sent_count + 1, score),
                    base_title=(
                        f"{kind} • {_display_symbol(score.symbol)} {plan.side} "
                        f"(hạng {score.setup_grade}) • CHỜ ENTRY"
                    ),
                    priority="4",
                    tags="dart,magnet",
                )
                if not sent:
                    # Không đánh dấu là đã gửi; vòng sau sẽ thử lại đúng setup.
                    continue
                self._setup_state[score.symbol] = snapshot
                sent_count += 1

            if sent_count == 0:
                log.debug("Không có setup mới/thay đổi đáng kể -> không gửi ntfy lặp")
            return sent_count

    @_observe_delivery("paper_updates")
    async def send_paper_updates(self, cycle: "ScanCycleResult") -> int:
        """Chỉ push khi entry/tp/sl/lifecycle đổi; không lặp PnL mỗi vòng."""
        if not self.enabled:
            return 0
        candidates = [
            event for event in list(getattr(cycle, "paper_events", None) or [])
            if str(event.get("event_type")) != "SIGNAL_CREATED"
        ]
        fresh = []
        keys = []
        for event in candidates:
            key = (
                str(event.get("paper_trade_id") or ""),
                str(event.get("event_type") or ""),
                int(event.get("event_time_ms") or 0),
            )
            if key in self._paper_event_state:
                continue
            fresh.append(event)
            keys.append(key)
        if not fresh:
            return 0

        event_types = {str(event.get("event_type") or "") for event in fresh}
        urgent = bool(event_types & {
            "SL", "SL_CONSERVATIVE", "SL_AFTER_PARTIAL", "DATA_GAP"
        })
        if len(fresh) == 1:
            event = fresh[0]
            title = (
                f"{paper_event_label(event.get('event_type'))} • "
                f"{_display_symbol(str(event.get('symbol') or '--'))} "
                f"{event.get('side') or '--'}"
            )
        else:
            title = f"Paper Tracker • {len(fresh)} trạng thái mới"

        async with self._send_lock:
            sent = await self._send_text(
                build_paper_events_text(fresh),
                base_title=title,
                priority="5" if urgent else "4",
                tags="clipboard,chart_with_upwards_trend",
            )
        if not sent:
            return 0
        self._paper_event_state.update(keys)
        return len(fresh)

    @_observe_delivery("intrabar_alerts")
    async def send_intrabar_alerts(self, alerts: List[dict]) -> int:
        """Push các touch mới đã được SQLite chống trùng theo trade/candle."""
        fresh = list(alerts or [])
        if not self.enabled or not fresh:
            return 0
        urgent = any(
            str(alert.get("alert_type") or "") in {"STOP_TOUCH", "BOTH_TOUCH"}
            for alert in fresh
        )
        if len(fresh) == 1:
            alert = fresh[0]
            title = (
                f"{paper_event_label(alert.get('event_type'))} • "
                f"{_display_symbol(str(alert.get('symbol') or '--'))} "
                f"{alert.get('side') or '--'}"
            )
        else:
            title = f"Paper intrabar • {len(fresh)} cảnh báo sớm"
        async with self._send_lock:
            sent = await self._send_text(
                build_intrabar_alerts_text(fresh),
                base_title=title,
                priority="5" if urgent else "4",
                tags="zap,warning",
            )
        return len(fresh) if sent else 0

    @_observe_delivery("breaking_news")
    async def send_breaking_news(self, alert: "BreakingNewsAlert") -> None:
        """Cảnh báo NGAY LẬP TỨC khi phát hiện tin breaking — ưu tiên cao
        nhất (priority 5), KHÔNG đợi chu kỳ quét định kỳ tiếp theo."""
        if not self.enabled:
            return
        async with self._send_lock:
            await self._send_text(
                build_breaking_news_text(alert),
                base_title="🚨 BREAKING NEWS (ngoài chu kỳ)",
                priority="5",
                tags="rotating_light,newspaper",
            )

    async def send_system_alert(
        self, title: str, message: str, *, priority: str = "4", tags: str = "warning"
    ) -> bool:
        """Canh bao VAN HANH (health-check/heartbeat cua scanner_health.py) -
        khong gan voi ScanCycleResult/BreakingNewsAlert nao, chi la 1 doan
        text ngan. Tai dung dung 1 co che HTTP/lock/retry voi cac send_*
        khac o tren; KHONG tao ket noi/luong gui rieng.

        Priority mac dinh "4" (cao, duoi muc "5" cua breaking news) vi day
        la canh bao ve chinh he thong dang gap su co - nguoi van hanh can
        thay ngay, nhung khong nen lan at tin breaking news that su khan cap.
        """
        if not self.enabled:
            return False
        async with self._send_lock:
            return await self._send_text(message, base_title=title, priority=priority, tags=tags)

    async def _send_text(self, text: str, base_title: str, priority: str, tags: str) -> bool:
        batch = _delivery_batch.get()
        if batch is not None and batch['owner'] is self and batch['token'] is None:
            batch['token'] = self.health_monitor.delivery_started(batch['kind'])
        result = await self._post_text(text, base_title, priority, tags)
        if batch is not None and batch['owner'] is self and not result:
            batch['failed'] = True
        return result

    async def _post_text(self, text: str, base_title: str, priority: str, tags: str) -> bool:
        chunks = _chunk_text(text)
        total = len(chunks)

        headers = {
            "Content-Type": "text/plain; charset=utf-8",
            "Title": base_title,
            "Priority": priority,
            "Tags": tags,
        }
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"

        timeout = aiohttp.ClientTimeout(total=self.timeout_seconds)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for index, chunk in enumerate(chunks, start=1):
                if total > 1:
                    headers["Title"] = f"{base_title} ({index}/{total})"

                sent = False
                for attempt in range(self.retries + 1):
                    try:
                        async with session.post(self.url, data=chunk.encode("utf-8"), headers=headers) as resp:
                            body = await resp.text()
                            if 200 <= resp.status < 300:
                                sent = True
                                break

                            # Retry lỗi tạm thời; lỗi cấu hình/auth thì dừng ngay.
                            if resp.status not in {408, 425, 429, 500, 502, 503, 504}:
                                log.error(f"ntfy trả về HTTP {resp.status}: {body[:300]}")
                                break

                            log.warning(
                                f"ntfy HTTP {resp.status}, chunk {index}/{total}, "
                                f"lần thử {attempt + 1}/{self.retries + 1}"
                            )
                    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                        log.warning(
                            f"ntfy request lỗi, chunk {index}/{total}, "
                            f"lần thử {attempt + 1}/{self.retries + 1}: {exc}"
                        )

                    if attempt < self.retries:
                        await asyncio.sleep(min(2 ** attempt, 8))

                if not sent:
                    log.error(f"Không thể gửi ntfy chunk {index}/{total}")
                    return False

        log.info(f"Đã gửi '{base_title}' qua ntfy thành công ({total} message)")
        return True


# =============================================================================
# WEBHOOK JSON TỔNG QUÁT — giữ lại để tương thích nếu người dùng cần
# =============================================================================
class WebhookNotifier:
    def __init__(self, webhook_url: Optional[str] = None):
        self.webhook_url = webhook_url

    async def send_report(self, cycle: "ScanCycleResult") -> None:
        if not self.webhook_url:
            return
        payload = {
            "scanned": cycle.symbols_scanned,
            "failed": cycle.symbols_failed,
            "duration_seconds": round(cycle.duration_seconds, 2),
            "market_news": {
                "fear_greed_index": cycle.market_news.fear_greed_index,
                "fear_greed_label": cycle.market_news.fear_greed_label,
                "highlights": [
                    {
                        "title": item.title,
                        "source": item.source,
                        "impact": item.impact,
                        "tags": item.tags,
                    }
                    for item in cycle.market_news.highlights
                ],
            },
            "pump_movers": [_mover_to_dict(m) for m in cycle.pump_movers],
            "dump_movers": [_mover_to_dict(m) for m in cycle.dump_movers],
            "trade_setups": [_score_to_dict(s) for s in cycle.trade_setups],
            "top_bullish": [_score_to_dict(s) for s in cycle.top_bullish],
            "top_bearish": [_score_to_dict(s) for s in cycle.top_bearish],
            "scalp_signals": [_scalp_to_dict(s) for s in cycle.scalp_signals],
        }
        try:
            timeout = aiohttp.ClientTimeout(total=10)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(self.webhook_url, json=payload) as resp:
                    if resp.status >= 300:
                        log.warning(f"Webhook trả về status {resp.status}")
        except Exception as e:  # noqa: BLE001
            log.error(f"Gửi webhook thất bại: {e}")

    async def send_breaking_news(self, alert: "BreakingNewsAlert") -> None:
        if not self.webhook_url:
            return
        try:
            timeout = aiohttp.ClientTimeout(total=10)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(self.webhook_url, json=_breaking_news_to_dict(alert)) as resp:
                    if resp.status >= 300:
                        log.warning(f"Webhook (breaking news) trả về status {resp.status}")
        except Exception as e:  # noqa: BLE001
            log.error(f"Gửi webhook breaking news thất bại: {e}")


def _breaking_news_to_dict(alert: "BreakingNewsAlert") -> dict:
    d = {
        "type": "breaking_news",
        "symbol": alert.symbol,
        "article_title": alert.article_title,
        "source": alert.source,
        "catalyst_tags": alert.catalyst_tags,
        "catalyst_boost": alert.catalyst_boost,
        "suggested_side": alert.suggested_side,
        "trend_agrees": alert.trend_agrees,
        "is_macro": alert.is_macro,
        "btc_correlation": alert.btc_correlation,
        "detected_at": alert.detected_at,
    }
    if alert.trade_plan:
        tp = alert.trade_plan
        d["trade_plan"] = {
            "side": tp.side,
            "entry": tp.entry,
            "current_price": tp.current_price,
            "entry_low": tp.entry_low,
            "entry_high": tp.entry_high,
            "entry_basis": tp.entry_basis,
            "entry_status": tp.entry_status,
            "entry_score": tp.entry_score,
            "stop_loss": tp.stop_loss,
            "tp1": tp.take_profit_1,
            "tp2": tp.take_profit_2,
            "sl_basis": tp.sl_basis,
        }
    return d


def _mover_to_dict(mover) -> dict:
    return {
        "symbol": mover.symbol,
        "direction": mover.direction,
        "price_change_pct_24h": mover.price_change_pct_24h,
        "quote_volume_24h": mover.quote_volume_24h,
        "relative_volume": mover.relative_volume,
        "buy_pressure_pct": mover.buy_pressure_pct,
        "volume_delta_ratio": mover.volume_delta_ratio,
        "open_interest_change_pct": mover.open_interest_change_pct,
        "strength_score": mover.strength_score,
    }


def _score_to_dict(s: ScoreResult) -> dict:
    d = {
        "symbol": s.symbol,
        "total_score": round(s.total_score, 2),
        "verdict": s.verdict,
        "confluence_ratio": round(s.confluence_ratio, 3),
        "short_term_score": round(s.short_term_score, 2),
        "medium_term_score": round(s.medium_term_score, 2),
        "wave_signal": s.wave_signal,
        "catalyst_tags": s.catalyst_tags,
        "market_cap": s.market_cap,
        "dilution_ratio": s.dilution_ratio,
        "turnover_ratio": s.turnover_ratio,
        "long_short_ratio": s.long_short_ratio,
        "funding_rate": s.funding_rate,
        "funding_rate_previous": s.funding_rate_previous,
        "funding_rate_mean": s.funding_rate_mean,
        "funding_interval_hours": s.funding_interval_hours,
        "next_funding_time_ms": s.next_funding_time_ms,
        "funding_cap_rate": s.funding_cap_rate,
        "funding_floor_rate": s.funding_floor_rate,
        "mark_price": s.mark_price,
        "index_price": s.index_price,
        "mark_index_basis_pct": s.mark_index_basis_pct,
        "funding_payer": s.funding_payer,
        "funding_regime": s.funding_regime,
        "funding_is_extreme": s.funding_is_extreme,
        "market_risk_flags": s.market_risk_flags,
        "volume_direction": s.volume_direction,
        "volume_alignment_ratio": round(s.volume_alignment_ratio, 3),
        "relative_volume": round(s.relative_volume, 3),
        "volume_delta_ratio": round(s.volume_delta_ratio, 3),
        "buy_pressure_pct": round(s.buy_pressure_pct, 2),
        "taker_buy_pressure_pct": s.taker_buy_pressure_pct,
        "taker_buy_sell_ratio": s.taker_buy_sell_ratio,
        "price_change_pct_24h": s.price_change_pct_24h,
        "quote_volume_24h": s.quote_volume_24h,
        "setup_score": round(s.setup_score, 2),
        "setup_grade": s.setup_grade,
        "actionable": s.actionable,
        "factors": {k: round(v, 2) for k, v in s.factor_breakdown.items()},
    }
    if s.price_projection:
        pp = s.price_projection
        d["price_projection"] = {
            "direction": pp.direction,
            "measured_move_target": pp.measured_move_target,
            "fib_targets": pp.fib_targets,
            "momentum_confidence": pp.momentum_confidence,
        }
    if s.trade_plan:
        tp = s.trade_plan
        d["trade_plan"] = {
            "side": tp.side,
            "entry": tp.entry,
            "current_price": tp.current_price,
            "entry_low": tp.entry_low,
            "entry_high": tp.entry_high,
            "entry_basis": tp.entry_basis,
            "entry_status": tp.entry_status,
            "entry_score": tp.entry_score,
            "stop_loss": tp.stop_loss,
            "tp1": tp.take_profit_1,
            "tp2": tp.take_profit_2,
            "rr1": tp.risk_reward_1,
            "sl_basis": tp.sl_basis,
            "tp1_basis": tp.tp1_basis,
            "tp2_basis": tp.tp2_basis,
            "rr2": tp.risk_reward_2,
            "liquidity_target": tp.liquidity_target,
            "liquidity_target_notional": tp.liquidity_target_notional,
            "order_book_imbalance": tp.order_book_imbalance,
            "funding_expected_holding_hours": tp.funding_expected_holding_hours,
            "funding_payments": tp.funding_payments,
            "funding_cost_pct": tp.funding_cost_pct,
            "funding_adjusted_rr1": tp.funding_adjusted_rr1,
            "funding_adjusted_rr2": tp.funding_adjusted_rr2,
            "funding_entry_adjustment": tp.funding_entry_adjustment,
        }
    if s.liquidity:
        liq = s.liquidity
        s_liq = {
            "mid_price": liq.mid_price,
            "bid_notional": liq.bid_notional,
            "ask_notional": liq.ask_notional,
            "imbalance": liq.imbalance,
            "bid_clusters": [vars(cluster) for cluster in liq.bid_clusters],
            "ask_clusters": [vars(cluster) for cluster in liq.ask_clusters],
        }
        d["liquidity"] = s_liq
    return d


def _scalp_to_dict(s: ScalpSignal) -> dict:
    d = {
        "symbol": s.symbol,
        "tide": s.tide,
        "side": "LONG" if s.tide == "BULLISH" else "SHORT",
        "rsi": {"1m": s.rsi.rsi_1m, "5m": s.rsi.rsi_5m, "15m": s.rsi.rsi_15m, "1h": s.rsi.rsi_1h},
        "wave_screens_confirmed": s.wave_screens_confirmed,
        "ripple_confirmed": s.ripple_confirmed,
        "note": s.note,
    }
    if s.trade_plan:
        tp = s.trade_plan
        d["trade_plan"] = {
            "side": tp.side,
            "entry": tp.entry,
            "stop_loss": tp.stop_loss,
            "take_profit": tp.take_profit,
            "risk_reward": tp.risk_reward,
            "basis": tp.basis,
        }
    return d
