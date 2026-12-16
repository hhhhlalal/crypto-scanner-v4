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
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

from app_version import APP_VERSION
from config import (
    ECONOMIC_LEARNING,
    ENTRY_POLICY_LAB,
    EXCHANGE,
    EXECUTION_LAB,
    EXIT_POLICY_LAB,
    LEARNING,
    OUTCOME_FACTORY,
    PAPER_PORTFOLIO,
    PAPER_TRACKER,
    REGIME_EVALUATION,
    TIMEFRAMES,
    TRADE_LIFECYCLE,
)
from learning.backtest import CostModel, evaluate_retest_plans
from learning.data_quality import timeframe_to_milliseconds
from learning.labs.entry_policy import EntryPolicyLab, load_latest_entry_policy_lab
from learning.labs.exit_policy import ExitPolicyLab, load_latest_exit_policy_lab
from learning.evaluation.outcome_analyzer import analyze_plan_outcomes
from learning.store import LearningStore


def _csv(value: str) -> List[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _timeframe_csv(value: str) -> List[str]:
    """Parse timeframe và tự chữa cú pháp PowerShell biến ``1d`` thành ``1``."""
    parsed = []
    for item in _csv(value):
        normalized = "1d" if item.strip() == "1" else item.strip().lower()
        timeframe_to_milliseconds(normalized)  # fail-fast trước khi gọi sàn
        parsed.append(normalized)
    return parsed


def _canonical_symbol(symbol: str) -> str:
    """Gộp BTC/USDT và BTC/USDT:USDT thành cùng một khóa để chống trùng."""
    return symbol.strip().upper().split(":", 1)[0]


def _select_collection_symbols(
    explicit: Sequence[str],
    discovered: Sequence[str],
    *,
    top_liquid: int = 0,
    excluded: Optional[Set[str]] = None,
    already_covered: Optional[Set[str]] = None,
) -> List[str]:
    excluded = {_canonical_symbol(item) for item in (excluded or set())}
    covered = {_canonical_symbol(item) for item in (already_covered or set())}
    selected: List[str] = []
    seen: Set[str] = set()

    # Symbol chỉ định thủ công luôn được tôn trọng; --new-only chỉ lọc phần
    # khám phá động. --exclude-symbols vẫn là lệnh loại bỏ tuyệt đối.
    for symbol in explicit:
        key = _canonical_symbol(symbol)
        if key and key not in excluded and key not in seen:
            selected.append(symbol)
            seen.add(key)

    added_dynamic = 0
    for symbol in discovered:
        if added_dynamic >= max(0, int(top_liquid)):
            break
        key = _canonical_symbol(symbol)
        if not key or key in excluded or key in covered or key in seen:
            continue
        selected.append(symbol)
        seen.add(key)
        added_dynamic += 1
    return selected


def _fully_covered_symbols(
    store: LearningStore,
    exchange: str,
    timeframes: Sequence[str],
    since_ms: int,
    until_ms: int,
) -> Set[str]:
    """Tìm coin đã phủ đủ mọi timeframe/range để khỏi tải lại hàng vạn nến."""
    coverage: Dict[str, Set[str]] = {}
    required = set(timeframes)
    for row in store.list_series(exchange):
        timeframe = str(row["timeframe"]).lower()
        if timeframe not in required:
            continue
        interval_ms = timeframe_to_milliseconds(timeframe)
        starts_early_enough = int(row["first_ms"]) <= int(since_ms) + interval_ms
        # Cho phép đuôi DB chậm tối đa 24h (hoặc 2 nến với khung ngày).
        # Mục tiêu --new-only là tránh tải lại cả năm chỉ vì scanner chưa
        # bổ sung vài nến mới nhất; vòng main.py sẽ nối phần đuôi này sau.
        end_tolerance_ms = max(2 * interval_ms, 86_400_000)
        ends_late_enough = int(row["last_ms"]) + end_tolerance_ms >= int(until_ms)
        if starts_early_enough and ends_late_enough:
            coverage.setdefault(_canonical_symbol(row["symbol"]), set()).add(timeframe)
    return {symbol for symbol, present in coverage.items() if required.issubset(present)}


def _print(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str, allow_nan=True))


async def _collect(args, store: LearningStore) -> None:
    from learning.historical import HistoricalCollector, parse_datetime_ms

    since_ms = parse_datetime_ms(args.since)
    timeframes = _timeframe_csv(args.timeframes)
    explicit = _csv(args.symbols or "")
    excluded = {_canonical_symbol(item) for item in _csv(args.exclude_symbols or "")}
    collector = HistoricalCollector(store)
    try:
        until_ms = (
            parse_datetime_ms(args.until)
            if args.until
            else await collector.collector.get_server_time_ms()
        )
        discovered: List[str] = []
        if args.top_liquid:
            # Lấy toàn bộ danh sách đã xếp hạng một lần rồi mới áp dụng
            # --new-only/--exclude; nhờ vậy người dùng nhận đủ N coin MỚI.
            discovered = await collector.collector.get_top_n_usdt_pairs(
                n=None, min_quote_volume=args.min_quote_volume
            )
        covered = (
            _fully_covered_symbols(
                store, EXCHANGE.exchange_id, timeframes, since_ms, until_ms
            )
            if args.new_only
            else set()
        )
        symbols = _select_collection_symbols(
            explicit,
            discovered,
            top_liquid=args.top_liquid or 0,
            excluded=excluded,
            already_covered=covered,
        )
        if not symbols:
            raise ValueError(
                "Không còn symbol nào sau bộ lọc. Bỏ --new-only, giảm danh sách "
                "exclude hoặc tăng --top-liquid."
            )
        _print({
            "selection_mode": "dynamic_top_liquidity" if args.top_liquid else "explicit",
            "selected_count": len(symbols),
            "selected_symbols": symbols,
            "skipped_fully_covered": len(covered),
        })
        result = await collector.collect(
            symbols,
            timeframes,
            since_ms,
            until_ms,
            include_funding=not args.no_funding,
            include_mark_price=bool(getattr(args, "mark_price", False)),
        )
        _print(vars(result))
    finally:
        await collector.close()


