"""
main.py
========
Điểm khởi chạy hệ thống. Sau mỗi chu kỳ quét, báo cáo được gửi trực tiếp
qua ntfy (HTTPS push notification), không còn phụ thuộc Telegram.

Ngoài vòng lặp quét chính (mặc định 60 giây/chu kỳ), còn có NEWS MONITOR
chạy SONG SONG, ĐỘC LẬP, tần suất cao hơn nhiều (mặc định 90s) để phát
hiện và cảnh báo tin tức breaking NHANH NHẤT CÓ THỂ — không đợi chu kỳ
quét chính. Xem chi tiết trong market/news.py.

Chạy:
    python main.py

Chạy một lần (không có news monitor, chỉ 1 chu kỳ quét chính):
    python main.py --once
"""
import argparse
import asyncio
import signal
import sqlite3
import sys
import time
from typing import List, Optional

from app_version import APP_VERSION

# Cho phép kiểm tra đúng gói vừa giải nén ngay cả trước khi cài dependencies.
# Khối này phải đứng trước các import aiohttp/ccxt bên dưới.
if __name__ == "__main__" and "--version" in sys.argv[1:]:
    print(APP_VERSION)
    raise SystemExit(0)

from config import NEWS_MONITOR, PAPER_PORTFOLIO, PAPER_TRACKER, RISK, SCANNER, SCANNER_HEALTH, TRADE_LIFECYCLE, TRAINING_APP
from learning.paper_lab.registry import protected
from learning.tracking.dashboard import (
    format_paper_board_lines,
    format_paper_transition_lines,
)
from market.news import NewsMonitor
from notifier import NtfyNotifier
from scanner.core import ScannerCore
from scanner.health import HealthDecision, ScannerHealthMonitor
from ops.runtime import record_cycle
from utils.logger import get_logger
from config.execution import EXECUTION

log = get_logger("main")


def _print_version_banner() -> None:
    warning = TRADE_LIFECYCLE.partial_warning(RISK.tp1_rr)
    if warning:
        log.warning(warning)
    log.info("#" * 100)
    log.info(
        f"CRYPTO SCANNER v{APP_VERSION} | PAPER BOARD + "
        f"ACCOUNT {PAPER_PORTFOLIO.initial_balance_usdt:g} USDT: ENABLED"
    )
    log.info(
        "Dashboard riêng: python paper_board.py --watch | "
        "Tài sản: python paper_account.py --watch"
    )
    log.info(
        "Training App: python training_app.py | "
        f"http://{TRAINING_APP.host}:{TRAINING_APP.port}"
    )
    log.info("#" * 100)


async def run_once(
    symbols: Optional[List[str]] = None,
    capital: Optional[float] = None,
) -> None:
    scanner = ScannerCore()
    ntfy = NtfyNotifier()
    try:
        _print_version_banner()
        if capital is not None:
            if scanner.learning is None:
                raise ValueError("Cannot configure capital while learning is unavailable")
            scanner.learning.paper_tracker.portfolio.configure_initial_capital(capital)
        _print_paper_dashboard(
            scanner.paper_board(), title="PAPER SNAPSHOT TRƯỚC KHI QUÉT"
        )
        cycle = await scanner.run_cycle(**({"symbols": symbols} if symbols is not None else {}))
        await ntfy.send_report(cycle)
        await ntfy.send_paper_updates(cycle)
        _print_summary(cycle)
        await scanner.run_learning_maintenance()
    finally:
        await scanner.close()


async def _run_news_monitor_loop(monitor: NewsMonitor, ntfy: NtfyNotifier, stop_event: asyncio.Event) -> None:
    """
    Vòng lặp ĐỘC LẬP, tần suất cao (NEWS_MONITOR.poll_interval_seconds,
    mặc định 90s) — phát hiện tin breaking và gửi cảnh báo NGAY LẬP TỨC,
    không phụ thuộc/chờ đợi chu kỳ quét chính (SCANNER.scan_interval_seconds,
    mặc định 60s).
    """
    log.info(f"News monitor bắt đầu (poll mỗi {NEWS_MONITOR.poll_interval_seconds}s)")
    while not stop_event.is_set():
        try:
            alerts = await monitor.poll_once()
            for alert in alerts:
                await ntfy.send_breaking_news(alert)
        except Exception as e:  # noqa: BLE001 - 1 lần poll lỗi không được làm chết cả vòng lặp
            log.exception(f"News monitor: lỗi không lường trước trong 1 lượt poll: {e}")

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=NEWS_MONITOR.poll_interval_seconds)
        except asyncio.TimeoutError:
            pass
    log.info("News monitor đã dừng")


