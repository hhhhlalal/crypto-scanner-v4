"""Portfolio subpackage - Sổ cái Paper, Quản lý Vốn (P8), và Replay kinh tế (P9)."""

import importlib

__all__ = [
    "PaperPortfolio",
    "RiskEngine",
    "RiskCalculationResult",
    "replay_portfolios",
    "verify_portfolio_report",
    "canonical_hash",
    "cost_fingerprint",
    "PaperRecovery",
    "recovery_status",
]

_EXPORTS = {
    "PaperPortfolio": (".paper_portfolio", "PaperPortfolio"),
    "RiskEngine": (".risk_engine", "RiskEngine"),
    "RiskCalculationResult": (".risk_engine", "RiskCalculationResult"),
    "replay_portfolios": (".economic_portfolio", "replay_portfolios"),
    "verify_portfolio_report": (".economic_portfolio", "verify_portfolio_report"),
    "canonical_hash": (".economic_evidence", "canonical_hash"),
    "cost_fingerprint": (".economic_evidence", "cost_fingerprint"),
    "PaperRecovery": (".paper_recovery", "PaperRecovery"),
    "recovery_status": (".paper_recovery", "recovery_status"),
}


def __getattr__(name: str):
    if name in _EXPORTS:
        mod_path, attr = _EXPORTS[name]
        mod = importlib.import_module(mod_path, package=__name__)
        val = getattr(mod, attr)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