async def _collect_funding(args, store: LearningStore) -> None:
    """Backfill funding riêng, hữu ích khi OHLCV đã có sẵn trong DB."""
    from learning.historical import HistoricalCollector, parse_datetime_ms

    since_ms = parse_datetime_ms(args.since)
    explicit = _csv(args.symbols or "")
    excluded = {_canonical_symbol(item) for item in _csv(args.exclude_symbols or "")}
    collector = HistoricalCollector(store)
    try:
        until_ms = (
            parse_datetime_ms(args.until)
            if args.until
            else await collector.collector.get_server_time_ms()
        )
        discovered: List[str] = []
        if args.top_liquid:
            discovered = await collector.collector.get_top_n_usdt_pairs(
                n=None, min_quote_volume=args.min_quote_volume
            )
        symbols = _select_collection_symbols(
            explicit,
            discovered,
            top_liquid=args.top_liquid or 0,
            excluded=excluded,
        )
        if not symbols:
            raise ValueError("Không còn symbol nào sau bộ lọc funding.")
        _print({"selected_count": len(symbols), "selected_symbols": symbols})
        result = await collector.collect_funding(symbols, since_ms, until_ms)
        _print(vars(result))
    finally:
        await collector.close()


def _available_symbols(store: LearningStore, exchange: str, label_timeframe: str) -> List[str]:
    return sorted({
        row["symbol"] for row in store.list_series(exchange)
        if row["timeframe"] == label_timeframe
    })


