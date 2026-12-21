"""CLI thu thập lịch sử, bootstrap feature, resolve label, backtest và train.

Ví dụ:
  python learning_cli.py collect --top-liquid 15 --new-only --since 2025-01-01
  python learning_cli.py bootstrap --stride 4
  python learning_cli.py replay-plans
  python learning_cli.py analyze-outcomes
  python learning_cli.py confluence-audit --db data/learning.db --output confluence-audit.json
  python learning_cli.py entry-policy-lab
  python learning_cli.py policy-lab
  python learning_cli.py regime-evaluation
  python learning_cli.py regime-evaluation --latest
  python learning_cli.py meta-status
  python learning_cli.py economic-status
  python learning_cli.py train-economic
  python learning_cli.py paper-status
  python learning_cli.py paper-board --watch
  python learning_cli.py paper-account
  python learning_cli.py training-jobs
  python learning_cli.py paper-trades --limit 20
  python learning_cli.py train
  python learning_cli.py status
  python learning_cli.py overview
"""

from __future__ import annotations

import argparse
import asyncio
import json

from config import (
    ECONOMIC_LEARNING,
    ENTRY_POLICY_LAB,
    EXCHANGE,
    EXIT_POLICY_LAB,
    LEARNING,
    TRADE_LIFECYCLE,
)
from learning.backtest import CostModel, evaluate_retest_plans
from learning.cli import arguments, governance, research, status
from learning.cli.collection import (
    _bootstrap,
    _canonical_symbol,
    _collect,
    _collect_funding,
    _csv,
)
from learning.cli.collection import _fully_covered_symbols as _fully_covered_symbols
from learning.cli.collection import (
    _select_collection_symbols as _select_collection_symbols,
)
from learning.cli.collection import _timeframe_csv as _timeframe_csv
from learning.cli.output import print_json as _print
from learning.cli.paper import run_paper_command
from learning.cli.research import research_end_ms as research_end_ms
from learning.evaluation.outcome_analyzer import analyze_plan_outcomes
from learning.labs.entry_policy import EntryPolicyLab, load_latest_entry_policy_lab
from learning.labs.exit_policy import ExitPolicyLab, load_latest_exit_policy_lab
from learning.store import LearningStore


