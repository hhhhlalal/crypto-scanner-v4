from typing import Any, Optional
import time
from config.base import ADAPTIVE_EXIT_POLICIES
from config import FUNDING, LEARNING, LIQUIDITY, TRADE_LIFECYCLE, VOLUME_FLOW
from learning.execution import rr_guard
from market.liquidity import OrderBookLiquidity, best_target_cluster, strongest_cluster_near
from utils.logger import get_logger
from scoring.models import TradePlan, ScoreResult
from scoring.trade_planner import _VP_TP1_MIN_RR

log = get_logger('setup_finalizer')

def _clip(val: float) -> float:
    return max(0.0, min(100.0, val))

def enrich_trade_plan_with_liquidity(
    plan: TradePlan, liquidity: Optional[OrderBookLiquidity]
) -> TradePlan:
    """Gắn visible-depth wall; chỉ wall bền mới được dịch entry/TP.

    Một snapshot đơn lẻ vẫn có ích như feature xác nhận phụ nhưng không còn
    quyền sửa mức giá, vì resting order có thể bị hủy hoặc spoof ngay sau đó.
    """
    if liquidity is None or plan.atr <= 0:
        return plan
    plan.order_book_imbalance = liquidity.imbalance
    support_clusters = liquidity.bid_clusters if plan.side == "LONG" else liquidity.ask_clusters
    support_wall = strongest_cluster_near(support_clusters, plan.entry, max_distance=0.75 * plan.atr)
    persistence = dict(getattr(liquidity, "persistence", {}) or {})
    support_side = "bid" if plan.side == "LONG" else "ask"
    target_side = "ask" if plan.side == "LONG" else "bid"
    support_state = dict(persistence.get(support_side) or {})
    target_state = dict(persistence.get(target_side) or {})
    support_confirmed = bool(support_state.get("confirmed"))
    target_confirmed = bool(target_state.get("confirmed"))
    allow_adjustment = bool(LIQUIDITY.persistent_wall_price_adjustment_enabled)
    plan.liquidity_persistence_confirmed = support_confirmed or target_confirmed
    plan.liquidity_persistence_observations = max(
        int(support_state.get("matching_observations") or 0),
        int(target_state.get("matching_observations") or 0),
    )
    if support_wall:
        plan.liquidity_support = support_wall.price
        plan.liquidity_support_notional = support_wall.notional
        if support_confirmed and allow_adjustment:
            # Vùng lịch sử vẫn là neo chính; wall đã bền chỉ được kéo 25%.
            blended = 0.75 * plan.entry + 0.25 * support_wall.price
            shift = blended - plan.entry
            plan.entry = blended
            plan.entry_low += shift
            plan.entry_high += shift
            plan.entry_basis += " + persistent visible-depth wall"
            plan.entry_reason += (
                f"; wall {support_wall.side} bền qua "
                f"{support_state.get('matching_observations', 0)} snapshot"
            )
            plan.entry_score = _clip(
                plan.entry_score + min(15.0, support_wall.share_of_side * 100.0)
            )
            plan.liquidity_price_adjustment_applied = True
        else:
            plan.entry_reason += (
                f"; wall {support_wall.side} visible mới quan sát, chưa dùng để dịch entry"
            )
            plan.entry_score = _clip(
                plan.entry_score + min(3.0, support_wall.share_of_side * 20.0)
            )

    risk = abs(plan.entry - plan.stop_loss)
    target = best_target_cluster(liquidity, plan.side, plan.entry, min_distance=max(0.5 * plan.atr, risk))
    if target:
        plan.liquidity_target = target.price
        plan.liquidity_target_notional = target.notional
        plan.liquidity_target_basis = f"visible_depth_{target.side.lower()}_wall"
        target_rr = abs(target.price - plan.entry) / risk if risk > 0 else 0.0
        # Chỉ dùng wall làm TP1 nếu R:R hợp lệ và vẫn giữ đúng thứ tự TP2.
        if target_confirmed and allow_adjustment and target_rr >= _VP_TP1_MIN_RR:
            if plan.side == "LONG" and plan.entry < target.price < plan.take_profit_2:
                plan.take_profit_1, plan.tp1_basis = target.price, "persistent_visible_depth"
                plan.liquidity_price_adjustment_applied = True
            elif plan.side == "SHORT" and plan.entry > target.price > plan.take_profit_2:
                plan.take_profit_1, plan.tp1_basis = target.price, "persistent_visible_depth"
                plan.liquidity_price_adjustment_applied = True

    risk = abs(plan.entry - plan.stop_loss)
    if risk > 0:
        plan.risk_reward_1 = abs(plan.take_profit_1 - plan.entry) / risk
        plan.risk_reward_2 = abs(plan.take_profit_2 - plan.entry) / risk
    return plan


