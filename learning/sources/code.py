"""Reproducible source identities for paper trials and market captures.

Use repository paths consistently, regardless of the importing package or cwd.
A partial source tree cannot stand in for a complete engine.
"""

from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def code_hash(files: tuple[str, ...], *, suffix: bytes = b"") -> str:
    digest = sha256()
    for name in files:
        digest.update((ROOT / name).read_bytes())
    digest.update(suffix)
    return digest.hexdigest()


def file_hashes(files: tuple[str, ...]) -> dict[str, str]:
    return {name: code_hash((name,)) for name in files}


PRODUCER_FILES = (
    "learning/capture/market_producers.py",
    "learning/capture/market_router.py",
    "config/router.py",
    "learning/regime.py",
    "learning/risk_engine.py",
    "learning/portfolio/sizing.py",
    "learning/portfolio/execution.py",
    "learning/tracking/live_matching.py",
    "scanner/scalp_engine.py",
    "scanner/price_action.py",
    "scanner/scalp_refresh.py",
    "learning/research/scalp_observation.py",
    "learning/execution/scalp_prices.py",
    "learning/execution/rr_guard.py",
)


SCALP_FILES = (
    "learning/research/scalp_research.py",
    "learning/risk_engine.py",
    "learning/portfolio/sizing.py",
    "learning/portfolio/execution.py",
    "learning/tracking/setup_registration.py",
    "learning/tracking/live_matching.py",
    "learning/execution/simulator.py",
    "scanner/scalp_engine.py",
    "scanner/price_action.py",
    "scanner/scalp_refresh.py",
    "learning/research/scalp_observation.py",
    "learning/execution/scalp_prices.py",
    "learning/execution/rr_guard.py",
    "config/base.py",
)


SESSION_FILES = (
    "learning/capture/market_session.py",
    "learning/capture/session_replay.py",
    "learning/research/capital_efficiency.py",
    "ops/capture_quality.py",
    "ops/research_capture.py",
    "ops/phase_b_session.py",
)


COHORT_FILES = (
    "learning/risk_engine.py",
    "learning/portfolio/sizing.py",
    "learning/portfolio/execution.py",
    "learning/portfolio/risk_gates.py",
    "learning/portfolio/equity.py",
    "learning/tracking/live_matching.py",
    "learning/portfolio/reporting.py",
    "learning/tracking/helpers.py",
    "learning/backtest.py",
    "learning/execution/quotes.py",
    "learning/tracking/setup_registration.py",
    "learning/execution/simulator.py",
    "learning/scalp_replay.py",
    "learning/research/economic_portfolio.py",
    "learning/research/scalp_observation.py",
    "learning/tracking/signal_clock.py",
    "ops/research_capture.py",
    "learning/research/replay_policy.py",
    "learning/execution/partial_exit.py",
    "learning/regime.py",
    "learning/features/candle_context.py",
    "learning/economics/evidence.py",
    "learning/capture/market_router.py",
    "learning/research/experiment_matrix.py",
    "learning/research/cohort.py",
    "learning/capture/market_producers.py",
    "config/router.py",
    "config/execution.py",
    "config/base.py",
    "scanner/scalp_engine.py",
    "scanner/price_action.py",
    "scanner/scalp_refresh.py",
    "learning/execution/scalp_prices.py",
    "learning/execution/rr_guard.py",
)


FORWARD_FILES = (
    "learning/forward_trial.py",
    "learning/economics/payoff.py",
    "learning/economic_learning.py",
    "learning/trainer.py",
    "learning/training/feedback.py",
    "learning/feature_schema.py",
    "learning/training/model_bundles.py",
    "learning/governance/model_governance.py",
    "learning/training/regime_calibration.py",
    "learning/risk_engine.py",
    "learning/portfolio/sizing.py",
    "learning/portfolio/execution.py",
    "learning/tracking/live_matching.py",
    "learning/execution/simulator.py",
)


EFFICACY_FILES = (
    "learning/learning_efficacy.py",
    "learning/economic_learning.py",
    "learning/economics/payoff.py",
    "learning/trainer.py",
)
