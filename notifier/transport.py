"""
notifier/transport.py
======================
Ntfy HTTP transport, retry logic, delivery monitoring, and state deduplication.
"""

from __future__ import annotations

import asyncio
import os
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from typing import TYPE_CHECKING, List, Optional

import aiohttp

from learning.tracking.dashboard import paper_event_label
from predictor_model import ScoreResult
from utils.logger import get_logger

from notifier.formatters import (
    _display_symbol,
    build_breaking_news_text,
    build_intrabar_alerts_text,
    build_market_news_text,
    build_movers_text,
    build_no_setup_text,
    build_paper_events_text,
    build_setup_text,
)

if TYPE_CHECKING:
    from market.news import BreakingNewsAlert
    from scanner.core import ScanCycleResult

log = get_logger("notifier")


def _get_notifier_fn(fn_name: str, fallback):
    """Đọc hàm từ notifier nếu được patch/mock trong quá trình testing."""
    import sys
    mod = sys.modules.get("notifier")
    if mod is not None and hasattr(mod, fn_name):
        return getattr(mod, fn_name)
    return fallback


def _chunk_text(text: str, max_bytes: int = 3900) -> List[str]:
    """Tách message theo số byte UTF-8 để nằm dưới giới hạn của ntfy."""
    if len(text.encode("utf-8")) <= max_bytes:
        return [text]

    chunks: List[str] = []
    current: List[str] = []
    current_bytes = 0

    for line in text.splitlines(keepends=True):
        line_bytes = len(line.encode("utf-8"))
        if current and current_bytes + line_bytes > max_bytes:
            chunks.append("".join(current))
            current = []
            current_bytes = 0
        current.append(line)
        current_bytes += line_bytes

    if current:
        chunks.append("".join(current))
    return chunks


@dataclass(frozen=True)
class _SetupSnapshot:
    side: str
    grade: str
    entry_status: str
    setup_score: float
    entry: float
    entry_low: float
    entry_high: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float
    atr: float
    funding_rate: Optional[float] = None
    funding_cost_pct: float = 0.0
    next_funding_time_ms: Optional[int] = None


_delivery_batch = ContextVar("scanner_delivery_batch", default=None)


def _observe_delivery(kind):
    """Observe complete notification batches; silent updates are not successes."""
    def decorate(method):
        @wraps(method)
        async def wrapped(self, *args, **kwargs):
            monitor = getattr(self, "health_monitor", None)
            if monitor is None or not monitor.enabled or not self.enabled:
                return await method(self, *args, **kwargs)
            batch = {"owner": self, "kind": kind, "token": None, "failed": False}
            context = _delivery_batch.set(batch)
            try:
                return await method(self, *args, **kwargs)
            except asyncio.CancelledError:
                batch["failed"] = True
                raise
            except Exception:
                batch["failed"] = True
                if batch["token"] is None:
                    batch["token"] = monitor.delivery_started(kind)
                raise
            finally:
                _delivery_batch.reset(context)
                if batch["token"] is not None:
                    monitor.delivery_finished(kind, batch["token"], not batch["failed"])
        return wrapped
    return decorate


