"""
Context Builder Module.
Aggregates technical indicators, order book liquidity, macro correlations,
past trade outcomes (RAG), and portfolio state into a cohesive TradeContext.
"""

import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from ai.memory.trade_memory import TradeMemory
from ai.models import TradeContext

logger = logging.getLogger(__name__)


def detect_trading_session() -> str:
    """Detect active market trading session based on current UTC time."""
    now = datetime.now(timezone.utc)
    if now.weekday() >= 5:
        return "weekend"
    hour = now.hour
    if 0 <= hour < 8:
        return "asia"
    elif 8 <= hour < 13:
        return "london"
    elif 13 <= hour < 21:
        return "new_york"
    else:
        return "transition"


class ContextBuilder:
    """Multi-source intelligence context aggregator for the AI Brain."""

    def __init__(
        self,
        trade_memory: Optional[TradeMemory] = None,
        portfolio_adapter: Optional[Any] = None,
        ta_engine: Optional[Any] = None,
        liquidity_engine: Optional[Any] = None,
        macro_engine: Optional[Any] = None,
    ):
        self.trade_memory = trade_memory or TradeMemory()
        self.portfolio_adapter = portfolio_adapter
        self.ta_engine = ta_engine
        self.liquidity_engine = liquidity_engine
        self.macro_engine = macro_engine

    async def build(
        self,
        symbol: str,
        current_price: float,
        timeframe: str = "5m",
        ta_indicators: Optional[Dict[str, Any]] = None,
        scalp_setup: Optional[Dict[str, Any]] = None,
        volume_profile: Optional[Dict[str, Any]] = None,
        liquidity: Optional[Dict[str, Any]] = None,
        macro_correlation: Optional[Dict[str, Any]] = None,
        market_regime: str = "ranging",
        portfolio_state: Optional[Dict[str, Any]] = None,
    ) -> TradeContext:
        """
        Build an enriched TradeContext combining external inputs and internal services.
        Handles missing inputs gracefully with sensible defaults.
        """
        session_name = detect_trading_session()
        ta = ta_indicators or {}

        # 1. Fetch TA if engine provided and not passed directly
        if not ta and self.ta_engine and hasattr(self.ta_engine, "analyze"):
            try:
                ta = await self.ta_engine.analyze(symbol)
            except Exception as exc:
                logger.debug("Could not fetch TA from engine for %s: %s", symbol, exc)

        # 2. Fetch liquidity if available
        liq = liquidity or {}
        if not liq and self.liquidity_engine and hasattr(self.liquidity_engine, "scan"):
            try:
                liq = await self.liquidity_engine.scan(symbol)
            except Exception as exc:
                logger.debug("Could not fetch liquidity for %s: %s", symbol, exc)

        # 3. Fetch macro correlation if available
        macro = macro_correlation or {}
        if not macro and self.macro_engine and hasattr(self.macro_engine, "measure"):
            try:
                macro = await self.macro_engine.measure(symbol)
            except Exception as exc:
                logger.debug("Could not fetch macro correlation for %s: %s", symbol, exc)

        # 4. Resolve portfolio state
        port = portfolio_state or {}
        if not port and self.portfolio_adapter:
            try:
                port = self._extract_portfolio_state(self.portfolio_adapter)
            except Exception as exc:
                logger.debug("Could not extract portfolio state: %s", exc)

        open_positions = int(port.get("open_positions_count", 0))
        total_exposure = float(port.get("total_exposure_pct", 0.0))
        drawdown = float(port.get("current_drawdown_pct", 0.0))
        available_balance = float(port.get("available_balance", 10000.0))
        equity = float(port.get("equity", 10000.0))

        # 5. Recall past similar setups via TradeMemory (RAG)
        context_features = {
            "rsi": ta.get("rsi", 50.0),
            "adx": ta.get("adx", 20.0),
            "atr_pct": ta.get("atr_pct", 0.01),
            "trend_slope": ta.get("trend_slope", 0.0),
            "regime": market_regime,
            "session": session_name,
            "volume_ratio": ta.get("volume_ratio", 1.0),
        }
        similar_past = self.trade_memory.recall(symbol=symbol, features=context_features, k=5)

        return TradeContext(
            symbol=symbol,
            timeframe=timeframe,
            timestamp=time.time(),
            current_price=current_price,
            ta_indicators=ta,
            scalp_setup=scalp_setup,
            volume_profile=volume_profile,
            liquidity=liq,
            macro_correlation=macro,
            market_regime=market_regime,
            session_name=session_name,
            similar_past_trades=similar_past,
            open_positions_count=open_positions,
            total_exposure_pct=total_exposure,
            correlated_stop_risk_pct=port.get("correlated_stop_risk_pct"),
            current_drawdown_pct=drawdown,
            available_balance=available_balance,
            equity=equity,
            atr_current=ta.get('atr_current'),
            atr_average=ta.get('atr_average'),
            bid_ask_spread_pct=(float(liq['spread_bps']) / 100.0 if liq.get('spread_bps') is not None else None),
        )

    def _extract_portfolio_state(self, adapter: Any) -> Dict[str, Any]:
        """Extract summary metrics from a paper portfolio instance."""
        state: Dict[str, Any] = {}
        if hasattr(adapter, "get_open_positions"):
            positions = adapter.get_open_positions()
            state["open_positions_count"] = len(positions)
        if hasattr(adapter, "get_equity"):
            state["equity"] = adapter.get_equity()
        if hasattr(adapter, "get_available_balance"):
            state["available_balance"] = adapter.get_available_balance()
        if hasattr(adapter, "get_drawdown_pct"):
            state["current_drawdown_pct"] = adapter.get_drawdown_pct()
        if hasattr(adapter, "get_total_exposure_pct"):
            state["total_exposure_pct"] = adapter.get_total_exposure_pct()
        return state
