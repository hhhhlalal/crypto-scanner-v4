"""Pipeline dữ liệu, paper tracking, backtest và adaptive learning.

Đã được phân tách thành 5 subpackages chuyên biệt:
- learning.store: Lưu trữ point-in-time, datasets và market data
- learning.portfolio: Sổ cái paper, quản lý vốn (P8) và replay kinh tế (P9)
- learning.tracker: Theo dõi paper trade, khớp lệnh live và vòng đời lệnh
- learning.governance: Quản trị mô hình, chính sách & cohort nghiên cứu
- learning.labs: Môi trường thực nghiệm, backtest, regime và scalp research

Facade tương thích 100% ngược về trước: Mọi module đều được ánh xạ
vào `sys.modules` và `learning.<module>`.
"""

from __future__ import annotations

import sys
import importlib
import importlib.abc

# Bản đồ phân rã 84 module phẳng cũ sang 5 subpackages mới
MODULE_SUBPACKAGE_MAP = {
    # Store subpackage (14 modules)
    "_store_cursors": "learning.store._store_cursors",
    "_store_datasets": "learning.store._store_datasets",
    "_store_helpers": "learning.store._store_helpers",
    "_store_jobs": "learning.store._store_jobs",
    "_store_market_data": "learning.store._store_market_data",
    "_store_schema": "learning.store._store_schema",
    "_store_signals": "learning.store._store_signals",
    "data_archive": "learning.store.data_archive",
    "data_quality": "learning.store.data_quality",
    "dataset_identity": "learning.store.dataset_identity",
    "feature_schema": "learning.store.feature_schema",
    "feature_store": "learning.store.feature_store",
    "feedback_store": "learning.store.feedback_store",
    "historical": "learning.store.historical",

    # Portfolio subpackage (17 modules)
    "paper_portfolio": "learning.portfolio.paper_portfolio",
    "_portfolio_enrichment": "learning.portfolio._portfolio_enrichment",
    "_portfolio_equity": "learning.portfolio._portfolio_equity",
    "_portfolio_execution": "learning.portfolio._portfolio_execution",
    "_portfolio_helpers": "learning.portfolio._portfolio_helpers",
    "_portfolio_reporting": "learning.portfolio._portfolio_reporting",
    "_portfolio_risk_gates": "learning.portfolio._portfolio_risk_gates",
    "_portfolio_schema": "learning.portfolio._portfolio_schema",
    "_portfolio_sizing": "learning.portfolio._portfolio_sizing",
    "economic_portfolio": "learning.portfolio.economic_portfolio",
    "economic_evidence": "learning.portfolio.economic_evidence",
    "economic_drift": "learning.portfolio.economic_drift",
    "economic_payoff": "learning.portfolio.economic_payoff",
    "economic_learning": "learning.portfolio.economic_learning",
    "paper_dashboard": "learning.portfolio.paper_dashboard",
    "paper_recovery": "learning.portfolio.paper_recovery",
    "risk_engine": "learning.portfolio.risk_engine",

    # Tracker subpackage (16 modules)
    "paper_trade_tracker": "learning.tracker.paper_trade_tracker",
    "_tracker_helpers": "learning.tracker._tracker_helpers",
    "_tracker_reporting": "learning.tracker._tracker_reporting",
    "_candle_evaluation": "learning.tracker._candle_evaluation",
    "_live_matching": "learning.tracker._live_matching",
    "_setup_registration": "learning.tracker._setup_registration",
    "_intrabar_audit": "learning.tracker._intrabar_audit",
    "trade_lifecycle": "learning.tracker.trade_lifecycle",
    "outcome_analyzer": "learning.tracker.outcome_analyzer",
    "outcome_factory": "learning.tracker.outcome_factory",
    "feedback": "learning.tracker.feedback",
    "feedback_evaluation": "learning.tracker.feedback_evaluation",
    "market_observations": "learning.tracker.market_observations",
    "market_observatory": "learning.tracker.market_observatory",
    "market_producers": "learning.tracker.market_producers",
    "market_router": "learning.tracker.market_router",

    # Governance subpackage (12 modules)
    "governance_kernel": "learning.governance.governance_kernel",
    "model_governance": "learning.governance.model_governance",
    "policy_governance": "learning.governance.policy_governance",
    "policy_registry": "learning.governance.policy_registry",
    "research_cohort": "learning.governance.research_cohort",
    "research_funding": "learning.governance.research_funding",
    "model_bundles": "learning.governance.model_bundles",
    "training_jobs": "learning.governance.training_jobs",
    "meta_label": "learning.governance.meta_label",
    "learning_efficacy": "learning.governance.learning_efficacy",
    "active_learning": "learning.governance.active_learning",
    "confluence_audit": "learning.governance.confluence_audit",

    # Labs subpackage (25 modules)
    "backtest": "learning.labs.backtest",
    "adaptive_cycle": "learning.labs.adaptive_cycle",
    "crowd_sentiment": "learning.labs.crowd_sentiment",
    "entry_policy_lab": "learning.labs.entry_policy_lab",
    "exit_policy_lab": "learning.labs.exit_policy_lab",
    "execution_lab": "learning.labs.execution_lab",
    "execution_quotes": "learning.labs.execution_quotes",
    "execution_replay": "learning.labs.execution_replay",
    "execution_simulator": "learning.labs.execution_simulator",
    "execution_tape": "learning.labs.execution_tape",
    "experiment_matrix": "learning.labs.experiment_matrix",
    "forward_trial": "learning.labs.forward_trial",
    "lab_lifecycle": "learning.labs.lab_lifecycle",
    "regime": "learning.labs.regime",
    "regime_calibration": "learning.labs.regime_calibration",
    "regime_evaluation": "learning.labs.regime_evaluation",
    "scalp_replay": "learning.labs.scalp_replay",
    "scalp_research": "learning.labs.scalp_research",
    "session_breakout_lab": "learning.labs.session_breakout_lab",
    "session_features": "learning.labs.session_features",
    "us_sessions": "learning.labs.us_sessions",
    "trainer": "learning.labs.trainer",
    "overview": "learning.labs.overview",
    "_execution_guard": "learning.labs._execution_guard",
    "pipeline": "learning.labs.pipeline",
}