async def _run_paper_intrabar_loop(
    scanner: ScannerCore, ntfy: NtfyNotifier, stop_event: asyncio.Event
) -> None:
    """Cảnh báo TP/SL sớm cho trade OPEN; không xác nhận outcome/entry."""
    interval = int(PAPER_TRACKER.intrabar_alert_interval_seconds)
    log.info(
        f"Paper intrabar monitor bắt đầu (poll mỗi {interval}s; "
        "chỉ cảnh báo tạm thời TP/SL)"
    )
    while not stop_event.is_set():
        try:
            tracker = scanner.learning.paper_tracker if scanner.learning else None
            if tracker is not None:
                watchlist = await asyncio.to_thread(
                    tracker.intrabar_watchlist,
                    PAPER_TRACKER.intrabar_alert_max_symbols,
                )
                if watchlist:
                    candles = await scanner.collector.fetch_intrabar_candles(watchlist)
                    result = await asyncio.to_thread(
                        tracker.record_intrabar_extremes, candles
                    )
                    alerts = list(result.get("alerts") or [])
                    if alerts:
                        alerts = await asyncio.to_thread(
                            tracker.portfolio.enrich_events, alerts
                        )
                        await ntfy.send_intrabar_alerts(alerts)
                        log.warning(
                            f"Paper intrabar: {len(alerts)} cảnh báo mới "
                            "(PROVISIONAL, chờ nến đóng)"
                        )
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                log.warning(f"Paper intrabar monitor: Database đang bận khóa ({exc}), tự động thử lại ở nhịp poll kế tiếp.")
            else:
                log.exception(f"Paper intrabar monitor lỗi database trong 1 lượt poll: {exc}")
        except Exception as exc:  # một lượt poll lỗi không dừng scanner
            log.exception(f"Paper intrabar monitor lỗi trong 1 lượt poll: {exc}")

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
    log.info("Paper intrabar monitor đã dừng")


async def _run_model_governance_loop(scanner, stop_event):
    previous = None
    while not stop_event.is_set():
        try:
            manager = scanner.learning.model_governance
            result = await asyncio.to_thread(manager.tick)
            if result.get('status') in ('promoted_shadow','rolled_back'):
                log.info('Shadow model transition: {}', result['status'])
            state = await asyncio.to_thread(manager.registry.read)
            fingerprint = (state or {}).get('report_fingerprint')
            if fingerprint != previous:
                await asyncio.to_thread(scanner.economic_predictor.reload)
                previous = fingerprint
        except Exception as exc:
            log.exception('Shadow model governance: {}', type(exc).__name__)
            await asyncio.to_thread(scanner.learning.model_governance.record_error, exc)
            # Do not retain an in-memory prediction model whose registry is invalid.
            await asyncio.to_thread(scanner.economic_predictor.reload)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=30)
        except asyncio.TimeoutError:
            pass


