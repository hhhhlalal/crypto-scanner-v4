from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from market.liquidity import OrderBookLiquidity
from market.projection import PriceProjection

@dataclass
class DerivativesSignal:
    """Dữ liệu phái sinh thô của một symbol, lấy từ data_collector.SymbolMarketData."""

    funding_rate: Optional[float] = None
    funding_rate_previous: Optional[float] = None
    funding_rate_mean: Optional[float] = None
    funding_interval_hours: Optional[float] = None
    next_funding_time_ms: Optional[int] = None
    funding_cap_rate: Optional[float] = None
    funding_floor_rate: Optional[float] = None
    mark_price: Optional[float] = None
    index_price: Optional[float] = None
    mark_index_basis_pct: Optional[float] = None
    open_interest_change_pct: Optional[float] = None
    long_short_ratio: Optional[float] = None


@dataclass
class TradePlan:
    side: str  # "LONG" | "SHORT"
    entry: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float
    risk_reward_1: float
    risk_reward_2: float
    atr: float
    # Mỗi mức được đặt theo phương pháp nào — "volume_profile" (dựa trên
    # vùng thanh khoản HVN thật sự tìm được) hay "atr" (fallback khi không
    # tìm được vùng thanh khoản phù hợp). Giúp người dùng biết mức độ "có
    # cơ sở cấu trúc thị trường" của từng mức, không chỉ là công thức cố định.
    sl_basis: str = "atr"
    tp1_basis: str = "atr"
    tp2_basis: str = "atr"
    # Entry luôn là midpoint của VÙNG CHỜ RETEST, không phải lệnh market
    # tại giá đang chạy. current_price được giữ riêng để tính khoảng chờ.
    current_price: float = 0.0
    entry_low: float = 0.0
    entry_high: float = 0.0
    entry_basis: str = "retest"
    entry_reason: str = ""
    entry_status: str = "WAIT_RETEST"  # "READY" | "WAIT_RETEST"
    entry_score: float = 0.0
    liquidity_target: Optional[float] = None
    liquidity_target_notional: Optional[float] = None
    liquidity_target_basis: Optional[str] = None
    order_book_imbalance: Optional[float] = None
    liquidity_support: Optional[float] = None
    liquidity_support_notional: Optional[float] = None
    liquidity_persistence_confirmed: bool = False
    liquidity_persistence_observations: int = 0
    liquidity_price_adjustment_applied: bool = False
    # Kinh tế sau funding. cost_pct > 0 nghĩa phía của plan phải trả;
    # cost_pct < 0 nghĩa dự kiến được nhận. Đây là ước tính theo horizon,
    # không phải khoản phí chắc chắn vì rate có thể đổi trước settlement.
    funding_expected_holding_hours: float = 0.0
    funding_payments: float = 0.0
    funding_cost_pct: float = 0.0
    funding_adjusted_rr1: Optional[float] = None
    funding_adjusted_rr2: Optional[float] = None
    funding_entry_adjustment: float = 0.0
    funding_applied: bool = False
    # rr-guard-v1: R:R ròng sau phí tại mép vùng bất lợi nhất (giá khớp xấu
    # nhất), phí quy ra R tại đó, và vùng có bị thu hẹp để đạt mức tối thiểu.
    net_rr1_worst_fill: Optional[float] = None
    cost_r_worst_fill: Optional[float] = None
    rr_zone_clipped: bool = False
    rr_rejection_reason: str = ""
    # Frozen only on the opt-in WAVE policy. Never change the trigger on an open position.
    effective_partial_r: Optional[float] = None


