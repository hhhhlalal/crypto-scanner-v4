"""Argument definitions and defaults for learning_cli.py."""

from __future__ import annotations

import argparse

from app_version import APP_VERSION
from config import (
    EXECUTION_LAB,
    OUTCOME_FACTORY,
    PAPER_TRACKER,
    REGIME_EVALUATION,
    TIMEFRAMES,
    TRADE_LIFECYCLE,
)


def build_parser(*, settings, exchange_config) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Crypto Scanner Learning & Backtest")
    parser.add_argument("--version", action="version", version=APP_VERSION)
    sub = parser.add_subparsers(dest="command", required=True)

    _add_archive(sub, settings)
    _add_observations(sub, exchange_config)
    _add_collection(sub, settings, exchange_config)
    _add_evaluation(sub)
    _add_governance(sub)
    _add_research(sub)
    _add_training_labs(sub)
    _add_paper(sub)
    _add_status(sub)
    return parser


def _add_archive(sub, settings) -> None:
    for name in ("archive-data", "verify-archive", "archive-prune"):
        archive = sub.add_parser(name, help="Snapshot/verify SQLite trước khi dọn raw history")
        archive.add_argument("--db", default=settings.database_path)
        archive.add_argument(
            "--directory", required=True, help="Archive root, hoặc session directory cho verify-archive"
        )
        if name == "archive-prune":
            archive.add_argument("--days", type=int, default=30)

    confluence = sub.add_parser(
        "confluence-audit", help="Đối chiếu grade cũ/nhóm trên bars đã lưu, chỉ đọc DB"
    )
    confluence.add_argument("--db", default=settings.database_path)
    confluence.add_argument(
        "--exchange", help="Giới hạn một exchange; mặc định đối chiếu riêng từng exchange"
    )
    confluence.add_argument(
        "--symbols", help="Danh sách symbol cách nhau bằng dấu phẩy; mặc định dùng các series đủ dữ liệu"
    )
    confluence.add_argument(
        "--max-samples", type=int, default=240, help="Ngân sách tổng snapshot, tối đa 2000"
    )
    confluence.add_argument("--stride", type=int, default=4, help="Bước lấy mẫu theo số nến label timeframe")
    confluence.add_argument("--as-of-ms", type=int, help="Chỉ dùng nến đã đóng tới epoch-ms này")
    confluence.add_argument("--output", help="Lưu JSON UTF-8 để review; không ghi báo cáo vào DB")
    rr_audit = sub.add_parser(
        "rr-audit",
        help="R:R thực tế của lệnh paper đã đóng: lệnh thắng/thua, R mất ở entry, cách thoát và phí; chỉ đọc DB",
    )
    rr_audit.add_argument("--db", default=settings.database_path)
    period = rr_audit.add_mutually_exclusive_group()
    period.add_argument("--split-at-ms", type=int, help="So hai giai đoạn theo thời điểm tín hiệu (epoch ms)")
    period.add_argument("--since-days", type=float, help="Chỉ tính lệnh đóng trong N ngày gần nhất")
    rr_audit.add_argument("--account-id", help="Tài khoản paper cho phần USDT; mặc định mọi tài khoản")
    rr_audit.add_argument("--output", help="Lưu JSON UTF-8; không ghi vào DB")
    focus = sub.add_parser(
        "target-focus",
        help="Xếp hạng coin, chiều lệnh, chế độ thị trường theo R ròng mỗi tín hiệu (co rút mẫu nhỏ, FDR); chỉ đọc DB",
    )
    focus.add_argument("--db", default=settings.database_path)
    focus.add_argument("--since-days", type=float, help="Chỉ tính tín hiệu trong N ngày gần nhất")
    focus.add_argument("--min-signals", type=int, default=30, help="Số tín hiệu tối thiểu mỗi nhóm")
    focus.add_argument("--min-days", type=int, default=5, help="Số ngày UTC tối thiểu mỗi nhóm")
    focus.add_argument("--fdr", type=float, default=0.10, help="Tỉ lệ phát hiện sai tối đa (Benjamini-Hochberg)")
    focus.add_argument("--summary", action="store_true", help="Chỉ in danh sách focus/avoid, bỏ chi tiết từng nhóm")
    focus.add_argument("--output", help="Lưu JSON UTF-8; không ghi vào DB")
    replay = sub.add_parser(
        "rr-guard-replay",
        help="Phát lại tín hiệu đã ghi trên nến của chúng: policy lúc đăng ký so với cổng R:R ròng + chốt toàn bộ tại TP; chỉ đọc DB",
    )
    replay.add_argument("--db", default=settings.database_path)
    replay.add_argument("--since-days", type=float, help="Chỉ phát lại tín hiệu trong N ngày gần nhất")
    replay.add_argument("--limit", type=int, help="Giới hạn số tín hiệu, cũ nhất trước")
    replay.add_argument("--output", help="Lưu JSON UTF-8; không ghi vào DB")


