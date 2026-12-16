import typing
from typing import Dict, List, Optional, Protocol, runtime_checkable

from market.capitalization import MarketCapInfo
from market.technical import TAResult

if typing.TYPE_CHECKING:
    from scoring.models import DerivativesSignal, ScoreResult

@runtime_checkable
class MLPredictorProtocol(Protocol):
    """Protocol for Machine Learning prediction models."""
    def predict_probability(self, features: Dict[str, float]) -> Optional[float]:
        ...

@runtime_checkable
class MultiFactorScorerProtocol(Protocol):
    """Protocol for orchestrating the scoring of symbols."""
    def score_symbol(
        self,
        symbol: str,
        ta_result: TAResult,
        deriv: 'DerivativesSignal',
        sentiment_score_0_100: float,
        catalyst_tags: Optional[List[str]] = None,
        market_info: Optional[MarketCapInfo] = None,
        price_change_pct_24h: Optional[float] = None,
        quote_volume_24h: Optional[float] = None,
        current_price: Optional[float] = None,
    ) -> 'ScoreResult':
        ...