def _funding_payment_count(
    *,
    now_ms: int,
    horizon_hours: float,
    next_funding_time_ms: Optional[int],
    interval_hours: float,
) -> float:
    """Số lần settlement nằm trong horizon nếu biết countdown.

    Khi sàn không trả nextFundingTime, dùng số kỳ kỳ vọng theo tỷ lệ thời
    gian thay vì mặc định sai rằng mọi lệnh đều chắc chắn qua một kỳ.
    """
    interval_ms = max(1.0, interval_hours) * 3_600_000.0
    horizon_end = now_ms + max(0.0, horizon_hours) * 3_600_000.0
    if next_funding_time_ms is None:
        return max(0.0, horizon_hours) / max(1.0, interval_hours)
    next_ms = float(next_funding_time_ms)
    # Snapshot có thể cũ vài giây ngay sau settlement; tiến tới kỳ kế tiếp.
    while next_ms < now_ms - 15_000:
        next_ms += interval_ms
    if next_ms > horizon_end:
        return 0.0
    return float(1 + int((horizon_end - next_ms) // interval_ms))


def _funding_long_rate_sum(score: ScoreResult, payments: float) -> float:
    """Tổng funding decimal phía LONG phải trả (âm = LONG được nhận)."""
    if score.funding_rate is None or payments <= 0:
        return 0.0
    current = float(score.funding_rate)
    historical = (
        float(score.funding_rate_mean)
        if score.funding_rate_mean is not None
        else current
    )
    whole = int(payments)
    fractional = max(0.0, payments - whole)
    if whole <= 0:
        return current * fractional
    # Kỳ gần nhất dùng rate live; các kỳ xa hơn dùng trung bình gần đây để
    # không giả định một mức cực đoan sẽ giữ nguyên vô hạn.
    return current + historical * max(0, whole - 1) + historical * fractional


def _classify_funding_regime(score: ScoreResult) -> str:
    rate = score.funding_rate
    if rate is None:
        return "NO_DATA"
    rate_pct = float(rate) * 100.0
    score.funding_payer = "LONG" if rate_pct > 0 else ("SHORT" if rate_pct < 0 else "NONE")
    dynamic_extreme = FUNDING.extreme_rate_pct
    cap = score.funding_cap_rate if rate_pct >= 0 else score.funding_floor_rate
    if cap not in (None, 0):
        dynamic_extreme = min(dynamic_extreme, abs(float(cap) * 100.0) * 0.8)
    score.funding_is_extreme = abs(rate_pct) >= max(0.01, dynamic_extreme)
    if not score.funding_is_extreme:
        return "NORMAL"

    crowded = "LONG" if rate_pct > 0 else "SHORT"
    basis = score.mark_index_basis_pct
    basis_confirms = (
        basis is not None
        and abs(float(basis)) >= FUNDING.basis_extreme_pct
        and ((rate_pct > 0 and basis > 0) or (rate_pct < 0 and basis < 0))
    )
    oi_confirms = (
        score.open_interest_change_pct is not None
        and score.open_interest_change_pct > 0
    )
    squeeze_side = "SHORT" if crowded == "LONG" else "LONG"
    plan_side = score.trade_plan.side if score.trade_plan else ""
    volume_confirms_squeeze = (
        (squeeze_side == "LONG" and score.volume_direction == "BULLISH")
        or (squeeze_side == "SHORT" and score.volume_direction == "BEARISH")
    )
    suffix = "_SQUEEZE_CONFIRMED" if plan_side == squeeze_side and volume_confirms_squeeze else ""
    if basis_confirms or oi_confirms:
        suffix = suffix or "_CONFIRMED"
    return f"{crowded}_CROWDED{suffix}"


def apply_funding_to_trade_plan(
    score: ScoreResult, *, now_ms: Optional[int] = None
) -> ScoreResult:
    """Điều chỉnh entry/R:R bằng funding nhưng không cho funding tự tạo hướng.

    Entry chỉ được dịch về phía có lợi *bên trong vùng retest đã xác nhận*.
    Phe nhận funding không được phép đuổi giá. Setup vẫn phải qua volume,
    trend, taker flow và thanh khoản như trước.
    """
    plan = score.trade_plan
    score.funding_regime = _classify_funding_regime(score)
    if plan is None:
        return score
    if plan.funding_applied:
        return score
    plan.funding_applied = True
    plan.funding_expected_holding_hours = FUNDING.expected_holding_hours
    plan.funding_adjusted_rr1 = plan.risk_reward_1
    plan.funding_adjusted_rr2 = plan.risk_reward_2
    if score.funding_rate is None:
        return score

    interval = float(score.funding_interval_hours or FUNDING.default_interval_hours)
    current_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    payments = _funding_payment_count(
        now_ms=current_ms,
        horizon_hours=FUNDING.expected_holding_hours,
        next_funding_time_ms=score.next_funding_time_ms,
        interval_hours=interval,
    )
    plan.funding_payments = payments
    long_rate_sum = _funding_long_rate_sum(score, payments)
    side_multiplier = 1.0 if plan.side == "LONG" else -1.0
    plan.funding_cost_pct = side_multiplier * long_rate_sum * 100.0

    # Nếu phía này phải trả funding, đòi một giá limit tốt hơn nhưng tuyệt
    # đối không kéo midpoint ra ngoài vùng retest có cấu trúc.
    adverse_cost_pct = max(0.0, plan.funding_cost_pct)
    if adverse_cost_pct > 0 and plan.entry > 0 and plan.atr > 0:
        desired = plan.entry * adverse_cost_pct / 100.0
        atr_cap = FUNDING.max_entry_adjustment_atr * plan.atr
        if plan.side == "LONG":
            adjustment = min(desired, atr_cap, max(0.0, plan.entry - plan.entry_low))
            plan.entry -= adjustment
            plan.funding_entry_adjustment = -adjustment
            # Dịch SL/TP cùng khoảng để giữ nguyên cấu trúc risk/reward.
            # Nếu chỉ dịch entry mà giữ SL cố định, risk bị thu hẹp giả tạo
            # → R:R lạc quan hơn thực tế cấu trúc giá.
            plan.stop_loss -= adjustment
            plan.take_profit_1 -= adjustment
            plan.take_profit_2 -= adjustment
        else:
            adjustment = min(desired, atr_cap, max(0.0, plan.entry_high - plan.entry))
            plan.entry += adjustment
            plan.funding_entry_adjustment = adjustment
            plan.stop_loss += adjustment
            plan.take_profit_1 += adjustment
            plan.take_profit_2 += adjustment
        if adjustment > 0:
            plan.entry_basis += " + funding-adjusted"
            plan.entry_reason += "; limit dịch về mép có lợi để bù funding dự kiến"
            # Kiểm tra sanity sau khi dịch: nếu SL/TP bị vi phạm thứ tự
            # (ví dụ SL <= 0 cho LONG), bỏ qua adjustment.
            if plan.side == "LONG" and not (plan.stop_loss < plan.entry < plan.take_profit_1):
                plan.entry += adjustment
                plan.stop_loss += adjustment
                plan.take_profit_1 += adjustment
                plan.take_profit_2 += adjustment
                plan.funding_entry_adjustment = 0.0
            elif plan.side == "SHORT" and not (plan.stop_loss > plan.entry > plan.take_profit_1):
                plan.entry -= adjustment
                plan.stop_loss -= adjustment
                plan.take_profit_1 -= adjustment
                plan.take_profit_2 -= adjustment
                plan.funding_entry_adjustment = 0.0

    risk_pct = _refresh_rr(plan)
    if risk_pct is None:
        return score

    cost_in_r = plan.funding_cost_pct / risk_pct if risk_pct > 0 else 0.0
    adjustment = max(
        -FUNDING.setup_score_adjustment_cap,
        min(FUNDING.setup_score_adjustment_cap, -8.0 * cost_in_r),
    )
    # Chỉ cộng thêm crowding/squeeze khi volume đã đi đúng phía; funding
    # một mình không bao giờ đảo hướng một setup.
    squeeze_confirmed = score.funding_regime.endswith("SQUEEZE_CONFIRMED")
    if squeeze_confirmed and plan.funding_cost_pct < 0:
        adjustment = min(FUNDING.setup_score_adjustment_cap, adjustment + 1.5)
    score.funding_score_adjustment = adjustment
    return score


def _refresh_rr(plan: TradePlan) -> Optional[float]:
    """Tính lại R:R thô và R:R sau funding từ entry hiện tại; trả về risk %."""
    risk = abs(plan.entry - plan.stop_loss)
    if plan.entry <= 0 or risk <= 0:
        return None
    reward1 = abs(plan.take_profit_1 - plan.entry)
    reward2 = abs(plan.take_profit_2 - plan.entry)
    plan.risk_reward_1 = reward1 / risk
    plan.risk_reward_2 = reward2 / risk
    risk_pct = risk / plan.entry * 100.0
    reward1_pct = reward1 / plan.entry * 100.0
    reward2_pct = reward2 / plan.entry * 100.0
    # Với phí phải trả, phí vừa giảm reward vừa tăng loss. Khoản được nhận
    # chỉ cộng vào reward; không giảm denominator để tránh đánh giá quá lạc quan.
    risk_after_cost = risk_pct + max(0.0, plan.funding_cost_pct)
    plan.funding_adjusted_rr1 = (
        (reward1_pct - plan.funding_cost_pct) / risk_after_cost
        if risk_after_cost > 0
        else None
    )
    plan.funding_adjusted_rr2 = (
        (reward2_pct - plan.funding_cost_pct) / risk_after_cost
        if risk_after_cost > 0
        else None
    )
    return risk_pct


def apply_rr_guard(
    plan: TradePlan,
    spread_bps: Any = None,
    *,
    min_rr: Optional[float] = None,
    learning: Any = LEARNING,
) -> bool:
    """rr-guard-v1: giữ lại phần vùng có R:R ròng đạt tối thiểu; trả về plan có đạt không.

    Đo cả hai mép theo tỷ lệ chốt đã cấu hình. Khi làm tròn xuống hoặc bỏ
    phần chốt quá nhỏ, tỷ lệ thực nhận tại TP chỉ có thể tốt hơn dự toán.
    Phí gồm hai chiều giao dịch, trượt giá theo spread và funding phải trả.
    """
    minimum = TRADE_LIFECYCLE.min_net_risk_reward if min_rr is None else float(min_rr)
    policy = dict(partial_r=TRADE_LIFECYCLE.partial_tp_r,
                  partial_fraction=TRADE_LIFECYCLE.partial_tp_fraction)
    cost = rr_guard.cost_fraction(
        fee_bps_per_side=float(getattr(learning, "fee_bps_per_side", 5.0)),
        slippage_bps_per_side=float(getattr(learning, "slippage_bps_per_side", 2.0)),
        spread_bps=spread_bps,
        adverse_funding_pct=max(0.0, float(plan.funding_cost_pct or 0.0)),
    )
    zone = None
    plan.effective_partial_r = None
    plan.rr_rejection_reason = ""
    if minimum > 0:
        if TRADE_LIFECYCLE.policy_version in ADAPTIVE_EXIT_POLICIES:
            plan.effective_partial_r = rr_guard.partial_threshold(
                plan.side, plan.entry_low, plan.entry_high, plan.stop_loss, plan.take_profit_1,
                cost, minimum, **policy)
            policy["partial_r"] = plan.effective_partial_r
        zone = rr_guard.clip_zone(plan.side, plan.entry_low, plan.entry_high,
                                   plan.stop_loss, plan.take_profit_1, cost, minimum, **policy)
        if zone is not None:
            low, high = zone
            tolerance = max(abs(plan.entry_high), abs(plan.entry_low)) * 1e-12
            if abs(low - plan.entry_low) > tolerance or abs(high - plan.entry_high) > tolerance:
                plan.entry_low, plan.entry_high = low, high
                plan.entry = (low + high) / 2.0
                plan.rr_zone_clipped = True
                plan.entry_status = (
                    "READY" if low <= plan.current_price <= high else "WAIT_RETEST"
                )
                plan.entry_reason += f"; vùng thu hẹp để R:R ròng ≥ {minimum:g}"
                _refresh_rr(plan)
    edges = [(rr_guard.net_rr(plan.side, price, plan.stop_loss, plan.take_profit_1,
                               cost, **policy), price) for price in (plan.entry_low, plan.entry_high)]
    plan.net_rr1_worst_fill, worst = min(
        edges, key=lambda pair: pair[0] if pair[0] is not None else float("-inf"))
    plan.cost_r_worst_fill = rr_guard.cost_r(plan.side, worst, plan.stop_loss, cost)
    if minimum <= 0:
        return True
    if zone is None or plan.net_rr1_worst_fill is None or plan.net_rr1_worst_fill < minimum - 1e-9:
        plan.rr_rejection_reason = "net_rr_worst_fill"
    else:
        plan.rr_rejection_reason = rr_guard.wave_width_rejection(
            plan.entry_low, plan.entry_high, plan.atr, TRADE_LIFECYCLE.wave_min_zone_atr)
    return not plan.rr_rejection_reason


def finalize_setup_score(
    score: ScoreResult,
    liquidity: Optional[OrderBookLiquidity],
    taker_flow: Optional[object] = None,
) -> ScoreResult:
    """Chấm setup cuối: volume chiếm 50%; order book chỉ là lớp xác nhận phụ."""
    if score.trade_plan is None:
        return score
    score.setup_features = dict(score.ml_features)
    score.liquidity = liquidity
    score.trade_plan = enrich_trade_plan_with_liquidity(score.trade_plan, liquidity)
    score = apply_funding_to_trade_plan(score)
    # Copy scalar values before the guard can narrow the plan in place.
    plan = score.trade_plan
    original = (plan.entry_low, plan.entry_high, plan.entry)
    old_rr = plan.funding_adjusted_rr1 if plan.funding_adjusted_rr1 is not None else plan.risk_reward_1
    rr_ok = apply_rr_guard(
        score.trade_plan, getattr(liquidity, "spread_bps", None) if liquidity else None)
    adjusted_rr1 = (
        score.trade_plan.funding_adjusted_rr1
        if score.trade_plan.funding_adjusted_rr1 is not None
        else score.trade_plan.risk_reward_1
    )
    if TRADE_LIFECYCLE.min_net_risk_reward > 0:
        strict_rr_ok = qualified_rr_ok = rr_ok
        rr_reason = plan.rr_rejection_reason or "net_rr_worst_fill"
    else:
        # MIN_NET_RR=0 khôi phục đúng cổng cũ: R:R thô sau funding tại tâm vùng.
        strict_rr_ok = adjusted_rr1 >= 1.0
        qualified_rr_ok = adjusted_rr1 >= LIQUIDITY.min_qualified_risk_reward
        rr_reason = "funding_adjusted_rr"
    side = score.trade_plan.side
    proxy_volume_strength = score.volume_score if side == "LONG" else 100.0 - score.volume_score
    strict_taker_flow_ok = True
    qualified_taker_flow_ok = True
    if taker_flow is not None:
        score.taker_buy_pressure_pct = float(getattr(taker_flow, "buy_pressure_pct"))
        score.taker_buy_sell_ratio = getattr(taker_flow, "buy_sell_ratio", None)
        score.taker_large_trade_ratio = getattr(taker_flow, "large_trade_ratio", None)
        score.taker_imbalance_ratio = float(getattr(taker_flow, "taker_imbalance_ratio", 0.0))
        score.taker_cumulative_volume_delta_1h = getattr(taker_flow, "cumulative_volume_delta_1h", None)
        taker_strength = (
            score.taker_buy_pressure_pct
            if side == "LONG"
            else 100.0 - score.taker_buy_pressure_pct
        )
        # Dﾃｲng taker th蘯ｭt lﾃ l盻孅 volume chﾃｭnh xﾃ｡c hﾆ｡n, nhﾆｰng proxy OHLCV v蘯ｫn
        # gi盻ｯ 65% ﾄ黛ｻ・trﾃ｡nh m盻冲 c盻ｭa s盻・15m ﾄ柁｡n l蘯ｻ ﾄ黛ｺ｣o toﾃn b盻・lu蘯ｭn ﾄ訴盻ノ.
        volume_strength = 0.65 * proxy_volume_strength + 0.35 * taker_strength
        strict_taker_flow_ok = (
            score.taker_buy_pressure_pct >= 48.0
            if side == "LONG"
            else score.taker_buy_pressure_pct <= 52.0
        )
        qualified_taker_flow_ok = (
            score.taker_buy_pressure_pct >= 45.0
            if side == "LONG"
            else score.taker_buy_pressure_pct <= 55.0
        )
        if "buy_pressure_pct" in score.setup_features:
            score.setup_features["buy_pressure_pct"] = score.taker_buy_pressure_pct
        if "large_trade_ratio" in score.setup_features:
            score.setup_features["large_trade_ratio"] = score.taker_large_trade_ratio
        if "taker_imbalance_ratio" in score.setup_features:
            score.setup_features["taker_imbalance_ratio"] = score.taker_imbalance_ratio
        if "cumulative_volume_delta_1h" in score.setup_features:
            score.setup_features["cumulative_volume_delta_1h"] = score.taker_cumulative_volume_delta_1h
    else:
        volume_strength = proxy_volume_strength
    trend_strength = score.trend_score if side == "LONG" else 100.0 - score.trend_score
    book_strength = 50.0
    toxic_market = False
    if liquidity:
        book_strength = liquidity.directional_score if side == "LONG" else 100.0 - liquidity.directional_score
        if "spread_bps_signal" in score.setup_features:
            score.setup_features["spread_bps_signal"] = float(liquidity.spread_bps)
        if "book_imbalance_signal" in score.setup_features:
            score.setup_features["book_imbalance_signal"] = float(liquidity.imbalance)
        if liquidity.spread_bps > 15.0:
            toxic_market = True

    score.setup_score = _clip(
        0.50 * volume_strength
        + 0.20 * trend_strength
        + 0.15 * score.trade_plan.entry_score
        + 0.10 * (score.confluence_ratio * 100.0)
        + 0.05 * book_strength
        + score.funding_score_adjustment
    )
    qualified_volume_direction_ok = (
        score.volume_direction == "BULLISH" if side == "LONG" else score.volume_direction == "BEARISH"
    )
    strict_volume_score_ok = (
        score.volume_score >= VOLUME_FLOW.bullish_score_threshold
        if side == "LONG"
        else score.volume_score <= VOLUME_FLOW.bearish_score_threshold
    )
    strict_base = bool(
        score.verdict in {"STRONG_BULLISH", "STRONG_BEARISH"}
        and score.setup_score >= LIQUIDITY.min_setup_score
        and qualified_volume_direction_ok
        and strict_volume_score_ok
        and score.volume_alignment_ratio >= VOLUME_FLOW.min_timeframe_alignment
        and score.relative_volume >= VOLUME_FLOW.min_relative_volume
        and strict_taker_flow_ok
        and not toxic_market
    )
    qualified_base = bool(
        score.verdict
        in {
            "STRONG_BULLISH",
            "QUALIFIED_BULLISH",
            "STRONG_BEARISH",
            "QUALIFIED_BEARISH",
        }
        and score.setup_score >= LIQUIDITY.min_qualified_setup_score
        and qualified_volume_direction_ok
        and score.volume_alignment_ratio >= VOLUME_FLOW.qualified_min_timeframe_alignment
        and score.relative_volume >= VOLUME_FLOW.qualified_min_relative_volume
        and qualified_taker_flow_ok
        and not toxic_market
    )
    strict_setup = strict_base and strict_rr_ok
    qualified_setup = qualified_base and qualified_rr_ok
    legacy_a = strict_base and old_rr >= 1.0
    legacy_b = qualified_base and old_rr >= LIQUIDITY.min_qualified_risk_reward
    score.rr_snapshot = {
        "original": original, "after_guard": (plan.entry_low, plan.entry_high, plan.entry),
        "stop_loss": plan.stop_loss, "take_profit_1": plan.take_profit_1,
        "legacy_ok": bool(legacy_a or legacy_b), "guard_ok": bool(rr_ok and (strict_base or qualified_base)),
        "legacy_grade": "A" if legacy_a else ("B" if legacy_b else ""),
        "guard_grade": "A" if strict_setup else ("B" if qualified_setup else ""),
        "minimum": TRADE_LIFECYCLE.min_net_risk_reward,
        "min_zone_atr": TRADE_LIFECYCLE.wave_min_zone_atr,
        "atr": plan.atr, "guard_rejection": plan.rr_rejection_reason,
        "base_ok": strict_base or qualified_base,
        "effective_partial_r": plan.effective_partial_r,
        "exit_only": TRADE_LIFECYCLE.policy_version == "rr-adaptive-exit-v1",
        "entry_price_bias": getattr(score, "entry_price_bias", None),
        "qualified_minimum": LIQUIDITY.min_qualified_risk_reward,
        "decision_funding_cost_pct": plan.funding_cost_pct,
        "decision_spread_bps": getattr(liquidity, "spread_bps", None),
        "fee": LEARNING.fee_bps_per_side, "slippage": LEARNING.slippage_bps_per_side,
        "expected_hours": FUNDING.expected_holding_hours,
    }
    score.setup_grade = "A" if strict_setup else ("B" if qualified_setup else "")
    score.actionable = bool(score.setup_grade)
    # Audit the existing qualified gate without changing its decision.
    score.setup_rejection_reasons = [] if score.actionable else [
        name for name, passed in (
            ("verdict", score.verdict in {"STRONG_BULLISH", "QUALIFIED_BULLISH", "STRONG_BEARISH", "QUALIFIED_BEARISH"}),
            ("setup_score", score.setup_score >= LIQUIDITY.min_qualified_setup_score),
            ("volume_direction", qualified_volume_direction_ok),
            ("timeframe_alignment", score.volume_alignment_ratio >= VOLUME_FLOW.qualified_min_timeframe_alignment),
            ("relative_volume", score.relative_volume >= VOLUME_FLOW.qualified_min_relative_volume),
            ("taker_flow", qualified_taker_flow_ok),
            (rr_reason, qualified_rr_ok),
            ("market_quality", not toxic_market),
        ) if not passed
    ]
    return score

