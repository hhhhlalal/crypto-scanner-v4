"""
AI Brain Layer Data Models.
Structured schemas and domain models for AI decision-making, context, and safety.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Literal

try:
    from pydantic import BaseModel, Field
    HAS_PYDANTIC = True
except ImportError:
    HAS_PYDANTIC = False

    class BaseModel:  # type: ignore[no-redef]
        """Lightweight fallback when Pydantic is not installed."""
        def __init__(self, **kwargs):
            for k, v in kwargs.items():
                setattr(self, k, v)

        def model_dump(self) -> Dict[str, Any]:
            return {k: v for k, v in self.__dict__.items() if not k.startswith("_")}

        dict = model_dump

    def Field(default=None, **kwargs):  # type: ignore[no-redef]
        """Lightweight Field fallback."""
        return default


class TradeAction(str, Enum):
    """Trading action proposed by AI or rule engine."""
    ENTER_LONG = "ENTER_LONG"
    ENTER_SHORT = "ENTER_SHORT"
    SKIP = "SKIP"
    WAIT = "WAIT"
    CLOSE_POSITION = "CLOSE_POSITION"


class DCAStrategy(str, Enum):
    """DCA execution strategy."""
    NONE = "NONE"


class TradeDecisionSchema(BaseModel):
    """Structured Pydantic schema for LLM JSON output."""
    action: str = Field(
        ...,
        description="Trade action: ENTER_LONG, ENTER_SHORT, SKIP, or WAIT"
    )
    confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Confidence score between 0.0 and 1.0"
    )
    reasoning: str = Field(
        ...,
        description="Detailed logical rationale behind this trade decision"
    )
    entry_price: float = Field(
        0.0,
        description="Recommended entry price"
    )
    stop_loss: float = Field(
        0.0,
        description="Mandatory stop loss price"
    )
    take_profit_1: float = Field(
        0.0,
        description="Primary target take-profit price"
    )
    take_profit_2: float = Field(
        0.0,
        description="Secondary runner take-profit price"
    )
    position_size_pct: float = Field(
        1.0,
        ge=0.0,
        le=5.0,
        description="Position risk size as percentage of equity (default 1.0%)"
    )
    dca_strategy: Literal['NONE'] = Field(
        "NONE",
        description="Legacy field; scale-ins are disabled"
    )
    max_dca_steps: int = Field(
        0,
        ge=0,
        le=0,
        description="Legacy field; always zero"
    )
    key_risks: List[str] = Field(
        default_factory=list,
        description="Key risks identified for this setup"
    )


@dataclass
class PastTrade:
    """Historical trade outcome for RAG memory recall."""
    trade_id: str
    symbol: str
    direction: str
    regime: str
    entry_price: float
    exit_price: float
    pnl_r: float
    outcome: str  # WIN, LOSS, BREAK_EVEN
    duration_bars: int = 0
    similarity_score: float = 0.0
    setup_name: str = "scalp"
    created_at: float = 0.0


@dataclass
class TradeContext:
    """Comprehensive multi-source intelligence context for AI evaluation."""
    symbol: str
    timeframe: str = "5m"
    timestamp: float = 0.0
    current_price: float = 0.0
    
    # Technical Analysis
    ta_indicators: Dict[str, Any] = field(default_factory=dict)
    scalp_setup: Optional[Dict[str, Any]] = None
    volume_profile: Optional[Dict[str, Any]] = None
    
    # Market Structure
    liquidity: Optional[Dict[str, Any]] = None
    macro_correlation: Optional[Dict[str, Any]] = None
    market_regime: str = "ranging"
    session_name: str = "asia"
    
    # Memory & History
    similar_past_trades: List[PastTrade] = field(default_factory=list)
    
    # Portfolio State
    open_positions_count: int = 0
    total_exposure_pct: float = 0.0
    current_drawdown_pct: float = 0.0
    available_balance: float = 10000.0
    equity: float = 10000.0

    # Market Microstructure (for safety rules)
    atr_current: Optional[float] = None
    atr_average: Optional[float] = None
    bid_ask_spread_pct: Optional[float] = None
    correlated_stop_risk_pct: Optional[float] = None

    def to_prompt_dict(self) -> Dict[str, Any]:
        """Convert context into a compact dictionary suitable for prompt generation."""
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "current_price": self.current_price,
            "regime": self.market_regime,
            "session": self.session_name,
            "ta": self.ta_indicators,
            "scalp_setup": self.scalp_setup or {},
            "volume_profile": self.volume_profile or {},
            "liquidity": self.liquidity or {},
            "macro": self.macro_correlation or {},
            "portfolio": {
                "open_positions": self.open_positions_count,
                "total_exposure_pct": self.total_exposure_pct,
                "correlated_stop_risk_pct": self.correlated_stop_risk_pct,
                "drawdown_pct": self.current_drawdown_pct,
                "available_balance": self.available_balance,
                "equity": self.equity,
            },
            "past_outcomes": [
                {
                    "trade_id": pt.trade_id,
                    "direction": pt.direction,
                    "outcome": pt.outcome,
                    "pnl_r": round(pt.pnl_r, 2),
                    "similarity": round(pt.similarity_score, 3),
                }
                for pt in self.similar_past_trades
            ],
        }


@dataclass
class SafetyCheckResult:
    """Result of an individual safety rule verification."""
    violated: bool
    rule_name: str
    reason: str
    action: str = "PASS"  # PASS, REJECT, MODIFY
    adjusted_fields: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TradeDecision:
    """Final, safety-validated trade decision."""
    action: str = "SKIP"
    confidence: float = 0.0
    reasoning: str = ""
    entry_price: float = 0.0
    stop_loss: float = 0.0
    take_profit_1: float = 0.0
    take_profit_2: float = 0.0
    position_size_pct: float = 1.0
    dca_strategy: str = "NONE"
    max_dca_steps: int = 0
    key_risks: List[str] = field(default_factory=list)
    
    # Audit & Safety Metadata
    is_approved: bool = False
    source: str = "ai"  # "ai", "rule_fallback", "safety_veto"
    veto_reasons: List[str] = field(default_factory=list)
    modifications: List[str] = field(default_factory=list)

    @property
    def is_actionable(self) -> bool:
        """Return True if decision is approved and actionable (ENTER_LONG/SHORT)."""
        return self.is_approved and self.action in (TradeAction.ENTER_LONG.value, TradeAction.ENTER_SHORT.value)