class NtfyNotifier:
    """Gửi push notification qua ntfy.sh hoặc một ntfy server tự host.

    Cấu hình qua biến môi trường:
      NTFY_ENABLED       mặc định: false; phải bật rõ ràng mới gửi HTTP
      NTFY_BASE_URL      mặc định: https://ntfy.sh
      NTFY_TOPIC         topic bí mật, nên dùng chuỗi khó đoán
      NTFY_ACCESS_TOKEN  tùy chọn nếu server/topic yêu cầu xác thực
      NTFY_TIMEOUT_SEC   timeout mỗi request, mặc định 10s
      NTFY_RETRIES       số lần retry sau lần đầu, mặc định 3
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        topic: Optional[str] = None,
        access_token: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        retries: Optional[int] = None,
        enabled: Optional[bool] = None,
    ):
        self.base_url = (base_url or os.getenv("NTFY_BASE_URL", "https://ntfy.sh")).rstrip("/")
        # Truyền ``topic=...`` trực tiếp là một opt-in có chủ đích (hữu ích
        # cho test/integration). Luồng production gọi constructor không đối
        # số và chỉ được gửi khi NTFY_ENABLED=true.
        explicit_topic = topic is not None
        self.topic = (topic if explicit_topic else os.getenv("NTFY_TOPIC", "")).strip()
        self.access_token = access_token or os.getenv("NTFY_ACCESS_TOKEN", "")
        self.timeout_seconds = float(timeout_seconds or os.getenv("NTFY_TIMEOUT_SEC", "10"))
        self.retries = max(0, int(retries if retries is not None else os.getenv("NTFY_RETRIES", "3")))
        if enabled is None:
            self._enabled = (
                bool(self.topic)
                if explicit_topic
                else os.getenv("NTFY_ENABLED", "false").strip().lower()
                in {"1", "true", "yes", "on"}
            )
        else:
            self._enabled = bool(enabled)
        self.url = (
            f"{self.base_url}/{self.topic}"
            if self._enabled and self.topic
            else ""
        )
        self._send_lock = asyncio.Lock()
        self._setup_state: dict[str, _SetupSnapshot] = {}
        self._paper_event_state: set[tuple] = set()
        self._setup_score_delta = float(os.getenv("SETUP_NOTIFY_SCORE_DELTA", "5"))
        self._setup_price_delta_atr = float(
            os.getenv("SETUP_NOTIFY_PRICE_DELTA_ATR", "0.25")
        )
        self._setup_funding_delta = float(
            os.getenv("SETUP_NOTIFY_FUNDING_DELTA_BPS", "5")
        ) / 10_000.0

        if not self._enabled:
            log.info(
                "Thông báo ntfy đang TẮT (NTFY_ENABLED=false); "
                "scanner/paper/training vẫn hoạt động"
            )
        elif not self.topic:
            log.warning("NTFY_TOPIC chưa được cấu hình -> ntfy notifier đang tắt")

    @property
    def enabled(self) -> bool:
        return self._enabled and bool(self.url)

    @staticmethod
    def _snapshot(score: ScoreResult) -> Optional[_SetupSnapshot]:
        plan = score.trade_plan
        if plan is None:
            return None
        return _SetupSnapshot(
            side=plan.side,
            grade=score.setup_grade,
            entry_status=plan.entry_status,
            setup_score=float(score.setup_score),
            entry=float(plan.entry),
            entry_low=float(plan.entry_low),
            entry_high=float(plan.entry_high),
            stop_loss=float(plan.stop_loss),
            take_profit_1=float(plan.take_profit_1),
            take_profit_2=float(plan.take_profit_2),
            atr=max(float(plan.atr), 0.0),
            funding_rate=(float(score.funding_rate) if score.funding_rate is not None else None),
            funding_cost_pct=float(plan.funding_cost_pct),
            next_funding_time_ms=score.next_funding_time_ms,
        )

    def _materially_changed(
        self, previous: _SetupSnapshot, current: _SetupSnapshot
    ) -> bool:
        if previous.side != current.side or previous.grade != current.grade:
            return True
        if previous.entry_status != current.entry_status:
            return True
        if abs(previous.setup_score - current.setup_score) >= self._setup_score_delta:
            return True
        if (previous.funding_rate is None) != (current.funding_rate is None):
            return True
        if previous.funding_rate is not None and current.funding_rate is not None:
            if previous.funding_rate * current.funding_rate < 0:
                return True
            if abs(previous.funding_rate - current.funding_rate) >= self._setup_funding_delta:
                return True
        # Qua một kỳ settlement là thay đổi kinh tế thật, dù entry chưa đổi.
        if previous.next_funding_time_ms != current.next_funding_time_ms:
            return True
        if abs(previous.funding_cost_pct - current.funding_cost_pct) >= (
            self._setup_funding_delta * 100.0
        ):
            return True
        atr = max(previous.atr, current.atr, abs(current.entry) * 1e-6)
        price_threshold = self._setup_price_delta_atr * atr
        return any(
            abs(old - new) >= price_threshold
            for old, new in (
                (previous.entry, current.entry),
                (previous.entry_low, current.entry_low),
                (previous.entry_high, current.entry_high),
                (previous.stop_loss, current.stop_loss),
                (previous.take_profit_1, current.take_profit_1),
                (previous.take_profit_2, current.take_profit_2),
            )
        )

    @_observe_delivery("report")
    async def send_report(self, cycle: "ScanCycleResult") -> bool:
        """Báo cáo đầy đủ 1→2→3+, chỉ dùng cho chu kỳ khởi động/--once."""
        if not self.enabled:
            return True
        async with self._send_lock:
            self._setup_state.clear()
            build_news = _get_notifier_fn("build_market_news_text", build_market_news_text)
            sent = await self._send_text(
                build_news(cycle),
                base_title="1 • Tin tức thị trường",
                priority="3",
                tags="newspaper,globe_with_meridians",
            )
            if not sent:
                return False
            build_movers = _get_notifier_fn("build_movers_text", build_movers_text)
            sent = await self._send_text(
                build_movers(cycle),
                base_title="2 • Coins đẩy / sập mạnh",
                priority="4",
                tags="fire,chart_with_upwards_trend",
            )
            if not sent:
                return False
            if cycle.trade_setups:
                build_setup = _get_notifier_fn("build_setup_text", build_setup_text)
                disp_sym = _get_notifier_fn("_display_symbol", _display_symbol)
                for index, score in enumerate(cycle.trade_setups, start=1):
                    plan = score.trade_plan
                    side = plan.side if plan else "SETUP"
                    sent = await self._send_text(
                        build_setup(index, score),
                        base_title=(
                            f"{index + 2} • {disp_sym(score.symbol)} {side} "
                            "• CHỜ ENTRY"
                        ),
                        priority="4",
                        tags="dart,magnet",
                    )
                    if not sent:
                        return False
                    snapshot = self._snapshot(score)
                    if snapshot is not None:
                        self._setup_state[score.symbol] = snapshot
            else:
                build_no_setup = _get_notifier_fn("build_no_setup_text", build_no_setup_text)
                sent = await self._send_text(
                    build_no_setup(cycle),
                    base_title="3 • Chờ setup chuẩn",
                    priority="3",
                    tags="hourglass_flowing_sand,shield",
                )
                if not sent:
                    return False
        return True

    @_observe_delivery("setup_updates")
    async def send_setup_updates(self, cycle: "ScanCycleResult") -> int:
        """Từ vòng 2: chỉ gửi setup mới/đổi đáng kể; im lặng nếu không có."""
        if not self.enabled:
            return 0
        async with self._send_lock:
            current = {
                score.symbol: score
                for score in cycle.trade_setups
                if score.trade_plan is not None and score.actionable
            }

            for symbol in set(self._setup_state) - set(current):
                self._setup_state.pop(symbol, None)

            sent_count = 0
            build_setup = _get_notifier_fn("build_setup_text", build_setup_text)
            disp_sym = _get_notifier_fn("_display_symbol", _display_symbol)
            for score in current.values():
                snapshot = self._snapshot(score)
                if snapshot is None:
                    continue
                previous = self._setup_state.get(score.symbol)
                if previous is not None and not self._materially_changed(previous, snapshot):
                    continue

                kind = "Setup mới" if previous is None else "Setup cập nhật"
                plan = score.trade_plan
                sent = await self._send_text(
                    build_setup(sent_count + 1, score),
                    base_title=(
                        f"{kind} • {disp_sym(score.symbol)} {plan.side} "
                        f"(hạng {score.setup_grade}) • CHỜ ENTRY"
                    ),
                    priority="4",
                    tags="dart,magnet",
                )
                if not sent:
                    continue
                self._setup_state[score.symbol] = snapshot
                sent_count += 1

            if sent_count == 0:
                log.debug("Không có setup mới/thay đổi đáng kể -> không gửi ntfy lặp")
            return sent_count

    @_observe_delivery("paper_updates")
    async def send_paper_updates(self, cycle: "ScanCycleResult") -> int:
        """Chỉ push khi entry/tp/sl/lifecycle đổi; không lặp PnL mỗi vòng."""
        from learning.paper_lab.registry import protected
        if protected():
            return 0
        if not self.enabled:
            return 0
        candidates = [
            event for event in list(getattr(cycle, "paper_events", None) or [])
            if str(event.get("event_type")) != "SIGNAL_CREATED"
        ]
        fresh = []
        keys = []
        for event in candidates:
            key = (
                str(event.get("paper_trade_id") or ""),
                str(event.get("event_type") or ""),
                int(event.get("event_time_ms") or 0),
            )
            if key in self._paper_event_state:
                continue
            fresh.append(event)
            keys.append(key)
        if not fresh:
            return 0

        event_types = {str(event.get("event_type") or "") for event in fresh}
        urgent = bool(event_types & {
            "SL", "SL_CONSERVATIVE", "SL_AFTER_PARTIAL", "DATA_GAP"
        })
        disp_sym = _get_notifier_fn("_display_symbol", _display_symbol)
        if len(fresh) == 1:
            event = fresh[0]
            title = (
                f"{paper_event_label(event.get('event_type'))} • "
                f"{disp_sym(str(event.get('symbol') or '--'))} "
                f"{event.get('side') or '--'}"
            )
        else:
            title = f"Paper Tracker • {len(fresh)} trạng thái mới"

        build_paper = _get_notifier_fn("build_paper_events_text", build_paper_events_text)
        async with self._send_lock:
            sent = await self._send_text(
                build_paper(fresh),
                base_title=title,
                priority="5" if urgent else "4",
                tags="clipboard,chart_with_upwards_trend",
            )
        if not sent:
            return 0
        self._paper_event_state.update(keys)
        return len(fresh)

    @_observe_delivery("intrabar_alerts")
    async def send_intrabar_alerts(self, alerts: List[dict]) -> int:
        """Push các touch mới đã được SQLite chống trùng theo trade/candle."""
        fresh = list(alerts or [])
        from learning.paper_lab.registry import protected
        if protected():
            return 0
        if not self.enabled or not fresh:
            return 0
        urgent = any(
            str(alert.get("alert_type") or "") in {"STOP_TOUCH", "BOTH_TOUCH"}
            for alert in fresh
        )
        disp_sym = _get_notifier_fn("_display_symbol", _display_symbol)
        if len(fresh) == 1:
            alert = fresh[0]
            title = (
                f"{paper_event_label(alert.get('event_type'))} • "
                f"{disp_sym(str(alert.get('symbol') or '--'))} "
                f"{alert.get('side') or '--'}"
            )
        else:
            title = f"Paper intrabar • {len(fresh)} cảnh báo sớm"
        build_intrabar = _get_notifier_fn("build_intrabar_alerts_text", build_intrabar_alerts_text)
        async with self._send_lock:
            sent = await self._send_text(
                build_intrabar(fresh),
                base_title=title,
                priority="5" if urgent else "4",
                tags="zap,warning",
            )
        return len(fresh) if sent else 0

    @_observe_delivery("breaking_news")
    async def send_breaking_news(self, alert: "BreakingNewsAlert") -> None:
        """Cảnh báo NGAY LẬP TỨC khi phát hiện tin breaking."""
        if not self.enabled:
            return
        build_breaking = _get_notifier_fn("build_breaking_news_text", build_breaking_news_text)
        async with self._send_lock:
            await self._send_text(
                build_breaking(alert),
                base_title="🚨 BREAKING NEWS (ngoài chu kỳ)",
                priority="5",
                tags="rotating_light,newspaper",
            )

    async def send_system_alert(
        self, title: str, message: str, *, priority: str = "4", tags: str = "warning"
    ) -> bool:
        """Cảnh báo VẬN HÀNH (health-check/heartbeat của scanner/health.py)."""
        if not self.enabled:
            return False
        async with self._send_lock:
            return await self._send_text(message, base_title=title, priority=priority, tags=tags)

    async def _send_text(self, text: str, base_title: str, priority: str, tags: str) -> bool:
        batch = _delivery_batch.get()
        if batch is not None and batch["owner"] is self and batch["token"] is None:
            batch["token"] = self.health_monitor.delivery_started(batch["kind"])
        result = await self._post_text(text, base_title, priority, tags)
        if batch is not None and batch["owner"] is self and not result:
            batch["failed"] = True
        return result

    async def _post_text(self, text: str, base_title: str, priority: str, tags: str) -> bool:
        chunks = _chunk_text(text)
        total = len(chunks)

        headers = {
            "Content-Type": "text/plain; charset=utf-8",
            "Title": base_title,
            "Priority": priority,
            "Tags": tags,
        }
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"

        timeout = aiohttp.ClientTimeout(total=self.timeout_seconds)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for index, chunk in enumerate(chunks, start=1):
                if total > 1:
                    headers["Title"] = f"{base_title} ({index}/{total})"

                sent = False
                for attempt in range(self.retries + 1):
                    try:
                        async with session.post(self.url, data=chunk.encode("utf-8"), headers=headers) as resp:
                            body = await resp.text()
                            if 200 <= resp.status < 300:
                                sent = True
                                break

                            # Retry lỗi tạm thời; lỗi cấu hình/auth thì dừng ngay.
                            if resp.status not in {408, 425, 429, 500, 502, 503, 504}:
                                log.error(f"ntfy trả về HTTP {resp.status}: {body[:300]}")
                                break

                            log.warning(
                                f"ntfy HTTP {resp.status}, chunk {index}/{total}, "
                                f"lần thử {attempt + 1}/{self.retries + 1}"
                            )
                    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                        log.warning(
                            f"ntfy request lỗi, chunk {index}/{total}, "
                            f"lần thử {attempt + 1}/{self.retries + 1}: {exc}"
                        )

                    if attempt < self.retries:
                        await asyncio.sleep(min(2 ** attempt, 8))

                if not sent:
                    log.error(f"Không thể gửi ntfy chunk {index}/{total}")
                    return False

        log.info(f"Đã gửi '{base_title}' qua ntfy thành công ({total} message)")
        return True
