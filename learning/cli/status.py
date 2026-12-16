"""CLI diagnostics and collection of independent market observations."""

from __future__ import annotations

import asyncio

from config import (
    ECONOMIC_LEARNING,
    EXCHANGE,
    LEARNING,
    PAPER_TRACKER,
    TRADE_LIFECYCLE,
)
from learning.cli.output import print_json as _print
from learning.labs.entry_policy import load_latest_entry_policy_lab
from learning.store import LearningStore


def collect_macro(store) -> None:
    from market.macro_correlation import MacroCorrelation

    _print(asyncio.run(MacroCorrelation(store).collect()))


def collect_dvol(store) -> None:
    from market.deribit_dvol import DeribitDvol

    _print(asyncio.run(DeribitDvol(store).collect()))


def show_dvol(args, store) -> None:
    from market.deribit_dvol import DeribitDvol

    _print(DeribitDvol(store, args.exchange).status(as_of_ms=args.as_of_ms))


def import_macro(args, store, parser) -> None:
    from pathlib import Path

    from market.macro_correlation import MacroCorrelation, parse_daily_csv

    path = Path(args.csv)
    if path.stat().st_size > 4_000_000:
        parser.error("CSV tối đa 4MB")
    source = {
        "provider": "user_csv",
        "reference_url": args.source_url,
        "instrument": args.instrument,
        "asset": args.asset,
    }
    _print(
        MacroCorrelation(store).ingest(
            args.asset, parse_daily_csv(path.read_text(encoding="utf-8-sig")), source=source
        )
    )


def show_macro(args, store) -> None:
    from market.macro_correlation import MacroCorrelation

    macro = MacroCorrelation(store, args.exchange)
    _print(
        macro.status()
        if args.latest
        else macro.run(
            coins=None
            if args.symbols is None
            else tuple(s.strip().upper() for s in args.symbols.split(",") if s.strip()),
            as_of_ms=args.as_of_ms,
        )
    )


def run_odds(args, store) -> None:
    from learning.evaluation.tp1_odds import Tp1OddsWatch

    _print(Tp1OddsWatch(store).run(as_of_ms=args.as_of_ms, limit=args.limit))


def show_odds(store) -> None:
    from learning.evaluation.tp1_odds import Tp1OddsWatch

    _print(Tp1OddsWatch(store).status())


def show_status(store: LearningStore) -> None:
    from learning.economic_learning import EconomicSetupTrainer
    from learning.paper_trade_tracker import PaperTradeTracker

    payload = store.status()
    payload["series"] = store.list_series()
    payload["funding_series"] = store.list_funding_series()
    payload["paper_tracker"] = PaperTradeTracker(store, PAPER_TRACKER).status()
    payload["economic_shadow"] = EconomicSetupTrainer(store).status()
    payload["entry_policy_lab"] = load_latest_entry_policy_lab(store, LEARNING.strategy_version)
    from learning.training.outcome_factory import OutcomeFactory

    payload["outcome_factory"] = OutcomeFactory(store).status()
    from learning.evaluation.regime import load_latest_regime_evaluation

    payload["regime_evaluation"] = load_latest_regime_evaluation(store, LEARNING.strategy_version)

    # A failing subsystem must not hide the other reports.
    def _safe(section: str, fn) -> None:
        try:
            payload[section] = fn()
        except Exception as exc:  # noqa: BLE001
            payload[section] = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}

    from learning.evaluation.feedback import load_latest_feedback

    feedback_report = load_latest_feedback(store, LEARNING.strategy_version) or {"status": "not_run"}
    payload["feedback"] = feedback_report
    payload["active_learning"] = feedback_report.get("active_learning") or {"status": "not_run"}

    from learning.economics.drift import load_latest_drift

    _safe(
        "drift",
        lambda: load_latest_drift(store, LEARNING.strategy_version) or {"status": "not_run"},
    )

    from learning.forward_trial import trial_status

    _safe(
        "forward_trial",
        lambda: trial_status(
            store,
            LEARNING.strategy_version,
            TRADE_LIFECYCLE.policy_version,
            ECONOMIC_LEARNING.target_version,
        ),
    )

    from learning.learning_efficacy import load_efficacy_report

    _safe(
        "learning_efficacy",
        lambda: (
            load_efficacy_report(
                store,
                LEARNING.strategy_version,
                TRADE_LIFECYCLE.policy_version,
                ECONOMIC_LEARNING.target_version,
                history=False,
            )
            or {"status": "not_run"}
        ),
    )

    from market.macro_correlation import MacroCorrelation

    _safe("macro_correlation", lambda: MacroCorrelation(store, EXCHANGE.exchange_id).status())

    from market.deribit_dvol import DeribitDvol

    _safe("deribit_dvol", lambda: DeribitDvol(store, EXCHANGE.exchange_id).status())

    from learning.governance.model_governance import governance_status

    _safe("model_governance", lambda: governance_status(store))

    from learning.tracking.recovery import recovery_status

    _safe("paper_repair", lambda: recovery_status(store))

    from learning.governance.policy_governance import PolicyGovernance

    _safe("policy_governance", lambda: PolicyGovernance(store).status())

    from learning.labs.session_breakout import SessionBreakoutLab

    _safe("session_breakout_lab", lambda: SessionBreakoutLab(store).latest())

    from learning.labs.execution import load_latest_execution_lab

    _safe(
        "execution_lab",
        lambda: load_latest_execution_lab(store, LEARNING.strategy_version) or {"status": "not_run"},
    )

    from learning.training.meta_label import MetaLabelTrainer

    _safe("meta_label", lambda: MetaLabelTrainer(store).status())

    from learning.evaluation.tp1_odds import Tp1OddsWatch

    _safe("tp1_odds", lambda: Tp1OddsWatch(store).status())

    _print(payload)
