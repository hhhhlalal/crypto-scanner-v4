"""Historical rule evaluation and research reports."""

from __future__ import annotations

import json
import time
from typing import Optional

from learning.cli.collection import _canonical_symbol, _csv
from learning.cli.output import print_json as _print


def research_end_ms(text: Optional[str], bar_ms: int, *, now_ms: Optional[int] = None) -> int:
    """Open time of the last bar of a research period (R1b-3).

    ``--end YYYY-MM-DD`` includes the bars that open on that day (UTC). Without
    it the period runs to the last bar closed now, so a panel that stops earlier
    reports the bars it lacks instead of measuring a shorter period unnoticed.
    """
    from datetime import date, datetime, timezone

    day_ms = 86_400_000
    if text:
        day = date.fromisoformat(text)
        start = int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)
        return start + max(day_ms, int(bar_ms)) - int(bar_ms)
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    return now // int(bar_ms) * int(bar_ms) - int(bar_ms)


def trend_research(args, store, parser, *, settings, exchange_config) -> None:
    from datetime import date, datetime, timezone
    from pathlib import Path

    from learning.research.rule_portfolio import Costs, load_panel
    from learning.research.trend_research import evaluate_trend_rules
    from learning.research.trend_research import render_markdown as render_trend
    from learning.sources.binance_vision import contract_symbol

    def _day_ms(text: str) -> int:
        try:
            day = date.fromisoformat(text)
        except ValueError:
            parser.error(f"Ngày không hợp lệ: {text!r}, ví dụ 2024-01-01")
        return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)

    symbols = [contract_symbol(_canonical_symbol(item)) for item in _csv(args.symbols)]
    close, funding = load_panel(store, exchange_config.exchange_id, symbols, "1d")
    if close.empty:
        parser.error("Không có nến 1d cho các symbol này; chạy collect-vision --timeframes 1d trước")
    from learning.research.trend_research import (
        load_dollar_volume,
        point_in_time_universe,
        tradable_panel,
    )

    volume = load_dollar_volume(store, exchange_config.exchange_id, list(close.columns), "1d")
    close = tradable_panel(close, funding, volume)
    universe = None
    if args.universe_top > 0:
        universe = point_in_time_universe(close, volume, top=args.universe_top)
    try:
        end_ms = research_end_ms(args.end, 86_400_000)
    except ValueError:
        parser.error(f"--end phải là ngày ISO, ví dụ 2026-11-29, không phải {args.end!r}")
    report = evaluate_trend_rules(
        close,
        funding,
        split_ms=_day_ms(args.split),
        measure_from_ms=_day_ms(args.measure_from) if args.measure_from else None,
        costs=Costs(settings.fee_bps_per_side, settings.slippage_bps_per_side),
        prior_trials=args.prior_trials,
        universe=universe,
        end_ms=end_ms,
        end_stated=args.end is not None,
    )
    if args.json_path:
        Path(args.json_path).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    markdown = render_trend(report)
    if args.markdown_path:
        Path(args.markdown_path).write_text(markdown, encoding="utf-8")
    print(markdown)


def rule_research(args, store, parser, *, settings, exchange_config) -> None:
    from datetime import date, datetime, timezone
    from pathlib import Path

    from learning.storage.data_quality import timeframe_to_milliseconds
    from learning.research.rule_portfolio import (
        Costs,
        evaluate_rules,
        load_panel,
        render_markdown,
    )
    from learning.sources.binance_vision import contract_symbol

    try:
        split_day = date.fromisoformat(args.split)
    except ValueError:
        parser.error("--split phải là ngày ISO, ví dụ 2026-01-01")
    symbols = [contract_symbol(_canonical_symbol(item)) for item in _csv(args.symbols)]
    close, funding = load_panel(store, exchange_config.exchange_id, symbols, args.timeframe)
    if close.empty:
        parser.error("Không có nến cho các symbol này; chạy collect hoặc collect-vision trước")
    split_ms = int(
        datetime(split_day.year, split_day.month, split_day.day, tzinfo=timezone.utc).timestamp() * 1000
    )
    bar_ms = timeframe_to_milliseconds(args.timeframe)
    try:
        end_ms = research_end_ms(args.end, bar_ms)
    except ValueError:
        parser.error(f"--end phải là ngày ISO, ví dụ 2026-11-29, không phải {args.end!r}")
    report = evaluate_rules(
        close,
        funding,
        split_ms=split_ms,
        bar_ms=bar_ms,
        costs=Costs(settings.fee_bps_per_side, settings.slippage_bps_per_side),
        end_ms=end_ms,
        end_stated=args.end is not None,
    )
    if args.json_path:
        Path(args.json_path).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    markdown = render_markdown(report)
    if args.markdown_path:
        Path(args.markdown_path).write_text(markdown, encoding="utf-8")
    print(markdown)