async def run_forever(
    symbols: Optional[List[str]] = None,
    capital: Optional[float] = None,
) -> None:
    scanner = ScannerCore()
    ntfy = NtfyNotifier()
    # CHIA SẺ collector với ScannerCore chính để dùng chung AsyncRateLimiter
    # (tránh 2 vòng lặp độc lập cùng gọi request vượt quá rate-limit tổng
    # của sàn khi chạy song song).
    news_monitor = NewsMonitor(
        scanner.collector,
        get_last_universe=lambda: scanner.last_universe,
        get_last_ta_by_symbol=lambda: scanner.last_ta_by_symbol,
    )

    stop_event = asyncio.Event()

    def _handle_stop(*_args) -> None:
        log.info("Nhận tín hiệu dừng, đang tắt an toàn...")
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handle_stop)
        except NotImplementedError:
            pass

    # Chỉ bật breaking monitor SAU báo cáo đầy đủ đầu tiên để notification
    # đầu tiên khi app khởi động luôn là "1 • Tin tức thị trường".
    news_monitor_task = None
    intrabar_task = None
    learning_task = None
    price_task = None
    execution_task = None
    derivative_task = None
    chart_task = None
    governance_task = None
    health_task = None
    first_cycle = True
    # Xem scanner/health.py: theo dõi RIÊNG việc scanner còn sống/hoạt động
    # bình thường hay không (khác chất lượng tín hiệu). None khi tắt qua
    # .env -> mọi observe_cycle bên dưới là no-op an toàn.
    health_monitor = (
        ScannerHealthMonitor.from_config(SCANNER_HEALTH)
        if SCANNER_HEALTH.enabled
        else None
    )

    scanner.collector.health_monitor = health_monitor
    ntfy.health_monitor = health_monitor
    try:
        _print_version_banner()
        if capital is not None:
            if scanner.learning is None:
                raise ValueError("Cannot configure capital while learning is unavailable")
            scanner.learning.paper_tracker.portfolio.configure_initial_capital(capital)
        if health_monitor is not None:
            health_task = asyncio.create_task(
                _run_scanner_health_loop(ntfy, health_monitor, SCANNER_HEALTH, stop_event))
        if scanner.learning is not None:
            from market.derivative_observer import DerivativeObserver
            derivative_task = asyncio.create_task(DerivativeObserver(
                scanner.learning.store, scanner.collector,
                lambda: list(scanner.last_ta_by_symbol)).run(stop_event))
            from market.live_prices import LivePriceService
            price_task = asyncio.create_task(LivePriceService(
                scanner.learning.store, scanner.collector).run(stop_event))
            from scanner.scalp_execution import ScalpExecutionService
            execution_task = asyncio.create_task(ScalpExecutionService(
                scanner.learning.store, scanner.collector, tracker=scanner.learning.paper_tracker).run(stop_event))
            from learning.capture.market_observatory import run_market_observatory
            if EXECUTION.trading_mode != "SCALP_ONLY":
                chart_task = asyncio.create_task(run_market_observatory(
                    scanner.learning.store, scanner.collector, scanner.learning.paper_tracker, stop_event))
                governance_task = asyncio.create_task(_run_model_governance_loop(scanner, stop_event))
        # Hiển thị trạng thái đã lưu ngay lập tức; người dùng không phải chờ
        # quét xong hàng trăm coin mới biết đang có lệnh nào mở.
        _print_paper_dashboard(
            scanner.paper_board(), title="PAPER SNAPSHOT TRƯỚC KHI QUÉT"
        )
        while not stop_event.is_set():
            cycle_started = time.monotonic()
            record_cycle("scanning")
            cycle_ok = True
            try:
                cycle = await scanner.run_cycle(**({"symbols": symbols} if symbols is not None else {}))
                # No setups is normal; no successfully evaluated symbol is not.
                cycle_ok = cycle.symbols_scanned > 0
                try:
                    if first_cycle:
                        # Chỉ vòng khởi động có chuỗi news -> movers -> setups.
                        if await ntfy.send_report(cycle):
                            first_cycle = False
                    else:
                        # Vòng sau chỉ gửi setup mới/đổi đáng kể, không lặp tin cũ.
                        await ntfy.send_setup_updates(cycle)
                    await ntfy.send_paper_updates(cycle)
                except Exception as notify_exc:  # noqa: BLE001
                    # Tách riêng khỏi lỗi chu kỳ quét: bản thân scan đã
                    # thành công, chỉ bước GỬI thất bại (vd ntfy.sh sập) -
                    # trước đây bị gộp chung nhãn "chu kỳ quét gặp lỗi",
                    # dễ hiểu nhầm nguyên nhân khi xem log.
                    log.exception(f"Gửi thông báo ntfy thất bại: {notify_exc}")
                _print_summary(cycle)

                # Scheduler được hỏi ở nền sau mỗi vòng nhưng SQLite chỉ
                # claim đúng một slot/ngày; LightGBM không chặn vòng quét.
                if learning_task is not None and learning_task.done():
                    await learning_task
                    learning_task = None
                if learning_task is None:
                    learning_task = asyncio.create_task(scanner.run_learning_maintenance())
                if EXECUTION.trading_mode != "SCALP_ONLY" and NEWS_MONITOR.enabled and news_monitor_task is None:
                    news_monitor_task = asyncio.create_task(
                        _run_news_monitor_loop(news_monitor, ntfy, stop_event)
                    )
                if (
                    PAPER_TRACKER.intrabar_alert_enabled
                    and scanner.learning is not None
                    and intrabar_task is None
                ):
                    intrabar_task = asyncio.create_task(
                        _run_paper_intrabar_loop(scanner, ntfy, stop_event)
                    )
            except Exception as e:  # noqa: BLE001
                log.exception(f"Chu kỳ quét gặp lỗi không lường trước: {e}")
                cycle_ok = False

            if health_monitor is not None:
                health_monitor.observe_cycle(cycle_ok=cycle_ok, decide=False)
            record_cycle("waiting", cycle_ok)

            # Nhịp start-to-start: thời gian quét không còn bị cộng thêm vào
            # interval như trước. Giữ nghỉ tối thiểu 5s nếu một vòng bị quá hạn.
            elapsed = time.monotonic() - cycle_started
            wait_seconds = max(5.0, SCANNER.scan_interval_seconds - elapsed)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=wait_seconds)
            except asyncio.TimeoutError:
                pass
    finally:
        active_error = sys.exc_info()[1]
        stop_event.set()  # đảm bảo news_monitor_task cũng nhận tín hiệu dừng
        for task in (derivative_task, health_task):
            if task is not None:
                task.cancel()
        tasks = [task for task in (
            derivative_task, health_task, price_task, execution_task, chart_task,
            governance_task, news_monitor_task, intrabar_task, learning_task,
        ) if task is not None]
        cleanup_error = None
        try:
            results = await asyncio.gather(*tasks, return_exceptions=True)
        except BaseException as exc:
            cleanup_error = exc
        else:
            for result in results:
                if isinstance(result, Exception):
                    if cleanup_error is None:
                        cleanup_error = result
                    else:
                        log.opt(exception=result).error("Background service shutdown failed")
        for close in (news_monitor.close, scanner.close):
            try:
                await close()
            except BaseException as exc:
                if cleanup_error is None:
                    cleanup_error = exc
                else:
                    log.opt(exception=exc).error("Resource close failed during scanner cleanup")
        if active_error is None and cleanup_error is not None:
            raise cleanup_error
        if cleanup_error is not None:
            log.opt(exception=cleanup_error).error("Scanner cleanup failed; original error retained")
        else:
            log.info("Đã tắt scanner an toàn")


