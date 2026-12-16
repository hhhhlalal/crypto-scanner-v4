"""Lifecycle operations for models, forward trials and policies."""

from __future__ import annotations

from config import (
    ECONOMIC_LEARNING,
    LEARNING,
    TRADE_LIFECYCLE,
)
from learning.cli.output import print_json as _print
from learning.labs.entry_policy import EntryPolicyLab
from learning.labs.exit_policy import ExitPolicyLab


def model_governance(args, store, parser) -> None:
    from learning.governance.model_governance import ModelGovernance, governance_status

    if args.command == "model-governance-status":
        _print(governance_status(store))
    else:
        manager = ModelGovernance(store)
        try:
            if args.command == "model-governance-start":
                result = manager.start(args.run_id)
            elif args.command == "model-governance-stop":
                result = manager.stop(args.reason)
            elif args.command == "model-governance-rollback":
                result = manager.rollback(args.reason)
            else:
                result = manager.tick(evaluate_now=True)
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        _print(result)


def forward_trial(args, store, parser) -> None:
    from learning.forward_trial import ForwardTrial, trial_status

    if args.command == "forward-trial-status":
        _print(
            trial_status(
                store,
                LEARNING.strategy_version,
                TRADE_LIFECYCLE.policy_version,
                ECONOMIC_LEARNING.target_version,
            )
        )
    else:
        trial = ForwardTrial(store)
        try:
            result = (
                trial.start(args.run_id)
                if args.command == "forward-trial-start"
                else trial.stop(args.reason)
                if args.command == "forward-trial-stop"
                else trial.evaluate()
            )
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        _print(result)


def policy_governance(args, store, parser) -> None:
    from dataclasses import asdict

    from learning.governance.policy_governance import PolicyGovernance

    governance = PolicyGovernance(store)
    try:
        if args.command == "policy-status":
            report = governance.status()
        elif args.command == "policy-evaluate":
            report = governance.run()
        elif args.command == "policy-register":
            lab = EntryPolicyLab(store) if args.lab == "entry" else ExitPolicyLab(store)
            selected = next((c for c in lab.candidates() if c.name == args.candidate), None)
            if selected is None or not getattr(selected, "selection_eligible", True):
                parser.error("Candidate không tồn tại hoặc chỉ dùng làm upper bound")
            report = governance.register(f"{args.lab}:{selected.name}", asdict(selected))
        elif args.command == "policy-promote":
            report = governance.promote(args.stage)
        else:
            report = governance.rollback(args.reason)
    except ValueError as exc:
        parser.error(str(exc))
    _print(report)