def build_parser() -> argparse.ArgumentParser:
    return arguments.build_parser(settings=LEARNING, exchange_config=EXCHANGE)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    from learning.paper_lab.registry import protected
    if args.command not in {"collect", "collect-funding", "bootstrap", "resolve"} and protected():
        parser.error("Protected PAPER period. Use python -m learning.paper_lab health --db PATH")
    if args.command in {"rr-audit", "rr-guard-replay", "target-focus"} and args.output:
        from pathlib import Path

        source = Path(args.db).expanduser().resolve()
        output = Path(args.output).expanduser().resolve()
        protected = [Path(str(source) + suffix) for suffix in ("", "-wal", "-shm", "-journal")]
        if output in protected or (output.exists() and any(p.exists() and output.samefile(p) for p in protected)):
            parser.error("--output không được trùng DB đầu vào hoặc file WAL/SHM/journal")
        args.output = str(output)
    if args.command in {'archive-data', 'verify-archive', 'archive-prune'}:
        import sqlite3
        from pathlib import Path

        from learning.sources.archive import create_archive, verify_archive
        try:
            if args.command == 'verify-archive':
                report = verify_archive(args.directory)
            elif args.command == 'archive-data':
                report = create_archive(args.db, args.directory)
            else:
                if not Path(args.db).is_file():
                    raise ValueError('Source database must exist')
                if args.days < 1:
                    raise ValueError('--days must be positive')
                store = LearningStore(args.db)
                before = store.get_metadata('last_retention_archive')
                deleted = store.vacuum_old_data(args.days, archive_root=args.directory)
                after = store.get_metadata('last_retention_archive')
                report = {'deleted': deleted, 'archive': json.loads(after) if after and after != before else None}
        except (OSError, ValueError, sqlite3.Error) as error:
            parser.error(str(error))
        _print(report)
        return
    if args.command == 'rr-guard-replay':
        import sqlite3
        import time
        from contextlib import closing
        from pathlib import Path

        from config import FUNDING
        from learning.research.rr_guard_replay import replay

        source = Path(args.db).expanduser().resolve()
        if not source.is_file():
            parser.error(f"Không thấy cơ sở dữ liệu: {source}")
        since_ms = (int(time.time() * 1000 - args.since_days * 86_400_000)
                    if args.since_days is not None else None)
        try:
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=30)) as conn:
                report = replay(conn, learning=LEARNING, lifecycle=TRADE_LIFECYCLE,
                                min_net_rr=TRADE_LIFECYCLE.min_net_risk_reward,
                                expected_holding_hours=FUNDING.expected_holding_hours,
                                since_ms=since_ms, limit=args.limit)
            if args.output:
                Path(args.output).write_text(
                    json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n',
                    encoding='utf-8')
        except (OSError, ValueError, sqlite3.Error) as error:
            parser.error(str(error))
        _print(report)
        return
    if args.command == 'target-focus':
        import sqlite3
        import time
        from contextlib import closing
        from pathlib import Path

        from learning.research.target_focus import load_rows, rank_segments

        source = Path(args.db).expanduser().resolve()
        if not source.is_file():
            parser.error(f"Không thấy cơ sở dữ liệu: {source}")
        if args.min_signals < 2 or args.min_days < 2 or not 0 < args.fdr < 1:
            parser.error("--min-signals và --min-days phải >= 2, --fdr trong (0, 1)")
        since_ms = (int(time.time() * 1000 - args.since_days * 86_400_000)
                    if args.since_days is not None else None)
        try:
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=30)) as conn:
                report = rank_segments(load_rows(conn, since_ms), min_signals=args.min_signals,
                                       min_days=args.min_days, fdr=args.fdr,
                                       min_net_rr=TRADE_LIFECYCLE.min_net_risk_reward)
            if args.output:
                Path(args.output).write_text(
                    json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n',
                    encoding='utf-8')
        except (OSError, ValueError, sqlite3.Error) as error:
            parser.error(str(error))
        _print({key: value for key, value in report.items() if key != "segments"}
               if args.summary else report)
        return
    if args.command == 'rr-audit':
        import sqlite3
        import time
        from contextlib import closing
        from pathlib import Path

        from learning.evaluation.rr_audit import audit

        source = Path(args.db).expanduser().resolve()
        if not source.is_file():
            parser.error(f"Không thấy cơ sở dữ liệu: {source}")
        since_ms = (int(time.time() * 1000 - args.since_days * 86_400_000)
                    if args.since_days is not None else None)
        try:
            # mode=ro: không tạo tệp, không migrate, không ghi vào DB đang chạy.
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=30)) as conn:
                conn.execute("BEGIN")
                if args.split_at_ms is not None:
                    from config import FUNDING
                    from learning.evaluation.entry_periods import compare
                    report = compare(conn, args.split_at_ms, LEARNING, TRADE_LIFECYCLE,
                                     FUNDING.expected_holding_hours, args.account_id)
                else:
                    report = audit(conn, min_net_rr=TRADE_LIFECYCLE.min_net_risk_reward,
                                   since_ms=since_ms, account_id=args.account_id)
            if args.output:
                Path(args.output).write_text(
                    json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n',
                    encoding='utf-8')
        except (OSError, ValueError, sqlite3.Error) as error:
            parser.error(str(error))
        _print(report)
        return
    if args.command == 'confluence-audit':
        import sqlite3
        from pathlib import Path

        from learning.evaluation.confluence_audit import audit_confluence

        try:
            if args.output:
                output = Path(args.output).expanduser().resolve()
                source = Path(args.db).expanduser().resolve()
                protected = {source, Path(str(source) + '-wal'), Path(str(source) + '-shm')}
                if output in protected or (output.exists() and source.exists() and output.samefile(source)):
                    parser.error('--output không được trùng DB đầu vào hoặc file WAL/SHM')
            report = audit_confluence(
                args.db, exchange=args.exchange, symbols=_csv(args.symbols) if args.symbols else None,
                max_samples=args.max_samples, stride=args.stride, as_of_ms=args.as_of_ms,
            )
            if args.output:
                output.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        except (OSError, ValueError, sqlite3.Error) as error:
            parser.error(str(error))
        _print(report)
        return  # Do not construct LearningStore: audit must not migrate/write the input DB.
    if args.command in {"collect", "collect-funding"} and not args.symbols and not args.top_liquid:
        parser.error(f"{args.command} cần --symbols hoặc --top-liquid N")
    if args.command in {"collect", "collect-funding"} and args.top_liquid is not None and args.top_liquid < 0:
        parser.error("--top-liquid phải >= 0")
    store = LearningStore(LEARNING.database_path)
    if args.command == 'lab-lifecycle':
        from learning.labs.lifecycle import lifecycle_status, record_decision
        try:
            if args.set_status:
                report = record_decision(store, args.lab, args.scope, args.set_status,
                    reason=args.reason, evidence_refs=args.evidence_ref,
                    expected_revision=args.expected_revision)
            else:
                report = lifecycle_status(store, args.lab, args.scope)
        except (ValueError, TypeError) as error:
            parser.error(str(error))
        _print(report)
    elif args.command == 'overview':
        from learning.cli.overview import collect_overview, render_overview
        rows = collect_overview(store)
        if args.json:
            _print({"rows": rows})
        else:
            print(render_overview(rows))
    elif args.command == 'macro-correlation-collect':
        status.collect_macro(store)
    elif args.command == 'dvol-collect':
        status.collect_dvol(store)
    elif args.command == 'dvol-status':
        status.show_dvol(args, store)
    elif args.command == 'macro-correlation-import':
        status.import_macro(args, store, parser)
    elif args.command == 'macro-correlation-status':
        status.show_macro(args, store)
    elif args.command == 'tp1-odds-run':
        status.run_odds(args, store)
    elif args.command == 'tp1-odds-status':
        status.show_odds(store)
    elif args.command in {'scalp-research','scalp-research-status','scalp-forward-start','scalp-forward-report'}:
        from learning.research.scalp_research import ScalpResearch
        lab = ScalpResearch(store)
        try:
            result = (lab.run(new_window=args.new_window) if args.command == 'scalp-research' else
                      lab.latest() if args.command == 'scalp-research-status' else
                      lab.start_forward() if args.command == 'scalp-forward-start' else lab.forward_report())
        except ValueError as exc:
            parser.error(str(exc))
        _print(result)
    elif args.command == 'session-breakout-lab':
        from learning.labs.session_breakout import SessionBreakoutLab
        lab = SessionBreakoutLab(store,source=args.source)
        _print(lab.latest() if args.latest else lab.run())
    elif args.command == "collect":
        asyncio.run(_collect(args, store))
    elif args.command == "collect-vision":
        from datetime import date

        from learning.sources.binance_vision import BinanceVisionCollector

        try:
            since = date.fromisoformat(args.since)
            until = date.fromisoformat(args.until) if args.until else None
        except ValueError:
            parser.error("--since/--until phải là ngày ISO, ví dụ 2025-01-01")
        symbols = [_canonical_symbol(item) for item in _csv(args.symbols)]
        if not symbols:
            parser.error("--symbols không được trống")
        result = BinanceVisionCollector(store, exchange=EXCHANGE.exchange_id).collect(
            symbols, _csv(args.timeframes), since, until, funding=not args.no_funding,
            metrics=args.metrics, progress=lambda line: print(line, flush=True),
        )
        _print(result.as_dict())
    elif args.command == "collect-funding":
        asyncio.run(_collect_funding(args, store))
    elif args.command == "bootstrap":
        _bootstrap(args, store)
    elif args.command == "resolve":
        if args.limit is not None and args.limit < 1:
            parser.error("--limit phải >= 1")
        _print(
            store.resolve_pending(
                LEARNING.label_horizon_bars,
                LEARNING.label_barrier_atr,
                sample_source=args.source,
                max_samples=args.limit,
            )
        )
    elif args.command == "replay-plans":
        if args.horizon_bars < 1:
            parser.error("--horizon-bars phải >= 1")
        if args.limit is not None and args.limit < 1:
            parser.error("--limit phải >= 1")
        _print(
            store.replay_plan_policy(
                args.horizon_bars,
                sample_source=args.source,
                max_compute=args.limit,
            )
        )
    elif args.command in {"outcome-factory", "outcome-factory-status"}:
        from learning.training.outcome_factory import OutcomeFactory

        factory = OutcomeFactory(store)
        if args.command == "outcome-factory-status":
            _print(factory.status())
        else:
            if min(
                args.max_symbols,
                args.samples_per_symbol,
                args.max_runtime_seconds,
            ) < 1:
                parser.error("Ngân sách Outcome Factory phải >= 1")
            _print(
                factory.run(
                    max_symbols=args.max_symbols,
                    samples_per_symbol=args.samples_per_symbol,
                    max_runtime_seconds=args.max_runtime_seconds,
                )
            )
    elif args.command == "regime-evaluation":
        from learning.evaluation.regime import (
            RegimeAwareEvaluator,
            load_latest_regime_evaluation,
        )

        if args.limit < 1:
            parser.error("--limit phải >= 1")
        if args.latest:
            report = load_latest_regime_evaluation(
                store, LEARNING.strategy_version, source=args.source
            )
            if report is None and args.source != "all":
                full_report = load_latest_regime_evaluation(
                    store, LEARNING.strategy_version
                )
                if full_report is not None:
                    dataset_key = (
                        "paper_forward"
                        if args.source == "paper"
                        else "historical_proxy"
                    )
                    report = {
                        **full_report,
                        "requested_source": args.source,
                        "datasets": {
                            dataset_key: full_report.get("datasets", {}).get(
                                dataset_key
                            )
                        },
                    }
            if report is None:
                report = {
                    "status": "not_run",
                    "recommendation": "Chạy: python learning_cli.py regime-evaluation",
                }
            _print(report)
        else:
            _print(
                RegimeAwareEvaluator(store).run(
                    source=args.source,
                    limit=args.limit,
                    backfill=not args.no_backfill,
                )
            )
    elif args.command in {"drift-report", "drift-status"}:
        from learning.economics.drift import EconomicDriftMonitor, load_latest_drift

        _print((load_latest_drift(store, LEARNING.strategy_version) or {"status": "not_run"})
               if args.command == "drift-status" else EconomicDriftMonitor(store).run())
    elif args.command in {"paper-repair", "paper-repair-status"}:
        from learning.paper_trade_tracker import PaperTradeTracker
        from learning.tracking.recovery import PaperRecovery, recovery_status

        if args.command == "paper-repair-status":
            _print(recovery_status(store))
        else:
            async def repair():
                from data_collector import DataCollector
                collector = DataCollector(public_only=True)
                tracker = PaperTradeTracker(store)
                try:
                    result = await PaperRecovery(tracker).run(collector)
                    result["tracker_update"] = tracker.update_active()
                    return result
                finally:
                    await collector.close()
            _print(asyncio.run(repair()))
    elif args.command in {'adaptive-cycle','adaptive-status'}:
        from learning.training.adaptive_cycle import AdaptiveCycle
        cycle = AdaptiveCycle(store)
        _print(cycle.run() if args.command == 'adaptive-cycle' else cycle.latest())
    elif args.command.startswith("model-governance-"):
        governance.model_governance(args, store, parser)
    elif args.command.startswith("forward-trial-"):
        governance.forward_trial(args, store, parser)
    elif args.command in {"learning-efficacy-report", "learning-efficacy-status"}:
        from learning.learning_efficacy import load_efficacy_report

        _print(load_efficacy_report(store, LEARNING.strategy_version, TRADE_LIFECYCLE.policy_version,
            ECONOMIC_LEARNING.target_version, history=args.command == "learning-efficacy-report")
            or {"status": "not_run", "reason": "wait_for_next_economic_training"})
    elif args.command in {"active-learning-report", "active-learning-status"}:
        from learning.evaluation.feedback import FeedbackEvaluator, load_latest_feedback

        report = ((load_latest_feedback(store, LEARNING.strategy_version) or {})
                  if args.command == "active-learning-status" else FeedbackEvaluator(store).run())
        _print(report.get("active_learning") or {"status": "not_run"})
    elif args.command in {"feedback-update", "feedback-status", "economic-forward-report"}:
        from learning.evaluation.feedback import FeedbackEvaluator, load_latest_feedback

        if args.command == "feedback-status":
            _print(load_latest_feedback(store, LEARNING.strategy_version) or {"status": "not_run"})
        else:
            if args.command == "feedback-update":
                from learning.training.feedback import FeedbackEngine

                FeedbackEngine(store).resolve()
            _print(FeedbackEvaluator(store).run())
    elif args.command == "execution-lab":
        from learning.labs.execution import ExecutionLab, load_latest_execution_lab

        if args.limit < 1:
            parser.error("--limit phải >= 1")
        _print((load_latest_execution_lab(store, LEARNING.strategy_version) or {"status": "not_run"})
               if args.latest else ExecutionLab(store).run(limit=args.limit))
    elif args.command in {"policy-status", "policy-evaluate", "policy-register", "policy-promote", "policy-rollback"}:
        governance.policy_governance(args, store, parser)
    elif args.command == "train":
        from learning.trainer import AdaptiveTrainer

        _print(AdaptiveTrainer(store).train(force=args.force, promote=not args.candidate_only))
    elif args.command == "trend-research":
        research.trend_research(args, store, parser, settings=LEARNING, exchange_config=EXCHANGE)
    elif args.command == "rule-research":
        research.rule_research(args, store, parser, settings=LEARNING, exchange_config=EXCHANGE)
    elif args.command == "rule-paper":
        research.rule_paper(args, store, parser, settings=LEARNING, exchange_config=EXCHANGE)
    elif args.command == "research-report":
        research.research_report(args, store, parser, settings=LEARNING)
    elif args.command == "backtest":
        from learning.trainer import AdaptiveTrainer

        trainer = AdaptiveTrainer(store)
        cost = CostModel(
            LEARNING.fee_bps_per_side,
            LEARNING.slippage_bps_per_side,
            LEARNING.funding_bps_per_8h,
        )
        plan_frame = store.load_plan_outcomes(
            plan_policy_version=TRADE_LIFECYCLE.policy_version
        )
        _print({
            "active_model": trainer.backtest_active(),
            "plan_policy_version": TRADE_LIFECYCLE.policy_version,
            "retest_plans": evaluate_retest_plans(plan_frame, cost),
            "outcome_analysis": analyze_plan_outcomes(
                plan_frame,
                cost,
                minimum_sample=TRADE_LIFECYCLE.outcome_minimum_sample,
            ),
        })
    elif args.command == "analyze-outcomes":
        cost = CostModel(
            LEARNING.fee_bps_per_side,
            LEARNING.slippage_bps_per_side,
            LEARNING.funding_bps_per_8h,
        )
        _print(
            analyze_plan_outcomes(
                store.load_plan_outcomes(
                    plan_policy_version=args.policy_version
                ),
                cost,
                min_group_trades=max(1, args.min_group_trades),
                minimum_sample=max(1, args.minimum_sample),
            )
        )
    elif args.command == "policy-lab":
        if args.latest:
            _print(
                load_latest_exit_policy_lab(store, LEARNING.strategy_version)
                or {
                    "status": "not_run",
                    "lab_version": EXIT_POLICY_LAB.lab_version,
                    "recommendation": "Chạy: python learning_cli.py policy-lab",
                }
            )
        else:
            _print(ExitPolicyLab(store).run())
    elif args.command == "entry-policy-lab":
        if args.latest:
            _print(
                load_latest_entry_policy_lab(store, LEARNING.strategy_version)
                or {
                    "status": "not_run",
                    "lab_version": ENTRY_POLICY_LAB.lab_version,
                    "recommendation": (
                        "Chạy: python learning_cli.py entry-policy-lab"
                    ),
                }
            )
        else:
            _print(EntryPolicyLab(store).run())
    elif args.command == "train-meta":
        from learning.training.meta_label import MetaLabelTrainer

        _print(MetaLabelTrainer(store).train(force=args.force))
    elif args.command == "meta-status":
        from learning.training.meta_label import MetaLabelTrainer

        _print(MetaLabelTrainer(store).status())
    elif args.command == "train-economic":
        from learning.economic_learning import EconomicSetupTrainer

        _print(
            EconomicSetupTrainer(store).train(
                force=args.force,
                promote=not args.candidate_only,
            )
        )
    elif args.command == "economic-status":
        from learning.economic_learning import EconomicSetupTrainer

        _print(EconomicSetupTrainer(store).status())
    elif args.command == "backtest-economic":
        from learning.economic_learning import EconomicSetupTrainer

        _print(EconomicSetupTrainer(store).backtest_active())
    elif args.command in {
        "paper-update", "paper-status", "paper-trades", "paper-events", "paper-board",
        "paper-account", "paper-account-history"
    }:
        run_paper_command(args, store, parser)
    elif args.command == "training-jobs":
        from learning.training.jobs import training_diagnostics, training_schedule_snapshot

        if args.limit < 1:
            parser.error("--limit phải >= 1")
        schedule = training_schedule_snapshot(store, LEARNING)
        schedule.pop("latest_job", None)
        _print({
            "schedule": schedule,
            "jobs": [{**job, "diagnostics": training_diagnostics(job)}
                     for job in store.list_training_jobs(args.limit)],
        })
    elif args.command == "status":
        status.show_status(store)


if __name__ == "__main__":
    main()