SUBPACKAGES = {"store", "portfolio", "tracker", "governance", "labs"}
_in_progress = set()


import importlib.util


class _AliasLoader:
    def __init__(self, mod):
        self.mod = mod

    def create_module(self, spec):
        return self.mod

    def exec_module(self, module):
        pass


class _LearningRedirectFinder(importlib.abc.MetaPathFinder):
    """Đảm bảo mọi import dạng `learning.<old_module>` chia sẻ cùng object với subpackage tương ứng."""
    def find_spec(self, fullname, path, target=None):
        if fullname in _in_progress:
            return None
        if fullname.startswith("learning.") and fullname.count(".") == 1:
            short_name = fullname.split(".")[1]
            if short_name in SUBPACKAGES:
                return None
            if short_name in MODULE_SUBPACKAGE_MAP:
                target_name = MODULE_SUBPACKAGE_MAP[short_name]
                if target_name in sys.modules:
                    mod = sys.modules[target_name]
                    return importlib.util.spec_from_loader(fullname, _AliasLoader(mod))

                _in_progress.add(fullname)
                try:
                    mod = importlib.import_module(target_name)
                    return importlib.util.spec_from_loader(fullname, _AliasLoader(mod))
                finally:
                    _in_progress.discard(fullname)
        return None


if not any(isinstance(finder, _LearningRedirectFinder) for finder in sys.meta_path):
    sys.meta_path.insert(0, _LearningRedirectFinder())


def __getattr__(name):
    if name == "LearningStore":
        from learning.store import LearningStore
        globals()["LearningStore"] = LearningStore
        return LearningStore
    if name in MODULE_SUBPACKAGE_MAP:
        fullname = f"learning.{name}"
        if fullname in sys.modules:
            return sys.modules[fullname]
        target_name = MODULE_SUBPACKAGE_MAP[name]
        mod = importlib.import_module(target_name)
        sys.modules[fullname] = mod
        this_pkg = sys.modules.get("learning")
        if this_pkg is not None:
            setattr(this_pkg, name, mod)
        return mod
    raise AttributeError(f"module 'learning' has no attribute '{name}'")


from learning.store import LearningStore
from learning import store, portfolio, tracker, governance, labs

__all__ = ["LearningStore", "store", "portfolio", "tracker", "governance", "labs"]