@dataclass
class ScoreResult:
    symbol: str
    trend_score: float
    volume_score: float
    derivatives_score: float
    sentiment_score: float
    total_score: float
    ml_probability: Optional[float]
    verdict: str  # STRONG/QUALIFIED/WEAK theo hướng BULLISH hoặc BEARISH
    trade_plan: Optional[TradePlan]
    factor_breakdown: Dict[str, float] = field(default_factory=dict)

    # --- Đồng thuận đa phương pháp & tín hiệu bổ sung ---
    confluence_ratio: float = 0.5          # đồng thuận family cho gate/grade, xem ta_engine
    short_term_score: float = 50.0         # xu hướng ngắn hạn (15m+1h)
    medium_term_score: float = 50.0        # xu hướng trung hạn (4h+1D)
    wave_signal: Optional[str] = None      # "BREAKOUT_BULLISH" | "BREAKOUT_BEARISH" | None
    price_projection: Optional[PriceProjection] = None  # dự đoán giá có thể chạy tới đâu (khung 1h)
    catalyst_tags: List[str] = field(default_factory=list)  # sự kiện tin tức phát hiện được

    # --- Cấu trúc thị trường: vốn hóa, FDV, thanh khoản phái sinh ---
    long_short_ratio: Optional[float] = None    # tỷ lệ long/short thực tế trên Binance Futures
    funding_rate: Optional[float] = None
    funding_rate_previous: Optional[float] = None
    funding_rate_mean: Optional[float] = None
    funding_interval_hours: Optional[float] = None
    next_funding_time_ms: Optional[int] = None
    funding_cap_rate: Optional[float] = None
    funding_floor_rate: Optional[float] = None
    mark_price: Optional[float] = None
    index_price: Optional[float] = None
    mark_index_basis_pct: Optional[float] = None
    funding_payer: str = "UNKNOWN"
    funding_regime: str = "NO_DATA"
    funding_is_extreme: bool = False
    funding_score_adjustment: float = 0.0
    open_interest_change_pct: Optional[float] = None
    market_cap: Optional[float] = None
    dilution_ratio: Optional[float] = None      # market_cap / FDV — thấp = rủi ro pha loãng cao
    turnover_ratio: Optional[float] = None      # volume_24h / market_cap — cao bất thường = nghi pump
    market_risk_flags: List[str] = field(default_factory=list)  # "dilution_risk" | "pump_risk"

    # --- Dòng tiền, sổ lệnh và chất lượng setup cuối cùng ---
    volume_direction: str = "NEUTRAL"
    volume_alignment_ratio: float = 0.0
    relative_volume: float = 1.0
    volume_delta_ratio: float = 0.0
    buy_pressure_pct: float = 50.0
    taker_buy_pressure_pct: Optional[float] = None
    taker_buy_sell_ratio: Optional[float] = None
    taker_large_trade_ratio: Optional[float] = None
    taker_imbalance_ratio: Optional[float] = None
    taker_cumulative_volume_delta_1h: Optional[float] = None
    price_change_pct_24h: Optional[float] = None
    quote_volume_24h: Optional[float] = None
    liquidity: Optional[OrderBookLiquidity] = None
    setup_score: float = 0.0
    setup_grade: str = ""  # "A" (xác nhận mạnh) | "B" (setup sớm) | ""
    actionable: bool = False
    # Vector point-in-time đúng như model nhìn thấy; recorder lưu lại để
    # gắn nhãn sau này, không tái tính bằng dữ liệu tương lai.
    ml_features: Dict[str, float] = field(default_factory=dict)
    # Enrichment belongs to the later economic head, not the direction snapshot.
    setup_features: Dict[str, float] = field(default_factory=dict)
    ai_review: Dict[str, Any] = field(default_factory=dict)
    # Economic model alpha.6 là SHADOW: các trường này chỉ dùng để ghi/audit
    # và hiển thị. Chúng không được tham gia verdict, actionable hay ranking.
    economic_fill_probability: Optional[float] = None
    economic_profit_probability: Optional[float] = None
    economic_expected_net_r: Optional[float] = None
    economic_model_run_id: Optional[str] = None
    economic_target_version: Optional[str] = None
    economic_prediction_mode: Optional[str] = None
    economic_prediction_time_ms: Optional[int] = None
    economic_model_trained_at_ms: Optional[int] = None
    economic_feature_schema_hash: Optional[str] = None
    economic_payoff: Optional[Dict[str, Any]] = None
    feedback_eligible: bool = False
    setup_rejection_reasons: List[str] = field(default_factory=list)
    wave_gate: str = ""  # diagnostic only, not an input to the score or ML
    shadow_wave_gate: str = ""
    entry_price_bias: Optional[float] = None
    rr_snapshot: Optional[Dict[str, Any]] = None  # research only
