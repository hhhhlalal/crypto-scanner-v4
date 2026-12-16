"""Stable public configuration API; load environment, construct, then validate.

Definitions live in base/labs/governance. All existing imports from config
remain valid, and singleton construction/validation keep their original order.
"""
import os
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

try:
    from dotenv import load_dotenv
except ImportError:  # status/DB inspection vẫn chạy được trước khi cài full requirements
    def load_dotenv(*_args, **_kwargs):
        return False

if os.getenv("SCANNER_SKIP_DOTENV") != "1":
    load_dotenv()  # CLI cũ vẫn nạp .env; service dùng file tường minh.


from .base import (
    _parse_leverage_overrides,
    ExchangeConfig,
    SentimentAPIConfig,
    RSS_FEED_URLS,
    MACRO_RSS_FEED_URLS,
    MACRO_CATALYST_KEYWORDS_BULLISH,
    MACRO_CATALYST_KEYWORDS_BEARISH,
    COIN_NAME_ALIASES,
    CATALYST_KEYWORDS_BULLISH,
    CATALYST_KEYWORDS_BEARISH,
    DEFAULT_FALLBACK_USDT_PAIRS,
    IndicatorThresholds,
    ConsensusConfig,
    ScalpConfig,
    MarketDataConfig,
    NewsMonitorConfig,
    MacroConfig,
    TimeframeConfig,
    ModelWeights,
    RiskConfig,
    VolumeFlowConfig,
    MoverConfig,
    LiquidityConfig,
    FundingConfig,
    DataQualityConfig,
    TradeLifecycleConfig,
    ScannerConfig,
    LearningConfig,
    PaperTrackerConfig,
    PaperPortfolioConfig,
    TrainingAppConfig,
    LivePricesConfig,
    ScannerHealthConfig,
    SafetyConfig,
)

from .labs import (
    ExitPolicyLabConfig,
    EntryPolicyLabConfig,
    OutcomeFactoryConfig,
    RegimeEvaluationConfig,
    ExecutionLabConfig,
    FeedbackConfig,
    LearningEfficacyConfig,
    ActiveLearningConfig,
    DriftConfig,
    MacroCorrelationConfig,
    SessionBreakoutLabConfig,
)

from .kronos import KronosFeatureConfig
from .derivatives_features import DerivativesFeatureConfig
from .dvol import DeribitDvolConfig

from .governance import (
    EconomicLearningConfig,
    PolicyGovernanceConfig,
    ForwardTrialConfig,
)
from .router import ROUTER, RouterConfig

# Preserve the public class identity used by existing pickled configs.
# Classes remain implemented in submodules; only their import address is stable.
_CONFIG_CLASSES = (
    ExchangeConfig,
    SentimentAPIConfig,
    IndicatorThresholds,
    ConsensusConfig,
    ScalpConfig,
    MarketDataConfig,
    NewsMonitorConfig,
    MacroConfig,
    TimeframeConfig,
    ModelWeights,
    RiskConfig,
    VolumeFlowConfig,
    MoverConfig,
    LiquidityConfig,
    FundingConfig,
    DataQualityConfig,
    TradeLifecycleConfig,
    ExitPolicyLabConfig,
    EntryPolicyLabConfig,
    ScannerConfig,
    LearningConfig,
    OutcomeFactoryConfig,
    RegimeEvaluationConfig,
    EconomicLearningConfig,
    PaperTrackerConfig,
    PaperPortfolioConfig,
    TrainingAppConfig,
    ExecutionLabConfig,
    PolicyGovernanceConfig,
    FeedbackConfig,
    LivePricesConfig,
    ForwardTrialConfig,
    LearningEfficacyConfig,
    ActiveLearningConfig,
    DriftConfig,
    MacroCorrelationConfig,
    SessionBreakoutLabConfig,
    ScannerHealthConfig,
    SafetyConfig,
)
for _config_class in _CONFIG_CLASSES:
    _config_class.__module__ = __name__
del _config_class



# =============================================================================
# SINGLETON INSTANCES — import trực tiếp các biến này ở nơi khác
# =============================================================================
EXCHANGE = ExchangeConfig()
SENTIMENT_API = SentimentAPIConfig()
INDICATORS = IndicatorThresholds()
CONSENSUS = ConsensusConfig()
SCALP = ScalpConfig()
MARKET_DATA = MarketDataConfig()
NEWS_MONITOR = NewsMonitorConfig()
MACRO = MacroConfig()
TIMEFRAMES = TimeframeConfig()
WEIGHTS = ModelWeights()
RISK = RiskConfig()
VOLUME_FLOW = VolumeFlowConfig()
MOVERS = MoverConfig()
LIQUIDITY = LiquidityConfig()
FUNDING = FundingConfig()
DATA_QUALITY = DataQualityConfig()
TRADE_LIFECYCLE = TradeLifecycleConfig()
EXIT_POLICY_LAB = ExitPolicyLabConfig()
ENTRY_POLICY_LAB = EntryPolicyLabConfig()
SCANNER = ScannerConfig()
LEARNING = LearningConfig()
OUTCOME_FACTORY = OutcomeFactoryConfig()
REGIME_EVALUATION = RegimeEvaluationConfig()
EXECUTION_LAB = ExecutionLabConfig()
POLICY_GOVERNANCE = PolicyGovernanceConfig()
FEEDBACK = FeedbackConfig()
ACTIVE_LEARNING = ActiveLearningConfig()
LEARNING_EFFICACY = LearningEfficacyConfig()
FORWARD_TRIAL = ForwardTrialConfig()
LIVE_PRICES = LivePricesConfig()
DRIFT = DriftConfig()
ECONOMIC_LEARNING = EconomicLearningConfig()
PAPER_TRACKER = PaperTrackerConfig()
PAPER_PORTFOLIO = PaperPortfolioConfig()
TRAINING_APP = TrainingAppConfig()
MACRO_CORRELATION = MacroCorrelationConfig()
SESSION_BREAKOUT_LAB = SessionBreakoutLabConfig()
KRONOS_FEATURES = KronosFeatureConfig()
DERIVATIVES_FEATURES = DerivativesFeatureConfig()
DERIBIT_DVOL = DeribitDvolConfig()
SCANNER_HEALTH = ScannerHealthConfig()
SAFETY = SafetyConfig()

# Validate ngay khi import để fail-fast nếu ai đó chỉnh sai trọng số trong .env/code
TIMEFRAMES.validate()
DERIBIT_DVOL.validate()
WEIGHTS.validate()
LEARNING.validate()
OUTCOME_FACTORY.validate()
REGIME_EVALUATION.validate()
EXECUTION_LAB.validate()
POLICY_GOVERNANCE.validate()
FEEDBACK.validate()
ACTIVE_LEARNING.validate()
LEARNING_EFFICACY.validate()
FORWARD_TRIAL.validate()
DRIFT.validate()
ECONOMIC_LEARNING.validate()
EXIT_POLICY_LAB.validate()
ENTRY_POLICY_LAB.validate()
TRADE_LIFECYCLE.validate()
PAPER_TRACKER.validate()
PAPER_PORTFOLIO.validate()
TRAINING_APP.validate()
MACRO_CORRELATION.validate()
SESSION_BREAKOUT_LAB.validate()
KRONOS_FEATURES.validate()
DERIVATIVES_FEATURES.validate()
SCANNER_HEALTH.validate()
SAFETY.validate()

from .system_config import SystemConfig
