"""
core/event_bus.py
=================
Asynchronous Publish/Subscribe Event Bus with Hybrid Dispatching
and Persistent SQLite Auditing for Crypto Scanner v5.

Features:
- Decoupled event-driven communication across system layers.
- Pattern-based topic subscription (e.g. 'price.tick', 'price.*', '*').
- Hybrid Dispatching:
    * Non-blocking background tasks (`inline=False`) for high-frequency telemetry & market feeds.
    * Awaited execution (`inline=True`) for high-priority risk gates & trade executions.
- Error isolation: exceptions in subscribers never crash other handlers or publishers.
- Persistent SQLite audit logging into `system_events` table.
- In-memory circular ring buffer for fast real-time feed queries.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
import fnmatch
import inspect
import json
from pathlib import Path
import sqlite3
import time
from typing import Any, Callable, Coroutine, Dict, List, Optional, Union
import uuid
import threading
import queue

from utils.logger import get_logger

log = get_logger("event_bus")


@dataclass
class Event:
    """Standardized event envelope across the scanner ecosystem."""

    type: str
    payload: Dict[str, Any] = field(default_factory=dict)
    timestamp_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    source: str = "system"
    correlation_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": self.type,
            "payload": self.payload,
            "timestamp_ms": self.timestamp_ms,
            "source": self.source,
            "correlation_id": self.correlation_id,
        }


EventHandler = Union[
    Callable[[Event], Any],
    Callable[[Event], Coroutine[Any, Any, Any]],
]


@dataclass
class Subscription:
    pattern: str
    handler: EventHandler
    is_async: bool


class EventBus:
    """Central asynchronous pub/sub event bus."""

    def __init__(
        self,
        *,
        history_size: int = 500,
        database_path: Optional[str] = None,
    ):
        self._subscribers: List[Subscription] = []
        self._history: deque[Event] = deque(maxlen=history_size)
        self._lock = asyncio.Lock()
        self._db_path = database_path
        self._store: Any = None
        self._db_queue: Optional[queue.Queue] = None
        self._db_worker_thread: Optional[threading.Thread] = None

        # Telemetry metrics
        self._metrics = {
            "published": 0,
            "handled": 0,
            "errors": 0,
            "persisted": 0,
        }

        if database_path:
            self.configure_persistence(database_path)

    def configure_persistence(self, database_path_or_store: Union[str, Any]) -> None:
        """Khai báo đường dẫn SQLite hoặc LearningStore để audit logging."""
        if hasattr(database_path_or_store, "database_path"):
            self._store = database_path_or_store
            self._db_path = str(database_path_or_store.database_path)
        else:
            self._db_path = str(database_path_or_store)

        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._ensure_audit_schema()

    def _ensure_audit_schema(self) -> None:
        if not self._db_path:
            return
        
        # Bắt đầu background thread
        if self._db_queue is None:
            self._db_queue = queue.Queue()
            self._db_worker_thread = threading.Thread(target=self._db_worker_loop, daemon=True, name="EventBus-DB-Worker")
            self._db_worker_thread.start()
        conn = None
        try:
            conn = sqlite3.connect(self._db_path, timeout=10)
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS system_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        event_type TEXT NOT NULL,
                        source TEXT NOT NULL,
                        correlation_id TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        timestamp_ms INTEGER NOT NULL,
                        created_at TEXT DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_events_type_ts ON system_events(event_type, timestamp_ms);"
                )
        except Exception as exc:
            log.warning(f"Không thể khởi tạo bảng system_events: {exc}")
        finally:
            if conn is not None:
                conn.close()

    def subscribe(self, pattern: str, handler: EventHandler) -> Subscription:
        """Đăng ký subscriber lắng nghe theo pattern (hỗ trợ wildcard vd: 'price.*', '*')."""
        is_async = inspect.iscoroutinefunction(handler)
        sub = Subscription(pattern=pattern, handler=handler, is_async=is_async)
        self._subscribers.append(sub)
        return sub

    def unsubscribe(self, pattern_or_sub: Union[str, Subscription], handler: Optional[EventHandler] = None) -> bool:
        """Hủy đăng ký subscriber."""
        if isinstance(pattern_or_sub, Subscription):
            if pattern_or_sub in self._subscribers:
                self._subscribers.remove(pattern_or_sub)
                return True
            return False

        for i, s in enumerate(self._subscribers):
            if s.pattern == pattern_or_sub and (handler is None or s.handler == handler):
                self._subscribers.pop(i)
                return True
        return False

    async def publish(self, event: Event, *, inline: bool = False) -> List[Any]:
        """
        Phát tán sự kiện tới tất cả subscriber phù hợp.
        
        Args:
            event: Đối tượng sự kiện.
            inline: Nếu True, await tuần tự/song song ngay lập tức (dành cho risk gates, critical order fills).
                    Nếu False (mặc định), dispatch dạng background task không chặn luồng publish.
        """
        self._metrics["published"] += 1
        self._history.append(event)

        # Ghi log audit SQLite
        if self._db_path:
            self._persist_event_sync_or_bg(event, inline=inline)

        # Lọc danh sách subscribers khớp pattern
        matching = [s for s in self._subscribers if fnmatch.fnmatchcase(event.type, s.pattern)]
        if not matching:
            return []

        results: List[Any] = []
        if inline:
            # Inline dispatch: await toàn bộ coroutine lập tức
            for sub in matching:
                try:
                    if sub.is_async:
                        res = await sub.handler(event)
                    else:
                        res = sub.handler(event)
                    self._metrics["handled"] += 1
                    results.append(res)
                except Exception as exc:
                    self._metrics["errors"] += 1
                    log.error(f"[{sub.pattern}] Lỗi thực thi handler inline: {exc}", exc_info=True)
                    results.append(exc)
        else:
            # Non-blocking async background dispatch
            for sub in matching:
                if sub.is_async:
                    asyncio.create_task(self._safe_async_dispatch(sub, event))
                else:
                    try:
                        sub.handler(event)
                        self._metrics["handled"] += 1
                    except Exception as exc:
                        self._metrics["errors"] += 1
                        log.error(f"[{sub.pattern}] Lỗi thực thi handler sync: {exc}", exc_info=True)

        return results

    async def _safe_async_dispatch(self, sub: Subscription, event: Event) -> None:
        try:
            await sub.handler(event)
            self._metrics["handled"] += 1
        except Exception as exc:
            self._metrics["errors"] += 1
            log.error(f"[{sub.pattern}] Lỗi thực thi handler async background: {exc}", exc_info=True)

    def _db_worker_loop(self):
        """Background thread xử lý ghi batch vào SQLite bằng 1 connection."""
        if not self._db_path:
            return
            
        conn = None
        try:
            conn = sqlite3.connect(self._db_path, timeout=60)
            while True:
                events_to_write = []
                try:
                    # Lấy event đầu tiên (blocking)
                    ev = self._db_queue.get(timeout=1.0)
                    if ev is None:  # Sentinel để dừng
                        break
                    events_to_write.append(ev)
                    
                    # Cố gắng lấy thêm các event khác (non-blocking) để batch
                    while True:
                        try:
                            ev_next = self._db_queue.get_nowait()
                            if ev_next is None:
                                break
                            events_to_write.append(ev_next)
                        except queue.Empty:
                            break
                            
                    # Batch Insert
                    with conn:
                        conn.executemany(
                            """
                            INSERT INTO system_events (event_type, source, correlation_id, payload_json, timestamp_ms)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            [(e.type, e.source, e.correlation_id, json.dumps(e.payload, ensure_ascii=False, default=str), e.timestamp_ms) for e in events_to_write]
                        )
                    self._metrics["persisted"] += len(events_to_write)
                    
                except queue.Empty:
                    continue
                except Exception as exc:
                    log.warning(f"Lỗi batch insert system_events: {exc}")
                    
        except Exception as exc:
            log.warning(f"Lỗi khởi tạo DB worker cho EventBus: {exc}")
        finally:
            if conn is not None:
                conn.close()

    def _persist_event_sync_or_bg(self, event: Event, inline: bool = False) -> None:
        """Gửi audit event vào Queue để background thread xử lý."""
        if not self._db_path or self._db_queue is None:
            return
            
        if inline:
            # Inline thực sự muốn ghi ngay. Dùng connection tạm.
            try:
                payload_str = json.dumps(event.payload, ensure_ascii=False, default=str)
                with sqlite3.connect(self._db_path, timeout=10) as conn:
                    conn.execute(
                        """
                        INSERT INTO system_events (event_type, source, correlation_id, payload_json, timestamp_ms)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (event.type, event.source, event.correlation_id, payload_str, event.timestamp_ms),
                    )
                self._metrics["persisted"] += 1
            except Exception as exc:
                log.warning(f"Lỗi ghi inline system_events: {exc}")
        else:
            try:
                self._db_queue.put_nowait(event)
            except Exception as exc:
                log.warning(f"Lỗi queue system_events: {exc}")

    def get_history(self, limit: int = 50, event_type: Optional[str] = None) -> List[Dict[str, Any]]:
        """Truy vấn các sự kiện gần nhất từ in-memory ring buffer."""
        items = list(self._history)
        if event_type:
            items = [e for e in items if fnmatch.fnmatchcase(e.type, event_type)]
        return [e.to_dict() for e in items[-limit:]]

    def query_audit_log(self, limit: int = 50, event_type: Optional[str] = None) -> List[Dict[str, Any]]:
        """Truy vấn lịch sử sự kiện từ SQLite bảng system_events."""
        if not self._db_path or not Path(self._db_path).exists():
            return []
        conn = None
        try:
            conn = sqlite3.connect(self._db_path, timeout=10)
            conn.row_factory = sqlite3.Row
            if event_type:
                rows = conn.execute(
                    """
                    SELECT id, event_type, source, correlation_id, payload_json, timestamp_ms, created_at
                    FROM system_events WHERE event_type LIKE ?
                    ORDER BY id DESC LIMIT ?
                    """,
                    (event_type.replace("*", "%"), limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, event_type, source, correlation_id, payload_json, timestamp_ms, created_at
                    FROM system_events ORDER BY id DESC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            result = []
            for r in rows:
                item = dict(r)
                try:
                    item["payload"] = json.loads(item.pop("payload_json"))
                except Exception:
                    item["payload"] = {}
                result.append(item)
            return result
        except Exception as exc:
            log.warning(f"Lỗi đọc system_events: {exc}")
            return []
        finally:
            if conn is not None:
                conn.close()

    def metrics(self) -> Dict[str, Any]:
        """Báo cáo chỉ số hoạt động của EventBus."""
        return {
            **self._metrics,
            "active_subscribers": len(self._subscribers),
            "history_cached": len(self._history),
        }

    def clear(self) -> None:
        """Dọn dẹp toàn bộ subscriber và bộ nhớ đệm (phục vụ test)."""
        self._subscribers.clear()
        self._history.clear()
        self._metrics = {k: 0 for k in self._metrics}

    def close(self) -> None:
        """Dọn dẹp tài nguyên và ngắt kết nối persistence."""
        self.clear()
        self._db_path = None


# Global singleton instance
_GLOBAL_BUS: Optional[EventBus] = None


def get_event_bus() -> EventBus:
    """Lấy thể hiện EventBus toàn cục của hệ thống."""
    global _GLOBAL_BUS
    if _GLOBAL_BUS is None:
        from config import LEARNING
        _GLOBAL_BUS = EventBus(database_path=LEARNING.database_path)
    return _GLOBAL_BUS


def reset_event_bus() -> EventBus:
    """Khởi tạo lại EventBus toàn cục (phục vụ testing)."""
    global _GLOBAL_BUS
    _GLOBAL_BUS = EventBus()
    return _GLOBAL_BUS