def _add_observations(sub, exchange_config) -> None:
    sub.add_parser("macro-correlation-collect", help="Tải daily macro keyless; chỉ lưu dữ liệu quan sát")
    macro_import = sub.add_parser("macro-correlation-import", help="Nhập CSV Date,Close có nguồn gốc rõ ràng")
    macro_import.add_argument("--asset", choices=("XAUUSD", "WTI", "DXY"), required=True)
    macro_import.add_argument("--csv", required=True)
    macro_import.add_argument(
        "--source-url", required=True, help="URL mô tả nguồn của file, không tự tải URL này"
    )
    macro_import.add_argument(
        "--instrument", required=True, help="Mô tả chính xác spot/index/futures và đơn vị"
    )
    macro = sub.add_parser(
        "macro-correlation-status", help="Rolling macro 30/90 ngày và độ ổn định; shadow-only"
    )
    macro.add_argument("--latest", action="store_true", help="Chỉ xem báo cáo đã lưu")
    macro.add_argument("--symbols", help="Mặc định dùng MACRO_CORRELATION_COINS")
    macro.add_argument("--exchange", default=exchange_config.exchange_id)
    macro.add_argument("--as-of-ms", type=int, help="Chỉ dùng vintage đã biết tại thời điểm này")
    sub.add_parser("dvol-collect", help="Tải Deribit DVOL BTC/ETH công khai, không cần khoá; chỉ quan sát")
    dvol = sub.add_parser(
        "dvol-status",
        help="DVOL mới nhất, đổi 24h, z-score và chênh lệch với biến động thực; không dùng để chấm điểm",
    )
    dvol.add_argument("--exchange", default=exchange_config.exchange_id)
    dvol.add_argument("--as-of-ms", type=int, help="Chỉ dùng nến DVOL đã đóng tại thời điểm này")
    for name in ("scalp-research", "scalp-research-status", "scalp-forward-start", "scalp-forward-report"):
        scalp_lab = sub.add_parser(
            name, help="P5: fixed scalp hypotheses, locked holdout and prospective paper filters"
        )
        if name == "scalp-research":
            scalp_lab.add_argument(
                "--new-window",
                action="store_true",
                help="Chỉ dùng dữ liệu mới sau cửa sổ nghiên cứu/forward trước",
            )
    session_lab = sub.add_parser(
        "session-breakout-lab", help="Lab ORB/Fibonacci offline, research/holdout có khóa"
    )
    session_lab.add_argument("--latest", action="store_true")
    session_lab.add_argument(
        "--source", choices=("historical_proxy", "paper_plans"), default="historical_proxy"
    )
    odds = sub.add_parser(
        "tp1-odds-run",
        help="Ước lượng bootstrap xác suất chạm TP1 trước SL cho paper plan; chỉ ghi log, không dùng để chấm điểm",
    )
    odds.add_argument("--as-of-ms", type=int, help="Chỉ chấm plan có signal trước thời điểm này")
    odds.add_argument("--limit", type=int, default=500)
    sub.add_parser("tp1-odds-status", help="Số plan đã chấm và kiểm tra calibration với kết quả paper thật")