async def _run_scanner_health_loop(ntfy, monitor, config, stop_event):
    """Independent of setup arrivals and async scan completion; bounded delivery."""
    while not stop_event.is_set():
        try:
            decision = monitor.poll()
            sent = await asyncio.wait_for(
                _apply_health_decision(ntfy, decision, config),
                timeout=config.notification_timeout_seconds,
            )
            if sent is not None:
                monitor.health_delivery_finished(sent)
        except Exception as exc:
            monitor.health_delivery_finished(False)
            log.warning("Scanner health delivery failed: {}", type(exc).__name__)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=config.check_interval_seconds)
        except asyncio.TimeoutError:
            pass


async def _apply_health_decision(ntfy: NtfyNotifier, decision: HealthDecision, config):
    """One compact message for all due conditions, through the existing channel."""
    warnings = []
    if decision.send_failure_alert:
        warnings.append(f"Scanner lỗi {decision.consecutive_cycle_failures} chu kỳ liên tiếp.")
    if decision.send_notify_failure_alert:
        warnings.append(f"Gửi thông báo lỗi {decision.consecutive_notify_failures} lần liên tiếp.")
    if decision.send_rate_limit_alert:
        warnings.append("Sàn trả HTTP 418/429 hoặc CCXT rate-limit/IP protection kéo dài.")
    if decision.send_report_failure_alert:
        warnings.append("Có report/update chưa gửi thành công trong thời gian cấu hình.")
    if decision.send_stale_alert:
        warnings.append("Chưa hoàn tất vòng quét mới trong thời gian cấu hình; xem log scanner.")
    lines = list(warnings)
    if decision.send_recovery_notice:
        lines.append("Chu kỳ quét đã phục hồi sau chuỗi lỗi trước đó.")
    if decision.send_heartbeat:
        lines.append("Scanner còn hoạt động; trạng thái: " +
                     ("DEGRADED — vẫn còn lỗi vận hành." if decision.degraded else "OK."))
    if not lines:
        return None
    message = "PAPER / READ-ONLY\n" + "\n".join(lines)
    if warnings:
        log.warning(message)
    else:
        log.info(message)
    if not ntfy.enabled:
        return None
    return await ntfy.send_system_alert(
        "Scanner health", message, priority="4" if warnings else "1",
        tags="warning" if warnings else "heartbeat",
    )