def rule_paper(args, store, parser, *, settings, exchange_config) -> None:
    from datetime import date, datetime, timezone
    from pathlib import Path

    from learning.research.rule_paper import (
        RulePaperTrial,
        TrialSpec,
        backtest_reference,
        existing_start_ms,
        first_decision_ms,
        render_paper_markdown,
    )
    from learning.research.rule_portfolio import (
        Costs,
        load_panel,
        rule_weights,
        simulate,
    )
    from learning.sources.binance_vision import contract_symbol

    def day_ms(text):
        day = date.fromisoformat(text) if text else datetime.now(timezone.utc).date()
        return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)

    try:
        params = {key: int(value) for key, value in (item.split("=", 1) for item in args.param)}
        reference_ms = day_ms(args.reference_start)
        start_ms = (
            day_ms(args.start) if args.start else (existing_start_ms(store, args.trial_id) or day_ms(None))
        )
    except ValueError:
        parser.error("--param phải dạng tên=số nguyên; --start/--reference-start là ngày ISO")
    symbols = [contract_symbol(_canonical_symbol(item)) for item in _csv(args.symbols)]
    costs = Costs(settings.fee_bps_per_side, settings.slippage_bps_per_side)
    try:
        trial = RulePaperTrial(
            store,
            TrialSpec(args.trial_id, args.rule, params, symbols, "1d", start_ms),
            exchange=exchange_config.exchange_id,
            costs=costs,
        )
    except ValueError as exc:  # settings changed, or a v1 trial: never continue it silently
        parser.error(str(exc))
    if args.action == "step":
        _print(trial.step())
    else:
        close, funding = load_panel(store, exchange_config.exchange_id, symbols, "1d")
        reference = {}
        if not close.empty:
            result = simulate(rule_weights(args.rule, params, close, funding), close, funding, costs)
            # The backtest reference stops where the forward trial starts: only rows
            # whose outcome was known before the first forward decision.
            forward_start = (
                first_decision_ms(store, args.trial_id) or existing_start_ms(store, args.trial_id) or start_ms
            )
            reference = backtest_reference(
                result, close.index, reference_start_ms=reference_ms, forward_start_ms=forward_start
            )
        report = trial.report(reference)
        if args.json_path:
            Path(args.json_path).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        markdown = render_paper_markdown(report)
        if args.markdown_path:
            Path(args.markdown_path).write_text(markdown, encoding="utf-8")
        print(markdown)


def research_report(args, store, parser, *, settings) -> None:
    from pathlib import Path

    from learning.research.report import (
        GoNoGoCriteria,
        build_research_report,
        render_markdown,
    )

    if args.min_holdout_trades < 1:
        parser.error("--min-holdout-positions phải >= 1")
    criteria = GoNoGoCriteria(
        min_holdout_positions=args.min_holdout_trades,
        min_auc=settings.min_candidate_auc,
    )
    report = build_research_report(store, settings.strategy_version, criteria)
    if args.json_path:
        Path(args.json_path).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_path).write_text(
            json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )
    if args.markdown_path:
        Path(args.markdown_path).parent.mkdir(parents=True, exist_ok=True)
        Path(args.markdown_path).write_text(render_markdown(report), encoding="utf-8")
    _print(report)
    if args.fail_on_no_go and report["verdict"] != "GO":
        raise SystemExit(2)
