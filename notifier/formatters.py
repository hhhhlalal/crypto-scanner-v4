"""
notifier/formatters.py
=======================
Text formatting and human-readable message builders for push notifications.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, List, Optional

from config import FUNDING, LEARNING, TRADE_LIFECYCLE
from learning.tracking.dashboard import format_paper_event_line
from predictor_model import ScoreResult
from scanner.scalp_engine import ScalpSignal

if TYPE_CHECKING:
    from market.news import BreakingNewsAlert
    from scanner.core import ScanCycleResult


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
        if round(abs_n / 1e9, 2) >= 1000:
            return f"${n/1e12:.2f}T"
        return f"${n/1e9:.2f}B"
    if abs_n >= 1e6:
        if round(abs_n / 1e6, 2) >= 1000:
            return f"${n/1e9:.2f}B"
        return f"${n/1e6:.2f}M"
    if abs_n >= 1e3:
        if round(abs_n / 1e3, 1) >= 1000:
            return f"${n/1e6:.2f}M"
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
    # "Đón sóng": breakout Donchian mới phát hiện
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
        if (getattr(s, "entry_evidence", None) or {}).get("feasible") is False:
            return line + "   Bỏ qua do vùng giá không đạt R:R ròng hoặc bước giá.\n"
        tp = s.trade_plan
        basis_icon = "🎯" if tp.basis == "volume_profile" else "📏"
        line += (
            f"   Entry: {_fmt_price(tp.entry)} | SL: {_fmt_price(tp.stop_loss)}{basis_icon} | "
            f"TP: {_fmt_price(tp.take_profit)} | R:R thô {tp.risk_reward:.2f}\n"
        )
        if getattr(tp, "net_rr_worst", None) is not None:
            line += (f"   Vùng {_fmt_price(tp.entry_low)} – {_fmt_price(tp.entry_high)}"
                     f" | R:R ròng dự kiến ở mép bất lợi {tp.net_rr_worst:.2f}\n")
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
        ratio_text = f"{score.taker_buy_sell_ratio:.2f}" if score.taker_buy_sell_ratio is not None else "N/A"
        lines.append(
            f"⚔️ Taker flow thật: Buy {score.taker_buy_pressure_pct:.0f}% / "
            f"Sell {100.0-score.taker_buy_pressure_pct:.0f}% | "
            f"B/S {ratio_text}"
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

    bias = getattr(score, "entry_price_bias", None)
    if bias is not None:
        label = "tăng" if bias > 0 else "giảm" if bias < 0 else "chưa cùng hướng"
        lines.append(f"Hướng 15m và 1h {label} (điểm đồng thuận {bias:+.2f})")
    trigger = getattr(plan, "effective_partial_r", None) or TRADE_LIFECYCLE.partial_tp_r
    fraction = TRADE_LIFECYCLE.partial_tp_fraction
    if trigger > 0 and fraction > 0:
        exit_text = f"chốt {fraction*100:.0f}% tại {trigger:.3f}R nếu chưa chạm TP1, phần còn lại tại TP1"
    else:
        exit_text = "chốt toàn bộ tại TP1"
    if getattr(plan, "net_rr1_worst_fill", None) is not None:
        lines.append(f"R:R ròng dự kiến tại mép bất lợi nếu tới TP1 là {plan.net_rr1_worst_fill:.2f}")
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
                f"🛡️ PAPER dự kiến {exit_text}. Dời SL về entry từ "
                f"{TRADE_LIFECYCLE.break_even_trigger_r:.1f}R. Time-stop sau "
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
