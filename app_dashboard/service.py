"""Read-only application service for the local training dashboard.

The service deliberately reuses :class:`PaperTradeTracker` and
:class:`PaperPortfolio` instead of duplicating PnL or lifecycle formulas in
the UI.  It never advances a trade, settles a position, trains a model, or
calls an exchange.  The scanner remains the sole writer of market state.
"""

from __future__ import annotations

import copy
import math
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Tuple

from app_version import APP_VERSION
from config import LEARNING, PAPER_PORTFOLIO, PAPER_TRACKER, TRADE_LIFECYCLE
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore


API_SCHEMA_VERSION = "4.0-alpha.1"
_TRADE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _iso_ms(value: Any) -> Optional[str]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(number / 1000.0, tz=timezone.utc).isoformat()


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


class DashboardService:
    """Compose stable JSON snapshots from the existing paper/learning stores."""

    def __init__(
        self,
        database_path: Optional[str] = None,
        *,
        cache_seconds: float = 2.0,
        refresh_seconds: float = 5.0,
        tracker_config: Any = PAPER_TRACKER,
        portfolio_config: Any = PAPER_PORTFOLIO,
        policy: Any = TRADE_LIFECYCLE,
        learning_config: Any = LEARNING,
    ):
        self.database_path = str(database_path or learning_config.database_path)
        self.cache_seconds = max(0.0, float(cache_seconds))
        self.refresh_seconds = max(1.0, float(refresh_seconds))
        self.store = LearningStore(self.database_path)
        self.tracker = PaperTradeTracker(
            self.store,
            tracker_config,
            policy,
            learning_config,
            portfolio_config,
        )
        self._lock = threading.RLock()
        self._cache: Dict[Tuple[Any, ...], Tuple[float, Any]] = {}

    def _cached(
        self,
        key: Tuple[Any, ...],
        factory: Callable[[], Any],
        *,
        ttl: Optional[float] = None,
        force: bool = False,
    ) -> Any:
        lifetime = self.cache_seconds if ttl is None else max(0.0, float(ttl))
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(key)
            if not force and cached and now - cached[0] <= lifetime:
                return copy.deepcopy(cached[1])
            value = factory()
            self._cache[key] = (now, value)
            return copy.deepcopy(value)

    @staticmethod
    def _model_summary(model: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(model, dict):
            return None
        metrics = model.get("metrics_json")
        metrics = metrics if isinstance(metrics, dict) else {}
        candidate = metrics.get("candidate")
        candidate = candidate if isinstance(candidate, dict) else {}
        economic = candidate.get("economic")
        economic = economic if isinstance(economic, dict) else {}
        portfolio = economic.get("portfolio_metrics")
        portfolio = portfolio if isinstance(portfolio, dict) else {}
        return {
            "run_id": model.get("run_id"),
            "created_at_ms": model.get("created_at_ms"),
            "created_at_utc": _iso_ms(model.get("created_at_ms")),
            "strategy_version": model.get("strategy_version"),
            "sample_count": model.get("sample_count"),
            "promoted": bool(model.get("promoted")),
            "decision_reason": model.get("decision_reason"),
            "auc": _finite(candidate.get("auc")),
            "brier": _finite(candidate.get("brier")),
            "portfolio_trades": portfolio.get("trades"),
            "portfolio_average_net_return_pct": _finite(
                portfolio.get("average_net_return_pct")
            ),
            "portfolio_profit_factor": _finite(portfolio.get("profit_factor")),
            "portfolio_max_drawdown_pct": _finite(
                portfolio.get("max_drawdown_pct")
            ),
        }

    def learning_summary(self, *, force: bool = False) -> Dict[str, Any]:
        def build() -> Dict[str, Any]:
            raw = self.store.status()
            samples = int(raw.get("samples") or 0)
            funding_samples = int(raw.get("samples_with_funding_snapshot") or 0)
            first_ms = raw.get("labeled_first_ms")
            last_ms = raw.get("labeled_last_ms")
            training_days = None
            if first_ms is not None and last_ms is not None:
                training_days = round(max(0, int(last_ms) - int(first_ms)) / 86_400_000, 2)
            return {
                "bars": int(raw.get("bars") or 0),
                "funding_rows": int(raw.get("funding_rows") or 0),
                "samples": samples,
                "labeled": int(raw.get("labeled") or 0),
                "pending": int(raw.get("pending") or 0),
                "funding_coverage_pct": round(100.0 * funding_samples / samples, 2)
                if samples
                else 0.0,
                "training_days": training_days,
                "label_status": dict(raw.get("label_status") or {}),
                "plan_status": dict(raw.get("plan_status") or {}),
                "last_model_run": self._model_summary(raw.get("last_model_run")),
            }

        # Counts/model registry change slowly and should not compete with the
        # scanner every time the browser polls the live positions.
        return self._cached(("learning",), build, ttl=60.0, force=force)

    def tracker_summary(self, *, force: bool = False) -> Dict[str, Any]:
        def build() -> Dict[str, Any]:
            raw = dict(self.tracker.status())
            raw.pop("portfolio", None)
            return raw

        return self._cached(("tracker",), build, ttl=10.0, force=force)

    def account_history(self, limit: int = 50, *, force: bool = False) -> list[Dict[str, Any]]:
        safe_limit = max(1, min(500, int(limit)))

        def build() -> list[Dict[str, Any]]:
            rows = self.tracker.portfolio.history(safe_limit)
            output = []
            for row in rows:
                item = dict(row)
                item["opened_at_utc"] = _iso_ms(item.get("opened_at_ms"))
                item["closed_at_utc"] = _iso_ms(item.get("closed_at_ms"))
                output.append(item)
            return output

        return self._cached(("history", safe_limit), build, ttl=10.0, force=force)

    def dashboard(
        self,
        *,
        waiting_limit: int = 100,
        position_limit: int = 100,
        history_limit: int = 50,
        force: bool = False,
    ) -> Dict[str, Any]:
        waiting_limit = max(1, min(500, int(waiting_limit)))
        position_limit = max(1, min(500, int(position_limit)))
        history_limit = max(1, min(500, int(history_limit)))

        def build() -> Dict[str, Any]:
            board = self.tracker.active_board(
                waiting_limit=waiting_limit,
                position_limit=position_limit,
            )
            generated_at_ms = _now_ms()
            return {
                "schema_version": API_SCHEMA_VERSION,
                "app_version": APP_VERSION,
                "generated_at_ms": generated_at_ms,
                "generated_at_utc": _iso_ms(generated_at_ms),
                "mode": "paper",
                "read_only": True,
                "refresh_seconds": self.refresh_seconds,
                "board": board,
                "account": dict(board.get("portfolio") or {}),
                "tracker": self.tracker_summary(force=force),
                "learning": self.learning_summary(force=force),
                "history": self.account_history(history_limit, force=force),
            }

        key = ("dashboard", waiting_limit, position_limit, history_limit)
        return self._cached(key, build, force=force)

    def trade_events(self, paper_trade_id: str) -> list[Dict[str, Any]]:
        trade_id = str(paper_trade_id or "").strip()
        if not _TRADE_ID_RE.fullmatch(trade_id):
            raise ValueError("paper_trade_id không hợp lệ")
        return self.tracker.portfolio.enrich_events(self.tracker.events(trade_id))

    def health(self) -> Dict[str, Any]:
        generated_at_ms = _now_ms()
        with self.store._connect() as conn:
            conn.execute("SELECT 1").fetchone()
        return {
            "status": "ok",
            "app_version": APP_VERSION,
            "schema_version": API_SCHEMA_VERSION,
            "generated_at_ms": generated_at_ms,
            "generated_at_utc": _iso_ms(generated_at_ms),
            "database_name": os.path.basename(self.database_path),
            "read_only": True,
        }
