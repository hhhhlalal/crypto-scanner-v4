"""
System Configuration v2.
Unified, strongly-typed configuration schema for Crypto Scanner v5.
Consolidates exchange, risk, strategy, AI, web, and notification parameters.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class ExchangeConfig:
    """Exchange connection and trading universe settings."""
    name: str = "binance"
    quote_currency: str = "USDT"
    symbols: List[str] = field(default_factory=lambda: ["BTC/USDT", "ETH/USDT", "SOL/USDT"])
    testnet: bool = False
    leverage: int = 5
    timeout_ms: int = 10000


@dataclass
class RiskConfig:
    """Institutional-grade risk guardrails and limits."""
    max_risk_pct_per_trade: float = 1.0  # Strictly capped at 1.0% NAV
    max_drawdown_halt_pct: float = 5.0   # Halts all trading if DD >= 5.0%
    max_open_positions: int = 5          # Concurrency limit
    max_correlated_exposure_pct: float = 3.0  # Max exposure on correlated coins
    max_dca_steps: int = 2               # Hard limit on scale-ins
    bounded_pullback_atr_mult: float = 1.8
    atr_multiplier_stop: float = 1.5


@dataclass
class ScalpConfig:
    """Scalp strategy and scanning frequency settings."""
    timeframes: List[str] = field(default_factory=lambda: ["1m", "5m"])
    min_score: float = 7.0
    min_rr_ratio: float = 1.5
    scan_interval_seconds: int = 60
    dca_enabled: bool = True


@dataclass
class AIConfig:
    """AI Brain Layer and LLM decision settings."""
    enabled: bool = True
    model_name: str = "gemini-2.5-flash"
    api_key: str = ""
    min_confidence: float = 0.60
    retrain_threshold_trades: int = 50
    memory_top_k: int = 5
    temperature: float = 0.1


@dataclass
class WebConfig:
    """Unified Web App server settings."""
    host: str = "0.0.0.0"
    port: int = 8766
    cors_enabled: bool = True


@dataclass
class NotificationConfig:
    """Intelligent alert system and ntfy push settings."""
    enabled: bool = True
    ntfy_topic: str = ""
    ntfy_server: str = "https://ntfy.sh"
    max_alerts_per_day: int = 20
    min_priority: str = "MEDIUM"  # LOW, MEDIUM, HIGH, CRITICAL


@dataclass
class SystemConfig:
    """
    Single source of truth for the autonomous scanner runtime.
    Replaces fragmented legacy configs with validated dataclasses.
    """
    exchange: ExchangeConfig = field(default_factory=ExchangeConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    scalp: ScalpConfig = field(default_factory=ScalpConfig)
    ai: AIConfig = field(default_factory=AIConfig)
    web: WebConfig = field(default_factory=WebConfig)
    notifications: NotificationConfig = field(default_factory=NotificationConfig)

    @classmethod
    def from_env(cls, env_path: Optional[str] = None) -> SystemConfig:
        """Load configuration from environment variables and .env file."""
        if env_path and Path(env_path).exists():
            try:
                from dotenv import load_dotenv
                load_dotenv(env_path, override=True)
            except ImportError:
                pass

        # Exchange
        symbols_raw = os.getenv("FOCUS_SYMBOLS") or os.getenv("SYMBOLS") or "BTC/USDT,ETH/USDT,SOL/USDT"
        symbols = [s.strip().upper() for s in symbols_raw.split(",") if s.strip()]
        exchange = ExchangeConfig(
            name=os.getenv("EXCHANGE_NAME", "binance").lower(),
            quote_currency=os.getenv("QUOTE_CURRENCY", "USDT").upper(),
            symbols=symbols,
            testnet=os.getenv("USE_TESTNET", "false").lower() in ("true", "1", "yes"),
            leverage=int(os.getenv("MAX_LEVERAGE", "5")),
        )

        # Risk
        risk = RiskConfig(
            max_risk_pct_per_trade=min(1.0, float(os.getenv("MAX_RISK_PER_TRADE_PCT", "1.0"))),
            max_drawdown_halt_pct=float(os.getenv("MAX_DRAWDOWN_HALT_PCT", "5.0")),
            max_open_positions=int(os.getenv("MAX_OPEN_POSITIONS", "5")),
            max_correlated_exposure_pct=float(os.getenv("MAX_CORRELATED_EXPOSURE_PCT", "3.0")),
            max_dca_steps=min(2, int(os.getenv("MAX_DCA_STEPS", "2"))),
        )

        # Scalp
        scalp = ScalpConfig(
            min_score=float(os.getenv("MIN_SCALP_SCORE", "7.0")),
            scan_interval_seconds=int(os.getenv("SCAN_INTERVAL_SECONDS", "60")),
            dca_enabled=os.getenv("AUTO_DCA_ENABLED", "true").lower() in ("true", "1", "yes"),
        )

        # AI Brain
        ai = AIConfig(
            enabled=os.getenv("AI_BRAIN_ENABLED", "true").lower() in ("true", "1", "yes"),
            model_name=os.getenv("AI_MODEL_NAME", "gemini-2.5-flash"),
            api_key=os.getenv("GEMINI_API_KEY", "") or os.getenv("GOOGLE_API_KEY", ""),
            min_confidence=float(os.getenv("AI_MIN_CONFIDENCE", "0.60")),
            retrain_threshold_trades=int(os.getenv("AI_RETRAIN_THRESHOLD", "50")),
        )

        # Web
        web = WebConfig(
            host=os.getenv("WEB_HOST", "0.0.0.0"),
            port=int(os.getenv("WEB_PORT", "8766")),
        )

        # Notifications
        notifications = NotificationConfig(
            enabled=os.getenv("NOTIFIER_ENABLED", "true").lower() in ("true", "1", "yes"),
            ntfy_topic=os.getenv("NTFY_TOPIC", ""),
            ntfy_server=os.getenv("NTFY_SERVER", "https://ntfy.sh"),
            max_alerts_per_day=int(os.getenv("MAX_ALERTS_PER_DAY", "20")),
            min_priority=os.getenv("ALERT_MIN_PRIORITY", "MEDIUM").upper(),
        )

        return cls(
            exchange=exchange,
            risk=risk,
            scalp=scalp,
            ai=ai,
            web=web,
            notifications=notifications,
        )

    def validate(self) -> List[str]:
        """
        Validate all system configuration parameters.
        Returns a list of error descriptions (empty if 100% valid).
        """
        errors: List[str] = []

        if not self.exchange.symbols:
            errors.append("Exchange symbols list cannot be empty.")
        if self.risk.max_risk_pct_per_trade > 1.0 or self.risk.max_risk_pct_per_trade <= 0:
            errors.append("Risk per trade must be strictly > 0 and <= 1.0% NAV.")
        if self.risk.max_drawdown_halt_pct <= 0:
            errors.append("Max drawdown halt percentage must be positive.")
        if self.risk.max_open_positions < 1:
            errors.append("Max open positions must be at least 1.")
        if self.risk.max_dca_steps > 2 or self.risk.max_dca_steps < 0:
            errors.append("Max DCA steps must be between 0 and 2.")
        if self.ai.min_confidence < 0.50 or self.ai.min_confidence > 1.0:
            errors.append("AI min confidence must be between 0.50 and 1.00.")
        if self.web.port < 1024 or self.web.port > 65535:
            errors.append(f"Web port {self.web.port} must be a valid user port (1024-65535).")

        return errors

    def to_dict(self) -> Dict[str, Any]:
        """Convert system config to dictionary representation."""
        return {
            "exchange": vars(self.exchange),
            "risk": vars(self.risk),
            "scalp": vars(self.scalp),
            "ai": vars(self.ai),
            "web": vars(self.web),
            "notifications": vars(self.notifications),
        }