def _print_summary(cycle) -> None:
    if protected():
        log.info("PAPER quality only | symbols={}", getattr(cycle, "symbols_scanned", 0))
        return
    log.info("=" * 60)
    log.info(f"PUMP MOVERS: {[m.symbol for m in cycle.pump_movers]}")
    log.info(f"DUMP MOVERS: {[m.symbol for m in cycle.dump_movers]}")
    log.info(
        f"TRADE SETUPS: {[(s.symbol, s.trade_plan.side, s.setup_grade, round(s.setup_score, 1)) for s in cycle.trade_setups if s.trade_plan]}"
    )
    log.info(f"SCALP (Triple Screen): {[(s.symbol, s.tide) for s in cycle.scalp_signals]}")
    board = dict(getattr(cycle, "paper_board", None) or {})
    paper_events = list(getattr(cycle, "paper_events", None) or [])
    if cycle.learning_summary:
        # Board có nhiều dòng riêng bên dưới; bỏ khỏi dict để log không bị
        # lặp thành một khối JSON/Python khó đọc.
        learning_summary = dict(cycle.learning_summary)
        paper_summary = dict(learning_summary.get("paper_tracker") or {})
        nested_board = paper_summary.pop("board", None)
        if not board:
            board = dict(nested_board or {})
        registration = dict(paper_summary.get("registration") or {})
        update = dict(paper_summary.get("update") or {})
        registration.pop("new_setups", None)
        update.pop("transitions", None)
        paper_summary["registration"] = registration
        paper_summary["update"] = update
        learning_summary["paper_tracker"] = paper_summary
        log.info(f"LEARNING: {learning_summary}")
    _print_paper_transitions(paper_events)
    _print_paper_dashboard(board)


def _print_paper_dashboard(board, *, title: str = "PAPER POSITION BOARD") -> None:
    """In board ở cuối output để các vị thế luôn nằm gần con trỏ terminal."""
    if protected():
        return
    for line in format_paper_board_lines(board, title=title):
        log.info(line)


def _print_paper_transitions(events) -> None:
    if protected():
        return
    for line in format_paper_transition_lines(list(events or [])):
        log.info(line)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Multi-Factor Crypto Scanner")
    parser.add_argument("--once", action="store_true", help="Chạy đúng 1 chu kỳ rồi thoát")
    parser.add_argument("--symbols", type=str, default=None, help="Danh sách coin quét (phân cách bằng dấu phẩy, vd: BTC/USDT,ETH/USDT)")
    parser.add_argument("--capital", type=float, default=None, help="Vốn paper cố định (USDT) cho tài khoản")
    parser.add_argument("--version", action="version", version=APP_VERSION)
    args = parser.parse_args()

    symbols_list = [s.strip() for s in args.symbols.split(",") if s.strip()] if args.symbols else None

    if args.once:
        asyncio.run(run_once(symbols=symbols_list, capital=args.capital))
    else:
        asyncio.run(run_forever(symbols=symbols_list, capital=args.capital))