def _add_collection(sub, settings, exchange_config) -> None:
    collect = sub.add_parser("collect", help="Backfill OHLCV lịch sử vào SQLite")
    collect.add_argument("--symbols", help="Danh sách cố định: BTC/USDT,ETH/USDT")
    collect.add_argument(
        "--top-liquid",
        type=int,
        default=0,
        help="Tự chọn thêm N cặp USDT xếp đầu theo quote volume 24h",
    )
    collect.add_argument(
        "--new-only",
        action="store_true",
        help="Với danh sách động, bỏ coin đã phủ đủ range/timeframe trong DB",
    )
    collect.add_argument(
        "--exclude-symbols",
        default="",
        help="Danh sách loại bỏ tuyệt đối, ví dụ BTC/USDT,ETH/USDT",
    )
    collect.add_argument(
        "--min-quote-volume",
        type=float,
        help="Ngưỡng thanh khoản 24h USDT; mặc định lấy từ .env",
    )
    collect.add_argument("--timeframes", default=",".join(TIMEFRAMES.timeframes))
    collect.add_argument("--since", required=True, help="ISO date, ví dụ 2025-01-01")
    collect.add_argument("--until", help="ISO date; bỏ trống = hiện tại")
    collect.add_argument(
        "--no-funding",
        action="store_true",
        help="Chỉ tải OHLCV; mặc định collect tải thêm funding settlement",
    )
    collect.add_argument(
        "--mark-price",
        action="store_true",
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
        "--metrics",
        action="store_true",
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
    bootstrap.add_argument("--label-timeframe", default=settings.label_timeframe)
    bootstrap.add_argument("--exchange", default=exchange_config.exchange_id)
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
    replay.add_argument("--horizon-bars", type=int, default=settings.label_horizon_bars)
    replay.add_argument("--source", help="Chỉ replay sample của provenance này")
    replay.add_argument("--limit", type=int, help="Giới hạn số plan cần compute")


def _add_evaluation(sub) -> None:
    factory = sub.add_parser(
        "outcome-factory",
        help="Sinh outcome OHLCV proxy theo batch/cursor; research-only",
    )
    factory.add_argument("--max-symbols", type=int, default=OUTCOME_FACTORY.max_symbols_per_run)
    factory.add_argument("--samples-per-symbol", type=int, default=OUTCOME_FACTORY.samples_per_symbol)
    factory.add_argument("--max-runtime-seconds", type=int, default=OUTCOME_FACTORY.max_runtime_seconds)
    sub.add_parser(
        "outcome-factory-status",
        help="Xem tiến độ Outcome Factory mà không chạy replay",
    )
    regime = sub.add_parser(
        "regime-evaluation",
        help=("Đánh giá outcome theo trend/volatility tại signal-time; paper và historical luôn tách riêng"),
    )
    regime.add_argument(
        "--latest",
        action="store_true",
        help="Chỉ đọc báo cáo gần nhất, không chạy đánh giá mới",
    )
    regime.add_argument("--source", choices=("all", "paper", "historical"), default="all")
    regime.add_argument(
        "--limit",
        type=int,
        default=REGIME_EVALUATION.max_outcomes_per_source,
        help="Hard limit outcome cho mỗi nguồn",
    )
    regime.add_argument(
        "--no-backfill",
        action="store_true",
        help="Không ghi tag còn thiếu; report vẫn reconstruct từ feature snapshot",
    )


def _add_governance(sub) -> None:
    sub.add_parser("feedback-update", help="Resolve một batch nhãn đã quan sát và cập nhật báo cáo Alpha.13")
    sub.add_parser("feedback-status", help="Đọc báo cáo feedback đã cache; không chạy worker")
    sub.add_parser("economic-forward-report", help="Chấm dự báo đã ghi trước outcome; không backfill dự báo")
    sub.add_parser(
        "drift-report", help="Alpha.15: cập nhật drift cùng model bằng paper đã trưởng thành; không train"
    )
    sub.add_parser("drift-status", help="Đọc báo cáo drift đã cache và trạng thái refresh")
    sub.add_parser(
        "active-learning-report", help="Alpha.16: báo cáo chọn mẫu shadow và sử dụng nhãn train; không train"
    )
    sub.add_parser("active-learning-status", help="Đọc báo cáo active learning đã cache")
    sub.add_parser(
        "learning-efficacy-report",
        help="Alpha.17: đọc so sánh hiệu quả học và tối đa 20 lần train; không train lại",
    )
    sub.add_parser("learning-efficacy-status", help="Đọc kết quả so sánh hiệu quả học gần nhất")
    sub.add_parser(
        "adaptive-cycle", help="P6: bounded daily challenger fit or advance managed trial (opt-in)"
    )
    sub.add_parser("adaptive-status", help="P6: latest daily cycle; no fit or promotion")
    managed = sub.add_parser(
        "model-governance-start",
        help="Alpha.19: thử candidate với incumbent, tự quản lý shadow sau khi đủ gate",
    )
    managed.add_argument("--run-id", required=True)
    sub.add_parser("model-governance-status", help="Đọc trạng thái model và các gate đang chặn")
    sub.add_parser(
        "model-governance-check",
        help="Đánh giá gate và thực hiện promotion/rollback shadow khi đủ bằng chứng",
    )
    for name in ("model-governance-stop", "model-governance-rollback"):
        managed = sub.add_parser(name)
        managed.add_argument("--reason", required=True)
    trial = sub.add_parser(
        "forward-trial-start", help="Alpha.18: đóng băng cặp model Alpha.17 để ghi dự báo paper mới"
    )
    trial.add_argument("--run-id", required=True)
    sub.add_parser("forward-trial-status", help="Chỉ đọc trạng thái và báo cáo thử nghiệm đã cache")
    sub.add_parser("forward-trial-report", help="Chấm thử nghiệm trên cohort cố định; không train/thay model")
    stop = sub.add_parser("forward-trial-stop", help="Dừng thử nghiệm, giữ toàn bộ audit")
    stop.add_argument("--reason", required=True)
    sub.add_parser("paper-repair", help="Bù một batch nến thiếu cho lệnh active qua API chỉ đọc")
    sub.add_parser("paper-repair-status", help="Đọc tình trạng và lần thử bù nến gần nhất")
    execution = sub.add_parser(
        "execution-lab", help="Replay execution paper: latency, spread, depth, gap-stop"
    )
    execution.add_argument("--latest", action="store_true")
    execution.add_argument("--limit", type=int, default=EXECUTION_LAB.max_plans)
    sub.add_parser("policy-status", help="Xem champion/challenger trong registry shadow")
    sub.add_parser("policy-evaluate", help="Đánh giá cặp outcome forward mới và tự rollback khi suy giảm")
    register = sub.add_parser(
        "policy-register", help="Đăng ký một candidate cố định để bắt đầu forward shadow"
    )
    register.add_argument("--lab", choices=("entry", "exit"), required=True)
    register.add_argument(
        "--candidate", required=True, help="Tên candidate từ entry-policy-lab hoặc policy-lab"
    )
    promote = sub.add_parser("policy-promote", help="Chuyển stage sau khi vượt toàn bộ gate; không có force")
    promote.add_argument("--stage", choices=("canary", "champion", "complete"), required=True)
    rollback = sub.add_parser("policy-rollback", help="Rollback registry shadow, giữ lịch sử và vị thế paper")
    rollback.add_argument("--reason", required=True)


def _add_research(sub) -> None:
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
        "--min-holdout-positions",
        "--min-holdout-trades",
        dest="min_holdout_trades",
        type=int,
        default=100,
        help="Số vị thế được cấp vốn tối thiểu trên tập cuối (không phải số tín hiệu)",
    )
    research.add_argument(
        "--fail-on-no-go",
        action="store_true",
        help="Thoát mã 2 khi verdict không phải GO (cho cron/CI)",
    )
    rules = sub.add_parser(
        "rule-research",
        help="Kiểm tra ngoài mẫu các quy tắc danh mục đơn giản (momentum, funding carry); không đặt lệnh",
    )
    rules.add_argument("--symbols", required=True, help="Danh sách cố định: BTC/USDT,ETH/USDT")
    rules.add_argument("--timeframe", default="1d", choices=["4h", "1d"])
    rules.add_argument(
        "--split", required=True, help="Ngày ISO bắt đầu giai đoạn ngoài mẫu, ví dụ 2026-01-01"
    )
    rules.add_argument(
        "--end",
        default=None,
        help="Ngày ISO của nến cuối cần đo (gồm các nến mở trong ngày đó, UTC). Bỏ trống = tới nến đã đóng gần nhất; "
        "khi đó đuôi chưa có funding hay nến thiếu sẽ chặn GO và báo mốc --end nên dùng",
    )
    rules.add_argument("--json", dest="json_path")
    rules.add_argument("--markdown", dest="markdown_path")
    paper_rule = sub.add_parser(
        "rule-paper",
        help="Paper trial chạy tới trước cho một quy tắc danh mục cố định; không đặt lệnh, không cần API key",
    )
    paper_rule.add_argument("action", choices=["step", "report"])
    paper_rule.add_argument(
        "--trial-id", required=True, help="Tên cố định cho lần chạy thử, ví dụ tsmom20-2026-12"
    )
    paper_rule.add_argument("--symbols", required=True)
    paper_rule.add_argument("--rule", default="tsmom", choices=["tsmom", "xsmom", "xsrev", "carry"])
    paper_rule.add_argument("--param", action="append", default=[], help="Ví dụ --param lookback=20")
    paper_rule.add_argument("--start", help="Ngày ISO bắt đầu tính; bỏ trống = hôm nay (UTC)")
    paper_rule.add_argument(
        "--reference-start", default="2026-01-01", help="Đầu giai đoạn backtest dùng để so sánh trong báo cáo"
    )
    paper_rule.add_argument("--json", dest="json_path")
    paper_rule.add_argument("--markdown", dest="markdown_path")
    trend = sub.add_parser(
        "trend-research",
        help="Kiểm tra ngoài mẫu trend Donchian có quản lý biến động, TSMOM và carry có vùng giữ; không đặt lệnh",
    )
    trend.add_argument("--symbols", required=True, help="Danh sách cố định: BTC/USDT,ETH/USDT")
    trend.add_argument("--split", required=True, help="Ngày ISO bắt đầu ngoài mẫu, ví dụ 2024-01-01")
    trend.add_argument(
        "--end",
        default=None,
        help="Ngày ISO của nến cuối cần đo (gồm các nến mở trong ngày đó, UTC). Bỏ trống = tới nến đã đóng gần nhất; "
        "khi đó đuôi chưa có funding hay nến thiếu sẽ chặn GO và báo mốc --end nên dùng",
    )
    trend.add_argument(
        "--measure-from",
        default=None,
        help="Ngày ISO bắt đầu đo trong mẫu (nến trước đó chỉ để khởi động chỉ báo)",
    )
    trend.add_argument(
        "--prior-trials",
        type=int,
        default=25,
        help="Số phép thử đã chạy trước trên cùng dữ liệu, tính vào deflated Sharpe",
    )
    trend.add_argument(
        "--universe-top",
        type=int,
        default=0,
        help="Nếu > 0: mỗi tháng chỉ giữ N coin có volume trung vị 30 ngày cao nhất trong danh sách "
        "(tính tại thời điểm đó, giảm sai lệch sống sót)",
    )
    trend.add_argument("--json", dest="json_path")
    trend.add_argument("--markdown", dest="markdown_path")


