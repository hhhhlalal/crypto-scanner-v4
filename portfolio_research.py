"""Offline, reproducible P8-P11 research commands; never promote a strategy."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from utils.paths import portfolio_research_root
from learning.research.cohort import audit_database, encode, freeze_cohort, load_cohort


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def write_report(report, output=None):
    if output:
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('x', encoding='utf-8') as stream:
            stream.write(encode(report))
    # Windows consoles can use a legacy code page; escaped JSON stays lossless.
    print(json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False))


def main(argv=None):
    from learning.paper_lab.registry import guard
    guard()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', default=portfolio_research_root())
    sub = parser.add_subparsers(dest='command', required=True)
    audit = sub.add_parser('audit', help='Read-only database coverage inventory')
    audit.add_argument('--database', required=True)
    audit.add_argument('--output')
    operational = sub.add_parser('p8-audit', help='Verify config, archive and runtime observations')
    operational.add_argument('--database', required=True)
    operational.add_argument('--checkpoint')
    operational.add_argument('--output')
    freeze = sub.add_parser('freeze', help='Seal an arrival-ordered JSONL cohort')
    freeze.add_argument('--events', required=True)
    freeze.add_argument('--contract', required=True)
    freeze.add_argument('--output', required=True)
    capture = sub.add_parser('capture', help='Capture a bounded public book feed and independent shadow observations')
    capture.add_argument('--symbols', nargs='+', required=True)
    capture.add_argument('--seconds', type=int, default=60)
    capture.add_argument('--scalp-rsi', action='store_true', help='Capture scanner RSI decisions once a minute in a separate cohort')
    capture.add_argument('--output', required=True)
    replay = sub.add_parser('replay', help='Replay a sealed cohort into two independent paper ledgers')
    replay.add_argument('--cohort', required=True)
    replay.add_argument('--baseline', required=True)
    replay.add_argument('--candidate', required=True)
    replay.add_argument('--output', required=True)
    walk = sub.add_parser('shadow-walk', help='Evaluate a frozen paper snapshot with purged time splits')
    walk.add_argument('--database', required=True)
    walk.add_argument('--strategy')
    walk.add_argument('--policy')
    walk.add_argument('--holdout', action='store_true', help='Explicitly evaluate the reserved final 15 percent')
    walk.add_argument('--output', required=True)
    stability = sub.add_parser('stability', help='Audit daily paired PnL after operating expenses')
    stability.add_argument('--report', required=True)
    stability.add_argument('--daily-cost-usdt', type=float, required=True)
    stability.add_argument('--registration', help='Original locked P9 registration, when available')
    stability.add_argument('--output', required=True)
    register = sub.add_parser('register', help='Preregister a locked experiment')
    register.add_argument('--spec', required=True)
    stage = sub.add_parser('register-stage', help='Lock a holdout or forward window before it starts')
    stage.add_argument('--experiment', required=True)
    stage.add_argument('--stage', choices=('holdout', 'forward'), required=True)
    stage.add_argument('--spec', required=True)
    evaluate = sub.add_parser('evaluate', help='Store a P9 gate result for a preregistered experiment')
    evaluate.add_argument('--experiment', required=True)
    evaluate.add_argument('--report', required=True)
    evaluate.add_argument('--stage', choices=('research', 'holdout', 'forward'), default='research')
    select = sub.add_parser('select-holdout', help='Lock the candidate selected for prospective validation')
    select.add_argument('--experiment', required=True)
    select.add_argument('--candidate')
    sub.add_parser('list', help='List persisted experiments, including failed and blocked results')
    matrix = sub.add_parser('matrix', help='Export persisted evidence without rerunning optimization')
    for key in ('method', 'regime', 'version'):
        matrix.add_argument('--' + key)
    matrix.add_argument('--output')
    covariance = sub.add_parser('covariance', help='Causal closed-return covariance diagnostics only')
    covariance.add_argument('--input', required=True)
    covariance.add_argument('--output')
    args = parser.parse_args(argv)
    try:
        if args.command == 'audit':
            report = audit_database(args.database)
        elif args.command == 'p8-audit':
            from ops.p8_readiness import operational_audit
            report = operational_audit(args.database, checkpoint=args.checkpoint)
        elif args.command == 'capture':
            import asyncio
            from ops.research_capture import capture_public_market
            receipt = asyncio.run(capture_public_market(args.output, args.symbols, duration_seconds=args.seconds,
                **({'scalp_rsi': True, 'observe_seconds': 60} if args.scalp_rsi else {})))
            write_report(receipt)
            return int(args.scalp_rsi and receipt['status'] != 'captured')
        elif args.command == 'stability':
            from learning.tracking.stability import analyze
            report = analyze(read_json(args.report), args.daily_cost_usdt,
                             read_json(args.registration) if args.registration else None)
            write_report(report, args.output)
            return int(report['status'] == 'blocked')
        elif args.command == 'shadow-walk':
            from learning.research.shadow_walk import from_database
            report = from_database(args.database, strategy=args.strategy, policy=args.policy, holdout=args.holdout)
            write_report(report, args.output)
            return int(report['status'] != 'diagnostic_only')
        elif args.command == 'freeze':
            events = [json.loads(row) for row in Path(args.events).read_text(encoding='utf-8-sig').splitlines() if row.strip()]
            report = freeze_cohort(events, read_json(args.contract), args.output)
            write_report(report)
            return 0
        elif args.command == 'replay':
            from learning.research.economic_portfolio import replay_portfolios
            manifest, events = load_cohort(args.cohort)
            report = replay_portfolios(events, output_directory=args.output,
                baseline=read_json(args.baseline), candidate=read_json(args.candidate),
                contract=manifest['contract'], manifest=manifest)
            write_report({'report': str(Path(args.output) / 'report.json'),
                          'coverage': report['coverage'], 'report_hash': report['report_hash']})
            return 0
        else:
            from learning.research.experiment_matrix import ExperimentRegistry, build_matrix, covariance_diagnostics
            registry = ExperimentRegistry(args.root)
            if args.command == 'register':
                report = registry.register(read_json(args.spec))
            elif args.command == 'register-stage':
                report = registry.register_stage(args.experiment, args.stage, read_json(args.spec))
            elif args.command == 'select-holdout':
                candidate = args.candidate or registry.get(args.experiment)['registration']['candidate_id']
                report = registry.select_holdout(args.experiment, candidate)
            elif args.command == 'evaluate':
                report = registry.evaluate(args.experiment, read_json(args.report), stage=args.stage)
                report = {key: report.get(key) for key in ('experiment_id', 'stage', 'status', 'evaluation')}
            elif args.command == 'covariance':
                value = read_json(args.input)
                report = covariance_diagnostics(value['returns_by_symbol'], value['signed_exposures'],
                    as_of_ms=value['as_of_ms'], horizon_ms=value['horizon_ms'],
                    shrinkage=value.get('shrinkage', .1), min_observations=value.get('min_observations', 30))
            elif args.command == 'matrix':
                report = build_matrix(registry.list())
                for key in ('method', 'regime', 'version'):
                    value = getattr(args, key)
                    if value:
                        from app_dashboard.research_portfolio import matches_scope
                        report['rows'] = [row for row in report['rows']
                                          if matches_scope(row, key, value)]
            else:
                report = registry.list()
        write_report(report, getattr(args, 'output', None))
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