def _bootstrap(args, store: LearningStore) -> None:
    from learning.historical import HistoricalFeatureBootstrapper

    exchange = args.exchange or EXCHANGE.exchange_id
    symbols = _csv(args.symbols) if args.symbols else _available_symbols(
        store, exchange, args.label_timeframe
    )
    builder = HistoricalFeatureBootstrapper(store, exchange, LEARNING.strategy_version)
    per_symbol = {}
    for symbol in symbols:
        per_symbol[symbol] = builder.build_symbol(
            symbol,
            timeframes=_timeframe_csv(args.timeframes),
            label_timeframe=args.label_timeframe,
            stride=args.stride,
            max_samples=args.max_samples,
        )
    resolution = store.resolve_pending(LEARNING.label_horizon_bars, LEARNING.label_barrier_atr)
    _print({"samples_written": per_symbol, "labels": resolution})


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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Crypto Scanner Learning & Backtest")
    parser.add_argument(
        "--version", action="version", version=APP_VERSION
    )
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ('archive-data', 'verify-archive', 'archive-prune'):
        archive = sub.add_parser(name, help='Snapshot/verify SQLite trước khi dọn raw history')
        archive.add_argument('--db', default=LEARNING.database_path)
        archive.add_argument('--directory', required=True, help='Archive root, hoặc session directory cho verify-archive')
        if name == 'archive-prune':
            archive.add_argument('--days', type=int, default=30)

    confluence = sub.add_parser('confluence-audit', help='Đối chiếu grade cũ/nhóm trên bars đã lưu, chỉ đọc DB')
    confluence.add_argument('--db', default=LEARNING.database_path)
    confluence.add_argument('--exchange', help='Giới hạn một exchange; mặc định đối chiếu riêng từng exchange')
    confluence.add_argument('--symbols', help='Danh sách symbol cách nhau bằng dấu phẩy; mặc định dùng các series đủ dữ liệu')
    confluence.add_argument('--max-samples', type=int, default=240, help='Ngân sách tổng snapshot, tối đa 2000')
    confluence.add_argument('--stride', type=int, default=4, help='Bước lấy mẫu theo số nến label timeframe')
    confluence.add_argument('--as-of-ms', type=int, help='Chỉ dùng nến đã đóng tới epoch-ms này')
    confluence.add_argument('--output', help='Lưu JSON UTF-8 để review; không ghi báo cáo vào DB')

    sub.add_parser('macro-correlation-collect',help='Tải daily macro keyless; chỉ lưu dữ liệu quan sát')
    macro_import = sub.add_parser('macro-correlation-import',help='Nhập CSV Date,Close có nguồn gốc rõ ràng')
    macro_import.add_argument('--asset',choices=('XAUUSD','WTI','DXY'),required=True)
    macro_import.add_argument('--csv',required=True)
    macro_import.add_argument('--source-url',required=True,help='URL mô tả nguồn của file, không tự tải URL này')
    macro_import.add_argument('--instrument',required=True,help='Mô tả chính xác spot/index/futures và đơn vị')
    macro = sub.add_parser('macro-correlation-status',help='Rolling macro 30/90 ngày và độ ổn định; shadow-only')
    macro.add_argument('--latest',action='store_true',help='Chỉ xem báo cáo đã lưu')
    macro.add_argument('--symbols',help='Mặc định dùng MACRO_CORRELATION_COINS')
    macro.add_argument('--exchange',default=EXCHANGE.exchange_id)
    macro.add_argument('--as-of-ms',type=int,help='Chỉ dùng vintage đã biết tại thời điểm này')
    sub.add_parser('dvol-collect',help='Tải Deribit DVOL BTC/ETH công khai, không cần khoá; chỉ quan sát')
    dvol = sub.add_parser('dvol-status',help='DVOL mới nhất, đổi 24h, z-score và chênh lệch với biến động thực; không dùng để chấm điểm')
    dvol.add_argument('--exchange',default=EXCHANGE.exchange_id)
    dvol.add_argument('--as-of-ms',type=int,help='Chỉ dùng nến DVOL đã đóng tại thời điểm này')
    for name in ('scalp-research', 'scalp-research-status', 'scalp-forward-start', 'scalp-forward-report'):
        scalp_lab = sub.add_parser(name, help='P5: fixed scalp hypotheses, locked holdout and prospective paper filters')
        if name == 'scalp-research':
            scalp_lab.add_argument('--new-window', action='store_true', help='Chỉ dùng dữ liệu mới sau cửa sổ nghiên cứu/forward trước')
    session_lab = sub.add_parser('session-breakout-lab',help='Lab ORB/Fibonacci offline, research/holdout có khóa')
    session_lab.add_argument('--latest',action='store_true')
    session_lab.add_argument('--source',choices=('historical_proxy','paper_plans'),default='historical_proxy')
    tp1_odds = sub.add_parser('tp1-odds-run',help='Ước lượng bootstrap xác suất chạm TP1 trước SL cho paper plan; chỉ ghi log, không dùng để chấm điểm')
    tp1_odds.add_argument('--as-of-ms',type=int,help='Chỉ chấm plan có signal trước thời điểm này')
    tp1_odds.add_argument('--limit',type=int,default=500)
    sub.add_parser('tp1-odds-status',help='Số plan đã chấm và kiểm tra calibration với kết quả paper thật')

    collect = sub.add_parser("collect", help="Backfill OHLCV lịch sử vào SQLite")
    collect.add_argument("--symbols", help="Danh sách cố định: BTC/USDT,ETH/USDT")
    collect.add_argument(
        "--top-liquid", type=int, default=0,
        help="Tự chọn thêm N cặp USDT xếp đầu theo quote volume 24h",
    )
    collect.add_argument(
        "--new-only", action="store_true",
        help="Với danh sách động, bỏ coin đã phủ đủ range/timeframe trong DB",
    )
    collect.add_argument(
        "--exclude-symbols", default="",
        help="Danh sách loại bỏ tuyệt đối, ví dụ BTC/USDT,ETH/USDT",
    )
    collect.add_argument(
        "--min-quote-volume", type=float,
        help="Ngưỡng thanh khoản 24h USDT; mặc định lấy từ .env",
    )
    collect.add_argument("--timeframes", default=",".join(TIMEFRAMES.timeframes))
    collect.add_argument("--since", required=True, help="ISO date, ví dụ 2025-01-01")
    collect.add_argument("--until", help="ISO date; bỏ trống = hiện tại")
    collect.add_argument(
        "--no-funding", action="store_true",
        help="Chỉ tải OHLCV; mặc định collect tải thêm funding settlement",
    )
    collect.add_argument(
        "--mark-price", action="store_true",
        help="Tải thêm nến giá mark để replay kiểm tra thanh lý theo giá mark",
    )

    vision = sub.add_parser(
        "collect-vision",
        help="Backfill OHLCV + funding từ kho công khai data.binance.vision (khi fapi bị chặn theo vùng)",
    )
    vision.add_argument("--symbols", required=True, help="Danh sách cố định: BTC/USDT,ETH/USDT")
    vision.add_argument("--timeframes", default=",".join(TIMEFRAMES.timeframes))
    vision.add_argument("--since", required=True, help="ISO date, ví dụ 2025-01-01")
    vision.add_argument("--until", help="ISO date; bỏ trống = hôm qua")
    vision.add_argument("--no-funding", action="store_true")
    vision.add_argument(
        "--metrics", action="store_true",
        help="Tải thêm open interest và tỷ lệ long/short 5 phút (file daily metrics); --timeframes '' để chỉ lấy metrics",
    )

    funding = sub.add_parser(
        "collect-funding",
        help="Backfill riêng lịch sử funding cho DB đã có OHLCV",
    )
    funding.add_argument("--symbols", help="Danh sách cố định: BTC/USDT,ETH/USDT")
    funding.add_argument("--top-liquid", type=int, default=0)
    funding.add_argument("--exclude-symbols", default="")
    funding.add_argument("--min-quote-volume", type=float)
    funding.add_argument("--since", required=True, help="ISO date, ví dụ 2025-01-01")
    funding.add_argument("--until", help="ISO date; bỏ trống = hiện tại")

    bootstrap = sub.add_parser("bootstrap", help="Tái tạo feature point-in-time từ bars")
    bootstrap.add_argument("--symbols", help="Bỏ trống = mọi symbol có trong DB")
    bootstrap.add_argument("--timeframes", default=",".join(TIMEFRAMES.timeframes))
    bootstrap.add_argument("--label-timeframe", default=LEARNING.label_timeframe)
    bootstrap.add_argument("--exchange", default=EXCHANGE.exchange_id)
    bootstrap.add_argument("--stride", type=int, default=4)
    bootstrap.add_argument("--max-samples", type=int)

    resolve = sub.add_parser("resolve", help="Gắn nhãn cho sample đã đủ future bars")
    resolve.add_argument(
        "--source",
        help="Chỉ resolve một provenance, ví dụ live_scanner hoặc historical_ohlcv_proxy",
    )
    resolve.add_argument("--limit", type=int, help="Giới hạn số sample mỗi lần")
    replay = sub.add_parser(
        "replay-plans",
        help="Chấm lại plan lịch sử bằng lifecycle hiện tại, không sửa outcome cũ",
    )
    replay.add_argument(
        "--horizon-bars", type=int, default=LEARNING.label_horizon_bars
    )
    replay.add_argument("--source", help="Chỉ replay sample của provenance này")
    replay.add_argument("--limit", type=int, help="Giới hạn số plan cần compute")
    factory = sub.add_parser(
        "outcome-factory",
        help="Sinh outcome OHLCV proxy theo batch/cursor; research-only",
    )
    factory.add_argument(
        "--max-symbols", type=int, default=OUTCOME_FACTORY.max_symbols_per_run
    )
    factory.add_argument(
        "--samples-per-symbol", type=int, default=OUTCOME_FACTORY.samples_per_symbol
    )
    factory.add_argument(
        "--max-runtime-seconds", type=int, default=OUTCOME_FACTORY.max_runtime_seconds
    )
    sub.add_parser(
        "outcome-factory-status",
        help="Xem tiến độ Outcome Factory mà không chạy replay",
    )
    regime = sub.add_parser(
        "regime-evaluation",
        help=(
            "Đánh giá outcome theo trend/volatility tại signal-time; "
            "paper và historical luôn tách riêng"
        ),
    )
    regime.add_argument(
        "--latest", action="store_true",
        help="Chỉ đọc báo cáo gần nhất, không chạy đánh giá mới",
    )
    regime.add_argument(
        "--source", choices=("all", "paper", "historical"), default="all"
    )
    regime.add_argument(
        "--limit", type=int, default=REGIME_EVALUATION.max_outcomes_per_source,
        help="Hard limit outcome cho mỗi nguồn",
    )
    regime.add_argument(
        "--no-backfill", action="store_true",
        help="Không ghi tag còn thiếu; report vẫn reconstruct từ feature snapshot",
    )
    sub.add_parser("feedback-update", help="Resolve một batch nhãn đã quan sát và cập nhật báo cáo Alpha.13")
    sub.add_parser("feedback-status", help="Đọc báo cáo feedback đã cache; không chạy worker")
    sub.add_parser("economic-forward-report", help="Chấm dự báo đã ghi trước outcome; không backfill dự báo")
    sub.add_parser("drift-report", help="Alpha.15: cập nhật drift cùng model bằng paper đã trưởng thành; không train")
    sub.add_parser("drift-status", help="Đọc báo cáo drift đã cache và trạng thái refresh")
    sub.add_parser("active-learning-report", help="Alpha.16: báo cáo chọn mẫu shadow và sử dụng nhãn train; không train")
    sub.add_parser("active-learning-status", help="Đọc báo cáo active learning đã cache")
    sub.add_parser("learning-efficacy-report", help="Alpha.17: đọc so sánh hiệu quả học và tối đa 20 lần train; không train lại")
    sub.add_parser("learning-efficacy-status", help="Đọc kết quả so sánh hiệu quả học gần nhất")
    sub.add_parser('adaptive-cycle', help='P6: bounded daily challenger fit or advance managed trial (opt-in)')
    sub.add_parser('adaptive-status', help='P6: latest daily cycle; no fit or promotion')
    managed = sub.add_parser("model-governance-start", help="Alpha.19: thử candidate với incumbent, tự quản lý shadow sau khi đủ gate")
    managed.add_argument("--run-id", required=True)
    sub.add_parser("model-governance-status", help="Đọc trạng thái model và các gate đang chặn")
    sub.add_parser("model-governance-check", help="Đánh giá gate và thực hiện promotion/rollback shadow khi đủ bằng chứng")
    for name in ("model-governance-stop", "model-governance-rollback"):
        managed = sub.add_parser(name)
        managed.add_argument("--reason", required=True)
    trial = sub.add_parser("forward-trial-start", help="Alpha.18: đóng băng cặp model Alpha.17 để ghi dự báo paper mới")
    trial.add_argument("--run-id", required=True)
    sub.add_parser("forward-trial-status", help="Chỉ đọc trạng thái và báo cáo thử nghiệm đã cache")
    sub.add_parser("forward-trial-report", help="Chấm thử nghiệm trên cohort cố định; không train/thay model")
    stop = sub.add_parser("forward-trial-stop", help="Dừng thử nghiệm, giữ toàn bộ audit")
    stop.add_argument("--reason", required=True)
    sub.add_parser("paper-repair", help="Bù một batch nến thiếu cho lệnh active qua API chỉ đọc")
    sub.add_parser("paper-repair-status", help="Đọc tình trạng và lần thử bù nến gần nhất")
    execution = sub.add_parser("execution-lab", help="Replay execution paper: latency, spread, depth, gap-stop")
    execution.add_argument("--latest", action="store_true")
    execution.add_argument("--limit", type=int, default=EXECUTION_LAB.max_plans)
    sub.add_parser("policy-status", help="Xem champion/challenger trong registry shadow")
    sub.add_parser("policy-evaluate", help="Đánh giá cặp outcome forward mới và tự rollback khi suy giảm")
    register = sub.add_parser("policy-register", help="Đăng ký một candidate cố định để bắt đầu forward shadow")
    register.add_argument("--lab", choices=("entry", "exit"), required=True)
    register.add_argument("--candidate", required=True, help="Tên candidate từ entry-policy-lab hoặc policy-lab")
    promote = sub.add_parser("policy-promote", help="Chuyển stage sau khi vượt toàn bộ gate; không có force")
    promote.add_argument("--stage", choices=("canary", "champion", "complete"), required=True)
    rollback = sub.add_parser("policy-rollback", help="Rollback registry shadow, giữ lịch sử và vị thế paper")
    rollback.add_argument("--reason", required=True)
    train = sub.add_parser("train", help="Walk-forward train + promotion gate")
    train.add_argument("--force", action="store_true", help="Cho phép train từ 80 sample để test pipeline")
    train.add_argument("--candidate-only", action="store_true", help="Không thăng hạng active model")
    sub.add_parser("backtest", help="Backtest active model và retest plans")
    research = sub.add_parser(
        "research-report",
        help="Go/no-go từ bằng chứng ngoài mẫu của model mới nhất; không train, không đặt lệnh",
    )
    research.add_argument("--json", dest="json_path", help="Ghi báo cáo JSON ra file")
    research.add_argument("--markdown", dest="markdown_path", help="Ghi báo cáo markdown ra file")
    research.add_argument(
        "--min-holdout-positions", "--min-holdout-trades", dest="min_holdout_trades", type=int,
        default=100, help="Số vị thế được cấp vốn tối thiểu trên tập cuối (không phải số tín hiệu)",
    )
    research.add_argument(
        "--fail-on-no-go", action="store_true",
        help="Thoát mã 2 khi verdict không phải GO (cho cron/CI)",
    )
    rules = sub.add_parser(
        "rule-research",
        help="Kiểm tra ngoài mẫu các quy tắc danh mục đơn giản (momentum, funding carry); không đặt lệnh",
    )
    rules.add_argument("--symbols", required=True, help="Danh sách cố định: BTC/USDT,ETH/USDT")
    rules.add_argument("--timeframe", default="1d", choices=["4h", "1d"])
    rules.add_argument("--split", required=True, help="Ngày ISO bắt đầu giai đoạn ngoài mẫu, ví dụ 2026-01-01")
    rules.add_argument("--end", default=None,
                       help="Ngày ISO của nến cuối cần đo (gồm các nến mở trong ngày đó, UTC). Bỏ trống = tới nến đã đóng gần nhất; "
                           "khi đó đuôi chưa có funding hay nến thiếu sẽ chặn GO và báo mốc --end nên dùng")
    rules.add_argument("--json", dest="json_path")
    rules.add_argument("--markdown", dest="markdown_path")
    paper_rule = sub.add_parser(
        "rule-paper",
        help="Paper trial chạy tới trước cho một quy tắc danh mục cố định; không đặt lệnh, không cần API key",
    )
    paper_rule.add_argument("action", choices=["step", "report"])
    paper_rule.add_argument("--trial-id", required=True, help="Tên cố định cho lần chạy thử, ví dụ tsmom20-2026-12")
    paper_rule.add_argument("--symbols", required=True)
    paper_rule.add_argument("--rule", default="tsmom", choices=["tsmom", "xsmom", "xsrev", "carry"])
    paper_rule.add_argument("--param", action="append", default=[], help="Ví dụ --param lookback=20")
    paper_rule.add_argument("--start", help="Ngày ISO bắt đầu tính; bỏ trống = hôm nay (UTC)")
    paper_rule.add_argument("--reference-start", default="2026-01-01",
                            help="Đầu giai đoạn backtest dùng để so sánh trong báo cáo")
    paper_rule.add_argument("--json", dest="json_path")
    paper_rule.add_argument("--markdown", dest="markdown_path")
    trend = sub.add_parser(
        "trend-research",
        help="Kiểm tra ngoài mẫu trend Donchian có quản lý biến động, TSMOM và carry có vùng giữ; không đặt lệnh",
    )
    trend.add_argument("--symbols", required=True, help="Danh sách cố định: BTC/USDT,ETH/USDT")
    trend.add_argument("--split", required=True, help="Ngày ISO bắt đầu ngoài mẫu, ví dụ 2024-01-01")
    trend.add_argument("--end", default=None,
                       help="Ngày ISO của nến cuối cần đo (gồm các nến mở trong ngày đó, UTC). Bỏ trống = tới nến đã đóng gần nhất; "
                           "khi đó đuôi chưa có funding hay nến thiếu sẽ chặn GO và báo mốc --end nên dùng")
    trend.add_argument("--measure-from", default=None,
                       help="Ngày ISO bắt đầu đo trong mẫu (nến trước đó chỉ để khởi động chỉ báo)")
    trend.add_argument("--prior-trials", type=int, default=25,
                       help="Số phép thử đã chạy trước trên cùng dữ liệu, tính vào deflated Sharpe")
    trend.add_argument("--universe-top", type=int, default=0,
                       help="Nếu > 0: mỗi tháng chỉ giữ N coin có volume trung vị 30 ngày cao nhất trong danh sách "
                            "(tính tại thời điểm đó, giảm sai lệch sống sót)")
    trend.add_argument("--json", dest="json_path")
    trend.add_argument("--markdown", dest="markdown_path")
    outcomes = sub.add_parser(
        "analyze-outcomes",
        help="Phân tích MFE/MAE, thời gian, net-R và failure mode của setup",
    )
    outcomes.add_argument("--min-group-trades", type=int, default=10)
    outcomes.add_argument(
        "--minimum-sample",
        type=int,
        default=TRADE_LIFECYCLE.outcome_minimum_sample,
    )
    outcomes.add_argument(
        "--policy-version", default=TRADE_LIFECYCLE.policy_version
    )
    policy_lab = sub.add_parser(
        "policy-lab",
        help="Replay TP/SL policy candidate với research/holdout purge; không tự áp dụng",
    )
    policy_lab.add_argument(
        "--latest",
        action="store_true",
        help="Chỉ đọc báo cáo lab gần nhất, không chạy replay mới",
    )
    entry_policy_lab = sub.add_parser(
        "entry-policy-lab",
        help=(
            "Preview entry candidate sớm trên research rồi kiểm định bằng "
            "holdout khi đủ gate; không tự áp dụng"
        ),
    )
    entry_policy_lab.add_argument(
        "--latest",
        action="store_true",
        help="Chỉ đọc báo cáo entry lab gần nhất, không chạy replay mới",
    )
    meta = sub.add_parser(
        "train-meta",
        help="Train bộ lọc chất lượng setup ở chế độ candidate-only",
    )
    meta.add_argument(
        "--force", action="store_true",
        help="Cho phép kiểm tra pipeline từ 80 filled outcome; không dùng để kết luận edge",
    )
    sub.add_parser("meta-status", help="Kiểm tra độ sẵn sàng của dataset meta-label")
    economic = sub.add_parser(
        "train-economic",
        help="Train xác suất và payoff theo setup; chỉ promote vào shadow",
    )
    economic.add_argument(
        "--force", action="store_true",
        help="Cho phép kiểm tra pipeline từ 80 terminal/40 filled outcomes",
    )
    economic.add_argument(
        "--candidate-only", action="store_true",
        help="Chỉ lưu candidate, không cập nhật model shadow đang quan sát",
    )
    sub.add_parser(
        "economic-status",
        help="Kiểm tra dataset và active economic shadow model",
    )
    sub.add_parser(
        "backtest-economic",
        help="Replay holdout của active economic shadow; tách paper/proxy và payoff baseline",
    )
    sub.add_parser(
        "paper-update",
        help="Cập nhật thủ công mọi paper trade từ nến đã đóng trong DB",
    )
    sub.add_parser(
        "paper-status",
        help="Thống kê setup, fill, TP, SL và hiệu quả LONG/SHORT",
    )
    paper_trades = sub.add_parser(
        "paper-trades",
        help="Liệt kê paper trade gần nhất và trạng thái vòng đời",
    )
    paper_trades.add_argument("--status", help="Ví dụ WAIT_ENTRY, OPEN, TP1, SL")
    paper_trades.add_argument("--side", choices=("LONG", "SHORT"))
    paper_trades.add_argument("--limit", type=int, default=50)
    paper_events = sub.add_parser(
        "paper-events",
        help="Xem timeline sự kiện của một paper_trade_id",
    )
    paper_events.add_argument("paper_trade_id")
    paper_board = sub.add_parser(
        "paper-board",
        help="Bảng dễ đọc: setup chờ entry và vị thế LONG/SHORT đang mở",
    )
    paper_board.add_argument(
        "--waiting-limit", type=int, default=PAPER_TRACKER.board_waiting_limit
    )
    paper_board.add_argument(
        "--position-limit", type=int, default=PAPER_TRACKER.board_position_limit,
        help="Số vị thế tối đa hiển thị cho mỗi phía LONG và SHORT",
    )
    paper_board.add_argument(
        "--watch", action="store_true",
        help="Giữ một terminal riêng và tự refresh từ DB",
    )
    paper_board.add_argument(
        "--interval-seconds", type=float, default=5.0,
        help="Chu kỳ refresh khi dùng --watch (mặc định 5 giây)",
    )
    sub.add_parser(
        "paper-account",
        help="Tổng tài sản giả định: balance, equity, margin và PnL USDT",
    )
    account_history = sub.add_parser(
        "paper-account-history",
        help="Lịch sử PnL USDT của các paper position đã đóng",
    )
    account_history.add_argument("--limit", type=int, default=50)
    training_jobs = sub.add_parser(
        "training-jobs",
        help="Xem lịch và nhật ký daily learning/backtest gần nhất",
    )
    training_jobs.add_argument("--limit", type=int, default=20)
    sub.add_parser("status", help="Thống kê dataset/model registry")
    overview = sub.add_parser("overview", help="Bảng tổng quan 10 status; không chạy research/worker")
    overview.add_argument("--json", action="store_true", help="Xuất các dòng tổng quan dạng JSON")
    lifecycle = sub.add_parser("lab-lifecycle", help="Đọc/ghi quyết định review vòng đời lab; không chạy nghiên cứu")
    from learning.labs.lifecycle import LABS, STATUSES
    lifecycle.add_argument("--lab", choices=LABS, required=True)
    lifecycle.add_argument("--scope", required=True, help="Dùng lifecycle.scope từ report tương ứng")
    lifecycle.add_argument("--set-status", choices=STATUSES)
    lifecycle.add_argument("--reason")
    lifecycle.add_argument("--evidence-ref", action="append", default=[])
    lifecycle.add_argument("--expected-revision", type=int)
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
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
        from learning.overview import collect_overview, render_overview
        rows = collect_overview(store)
        if args.json:
            _print({"rows": rows})
        else:
            print(render_overview(rows))
    elif args.command == 'macro-correlation-collect':
        from market.macro_correlation import MacroCorrelation
        _print(asyncio.run(MacroCorrelation(store).collect()))
    elif args.command == 'dvol-collect':
        from market.deribit_dvol import DeribitDvol
        _print(asyncio.run(DeribitDvol(store).collect()))
    elif args.command == 'dvol-status':
        from market.deribit_dvol import DeribitDvol
        _print(DeribitDvol(store,args.exchange).status(as_of_ms=args.as_of_ms))
    elif args.command == 'macro-correlation-import':
        from pathlib import Path
        from market.macro_correlation import MacroCorrelation, parse_daily_csv
        path = Path(args.csv)
        if path.stat().st_size>4_000_000:
            parser.error('CSV tối đa 4MB')
        source = {'provider':'user_csv','reference_url':args.source_url,
                  'instrument':args.instrument,'asset':args.asset}
        _print(MacroCorrelation(store).ingest(args.asset,parse_daily_csv(path.read_text(encoding='utf-8-sig')),source=source))
    elif args.command == 'macro-correlation-status':
        from market.macro_correlation import MacroCorrelation
        macro = MacroCorrelation(store,args.exchange)
        _print(macro.status() if args.latest else macro.run(
            coins=None if args.symbols is None else tuple(s.strip().upper() for s in args.symbols.split(',') if s.strip()),
            as_of_ms=args.as_of_ms))
    elif args.command == 'tp1-odds-run':
        from learning.tp1_odds import Tp1OddsWatch
        _print(Tp1OddsWatch(store).run(as_of_ms=args.as_of_ms, limit=args.limit))
    elif args.command == 'tp1-odds-status':
        from learning.tp1_odds import Tp1OddsWatch
        _print(Tp1OddsWatch(store).status())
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
        from learning.tracking.recovery import PaperRecovery, recovery_status
        from learning.paper_trade_tracker import PaperTradeTracker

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
    elif args.command.startswith("forward-trial-"):
        from learning.forward_trial import ForwardTrial, trial_status

        if args.command == "forward-trial-status":
            _print(trial_status(store, LEARNING.strategy_version, TRADE_LIFECYCLE.policy_version, ECONOMIC_LEARNING.target_version))
        else:
            trial = ForwardTrial(store)
            try:
                result = (trial.start(args.run_id) if args.command == "forward-trial-start"
                    else trial.stop(args.reason) if args.command == "forward-trial-stop" else trial.evaluate())
            except (ValueError, OSError) as exc:
                parser.error(str(exc))
            _print(result)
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
    elif args.command == "train":
        from learning.trainer import AdaptiveTrainer

        _print(AdaptiveTrainer(store).train(force=args.force, promote=not args.candidate_only))
    elif args.command == "trend-research":
        from datetime import date, datetime, timezone
        from pathlib import Path

        from learning.sources.binance_vision import contract_symbol
        from learning.research.rule_portfolio import Costs, load_panel
        from learning.research.trend_research import evaluate_trend_rules, render_markdown as render_trend

        def _day_ms(text: str) -> int:
            try:
                day = date.fromisoformat(text)
            except ValueError:
                parser.error(f"Ngày không hợp lệ: {text!r}, ví dụ 2024-01-01")
            return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)

        symbols = [contract_symbol(_canonical_symbol(item)) for item in _csv(args.symbols)]
        close, funding = load_panel(store, EXCHANGE.exchange_id, symbols, "1d")
        if close.empty:
            parser.error("Không có nến 1d cho các symbol này; chạy collect-vision --timeframes 1d trước")
        from learning.research.trend_research import load_dollar_volume, point_in_time_universe, tradable_panel

        volume = load_dollar_volume(store, EXCHANGE.exchange_id, list(close.columns), "1d")
        close = tradable_panel(close, funding, volume)
        universe = None
        if args.universe_top > 0:
            universe = point_in_time_universe(close, volume, top=args.universe_top)
        try:
            end_ms = research_end_ms(args.end, 86_400_000)
        except ValueError:
            parser.error(f"--end phải là ngày ISO, ví dụ 2026-11-29, không phải {args.end!r}")
        report = evaluate_trend_rules(
            close, funding, split_ms=_day_ms(args.split),
            measure_from_ms=_day_ms(args.measure_from) if args.measure_from else None,
            costs=Costs(LEARNING.fee_bps_per_side, LEARNING.slippage_bps_per_side),
            prior_trials=args.prior_trials, universe=universe,
            end_ms=end_ms, end_stated=args.end is not None,
        )
        if args.json_path:
            Path(args.json_path).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        markdown = render_trend(report)
        if args.markdown_path:
            Path(args.markdown_path).write_text(markdown, encoding="utf-8")
        print(markdown)
    elif args.command == "rule-research":
        from datetime import date, datetime, timezone
        from pathlib import Path

        from learning.sources.binance_vision import contract_symbol
        from learning.data_quality import timeframe_to_milliseconds
        from learning.research.rule_portfolio import Costs, evaluate_rules, load_panel, render_markdown

        try:
            split_day = date.fromisoformat(args.split)
        except ValueError:
            parser.error("--split phải là ngày ISO, ví dụ 2026-01-01")
        symbols = [contract_symbol(_canonical_symbol(item)) for item in _csv(args.symbols)]
        close, funding = load_panel(store, EXCHANGE.exchange_id, symbols, args.timeframe)
        if close.empty:
            parser.error("Không có nến cho các symbol này; chạy collect hoặc collect-vision trước")
        split_ms = int(datetime(split_day.year, split_day.month, split_day.day,
                                tzinfo=timezone.utc).timestamp() * 1000)
        bar_ms = timeframe_to_milliseconds(args.timeframe)
        try:
            end_ms = research_end_ms(args.end, bar_ms)
        except ValueError:
            parser.error(f"--end phải là ngày ISO, ví dụ 2026-11-29, không phải {args.end!r}")
        report = evaluate_rules(
            close, funding, split_ms=split_ms, bar_ms=bar_ms,
            costs=Costs(LEARNING.fee_bps_per_side, LEARNING.slippage_bps_per_side),
            end_ms=end_ms, end_stated=args.end is not None,
        )
        if args.json_path:
            Path(args.json_path).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        markdown = render_markdown(report)
        if args.markdown_path:
            Path(args.markdown_path).write_text(markdown, encoding="utf-8")
        print(markdown)
    elif args.command == "rule-paper":
        from datetime import date, datetime, timezone
        from pathlib import Path

        from learning.sources.binance_vision import contract_symbol
        from learning.data_quality import timeframe_to_milliseconds
        from learning.research.rule_paper import (
            RulePaperTrial, TrialSpec, backtest_reference, existing_start_ms, first_decision_ms,
            render_paper_markdown,
        )
        from learning.research.rule_portfolio import Costs, load_panel, rule_weights, simulate

        def day_ms(text):
            day = date.fromisoformat(text) if text else datetime.now(timezone.utc).date()
            return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)

        try:
            params = {key: int(value) for key, value in (item.split("=", 1) for item in args.param)}
            reference_ms = day_ms(args.reference_start)
            start_ms = day_ms(args.start) if args.start else (existing_start_ms(store, args.trial_id) or day_ms(None))
        except ValueError:
            parser.error("--param phải dạng tên=số nguyên; --start/--reference-start là ngày ISO")
        symbols = [contract_symbol(_canonical_symbol(item)) for item in _csv(args.symbols)]
        costs = Costs(LEARNING.fee_bps_per_side, LEARNING.slippage_bps_per_side)
        try:
            trial = RulePaperTrial(store, TrialSpec(args.trial_id, args.rule, params, symbols, "1d", start_ms),
                                   exchange=EXCHANGE.exchange_id, costs=costs)
        except ValueError as exc:  # settings changed, or a v1 trial: never continue it silently
            parser.error(str(exc))
        if args.action == "step":
            _print(trial.step())
        else:
            close, funding = load_panel(store, EXCHANGE.exchange_id, symbols, "1d")
            reference = {}
            if not close.empty:
                result = simulate(rule_weights(args.rule, params, close, funding), close, funding, costs)
                # The backtest reference stops where the forward trial starts: only rows
                # whose outcome was known before the first forward decision.
                forward_start = (first_decision_ms(store, args.trial_id)
                                 or existing_start_ms(store, args.trial_id) or start_ms)
                reference = backtest_reference(result, close.index, reference_start_ms=reference_ms,
                                               forward_start_ms=forward_start)
            report = trial.report(reference)
            if args.json_path:
                Path(args.json_path).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
            markdown = render_paper_markdown(report)
            if args.markdown_path:
                Path(args.markdown_path).write_text(markdown, encoding="utf-8")
            print(markdown)
    elif args.command == "research-report":
        from pathlib import Path

        from learning.research.report import GoNoGoCriteria, build_research_report, render_markdown

        if args.min_holdout_trades < 1:
            parser.error("--min-holdout-positions phải >= 1")
        criteria = GoNoGoCriteria(
            min_holdout_positions=args.min_holdout_trades,
            min_auc=LEARNING.min_candidate_auc,
        )
        report = build_research_report(store, LEARNING.strategy_version, criteria)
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
        from learning.paper_trade_tracker import PaperTradeTracker

        tracker = PaperTradeTracker(store, PAPER_TRACKER)
        if args.command == "paper-update":
            _print({"update": tracker.update_active(), "status": tracker.status()})
        elif args.command == "paper-status":
            _print(tracker.status())
        elif args.command == "paper-trades":
            if args.limit < 1:
                parser.error("--limit phải >= 1")
            trades = tracker.list_trades(
                status=args.status, side=args.side, limit=args.limit
            )
            _print({
                "count": len(trades),
                "trades": trades,
            })
        elif args.command == "paper-events":
            _print({
                "paper_trade_id": args.paper_trade_id,
                "events": tracker.events(args.paper_trade_id),
            })
        elif args.command == "paper-account":
            tracker.portfolio.sync()
            payload = tracker.portfolio.snapshot()
            payload.pop("positions_by_trade_id", None)
            _print(payload)
        elif args.command == "paper-account-history":
            if args.limit < 1:
                parser.error("--limit phải >= 1")
            tracker.portfolio.sync()
            history = tracker.portfolio.history(args.limit)
            _print({"count": len(history), "trades": history})
        else:
            from learning.tracking.dashboard import format_paper_board_lines

            if args.waiting_limit < 1 or args.position_limit < 1:
                parser.error("--waiting-limit và --position-limit phải >= 1")
            if args.interval_seconds < 1:
                parser.error("--interval-seconds phải >= 1")
            try:
                while True:
                    board = tracker.active_board(
                        waiting_limit=args.waiting_limit,
                        position_limit=args.position_limit,
                    )
                    if args.watch:
                        # ANSI clear + cursor home hoạt động trong VS Code
                        # PowerShell/Windows Terminal, không sinh log lặp.
                        print("\033[2J\033[H", end="")
                    print("\n".join(format_paper_board_lines(board)), flush=True)
                    if not args.watch:
                        break
                    time.sleep(args.interval_seconds)
            except KeyboardInterrupt:
                print("\nĐã dừng Paper Position Board.")
    elif args.command == "training-jobs":
        from learning.training.jobs import training_schedule_snapshot

        if args.limit < 1:
            parser.error("--limit phải >= 1")
        schedule = training_schedule_snapshot(store, LEARNING)
        schedule.pop("latest_job", None)
        _print({
            "schedule": schedule,
            "jobs": store.list_training_jobs(args.limit),
        })
    elif args.command == "status":
        from learning.economic_learning import EconomicSetupTrainer
        from learning.paper_trade_tracker import PaperTradeTracker

        payload = store.status()
        payload["series"] = store.list_series()
        payload["funding_series"] = store.list_funding_series()
        payload["paper_tracker"] = PaperTradeTracker(store, PAPER_TRACKER).status()
        payload["economic_shadow"] = EconomicSetupTrainer(store).status()
        payload["entry_policy_lab"] = load_latest_entry_policy_lab(
            store, LEARNING.strategy_version
        )
        from learning.training.outcome_factory import OutcomeFactory

        payload["outcome_factory"] = OutcomeFactory(store).status()
        from learning.evaluation.regime import load_latest_regime_evaluation

        payload["regime_evaluation"] = load_latest_regime_evaluation(
            store, LEARNING.strategy_version
        )

        # Mục 2.2 (Phase 2): trước đây phải nhớ chạy RIÊNG 10+ lệnh *-status
        # khác nhau mới thấy hết bức tranh. Gộp thêm vào đây - gọi lại ĐÚNG
        # hàm/method mà lệnh *-status tương ứng đã dùng (xem chỗ dispatch
        # phía trên), không viết logic tổng hợp mới. Mỗi mục tự cô lập lỗi
        # (try/except) để một bảng con lỗi (vd DB mới chưa có dữ liệu cho
        # tính năng đó) không làm hỏng toàn bộ `status` - đúng tinh thần
        # "1 symbol lỗi không crash cả chu kỳ" áp dụng cho chính CLI này.
        def _safe(section: str, fn) -> None:
            try:
                payload[section] = fn()
            except Exception as exc:  # noqa: BLE001
                payload[section] = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}

        from learning.evaluation.feedback import load_latest_feedback

        feedback_report = load_latest_feedback(store, LEARNING.strategy_version) or {
            "status": "not_run"
        }
        payload["feedback"] = feedback_report
        payload["active_learning"] = feedback_report.get("active_learning") or {
            "status": "not_run"
        }

        from learning.economics.drift import load_latest_drift

        _safe(
            "drift",
            lambda: load_latest_drift(store, LEARNING.strategy_version)
            or {"status": "not_run"},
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
            lambda: load_efficacy_report(
                store,
                LEARNING.strategy_version,
                TRADE_LIFECYCLE.policy_version,
                ECONOMIC_LEARNING.target_version,
                history=False,
            )
            or {"status": "not_run"},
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
            lambda: load_latest_execution_lab(store, LEARNING.strategy_version)
            or {"status": "not_run"},
        )

        from learning.training.meta_label import MetaLabelTrainer

        _safe("meta_label", lambda: MetaLabelTrainer(store).status())

        from learning.tp1_odds import Tp1OddsWatch

        _safe("tp1_odds", lambda: Tp1OddsWatch(store).status())

        _print(payload)


if __name__ == "__main__":
    main()