def _add_training_labs(sub) -> None:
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
    outcomes.add_argument("--policy-version", default=TRADE_LIFECYCLE.policy_version)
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
        "--force",
        action="store_true",
        help="Cho phép kiểm tra pipeline từ 80 filled outcome; không dùng để kết luận edge",
    )
    sub.add_parser("meta-status", help="Kiểm tra độ sẵn sàng của dataset meta-label")
    economic = sub.add_parser(
        "train-economic",
        help="Train xác suất và payoff theo setup; chỉ promote vào shadow",
    )
    economic.add_argument(
        "--force",
        action="store_true",
        help="Cho phép kiểm tra pipeline từ 80 terminal/40 filled outcomes",
    )
    economic.add_argument(
        "--candidate-only",
        action="store_true",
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


def _add_paper(sub) -> None:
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
    paper_board.add_argument("--waiting-limit", type=int, default=PAPER_TRACKER.board_waiting_limit)
    paper_board.add_argument(
        "--position-limit",
        type=int,
        default=PAPER_TRACKER.board_position_limit,
        help="Số vị thế tối đa hiển thị cho mỗi phía LONG và SHORT",
    )
    paper_board.add_argument(
        "--watch",
        action="store_true",
        help="Giữ một terminal riêng và tự refresh từ DB",
    )
    paper_board.add_argument(
        "--interval-seconds",
        type=float,
        default=5.0,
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


def _add_status(sub) -> None:
    training_jobs = sub.add_parser(
        "training-jobs",
        help="Xem lịch và nhật ký daily learning/backtest gần nhất",
    )
    training_jobs.add_argument("--limit", type=int, default=20)
    sub.add_parser("status", help="Thống kê dataset/model registry")
    overview = sub.add_parser("overview", help="Bảng tổng quan 10 status; không chạy research/worker")
    overview.add_argument("--json", action="store_true", help="Xuất các dòng tổng quan dạng JSON")
    lifecycle = sub.add_parser(
        "lab-lifecycle", help="Đọc/ghi quyết định review vòng đời lab; không chạy nghiên cứu"
    )
    from learning.labs.lifecycle import LABS, STATUSES

    lifecycle.add_argument("--lab", choices=LABS, required=True)
    lifecycle.add_argument("--scope", required=True, help="Dùng lifecycle.scope từ report tương ứng")
    lifecycle.add_argument("--set-status", choices=STATUSES)
    lifecycle.add_argument("--reason")
    lifecycle.add_argument("--evidence-ref", action="append", default=[])
    lifecycle.add_argument("--expected-revision", type=int)
