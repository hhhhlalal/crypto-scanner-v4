"""Persistent paper-trade tracker cho mọi setup LONG/SHORT đã qua gate.

Module này KHÔNG gọi API đặt lệnh. Nó chỉ dùng nến đã đóng trong LearningStore
để mô phỏng causal: phát tín hiệu -> chờ retest -> khớp entry -> TP/SL/hết hạn.
Mọi thay đổi quan trọng được lưu thành event idempotent để khởi động lại bot
không làm mất trạng thái hoặc đếm trùng.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections import Counter
from types import SimpleNamespace
from typing import Any, Dict, Iterable, List, Optional, Sequence

from config import (
    LEARNING,
    DATA_QUALITY,
    PAPER_PORTFOLIO,
    PAPER_TRACKER,
    TRADE_LIFECYCLE,
)
from learning.backtest import CostModel
from learning.data_quality import timeframe_to_milliseconds
from learning.execution_simulator import effective_slippage_bps, simulate_order_size
from learning.paper_portfolio import PaperPortfolio
from learning.regime import classify_regime
from learning.store import LearningStore
from learning.trade_lifecycle import simulate_retest_plan

DATA_REPAIR_STATUS = "DATA_REPAIR_PENDING"
ACTIVE_STATUSES = frozenset(
    {"WAIT_ENTRY", "WAIT_CONFIRMATION", "OPEN", "PARTIAL_OPEN", DATA_REPAIR_STATUS}
)
WAITING_STATUSES = frozenset({"WAIT_ENTRY", "WAIT_CONFIRMATION"})
OPEN_STATUSES = frozenset({"OPEN", "PARTIAL_OPEN"})
# DATA_REPAIR_PENDING có thể là một vị thế đã fill. Nó vẫn phải được giữ mở
# trong sổ vốn và không được vô hiệu hóa cảnh báo intrabar trong lúc chờ bù nến.
OPEN_LIKE_STATUSES = OPEN_STATUSES | frozenset({DATA_REPAIR_STATUS})
NO_FILL_STATUSES = frozenset({"NO_FILL_EXPIRED", "NO_CONFIRMATION_EXPIRED"})
TP_STATUSES = frozenset({"TP1"})
SL_STATUSES = frozenset({"SL", "SL_CONSERVATIVE", "SL_AFTER_PARTIAL"})
BREAKEVEN_STATUSES = frozenset({"BREAKEVEN", "BREAKEVEN_AFTER_PARTIAL"})
TIME_EXIT_STATUSES = frozenset(
    {"TIME_STOP", "TIME_STOP_AFTER_PARTIAL", "OPEN_EXPIRED", "OPEN_EXPIRED_PARTIAL"}
)
RESOLVED_EXIT_STATUSES = TP_STATUSES | SL_STATUSES | BREAKEVEN_STATUSES | TIME_EXIT_STATUSES


def _now_ms() -> int:
    return int(time.time() * 1000)


def _number(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _iso_ms(value: Any) -> Optional[str]:
    number = _number(value)
    if number is None:
        return None
    from datetime import datetime, timezone

    return datetime.fromtimestamp(number / 1000.0, tz=timezone.utc).isoformat()


def _canonical_symbol(symbol: Any) -> str:
    """Gộp BTC/USDT và BTC/USDT:USDT khi ghép DB với universe ccxt."""
    return str(symbol or "").strip().upper().split(":", 1)[0]


def _json_dict(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    try:
        decoded = json.loads(str(value or "{}"))
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return dict(decoded) if isinstance(decoded, dict) else {}


class PaperTradeTracker:
    """Đăng ký và cập nhật vòng đời setup từ SQLite point-in-time."""

    def __init__(
        self,
        store: LearningStore,
        config: Any = PAPER_TRACKER,
        policy: Any = TRADE_LIFECYCLE,
        learning_config: Any = LEARNING,
        portfolio_config: Any = PAPER_PORTFOLIO,
    ):
        self.store = store
        self.config = config
        self.policy = policy
        self.learning_config = learning_config
        self.cost_model = CostModel(
            learning_config.fee_bps_per_side,
            learning_config.slippage_bps_per_side,
            learning_config.funding_bps_per_8h,
        )
        self.portfolio = PaperPortfolio(store, portfolio_config)

    @staticmethod
    def _universe_bundle(
        universe: Optional[Dict[str, Any]], symbol: str
    ) -> Optional[Any]:
        if not universe:
            return None
        exact = str(symbol).strip().upper()
        canonical = _canonical_symbol(exact)
        direct = universe.get(symbol) or universe.get(exact) or universe.get(canonical)
        if direct is not None:
            return direct
        for key, bundle in universe.items():
            if _canonical_symbol(key) == canonical or _canonical_symbol(
                getattr(bundle, "symbol", "")
            ) == canonical:
                return bundle
        return None

    @staticmethod
    def _trade_id(
        exchange: str,
        symbol: str,
        timeframe: str,
        signal_time_ms: int,
        strategy_version: str,
        policy_version: str,
        side: str,
    ) -> str:
        identity = "|".join(
            (
                exchange.lower(),
                symbol.upper(),
                timeframe.lower(),
                str(int(signal_time_ms)),
                strategy_version,
                policy_version,
                side.upper(),
            )
        )
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]

    @staticmethod
    def _insert_event(
        conn: Any,
        trade_id: str,
        event_type: str,
        event_time_ms: int,
        *,
        price: Optional[float] = None,
        r_multiple: Optional[float] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> int:
        before = conn.total_changes
        conn.execute(
            """
            INSERT OR IGNORE INTO paper_trade_events(
                paper_trade_id, event_type, event_time_ms, price,
                r_multiple, metadata_json, created_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trade_id,
                event_type,
                int(event_time_ms),
                _number(price),
                _number(r_multiple),
                json.dumps(metadata or {}, sort_keys=True, separators=(",", ":")),
                _now_ms(),
            ),
        )
        return conn.total_changes - before

    @staticmethod
    def _valid_geometry(side: str, entry: float, stop: float, target: float) -> bool:
        return (
            stop < entry < target
            if side == "LONG"
            else target < entry < stop
        )

    def register_setups(
        self,
        *,
        exchange: str,
        setups: Iterable[Any],
        ta_by_symbol: Dict[str, Any],
        strategy_version: str,
        timeframe: Optional[str] = None,
        universe: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Đăng ký setup mới; lặp scan/restart không tạo bản ghi trùng."""
        counters = Counter()
        new_setups: List[Dict[str, Any]] = []
        if not bool(self.config.enabled):
            return {"disabled": 1, "registered": 0, "new_setups": []}

        selected_timeframe = str(timeframe or self.config.timeframe).lower()
        now_ms = _now_ms()
        active_placeholders = ",".join("?" for _ in ACTIVE_STATUSES)

        for score in setups:
            plan = getattr(score, "trade_plan", None)
            symbol = str(getattr(score, "symbol", "")).upper()
            ta_result = ta_by_symbol.get(getattr(score, "symbol", symbol))
            if plan is None or not symbol or ta_result is None:
                counters["invalid"] += 1
                continue

            side = str(getattr(plan, "side", "")).upper()
            signal_time_ms = _number(getattr(ta_result, "as_of_ms", None))
            entry_low = _number(getattr(plan, "entry_low", None))
            entry_high = _number(getattr(plan, "entry_high", None))
            planned_entry = _number(getattr(plan, "entry", None))
            stop = _number(getattr(plan, "stop_loss", None))
            target_1 = _number(getattr(plan, "take_profit_1", None))
            target_2 = _number(getattr(plan, "take_profit_2", None))
            required = (signal_time_ms, entry_low, entry_high, planned_entry, stop, target_1)
            if side not in {"LONG", "SHORT"} or any(value is None for value in required):
                counters["invalid"] += 1
                continue

            if entry_low > entry_high:
                entry_low, entry_high = entry_high, entry_low
            if not (
                entry_low <= planned_entry <= entry_high
                and self._valid_geometry(side, planned_entry, stop, target_1)
            ):
                counters["invalid"] += 1
                continue

            trade_id = self._trade_id(
                exchange,
                symbol,
                selected_timeframe,
                int(signal_time_ms),
                strategy_version,
                str(self.policy.policy_version),
                side,
            )
            safe_features = {
                key: value
                for key, raw in dict(getattr(score, "ml_features", {}) or {}).items()
                if (value := _number(raw)) is not None
            }
            regime = classify_regime(safe_features, side=side).storage_values()
            bundle = self._universe_bundle(universe, symbol)
            max_leverage = _number(getattr(score, "max_leverage", None))
            if max_leverage is None and bundle is not None:
                max_leverage = _number(getattr(bundle, "max_leverage", None))
            liquidity = getattr(score, "liquidity", None)
            execution_rules = dict(
                getattr(bundle, "execution_rules", {}) or {}
            ) if bundle is not None else {}

            with self.store._connect() as conn:
                if conn.execute(
                    "SELECT 1 FROM paper_trades WHERE paper_trade_id=?", (trade_id,)
                ).fetchone():
                    counters["duplicate"] += 1
                    continue

                active_count = conn.execute(
                    f"""
                    SELECT COUNT(*) AS n FROM paper_trades
                    WHERE exchange=? AND symbol=? AND status IN ({active_placeholders})
                    """,
                    (exchange, symbol, *sorted(ACTIVE_STATUSES)),
                ).fetchone()["n"]
                if int(active_count) >= int(self.config.max_active_per_symbol):
                    counters["blocked_active"] += 1
                    continue

                conn.execute(
                    """
                    INSERT INTO paper_trades(
                        paper_trade_id, exchange, symbol, timeframe, signal_time_ms,
                        strategy_version, policy_version, tracking_horizon_bars,
                        require_retest_confirmation, entry_expiry_bars,
                        confirmation_max_bars, partial_tp_r, partial_tp_fraction,
                        break_even_trigger_r, time_stop_bars, time_stop_min_mfe_r,
                        side, entry_low, entry_high, planned_entry, stop_loss,
                        take_profit_1, take_profit_2, current_price_at_signal,
                        atr_at_signal, setup_score, setup_grade, total_score, verdict,
                        feature_json, regime_version, market_regime,
                        trend_regime, volatility_regime, regime_quality,
                        funding_rate, funding_rate_mean,
                        funding_interval_hours, next_funding_time_ms,
                        mark_index_basis_pct, funding_cost_pct, funding_adjusted_rr1,
                        max_leverage_at_signal, best_bid_at_signal,
                        best_ask_at_signal, spread_bps_at_signal,
                        order_book_observed_at_ms, bid_depth_notional_at_signal,
                        ask_depth_notional_at_signal,
                        order_book_imbalance_at_signal,
                        liquidity_persistence_json, exchange_rules_json,
                        economic_target_version, economic_model_run_id,
                        economic_fill_probability, economic_profit_probability,
                        economic_expected_net_r, economic_prediction_mode,
                        status, active_stop,
                        created_at_ms, updated_at_ms
                    ) VALUES (
                        :paper_trade_id, :exchange, :symbol, :timeframe,
                        :signal_time_ms, :strategy_version, :policy_version,
                        :tracking_horizon_bars, :require_retest_confirmation,
                        :entry_expiry_bars, :confirmation_max_bars, :partial_tp_r,
                        :partial_tp_fraction, :break_even_trigger_r,
                        :time_stop_bars, :time_stop_min_mfe_r, :side, :entry_low,
                        :entry_high, :planned_entry, :stop_loss, :take_profit_1,
                        :take_profit_2, :current_price_at_signal, :atr_at_signal,
                        :setup_score, :setup_grade, :total_score, :verdict,
                        :feature_json, :regime_version, :market_regime,
                        :trend_regime, :volatility_regime, :regime_quality,
                        :funding_rate, :funding_rate_mean,
                        :funding_interval_hours, :next_funding_time_ms,
                        :mark_index_basis_pct, :funding_cost_pct,
                        :funding_adjusted_rr1, :max_leverage_at_signal,
                        :best_bid_at_signal, :best_ask_at_signal,
                        :spread_bps_at_signal, :order_book_observed_at_ms,
                        :bid_depth_notional_at_signal,
                        :ask_depth_notional_at_signal,
                        :order_book_imbalance_at_signal,
                        :liquidity_persistence_json, :exchange_rules_json,
                        :economic_target_version, :economic_model_run_id,
                        :economic_fill_probability, :economic_profit_probability,
                        :economic_expected_net_r, :economic_prediction_mode,
                        'WAIT_ENTRY', :active_stop,
                        :created_at_ms, :updated_at_ms
                    )
                    """,
                    {
                        "paper_trade_id": trade_id,
                        "exchange": exchange,
                        "symbol": symbol,
                        "timeframe": selected_timeframe,
                        "signal_time_ms": int(signal_time_ms),
                        "strategy_version": strategy_version,
                        "policy_version": str(self.policy.policy_version),
                        "tracking_horizon_bars": int(self.config.horizon_bars),
                        "require_retest_confirmation": int(
                            bool(self.policy.require_retest_confirmation)
                        ),
                        "entry_expiry_bars": int(self.policy.entry_expiry_bars),
                        "confirmation_max_bars": int(self.policy.confirmation_max_bars),
                        "partial_tp_r": float(self.policy.partial_tp_r),
                        "partial_tp_fraction": float(self.policy.partial_tp_fraction),
                        "break_even_trigger_r": float(self.policy.break_even_trigger_r),
                        "time_stop_bars": int(self.policy.time_stop_bars),
                        "time_stop_min_mfe_r": float(self.policy.time_stop_min_mfe_r),
                        "side": side,
                        "entry_low": entry_low,
                        "entry_high": entry_high,
                        "planned_entry": planned_entry,
                        "stop_loss": stop,
                        "take_profit_1": target_1,
                        "take_profit_2": target_2,
                        "current_price_at_signal": _number(
                            getattr(plan, "current_price", None),
                            _number(getattr(ta_result, "last_close", None)),
                        ),
                        "atr_at_signal": _number(getattr(ta_result, "atr_primary", None)),
                        "setup_score": _number(getattr(score, "setup_score", None)),
                        "setup_grade": str(getattr(score, "setup_grade", "") or ""),
                        "total_score": _number(getattr(score, "total_score", None)),
                        "verdict": str(getattr(score, "verdict", "") or ""),
                        "feature_json": json.dumps(
                            safe_features, sort_keys=True, separators=(",", ":")
                        ),
                        **regime,
                        "funding_rate": _number(getattr(score, "funding_rate", None)),
                        "funding_rate_mean": _number(
                            getattr(score, "funding_rate_mean", None)
                        ),
                        "funding_interval_hours": _number(
                            getattr(score, "funding_interval_hours", None)
                        ),
                        "next_funding_time_ms": _number(
                            getattr(score, "next_funding_time_ms", None)
                        ),
                        "mark_index_basis_pct": _number(
                            getattr(score, "mark_index_basis_pct", None)
                        ),
                        "funding_cost_pct": _number(
                            getattr(plan, "funding_cost_pct", None)
                        ),
                        "funding_adjusted_rr1": _number(
                            getattr(plan, "funding_adjusted_rr1", None)
                        ),
                        "max_leverage_at_signal": max_leverage,
                        "best_bid_at_signal": _number(
                            getattr(liquidity, "best_bid", None)
                        ),
                        "best_ask_at_signal": _number(
                            getattr(liquidity, "best_ask", None)
                        ),
                        "spread_bps_at_signal": _number(
                            getattr(liquidity, "spread_bps", None)
                        ),
                        "order_book_observed_at_ms": _number(
                            getattr(liquidity, "observed_at_ms", None)
                        ),
                        "bid_depth_notional_at_signal": _number(
                            getattr(liquidity, "bid_notional", None)
                        ),
                        "ask_depth_notional_at_signal": _number(
                            getattr(liquidity, "ask_notional", None)
                        ),
                        "order_book_imbalance_at_signal": _number(
                            getattr(liquidity, "imbalance", None)
                        ),
                        "liquidity_persistence_json": json.dumps(
                            dict(getattr(liquidity, "persistence", {}) or {}),
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                        "exchange_rules_json": json.dumps(
                            execution_rules, sort_keys=True, separators=(",", ":")
                        ),
                        "economic_target_version": str(
                            getattr(score, "economic_target_version", "") or ""
                        ) or None,
                        "economic_model_run_id": str(
                            getattr(score, "economic_model_run_id", "") or ""
                        ) or None,
                        "economic_fill_probability": _number(
                            getattr(score, "economic_fill_probability", None)
                        ),
                        "economic_profit_probability": _number(
                            getattr(score, "economic_profit_probability", None)
                        ),
                        "economic_expected_net_r": _number(
                            getattr(score, "economic_expected_net_r", None)
                        ),
                        "economic_prediction_mode": str(
                            getattr(score, "economic_prediction_mode", "") or ""
                        ) or None,
                        "active_stop": stop,
                        "created_at_ms": now_ms,
                        "updated_at_ms": now_ms,
                    },
                )
                self._insert_event(
                    conn,
                    trade_id,
                    "SIGNAL_CREATED",
                    int(signal_time_ms),
                    price=planned_entry,
                    metadata={
                        "side": side,
                        "entry_low": entry_low,
                        "entry_high": entry_high,
                        "stop_loss": stop,
                        "take_profit_1": target_1,
                        "take_profit_2": target_2,
                        "max_leverage_at_signal": max_leverage,
                        "spread_bps_at_signal": _number(
                            getattr(liquidity, "spread_bps", None)
                        ),
                        "economic_shadow": {
                            "fill_probability": _number(
                                getattr(score, "economic_fill_probability", None)
                            ),
                            "profit_probability": _number(
                                getattr(score, "economic_profit_probability", None)
                            ),
                            "expected_net_r": _number(
                                getattr(score, "economic_expected_net_r", None)
                            ),
                            "model_run_id": getattr(
                                score, "economic_model_run_id", None
                            ),
                        },
                        "regime_snapshot": regime,
                        "exchange_rules": execution_rules,
                    },
                )
                counters["registered"] += 1
                new_setups.append({
                    "event_type": "SIGNAL_CREATED",
                    "paper_trade_id": trade_id,
                    "event_time_ms": int(signal_time_ms),
                    "symbol": symbol,
                    "side": side,
                    "previous_status": None,
                    "status": "WAIT_ENTRY",
                    "price": planned_entry,
                    "current_price": _number(getattr(plan, "current_price", None)),
                    "planned_entry": planned_entry,
                    "entry_low": entry_low,
                    "entry_high": entry_high,
                    "actual_entry_price": None,
                    "stop_loss": stop,
                    "take_profit_1": target_1,
                    "max_leverage_at_signal": max_leverage,
                    "market_regime": regime["market_regime"],
                    "trend_regime": regime["trend_regime"],
                    "volatility_regime": regime["volatility_regime"],
                    "gross_r": None,
                    "net_r": None,
                })

        return {
            "registered": int(counters["registered"]),
            "duplicate": int(counters["duplicate"]),
            "blocked_active": int(counters["blocked_active"]),
            "invalid": int(counters["invalid"]),
            "new_setups": new_setups,
        }

    def register_scalp_setups(
        self,
        *,
        exchange: str,
        scalp_signals: Iterable[Any],
        ta_by_symbol: Optional[Dict[str, Any]] = None,
        strategy_version: Optional[str] = None,
        now_ms: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Đăng ký tín hiệu Scalp chuyên gia vào paper_trades để tự động theo dõi và khớp lệnh."""
        counters = Counter()
        new_setups: List[Dict[str, Any]] = []
        if not bool(self.config.enabled):
            return {"disabled": 1, "registered": 0, "new_setups": []}

        strategy_ver = str(strategy_version or getattr(self.config, "strategy_version", "v4-scalp"))
        now = int(now_ms if now_ms is not None else _now_ms())
        active_placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
        ta_map = ta_by_symbol or {}

        for sig in scalp_signals:
            plan = getattr(sig, "trade_plan", None)
            symbol = str(getattr(sig, "symbol", "")).upper()
            ta_result = ta_map.get(symbol)
            if plan is None or not symbol:
                counters["invalid"] += 1
                continue

            side = str(getattr(plan, "side", "")).upper()
            signal_time_ms = int(_number(getattr(ta_result, "as_of_ms", None), now))
            planned_entry = float(getattr(plan, "entry", 0.0))
            stop = float(getattr(plan, "stop_loss", 0.0))
            target_1 = float(getattr(plan, "take_profit", 0.0))
            target_2 = float(getattr(plan, "take_profit_2", 0.0)) if getattr(plan, "take_profit_2", None) else None
            entry_low = float(getattr(plan, "entry_low", planned_entry * 0.999) or planned_entry * 0.999)
            entry_high = float(getattr(plan, "entry_high", planned_entry * 1.001) or planned_entry * 1.001)
            if entry_low > entry_high:
                entry_low, entry_high = entry_high, entry_low

            if not self._valid_geometry(side, planned_entry, stop, target_1):
                counters["invalid"] += 1
                continue

            trade_id = f"scalp_{exchange}_{symbol.replace('/', '_')}_{signal_time_ms}_{side}"
            with self.store._connect() as conn:
                existing = conn.execute(
                    "SELECT 1 FROM paper_trades WHERE paper_trade_id=?", (trade_id,)
                ).fetchone()
                if existing:
                    counters["duplicate"] += 1
                    continue

                active_count = conn.execute(
                    f"""
                    SELECT COUNT(*) AS n FROM paper_trades
                    WHERE exchange=? AND symbol=? AND status IN ({active_placeholders})
                    """,
                    (exchange, symbol, *sorted(ACTIVE_STATUSES)),
                ).fetchone()["n"]
                if int(active_count) >= int(self.config.max_active_per_symbol):
                    counters["blocked_active"] += 1
                    continue

                payload = {
                    "paper_trade_id": trade_id,
                    "exchange": exchange,
                    "symbol": symbol,
                    "timeframe": "5m",
                    "signal_time_ms": signal_time_ms,
                    "strategy_version": strategy_ver,
                    "policy_version": str(self.policy.policy_version),
                    "tracking_horizon_bars": 48,
                    "require_retest_confirmation": 0,
                    "entry_expiry_bars": 12,
                    "confirmation_max_bars": 4,
                    "partial_tp_r": 1.0,
                    "partial_tp_fraction": float(self.policy.partial_tp_fraction or 0.5),
                    "break_even_trigger_r": 1.0,
                    "time_stop_bars": 24,
                    "time_stop_min_mfe_r": 0.2,
                    "side": side,
                    "entry_low": entry_low,
                    "entry_high": entry_high,
                    "planned_entry": planned_entry,
                    "stop_loss": stop,
                    "take_profit_1": target_1,
                    "take_profit_2": target_2,
                    "current_price_at_signal": planned_entry,
                    "atr_at_signal": abs(planned_entry - stop),
                    "setup_score": 85.0 if getattr(sig, "ripple_confirmed", False) else 75.0,
                    "setup_grade": "A" if getattr(sig, "ripple_confirmed", False) else "B",
                    "total_score": 85.0,
                    "verdict": "ENTER_SCALP",
                    "feature_json": json.dumps({"confluence": getattr(sig, "confluence_factors", [])}),
                    "status": "WAIT_ENTRY",
                    "active_stop": stop,
                    "strategy_type": "SCALP",
                    "dca_count": 0,
                    "created_at_ms": now,
                    "updated_at_ms": now,
                }
                cols = ", ".join(payload.keys())
                vals = ", ".join(f":{k}" for k in payload.keys())
                conn.execute(f"INSERT INTO paper_trades({cols}) VALUES ({vals})", payload)
                self._insert_event(
                    conn,
                    trade_id,
                    "SCALP_REGISTERED",
                    signal_time_ms,
                    price=planned_entry,
                    metadata={"side": side, "basis": getattr(plan, "basis", "atr")},
                )
                counters["registered"] += 1
                new_setups.append({
                    "paper_trade_id": trade_id,
                    "symbol": symbol,
                    "side": side,
                    "entry": planned_entry,
                    "strategy_type": "SCALP",
                })

        return {
            "registered": int(counters["registered"]),
            "duplicate": int(counters["duplicate"]),
            "blocked_active": int(counters["blocked_active"]),
            "invalid": int(counters["invalid"]),
            "new_setups": new_setups,
        }

    def _load_future_bars(self, trade: Any, now_ms: Optional[int] = None) -> List[Any]:
        interval = timeframe_to_milliseconds(str(trade["timeframe"]))
        cutoff = int(now_ms if now_ms is not None else _now_ms()) - DATA_QUALITY.candle_close_grace_ms
        with self.store._connect() as conn:
            return conn.execute(
                """
                SELECT event_time_ms, open, high, low, close, volume
                FROM bars
                WHERE exchange=? AND symbol=? AND timeframe=? AND event_time_ms>=?
                  AND event_time_ms<? AND event_time_ms+?<=?
                ORDER BY event_time_ms ASC LIMIT ?
                """,
                (
                    trade["exchange"],
                    trade["symbol"],
                    trade["timeframe"],
                    int(trade["signal_time_ms"]),
                    int(trade["signal_time_ms"]) + int(trade["tracking_horizon_bars"]) * interval,
                    interval, cutoff,
                    int(trade["tracking_horizon_bars"]),
                ),
            ).fetchall()

    def sync_active_bars(
        self, *, exchange: str, universe: Dict[str, Any]
    ) -> Dict[str, int]:
        """Lưu path đủ dài cho setup active từ frame đã fetch sẵn.

        Recorder ML mặc định chỉ ghi ba nến cuối để nhẹ. Tracker cần nhiều hơn
        khi bot vừa restart hoặc từng offline. Mặc định chép cả frame đã fetch
        của riêng các coin đang theo dõi; không phát sinh request mạng mới.
        """
        if not bool(self.config.enabled):
            return {"active_series": 0, "new_bars": 0}
        placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
        with self.store._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT symbol, timeframe, MAX(tracking_horizon_bars) AS horizon
                FROM paper_trades
                WHERE exchange=? AND status IN ({placeholders})
                GROUP BY symbol, timeframe
                """,
                (exchange, *sorted(ACTIVE_STATUSES)),
            ).fetchall()

        inserted = 0
        synced = 0
        for row in rows:
            bundle = self._universe_bundle(universe, row["symbol"])
            frame = (
                getattr(bundle, "ohlcv", {}).get(row["timeframe"])
                if bundle is not None else None
            )
            if frame is None or frame.empty:
                continue
            inserted += self.store.append_bars(
                exchange,
                row["symbol"],
                row["timeframe"],
                frame,
                tail=int(getattr(self.config, "backfill_tail_bars", 0)) or None,
            )
            synced += 1
        return {"active_series": synced, "new_bars": inserted}

    @staticmethod
    def _policy_for_trade(trade: Any) -> Any:
        """Khôi phục đúng policy đã snapshot khi setup được phát hiện."""
        return SimpleNamespace(
            policy_version=str(trade["policy_version"]),
            require_retest_confirmation=bool(trade["require_retest_confirmation"]),
            entry_expiry_bars=int(trade["entry_expiry_bars"]),
            confirmation_max_bars=int(trade["confirmation_max_bars"]),
            partial_tp_r=float(trade["partial_tp_r"]),
            partial_tp_fraction=float(trade["partial_tp_fraction"]),
            break_even_trigger_r=float(trade["break_even_trigger_r"]),
            time_stop_bars=int(trade["time_stop_bars"]),
            time_stop_min_mfe_r=float(trade["time_stop_min_mfe_r"]),
        )

    def _cost_r(
        self,
        trade: Any,
        result: Dict[str, Any],
        bars: Sequence[Any],
        interval_ms: int,
    ) -> Dict[str, Optional[float]]:
        entry = _number(result.get("actual_entry_price"))
        fill_time_ms = _number(result.get("fill_time_ms"))
        if entry is None or fill_time_ms is None:
            return {
                "gross_r": None,
                "cost_r": None,
                "net_r": None,
                "realized_funding_rate_sum_long": None,
            }

        risk_pct = abs(entry - float(trade["stop_loss"])) / entry * 100.0
        if risk_pct <= 0:
            return {
                "gross_r": _number(result.get("plan_r_multiple")),
                "cost_r": None,
                "net_r": None,
                "realized_funding_rate_sum_long": None,
            }

        event_end_ms = result.get("outcome_time_ms")
        if event_end_ms is None and bars:
            event_end_ms = int(bars[-1]["event_time_ms"])
        funding_exit_ms = int(event_end_ms) + interval_ms if event_end_ms is not None else int(fill_time_ms)
        holding_hours = max(0.0, (funding_exit_ms - int(fill_time_ms)) / 3_600_000.0)

        # Dùng settlement thật nếu DB có coverage; nếu thiếu, CostModel sẽ
        # fallback về funding snapshot tại đúng thời điểm phát tín hiệu.
        realized_funding = self._realized_funding_sum(
            trade,
            int(fill_time_ms),
            funding_exit_ms,
        )
        dynamic_cost_model = CostModel(
            self.cost_model.fee_bps_per_side,
            effective_slippage_bps(
                self.cost_model.slippage_bps_per_side,
                trade["spread_bps_at_signal"],
            ),
            self.cost_model.funding_bps_per_8h,
        )
        cost_pct = dynamic_cost_model.round_trip_cost_pct(
            holding_hours,
            side=trade["side"],
            funding_rate=trade["funding_rate"],
            funding_rate_mean=trade["funding_rate_mean"],
            funding_interval_hours=trade["funding_interval_hours"],
            next_funding_time_ms=trade["next_funding_time_ms"],
            entry_time_ms=int(fill_time_ms),
            exit_time_ms=funding_exit_ms,
            realized_funding_rate_sum_long=realized_funding,
        )
        gross_r = _number(result.get("plan_r_multiple"), 0.0) or 0.0
        cost_r = cost_pct / risk_pct
        return {
            "gross_r": gross_r,
            "cost_r": cost_r,
            "net_r": gross_r - cost_r,
            "realized_funding_rate_sum_long": _number(realized_funding),
        }

    def _realized_funding_sum(
        self, trade: Any, entry_time_ms: int, exit_time_ms: int
    ) -> Optional[float]:
        """Tính funding settlement thật bằng range query có index.

        ``0.0`` nghĩa kỳ kế tiếp có dữ liệu nhưng xảy ra sau lúc thoát;
        ``None`` nghĩa đoạn thời gian chưa đủ coverage và phải dùng snapshot.
        """
        canonical_symbol = str(trade["symbol"]).split(":", 1)[0].upper()
        with self.store._connect() as conn:
            first = conn.execute(
                """
                SELECT funding_time_ms FROM funding_rates
                WHERE exchange=? AND symbol=? AND funding_time_ms>?
                ORDER BY funding_time_ms LIMIT 1
                """,
                (trade["exchange"], canonical_symbol, int(entry_time_ms)),
            ).fetchone()
            if first is None:
                return None
            interval_hours = _number(trade["funding_interval_hours"], 8.0) or 8.0
            max_gap_ms = max(2.0, interval_hours * 1.5) * 3_600_000
            if int(first["funding_time_ms"]) - int(entry_time_ms) > max_gap_ms:
                return None
            row = conn.execute(
                """
                SELECT COALESCE(SUM(funding_rate), 0.0) AS total
                FROM funding_rates
                WHERE exchange=? AND symbol=?
                  AND funding_time_ms>? AND funding_time_ms<=?
                """,
                (
                    trade["exchange"],
                    canonical_symbol,
                    int(entry_time_ms),
                    int(exit_time_ms),
                ),
            ).fetchone()
        return float(row["total"])

    def _write_evaluation(
        self,
        trade: Any,
        result: Dict[str, Any],
        bars: Sequence[Any],
        interval_ms: int,
        policy: Any,
    ) -> bool:
        trade_id = str(trade["paper_trade_id"])
        status = str(result.get("plan_status") or "INVALID_PLAN")
        costs = self._cost_r(trade, result, bars, interval_ms)
        evaluated_ms = (
            int(bars[-1]["event_time_ms"]) + interval_ms
            if bars
            else int(trade["signal_time_ms"])
        )
        now_ms = _now_ms()
        changed = any(
            (
                trade["status"] != status,
                trade["entry_touch_time_ms"] != result.get("entry_touch_time_ms"),
                trade["fill_time_ms"] != result.get("fill_time_ms"),
                trade["partial_time_ms"] != result.get("partial_time_ms"),
                trade["exit_time_ms"] != result.get("outcome_time_ms"),
            )
        )

        with self.store._connect() as conn:
            if status == DATA_REPAIR_STATUS:
                expected_ms = result.get("data_gap_expected_ms")
                conn.execute(
                    """
                    UPDATE paper_trades SET
                        data_gap_expected_ms=?,
                        data_gap_detected_at_ms=COALESCE(data_gap_detected_at_ms, ?),
                        data_gap_repair_attempts=COALESCE(data_gap_repair_attempts, 0) + 1
                    WHERE paper_trade_id=?
                    """,
                    (expected_ms, now_ms, trade_id),
                )
                if trade["status"] != DATA_REPAIR_STATUS:
                    self._insert_event(
                        conn,
                        trade_id,
                        DATA_REPAIR_STATUS,
                        int(expected_ms or evaluated_ms),
                        price=result.get("current_price"),
                        metadata={
                            "expected_ms": expected_ms,
                            "actual_ms": result.get("data_gap_actual_ms"),
                            "missing_bars": result.get("data_gap_missing_bars"),
                            "retryable": True,
                        },
                    )
            elif trade["status"] == DATA_REPAIR_STATUS:
                conn.execute(
                    """
                    UPDATE paper_trades SET data_gap_expected_ms=NULL,
                        data_gap_recovered_at_ms=?
                    WHERE paper_trade_id=?
                    """,
                    (now_ms, trade_id),
                )
                self._insert_event(
                    conn,
                    trade_id,
                    "DATA_REPAIR_RECOVERED",
                    evaluated_ms,
                    price=result.get("current_price"),
                    metadata={"resumed_status": status},
                )
            if trade["entry_touch_time_ms"] is None and result.get("entry_touch_time_ms") is not None:
                self._insert_event(
                    conn,
                    trade_id,
                    "ENTRY_TOUCHED",
                    int(result["entry_touch_time_ms"]),
                    price=float(trade["planned_entry"]),
                    metadata={
                        "entry_low": trade["entry_low"],
                        "entry_high": trade["entry_high"],
                    },
                )
            if trade["fill_time_ms"] is None and result.get("fill_time_ms") is not None:
                self._insert_event(
                    conn,
                    trade_id,
                    "ENTRY_FILLED",
                    int(result["fill_time_ms"]),
                    price=result.get("actual_entry_price"),
                    metadata={"confirmation_time_ms": result.get("confirmation_time_ms")},
                )
            if trade["partial_time_ms"] is None and result.get("partial_time_ms") is not None:
                entry = _number(result.get("actual_entry_price"), float(trade["planned_entry"]))
                risk = abs(float(entry) - float(trade["stop_loss"]))
                direction = 1.0 if trade["side"] == "LONG" else -1.0
                partial_price = float(entry) + direction * risk * float(policy.partial_tp_r)
                self._insert_event(
                    conn,
                    trade_id,
                    "PARTIAL_TP",
                    int(result["partial_time_ms"]),
                    price=partial_price,
                    r_multiple=float(policy.partial_tp_r),
                )
            if trade["status"] in ACTIVE_STATUSES and status not in ACTIVE_STATUSES:
                self._insert_event(
                    conn,
                    trade_id,
                    status,
                    int(result.get("outcome_time_ms") or evaluated_ms),
                    price=result.get("exit_price"),
                    r_multiple=costs["net_r"],
                    metadata={
                        "gross_r": costs["gross_r"],
                        "cost_r": costs["cost_r"],
                    },
                )

            conn.execute(
                """
                UPDATE paper_trades SET
                    status=?, entry_touch_time_ms=?, confirmation_time_ms=?,
                    fill_time_ms=?, actual_entry_price=?, partial_time_ms=?,
                    exit_time_ms=?, exit_price=?, wait_bars=?, holding_bars=?,
                    mfe_pct=?, mae_pct=?, mfe_r=?, mae_r=?, gross_r=?, cost_r=?,
                    net_r=?, realized_funding_rate_sum_long=?, last_mark_price=COALESCE(?, last_mark_price),
                    active_stop=COALESCE(?, active_stop), break_even_armed=?, last_evaluated_ms=?,
                    updated_at_ms=?
                WHERE paper_trade_id=?
                """,
                (
                    status,
                    result.get("entry_touch_time_ms"),
                    result.get("confirmation_time_ms"),
                    result.get("fill_time_ms"),
                    result.get("actual_entry_price"),
                    result.get("partial_time_ms"),
                    result.get("outcome_time_ms") if status not in ACTIVE_STATUSES else None,
                    result.get("exit_price") if status not in ACTIVE_STATUSES else None,
                    result.get("wait_bars"),
                    result.get("holding_bars"),
                    result.get("mfe_pct"),
                    result.get("mae_pct"),
                    result.get("mfe_r"),
                    result.get("mae_r"),
                    costs["gross_r"],
                    costs["cost_r"],
                    costs["net_r"],
                    costs["realized_funding_rate_sum_long"],
                    result.get("current_price"),
                    result.get("active_stop"),
                    int(bool(result.get("break_even_armed"))),
                    evaluated_ms,
                    now_ms,
                    trade_id,
                ),
            )
        return changed

    def _transition_record(
        self,
        trade: Any,
        result: Dict[str, Any],
        bars: Sequence[Any],
        interval_ms: int,
    ) -> Optional[Dict[str, Any]]:
        """Tạo một thông báo duy nhất cho thay đổi quan trọng nhất của lượt replay."""
        previous_status = str(trade["status"])
        status = str(result.get("plan_status") or "INVALID_PLAN")
        if status == DATA_REPAIR_STATUS:
            event_type = DATA_REPAIR_STATUS
            event_time_ms = result.get("data_gap_expected_ms")
            price = result.get("current_price")
        elif previous_status == DATA_REPAIR_STATUS and status in ACTIVE_STATUSES:
            event_type = "DATA_REPAIR_RECOVERED"
            event_time_ms = (
                int(bars[-1]["event_time_ms"]) + interval_ms
                if bars else trade["signal_time_ms"]
            )
            price = result.get("current_price")
        elif status not in ACTIVE_STATUSES:
            event_type = status
            event_time_ms = result.get("outcome_time_ms")
            price = result.get("exit_price") or result.get("current_price")
        elif trade["fill_time_ms"] is None and result.get("fill_time_ms") is not None:
            event_type = "ENTRY_FILLED"
            event_time_ms = result.get("fill_time_ms")
            price = result.get("actual_entry_price")
        elif trade["partial_time_ms"] is None and result.get("partial_time_ms") is not None:
            event_type = "PARTIAL_TP"
            event_time_ms = result.get("partial_time_ms")
            price = result.get("current_price")
        elif (
            trade["entry_touch_time_ms"] is None
            and result.get("entry_touch_time_ms") is not None
        ):
            event_type = "ENTRY_TOUCHED"
            event_time_ms = result.get("entry_touch_time_ms")
            price = trade["planned_entry"]
        elif status != previous_status:
            event_type = "STATUS_CHANGED"
            event_time_ms = (
                int(bars[-1]["event_time_ms"]) + interval_ms
                if bars else trade["signal_time_ms"]
            )
            price = result.get("current_price")
        else:
            return None

        costs = self._cost_r(trade, result, bars, interval_ms)
        return {
            "event_type": event_type,
            "paper_trade_id": str(trade["paper_trade_id"]),
            "event_time_ms": int(event_time_ms or trade["signal_time_ms"]),
            "symbol": str(trade["symbol"]),
            "side": str(trade["side"]),
            "previous_status": previous_status,
            "status": status,
            "price": _number(price),
            "current_price": _number(result.get("current_price")),
            "planned_entry": _number(trade["planned_entry"]),
            "entry_low": _number(trade["entry_low"]),
            "entry_high": _number(trade["entry_high"]),
            "actual_entry_price": _number(result.get("actual_entry_price")),
            "stop_loss": _number(trade["stop_loss"]),
            "take_profit_1": _number(trade["take_profit_1"]),
            "gross_r": costs["gross_r"],
            "net_r": costs["net_r"],
        }

    def update_active(self, *, now_ms: Optional[int] = None) -> Dict[str, Any]:
        """Replay causal toàn bộ path đang có; an toàn khi gọi lặp/restart."""
        if not bool(self.config.enabled):
            return {"disabled": True, "evaluated": 0, "transitions": []}

        placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
        with self.store._connect() as conn:
            trades = conn.execute(
                f"""
                SELECT * FROM paper_trades WHERE status IN ({placeholders})
                ORDER BY signal_time_ms, paper_trade_id
                """,
                tuple(sorted(ACTIVE_STATUSES)),
            ).fetchall()
        counters = Counter()
        transitions: List[Dict[str, Any]] = []
        now = int(now_ms if now_ms is not None else _now_ms())
        for trade in trades:
            bars = self._load_future_bars(trade, now)
            interval_ms = timeframe_to_milliseconds(str(trade["timeframe"]))
            policy = self._policy_for_trade(trade)
            # Replay only the contiguous prefix. A later gap must not hide
            # a TP/SL already observed before it, or erase a confirmed fill.
            contiguous = []
            for bar in bars:
                if int(bar["event_time_ms"]) != int(trade["signal_time_ms"]) + len(contiguous) * interval_ms:
                    break
                contiguous.append(bar)
            result = simulate_retest_plan(
                trade, contiguous, interval_ms=interval_ms, policy=policy,
                observation_complete=len(contiguous) >= int(trade["tracking_horizon_bars"]),
            )
            due_bars = min(int(trade["tracking_horizon_bars"]), max(0,
                (now - DATA_QUALITY.candle_close_grace_ms - int(trade["signal_time_ms"])) // interval_ms))
            if len(contiguous) < due_bars and result.get("plan_status") in ACTIVE_STATUSES:
                expected_ms = int(trade["signal_time_ms"]) + len(contiguous) * interval_ms
                actual_ms = int(bars[len(contiguous)]["event_time_ms"]) if len(contiguous) < len(bars) else None
                result.update(plan_status=DATA_REPAIR_STATUS, data_gap_expected_ms=expected_ms,
                    data_gap_actual_ms=actual_ms,
                    data_gap_missing_bars=max(1, (actual_ms-expected_ms)//interval_ms) if actual_ms else 1)
                # A pruned prefix cannot revoke entry/partial events observed
                # earlier. Keep those until historical bars can reconstruct it.
                for key in ("entry_touch_time_ms", "confirmation_time_ms", "fill_time_ms",
                            "actual_entry_price", "partial_time_ms", "active_stop"):
                    if result.get(key) is None:
                        result[key] = trade[key]
                if trade["break_even_armed"]:
                    result["break_even_armed"] = True
                counters["data_gap"] += 1
            bars = contiguous
            if self._write_evaluation(trade, result, bars, interval_ms, policy):
                counters["changed"] += 1
                transition = self._transition_record(trade, result, bars, interval_ms)
                if transition is not None:
                    transitions.append(transition)
            counters["evaluated"] += 1
            counters[f"status:{result.get('plan_status', 'UNKNOWN')}"] += 1

        portfolio_update = self.portfolio.sync()
        intrabar_reconciliation = self._reconcile_intrabar_alerts()
        transitions = self.portfolio.enrich_events(transitions)
        return {
            "evaluated": int(counters["evaluated"]),
            "changed": int(counters["changed"]),
            "data_gap": int(counters["data_gap"]),
            "current_status": {
                key.split(":", 1)[1]: int(value)
                for key, value in sorted(counters.items())
                if key.startswith("status:")
            },
            "transitions": transitions,
            "portfolio": portfolio_update,
            "intrabar_reconciliation": intrabar_reconciliation,
        }

    @staticmethod
    def _universe_mark_map(universe: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        """Lấy mark/last live mà không dùng nó để đánh giá outcome."""
        output: Dict[str, Dict[str, Any]] = {}
        for key, bundle in (universe or {}).items():
            mark = _number(getattr(bundle, "mark_price", None))
            source = "futures_mark"
            if mark is None or mark <= 0:
                mark = _number(getattr(bundle, "last_price", None))
                source = "ticker_last"
            if mark is None or mark <= 0:
                continue

            mark_time_ms = _number(getattr(bundle, "as_of_ms", None))
            if mark_time_ms is None:
                fetched_at = _number(getattr(bundle, "fetched_at", None))
                mark_time_ms = fetched_at * 1000.0 if fetched_at is not None else _now_ms()
            payload = {
                "price": float(mark),
                "time_ms": int(mark_time_ms),
                "source": source,
            }
            aliases = {
                str(key).strip().upper(),
                str(getattr(bundle, "symbol", key)).strip().upper(),
                _canonical_symbol(key),
                _canonical_symbol(getattr(bundle, "symbol", key)),
            }
            for alias in aliases:
                if alias:
                    output[alias] = payload
        return output

    def refresh_live_marks(self, universe: Dict[str, Any]) -> Dict[str, int]:
        """Lưu giá quan sát live riêng khỏi mark của nến đóng.

        Nhờ vậy một terminal chạy ``paper-board --watch`` vẫn đọc được PnL
        mới nhất do scanner chính ghi vào SQLite, trong khi backtest/TP/SL chỉ
        tiếp tục sử dụng ``last_mark_price`` từ nến đã đóng.
        """
        if not bool(self.config.enabled):
            return {"active": 0, "updated": 0, "missing": 0}

        marks = self._universe_mark_map(universe)
        placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
        with self.store._connect() as conn:
            trades = conn.execute(
                f"""
                SELECT paper_trade_id, symbol FROM paper_trades
                WHERE status IN ({placeholders})
                """,
                tuple(sorted(ACTIVE_STATUSES)),
            ).fetchall()
            updated = 0
            missing = 0
            for trade in trades:
                exact = str(trade["symbol"]).strip().upper()
                mark = marks.get(exact) or marks.get(_canonical_symbol(exact))
                if mark is None:
                    missing += 1
                    continue
                cursor = conn.execute(
                    """
                    UPDATE paper_trades
                    SET live_mark_price=?, live_mark_time_ms=?, live_mark_source=?
                    WHERE paper_trade_id=? AND COALESCE(live_mark_time_ms,0)<=?
                    """,
                    (
                        mark["price"],
                        mark["time_ms"],
                        mark["source"],
                        trade["paper_trade_id"],
                        mark["time_ms"],
                    ),
                )
                updated += cursor.rowcount
        return {"active": len(trades), "updated": updated, "missing": missing}

    def update_with_live_prices(
        self,
        quotes: Dict[str, Dict[str, Any]],
        *,
        now_ms: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Khớp lệnh và chốt lời/cắt lỗ theo đúng giá live thời gian thực (không chờ nến đóng).

        Cho phép người dùng theo dõi và khớp lệnh tức thời theo tick giá live mới nhất
        nhận được từ Binance WebSocket hoặc REST fallback.
        """
        if not bool(self.config.enabled) or not quotes:
            return {"evaluated": 0, "filled": 0, "exited": 0, "dca_count": 0, "dca_scale_ins": 0, "transitions": []}

        try:
            from live_prices import contract_id
        except ImportError:
            contract_id = lambda ex, s: None

        now = int(now_ms if now_ms is not None else _now_ms())
        placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
        transitions: List[Dict[str, Any]] = []
        filled_count = 0
        exited_count = 0
        dca_count = 0

        with self.store._connect() as conn:
            trades = conn.execute(
                f"""
                SELECT * FROM paper_trades
                WHERE status IN ({placeholders})
                ORDER BY signal_time_ms, paper_trade_id
                """,
                tuple(sorted(ACTIVE_STATUSES)),
            ).fetchall()

            for trade in trades:
                sym = str(trade["symbol"]).strip().upper()
                c_sym = _canonical_symbol(sym)
                base = sym.split("/")[0]
                contract = contract_id(trade["exchange"], sym)
                # Tìm quote phù hợp theo thứ tự ưu tiên
                quote = (
                    quotes.get(sym)
                    or quotes.get(c_sym)
                    or (quotes.get(contract) if contract else None)
                    or quotes.get(f"{base}/USDT")
                    or (quotes.get("PAXG/USDT") if base in ("XAU", "GOLD") else None)
                    or (quotes.get("PAXGUSDT") if base in ("XAU", "GOLD") else None)
                )
                if not quote:
                    continue

                price = _number(quote.get("price"))
                if price is None or price <= 0:
                    continue
                quote_time_ms = int(
                    _number(
                        quote.get("event_ms")
                        or quote.get("time_ms")
                        or quote.get("received_ms"),
                        now,
                    )
                    or now
                )
                source = str(quote.get("source") or "live_price")
                trade_id = trade["paper_trade_id"]
                status = str(trade["status"])
                side = str(trade["side"]).upper()
                direction = 1.0 if side == "LONG" else -1.0
                policy = self._policy_for_trade(trade)

                # Cập nhật live mark price
                conn.execute(
                    """
                    UPDATE paper_trades
                    SET live_mark_price=?, live_mark_time_ms=?, live_mark_source=?
                    WHERE paper_trade_id=? AND COALESCE(live_mark_time_ms, 0) <= ?
                    """,
                    (price, quote_time_ms, source, trade_id, quote_time_ms),
                )

                # 1. Xử lý khớp lệnh vào (ENTRY FILL) cho lệnh đang chờ (WAIT_ENTRY / WAIT_CONFIRMATION)
                if status in ("WAIT_ENTRY", "WAIT_CONFIRMATION"):
                    entry_low = float(trade["entry_low"])
                    entry_high = float(trade["entry_high"])
                    planned_entry = float(trade["planned_entry"])
                    stop_loss = float(trade["stop_loss"])

                    # Điều kiện khớp lệnh live:
                    # LONG: giá live nằm trong vùng entry [entry_low, entry_high] hoặc chạm/vượt planned_entry (và chưa thủng SL)
                    # SHORT: giá live nằm trong vùng entry [entry_low, entry_high] hoặc chạm/vượt planned_entry (và chưa vượt SL)
                    touches_zone = entry_low <= price <= entry_high
                    can_fill = False
                    if side == "LONG":
                        can_fill = (touches_zone or price <= planned_entry) and price > stop_loss
                    elif side == "SHORT":
                        can_fill = (touches_zone or price >= planned_entry) and price < stop_loss

                    if can_fill:
                        touch_time = int(trade["entry_touch_time_ms"] or quote_time_ms)
                        fill_time = quote_time_ms
                        actual_entry = price

                        if trade["entry_touch_time_ms"] is None:
                            self._insert_event(
                                conn,
                                trade_id,
                                "ENTRY_TOUCHED",
                                touch_time,
                                price=planned_entry,
                                metadata={
                                    "entry_low": entry_low,
                                    "entry_high": entry_high,
                                    "source": source,
                                },
                            )

                        self._insert_event(
                            conn,
                            trade_id,
                            "ENTRY_FILLED",
                            fill_time,
                            price=actual_entry,
                            metadata={
                                "confirmation_time_ms": fill_time,
                                "source": source,
                                "fill_type": "live_price",
                            },
                        )

                        conn.execute(
                            """
                            UPDATE paper_trades
                            SET status='OPEN', entry_touch_time_ms=?, confirmation_time_ms=?,
                                fill_time_ms=?, actual_entry_price=?, active_stop=?,
                                last_mark_price=?, last_evaluated_ms=?, updated_at_ms=?
                            WHERE paper_trade_id=?
                            """,
                            (
                                touch_time,
                                fill_time,
                                fill_time,
                                actual_entry,
                                stop_loss,
                                actual_entry,
                                fill_time,
                                now,
                                trade_id,
                            ),
                        )
                        filled_count += 1
                        transitions.append({
                            "paper_trade_id": trade_id,
                            "symbol": trade["symbol"],
                            "event_type": "ENTRY_FILLED",
                            "event_time_ms": fill_time,
                            "price": actual_entry,
                            "source": source,
                            "side": side,
                        })
                    continue

                # 2. Xử lý Chốt Lời / Cắt Lỗ theo giá live cho vị thế đang mở (OPEN / PARTIAL_OPEN)
                if status in ("OPEN", "PARTIAL_OPEN") and trade["fill_time_ms"] is not None:
                    entry = float(trade["actual_entry_price"] or trade["planned_entry"])
                    stop_loss = float(trade["stop_loss"])
                    active_stop = float(
                        trade["active_stop"] if trade["active_stop"] is not None else stop_loss
                    )
                    risk = abs(entry - stop_loss)
                    if risk <= 0:
                        continue

                    target_1 = float(trade["take_profit_1"])
                    target_2 = (
                        float(trade["take_profit_2"])
                        if trade["take_profit_2"] is not None
                        else None
                    )

                    # Kiểm tra và tự động kích hoạt DCA nếu sóng ổn (Scale-In / Pyramiding)
                    try:
                        from config import SCALP
                        from scalp_engine import evaluate_dca_eligibility
                        strat = str(trade["strategy_type"] or "WAVE").upper() if "strategy_type" in trade.keys() else "WAVE"
                        if getattr(SCALP, "dca_enabled", True) and strat == "SCALP":
                            dca_eval = evaluate_dca_eligibility(
                                dict(trade), price, max_dca_steps=int(getattr(SCALP, "dca_max_steps", 2))
                            )
                            if dca_eval.get("eligible"):
                                next_step = int(dca_eval["next_dca_step"])
                                new_avg = float(dca_eval["new_avg_entry"])
                                new_stop = float(dca_eval["new_stop_loss"])
                                vol_mult = float(dca_eval.get("volume_multiplier", 0.5))

                                conn.execute(
                                    """
                                    UPDATE paper_trades
                                    SET dca_count=?, dca_last_time_ms=?, dca_last_price=?,
                                        dca_avg_entry_price=?, actual_entry_price=?, active_stop=?,
                                        dca_total_risk_multiplier=COALESCE(dca_total_risk_multiplier, 1.0) + ?,
                                        updated_at_ms=?
                                    WHERE paper_trade_id=?
                                    """,
                                    (
                                        next_step,
                                        quote_time_ms,
                                        price,
                                        new_avg,
                                        new_avg,
                                        new_stop,
                                        vol_mult,
                                        now,
                                        trade_id,
                                    ),
                                )
                                self._insert_event(
                                    conn,
                                    trade_id,
                                    "DCA_SCALE_IN",
                                    quote_time_ms,
                                    price=price,
                                    metadata={
                                        "dca_step": next_step,
                                        "reason": dca_eval.get("reason"),
                                        "new_avg_entry": new_avg,
                                        "new_stop": new_stop,
                                        "source": source,
                                    },
                                )
                                transitions.append({
                                    "paper_trade_id": trade_id,
                                    "symbol": trade["symbol"],
                                    "event_type": "DCA_SCALE_IN",
                                    "event_time_ms": quote_time_ms,
                                    "price": price,
                                    "dca_step": next_step,
                                    "new_avg_entry": new_avg,
                                    "reason": dca_eval.get("reason"),
                                })
                                dca_count += 1
                                entry = new_avg
                                active_stop = new_stop
                                risk = abs(entry - active_stop)
                    except Exception:
                        pass

                    # Cập nhật MFE / MAE theo giá live
                    cur_pnl_pct = (price - entry) / entry * 100.0 * direction
                    cur_r = (price - entry) / risk * direction
                    mfe_pct = max(float(trade["mfe_pct"] or 0.0), max(0.0, cur_pnl_pct))
                    mae_pct = max(float(trade["mae_pct"] or 0.0), max(0.0, -cur_pnl_pct))
                    mfe_r = max(float(trade["mfe_r"] or 0.0), max(0.0, cur_r))
                    mae_r = max(float(trade["mae_r"] or 0.0), max(0.0, -cur_r))

                    # Chi phí trượt giá & phí sàn ước tính (round-trip)
                    cost_pct = (
                        2.0
                        * (float(LEARNING.fee_bps_per_side) + float(LEARNING.slippage_bps_per_side))
                        / 10000.0
                        * 100.0
                    )
                    cost_r = (cost_pct / (risk / entry * 100.0)) if risk > 0 else 0.0

                    new_status: Optional[str] = None
                    exit_price: Optional[float] = None
                    partial_taken = (status == "PARTIAL_OPEN") or (trade["partial_time_ms"] is not None)

                    # A. Kiểm tra Take Profit 2
                    if target_2 is not None and (
                        (side == "LONG" and price >= target_2)
                        or (side == "SHORT" and price <= target_2)
                    ):
                        new_status = "TP1"
                        exit_price = price

                    # B. Kiểm tra Take Profit 1
                    elif (side == "LONG" and price >= target_1) or (
                        side == "SHORT" and price <= target_1
                    ):
                        if (
                            status == "OPEN"
                            and float(policy.partial_tp_fraction) > 0
                            and target_2 is not None
                        ):
                            # Chốt lời từng phần (Partial TP) và dời SL về hòa vốn (Break-Even)
                            conn.execute(
                                """
                                UPDATE paper_trades
                                SET status='PARTIAL_OPEN', partial_time_ms=?, active_stop=?,
                                    break_even_armed=1, mfe_pct=?, mae_pct=?, mfe_r=?, mae_r=?,
                                    last_evaluated_ms=?, updated_at_ms=?
                                WHERE paper_trade_id=?
                                """,
                                (
                                    quote_time_ms,
                                    entry,
                                    mfe_pct,
                                    mae_pct,
                                    mfe_r,
                                    mae_r,
                                    quote_time_ms,
                                    now,
                                    trade_id,
                                ),
                            )
                            self._insert_event(
                                conn,
                                trade_id,
                                "PARTIAL_TP",
                                quote_time_ms,
                                price=price,
                                r_multiple=float(policy.partial_tp_r),
                                metadata={"source": source, "fill_type": "live_price"},
                            )
                            transitions.append({
                                "paper_trade_id": trade_id,
                                "symbol": trade["symbol"],
                                "event_type": "PARTIAL_TP",
                                "event_time_ms": quote_time_ms,
                                "price": price,
                                "source": source,
                            })
                            continue
                        else:
                            new_status = "TP1"
                            exit_price = price

                    # C. Kiểm tra Stop Loss / Break Even
                    elif (side == "LONG" and price <= active_stop) or (
                        side == "SHORT" and price >= active_stop
                    ):
                        is_be = bool(trade["break_even_armed"]) and (
                            abs(active_stop - entry) / entry < 0.002
                        )
                        if is_be:
                            new_status = "BREAKEVEN_AFTER_PARTIAL" if partial_taken else "BREAKEVEN"
                        else:
                            new_status = "SL_AFTER_PARTIAL" if partial_taken else "SL"
                        exit_price = price

                    if new_status and exit_price is not None:
                        exit_time = quote_time_ms
                        cur_exit_r = (exit_price - entry) / risk * direction
                        if partial_taken:
                            p_frac = max(0.0, min(1.0, float(policy.partial_tp_fraction or 0.5)))
                            p_r = float(policy.partial_tp_r or 1.0)
                            gross_r = (p_frac * p_r) + ((1.0 - p_frac) * cur_exit_r)
                        else:
                            gross_r = cur_exit_r
                        net_r = gross_r - cost_r

                        conn.execute(
                            """
                            UPDATE paper_trades
                            SET status=?, exit_time_ms=?, exit_price=?, gross_r=?, cost_r=?,
                                net_r=?, mfe_pct=?, mae_pct=?, mfe_r=?, mae_r=?,
                                last_mark_price=?, last_evaluated_ms=?, updated_at_ms=?
                            WHERE paper_trade_id=?
                            """,
                            (
                                new_status,
                                exit_time,
                                exit_price,
                                gross_r,
                                cost_r,
                                net_r,
                                mfe_pct,
                                mae_pct,
                                mfe_r,
                                mae_r,
                                exit_price,
                                exit_time,
                                now,
                                trade_id,
                            ),
                        )
                        self._insert_event(
                            conn,
                            trade_id,
                            new_status,
                            exit_time,
                            price=exit_price,
                            r_multiple=net_r,
                            metadata={
                                "gross_r": gross_r,
                                "cost_r": cost_r,
                                "source": source,
                                "exit_type": "live_price",
                            },
                        )
                        exited_count += 1
                        transitions.append({
                            "paper_trade_id": trade_id,
                            "symbol": trade["symbol"],
                            "event_type": new_status,
                            "event_time_ms": exit_time,
                            "price": exit_price,
                            "r_multiple": net_r,
                            "source": source,
                        })
                    else:
                        # Chỉ cập nhật MFE/MAE
                        conn.execute(
                            """
                            UPDATE paper_trades
                            SET mfe_pct=?, mae_pct=?, mfe_r=?, mae_r=?, updated_at_ms=?
                            WHERE paper_trade_id=?
                            """,
                            (mfe_pct, mae_pct, mfe_r, mae_r, now, trade_id),
                        )

        # Đồng bộ portfolio nếu có lệnh fill hoặc exit
        portfolio_update = None
        if filled_count > 0 or exited_count > 0:
            portfolio_update = self.portfolio.sync()
            transitions = self.portfolio.enrich_events(transitions)

        return {
            "evaluated": len(trades),
            "filled": filled_count,
            "exited": exited_count,
            "dca_count": dca_count,
            "dca_scale_ins": dca_count,
            "transitions": transitions,
            "portfolio": portfolio_update,
        }

    def pending_fill_execution_audits(
        self,
        *,
        limit: Optional[int] = None,
        now_ms: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Lấy vị thế vừa fill nhưng chưa có snapshot depth hậu xác nhận.

        Snapshot này không phải order book lịch sử tại tick fill. Nó được ghi
        rõ là quan sát *sau xác nhận nến đóng* và chỉ dùng để đo độ trễ/chất
        lượng execution proxy, không sửa allocation hay PnL đã tính.
        """
        if not bool(getattr(self.config, "fill_execution_audit_enabled", True)):
            return []
        current_ms = int(now_ms if now_ms is not None else _now_ms())
        cap = max(
            1,
            int(
                limit
                if limit is not None
                else getattr(self.config, "fill_execution_audit_max_symbols", 30)
            ),
        )
        max_age_ms = max(
            60_000,
            int(getattr(self.config, "fill_execution_audit_max_age_seconds", 21_600))
            * 1000,
        )
        max_attempts = max(
            1, int(getattr(self.config, "fill_execution_audit_max_attempts", 3))
        )
        auditable_statuses = tuple(sorted(OPEN_LIKE_STATUSES))
        placeholders = ",".join("?" for _ in auditable_statuses)
        with self.store._connect() as conn:
            # Các fill cũ/đã terminal không thể được mô tả trung thực như một
            # snapshot gần fill. Đánh dấu rõ coverage gap thay vì giả dữ liệu.
            conn.execute(
                f"""
                UPDATE paper_trades
                SET fill_audit_status='MISSED_TERMINAL',
                    fill_audit_last_attempt_ms=?, updated_at_ms=?
                WHERE fill_time_ms IS NOT NULL AND fill_audit_status IS NULL
                  AND status NOT IN ({placeholders})
                """,
                (current_ms, current_ms, *auditable_statuses),
            )
            conn.execute(
                f"""
                UPDATE paper_trades
                SET fill_audit_status='MISSED_MAX_AGE',
                    fill_audit_last_attempt_ms=?, updated_at_ms=?
                WHERE fill_time_ms IS NOT NULL AND fill_audit_status IS NULL
                  AND status IN ({placeholders}) AND fill_time_ms<?
                """,
                (current_ms, current_ms, *auditable_statuses, current_ms - max_age_ms),
            )
            rows = conn.execute(
                f"""
                SELECT t.paper_trade_id, t.exchange, t.symbol, t.side,
                       t.fill_time_ms, t.actual_entry_price,
                       t.exchange_rules_json, t.fill_audit_attempts,
                       p.requested_notional_usdt,
                       p.notional_usdt AS allocated_notional_usdt,
                       p.allocation_status
                FROM paper_trades AS t
                LEFT JOIN paper_portfolio_positions AS p
                  ON p.paper_trade_id=t.paper_trade_id
                 AND p.account_id=?
                WHERE t.fill_time_ms IS NOT NULL
                  AND t.fill_audit_status IS NULL
                  AND t.status IN ({placeholders})
                  AND COALESCE(t.fill_audit_attempts, 0)<?
                ORDER BY t.fill_time_ms, t.paper_trade_id
                LIMIT ?
                """,
                (
                    self.portfolio.account_id,
                    *auditable_statuses,
                    max_attempts,
                    cap,
                ),
            ).fetchall()
        return [dict(row) for row in rows]

    def record_fill_execution_audits(
        self,
        requests: Sequence[Dict[str, Any]],
        liquidity_by_symbol: Dict[str, Any],
        *,
        observed_at_ms: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Lưu execution proxy hậu xác nhận; không gọi ``portfolio.sync``."""
        fallback_observed_ms = int(
            observed_at_ms if observed_at_ms is not None else _now_ms()
        )
        lookup: Dict[str, Any] = {}
        for symbol, liquidity in dict(liquidity_by_symbol or {}).items():
            lookup[str(symbol).strip().upper()] = liquidity
            lookup[_canonical_symbol(symbol)] = liquidity

        counters = Counter()
        audited: List[Dict[str, Any]] = []
        participation = float(
            getattr(self.portfolio.config, "max_depth_participation_pct", 1.0)
        )
        for request in requests:
            trade_id = str(request.get("paper_trade_id") or "")
            symbol = str(request.get("symbol") or "").strip().upper()
            liquidity = lookup.get(symbol) or lookup.get(_canonical_symbol(symbol))
            attempt_ms = fallback_observed_ms
            if not trade_id:
                counters["invalid"] += 1
                continue
            if liquidity is None:
                with self.store._connect() as conn:
                    conn.execute(
                        """
                        UPDATE paper_trades
                        SET fill_audit_attempts=COALESCE(fill_audit_attempts, 0)+1,
                            fill_audit_last_attempt_ms=?, updated_at_ms=?
                        WHERE paper_trade_id=? AND fill_audit_status IS NULL
                        """,
                        (attempt_ms, attempt_ms, trade_id),
                    )
                counters["missing_book"] += 1
                continue

            observed_ms = int(
                _number(getattr(liquidity, "observed_at_ms", None), attempt_ms)
                or attempt_ms
            )
            fill_ms = int(_number(request.get("fill_time_ms"), observed_ms) or observed_ms)
            side = str(request.get("side") or "").upper()
            requested_notional = _number(request.get("requested_notional_usdt"))
            if requested_notional is None or requested_notional <= 0:
                requested_notional = _number(request.get("allocated_notional_usdt"))
            execution: Dict[str, Any]
            if requested_notional is not None and requested_notional > 0:
                visible_depth = (
                    getattr(liquidity, "ask_notional", None)
                    if side == "LONG"
                    else getattr(liquidity, "bid_notional", None)
                )
                decision = simulate_order_size(
                    requested_notional_usdt=requested_notional,
                    reference_price=float(request.get("actual_entry_price") or 0.0),
                    rules=_json_dict(request.get("exchange_rules_json")),
                    visible_depth_notional_usdt=visible_depth,
                    max_depth_participation_pct=participation,
                )
                execution = decision.to_dict()
            else:
                execution = {
                    "status": "OBSERVED_NO_ALLOCATION",
                    "reason": "paper_position_not_funded",
                    "requested_notional_usdt": 0.0,
                }
            latency_ms = max(0, observed_ms - fill_ms)
            metadata = {
                "audit_role": "post_confirmation_execution_proxy",
                "audit_only": True,
                "portfolio_rewritten": False,
                "latency_ms": latency_ms,
                "spread_bps": _number(getattr(liquidity, "spread_bps", None)),
                "execution": execution,
            }
            with self.store._connect() as conn:
                cursor = conn.execute(
                    """
                    UPDATE paper_trades SET
                        fill_audit_status='POST_CONFIRMATION_OBSERVED',
                        fill_audit_observed_at_ms=?, fill_audit_latency_ms=?,
                        fill_audit_best_bid=?, fill_audit_best_ask=?,
                        fill_audit_spread_bps=?,
                        fill_audit_bid_depth_notional=?,
                        fill_audit_ask_depth_notional=?, fill_audit_imbalance=?,
                        fill_audit_execution_json=?,
                        fill_audit_attempts=COALESCE(fill_audit_attempts, 0)+1,
                        fill_audit_last_attempt_ms=?, updated_at_ms=?
                    WHERE paper_trade_id=? AND fill_audit_status IS NULL
                    """,
                    (
                        observed_ms,
                        latency_ms,
                        _number(getattr(liquidity, "best_bid", None)),
                        _number(getattr(liquidity, "best_ask", None)),
                        _number(getattr(liquidity, "spread_bps", None)),
                        _number(getattr(liquidity, "bid_notional", None)),
                        _number(getattr(liquidity, "ask_notional", None)),
                        _number(getattr(liquidity, "imbalance", None)),
                        json.dumps(execution, sort_keys=True, separators=(",", ":")),
                        attempt_ms,
                        attempt_ms,
                        trade_id,
                    ),
                )
                if cursor.rowcount:
                    self._insert_event(
                        conn,
                        trade_id,
                        "FILL_EXECUTION_AUDITED",
                        observed_ms,
                        price=request.get("actual_entry_price"),
                        metadata=metadata,
                    )
                    counters["audited"] += 1
                    audited.append(
                        {
                            "paper_trade_id": trade_id,
                            "symbol": symbol,
                            "side": side,
                            "status": "POST_CONFIRMATION_OBSERVED",
                            "latency_ms": latency_ms,
                            "execution": execution,
                        }
                    )
                else:
                    counters["duplicate"] += 1
        return {
            "requested": len(requests),
            "audited": int(counters["audited"]),
            "missing_book": int(counters["missing_book"]),
            "duplicate": int(counters["duplicate"]),
            "invalid": int(counters["invalid"]),
            "audit_only": True,
            "portfolio_rewritten": False,
            "items": audited,
        }

    def intrabar_watchlist(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """Danh sách duy nhất các symbol/timeframe đã fill cần poll nhẹ."""
        cap = max(
            1,
            int(
                limit
                if limit is not None
                else getattr(self.config, "intrabar_alert_max_symbols", 100)
            ),
        )
        placeholders = ",".join("?" for _ in OPEN_LIKE_STATUSES)
        with self.store._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT exchange, symbol, timeframe, MIN(fill_time_ms) AS first_fill_ms
                FROM paper_trades
                WHERE status IN ({placeholders}) AND fill_time_ms IS NOT NULL
                GROUP BY exchange, symbol, timeframe
                ORDER BY first_fill_ms, symbol
                LIMIT ?
                """,
                (*sorted(OPEN_LIKE_STATUSES), cap),
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _intrabar_key(symbol: Any, timeframe: Any) -> tuple[str, str]:
        return str(symbol or "").strip().upper(), str(timeframe or "").lower()

    def record_intrabar_extremes(
        self,
        candles: Dict[tuple[str, str], Dict[str, Any]],
        *,
        observed_at_ms: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Ghi cảnh báo TP/SL sớm mà tuyệt đối không đổi lifecycle.

        ``candles`` chỉ chứa nến đang hình thành. Mỗi mức/cây nến chỉ ghi một
        lần nhờ unique key; kết quả mang trạng thái PROVISIONAL cho đến khi
        replay nến đóng xác nhận bằng ``simulate_retest_plan``.
        """
        if not bool(getattr(self.config, "intrabar_alert_enabled", True)):
            return {"enabled": False, "watched": 0, "alerts": []}
        observed_ms = int(observed_at_ms if observed_at_ms is not None else _now_ms())
        normalized: Dict[tuple[str, str], Dict[str, Any]] = {}
        for key, candle in dict(candles or {}).items():
            if isinstance(key, tuple) and len(key) == 2:
                symbol, timeframe = key
            else:
                symbol = candle.get("symbol", key)
                timeframe = candle.get("timeframe", self.config.timeframe)
            payload = dict(candle or {})
            normalized[self._intrabar_key(symbol, timeframe)] = payload
            normalized[
                self._intrabar_key(_canonical_symbol(symbol), timeframe)
            ] = payload

        placeholders = ",".join("?" for _ in OPEN_LIKE_STATUSES)
        alerts: List[Dict[str, Any]] = []
        watched = 0
        marks_updated = 0
        with self.store._connect() as conn:
            trades = conn.execute(
                f"""
                SELECT * FROM paper_trades
                WHERE status IN ({placeholders}) AND fill_time_ms IS NOT NULL
                ORDER BY fill_time_ms, paper_trade_id
                """,
                tuple(sorted(OPEN_LIKE_STATUSES)),
            ).fetchall()
            for trade in trades:
                exact_key = self._intrabar_key(trade["symbol"], trade["timeframe"])
                canonical_key = self._intrabar_key(
                    _canonical_symbol(trade["symbol"]), trade["timeframe"]
                )
                candle = normalized.get(exact_key) or normalized.get(canonical_key)
                if not candle:
                    continue
                candle_open_ms = int(_number(candle.get("open_time_ms"), -1) or -1)
                high = _number(candle.get("high"))
                low = _number(candle.get("low"))
                mark = _number(candle.get("close"))
                candle_observed_ms = int(
                    _number(candle.get("observed_at_ms"), observed_ms) or observed_ms
                )
                if (
                    candle_open_ms < 0
                    or candle_open_ms < int(trade["fill_time_ms"])
                    or high is None
                    or low is None
                    or high < low
                ):
                    continue
                watched += 1
                if mark is not None and mark > 0:
                    conn.execute(
                        """
                        UPDATE paper_trades
                        SET live_mark_price=?, live_mark_time_ms=?,
                            live_mark_source='intrabar_kline'
                        WHERE paper_trade_id=? AND COALESCE(live_mark_time_ms,0)<=?
                        """,
                        (mark, candle_observed_ms, trade["paper_trade_id"], candle_observed_ms),
                    )
                    marks_updated += 1

                target = float(trade["take_profit_1"])
                stop = float(
                    _number(trade["active_stop"], float(trade["stop_loss"]))
                )
                if trade["side"] == "LONG":
                    target_touched, stop_touched = high >= target, low <= stop
                else:
                    target_touched, stop_touched = low <= target, high >= stop
                if not target_touched and not stop_touched:
                    continue
                alert_type = (
                    "BOTH_TOUCH"
                    if target_touched and stop_touched
                    else "TP1_TOUCH"
                    if target_touched
                    else "STOP_TOUCH"
                )
                metadata = {
                    "provisional": True,
                    "source": "current_intrabar_kline",
                    "timeframe": str(trade["timeframe"]),
                    "target": target,
                    "active_stop": stop,
                    "message": (
                        "Cả TP1 và stop cùng nằm trong biên nến; chưa biết thứ tự."
                        if alert_type == "BOTH_TOUCH"
                        else "Chờ nến đóng để xác nhận outcome chính thức."
                    ),
                }
                before = conn.total_changes
                conn.execute(
                    """
                    INSERT OR IGNORE INTO paper_intrabar_alerts(
                        paper_trade_id, alert_type, candle_open_ms,
                        observed_at_ms, high, low, mark_price, state,
                        metadata_json, created_at_ms, updated_at_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PROVISIONAL', ?, ?, ?)
                    """,
                    (
                        trade["paper_trade_id"],
                        alert_type,
                        candle_open_ms,
                        candle_observed_ms,
                        high,
                        low,
                        mark,
                        json.dumps(metadata, sort_keys=True, separators=(",", ":")),
                        observed_ms,
                        observed_ms,
                    ),
                )
                if conn.total_changes == before:
                    continue
                event_type = {
                    "TP1_TOUCH": "INTRABAR_TP1_TOUCH",
                    "STOP_TOUCH": "INTRABAR_STOP_TOUCH",
                    "BOTH_TOUCH": "INTRABAR_BOTH_TOUCH",
                }[alert_type]
                alerts.append(
                    {
                        "paper_trade_id": str(trade["paper_trade_id"]),
                        "symbol": str(trade["symbol"]),
                        "side": str(trade["side"]),
                        "status": str(trade["status"]),
                        "event_type": event_type,
                        "alert_type": alert_type,
                        "event_time_ms": candle_observed_ms,
                        "candle_open_ms": candle_open_ms,
                        "price": mark,
                        "high": high,
                        "low": low,
                        "take_profit_1": target,
                        "active_stop": stop,
                        "state": "PROVISIONAL",
                        "provisional": True,
                        "metadata": metadata,
                    }
                )
        return {
            "enabled": True,
            "watched": watched,
            "marks_updated": marks_updated,
            "alerts_created": len(alerts),
            "alerts": alerts,
        }

    def _reconcile_intrabar_alerts(self) -> Dict[str, int]:
        """Đóng nhãn cảnh báo tạm thời sau outcome nến đóng của tracker."""
        placeholders = ",".join("?" for _ in OPEN_LIKE_STATUSES)
        confirmed = 0
        invalidated = 0
        now_ms = _now_ms()
        with self.store._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT a.alert_id, a.alert_type, t.status, t.exit_time_ms
                FROM paper_intrabar_alerts AS a
                JOIN paper_trades AS t ON t.paper_trade_id=a.paper_trade_id
                WHERE a.state='PROVISIONAL' AND t.status NOT IN ({placeholders})
                """,
                tuple(sorted(OPEN_LIKE_STATUSES)),
            ).fetchall()
            for row in rows:
                status = str(row["status"])
                alert_type = str(row["alert_type"])
                is_target = status in TP_STATUSES
                is_stop = status in (SL_STATUSES | BREAKEVEN_STATUSES)
                matches = (
                    (alert_type == "TP1_TOUCH" and is_target)
                    or (alert_type == "STOP_TOUCH" and is_stop)
                    or (alert_type == "BOTH_TOUCH" and (is_target or is_stop))
                )
                state = "CONFIRMED" if matches else "INVALIDATED"
                conn.execute(
                    """
                    UPDATE paper_intrabar_alerts
                    SET state=?, resolved_at_ms=?, resolution_event_type=?,
                        updated_at_ms=?
                    WHERE alert_id=? AND state='PROVISIONAL'
                    """,
                    (
                        state,
                        int(row["exit_time_ms"] or now_ms),
                        status,
                        now_ms,
                        int(row["alert_id"]),
                    ),
                )
                if matches:
                    confirmed += 1
                else:
                    invalidated += 1
        return {"confirmed": confirmed, "invalidated": invalidated}

    def intrabar_alerts(
        self, *, limit: int = 20, paper_trade_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        where = "WHERE a.paper_trade_id=?" if paper_trade_id else ""
        params: List[Any] = [paper_trade_id] if paper_trade_id else []
        params.append(max(1, min(200, int(limit))))
        with self.store._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT a.*, t.symbol, t.side, t.status
                FROM paper_intrabar_alerts AS a
                JOIN paper_trades AS t ON t.paper_trade_id=a.paper_trade_id
                {where}
                ORDER BY a.observed_at_ms DESC, a.alert_id DESC LIMIT ?
                """,
                params,
            ).fetchall()
        output: List[Dict[str, Any]] = []
        for row in rows:
            record = dict(row)
            record["event_type"] = {
                "TP1_TOUCH": "INTRABAR_TP1_TOUCH",
                "STOP_TOUCH": "INTRABAR_STOP_TOUCH",
                "BOTH_TOUCH": "INTRABAR_BOTH_TOUCH",
            }.get(str(record.get("alert_type")), "INTRABAR_TOUCH")
            record["event_time_ms"] = record["observed_at_ms"]
            record["event_time_utc"] = _iso_ms(record["observed_at_ms"])
            record["price"] = record.get("mark_price")
            record["provisional"] = record.get("state") == "PROVISIONAL"
            try:
                record["metadata"] = json.loads(record.pop("metadata_json"))
            except (TypeError, json.JSONDecodeError):
                record["metadata"] = {}
            output.append(record)
        return output

    def recent_events(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Các mốc lifecycle gần nhất của mọi paper trade, mới nhất trước."""
        safe_limit = max(1, min(100, int(limit)))
        with self.store._connect() as conn:
            rows = conn.execute(
                """
                SELECT e.event_type, e.event_time_ms, e.price, e.r_multiple,
                       t.paper_trade_id, t.symbol, t.side, t.status,
                       t.entry_low, t.entry_high,
                       t.planned_entry, t.actual_entry_price,
                       t.stop_loss, t.take_profit_1
                FROM paper_trade_events AS e
                JOIN paper_trades AS t
                  ON t.paper_trade_id=e.paper_trade_id
                ORDER BY e.event_time_ms DESC, e.event_id DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        lifecycle = [
            {
                **dict(row),
                "event_time_utc": _iso_ms(row["event_time_ms"]),
            }
            for row in rows
        ]
        combined = [*lifecycle, *self.intrabar_alerts(limit=safe_limit)]
        combined.sort(key=lambda item: int(item.get("event_time_ms") or 0), reverse=True)
        return combined[:safe_limit]

    def active_board(
        self,
        *,
        universe: Optional[Dict[str, Any]] = None,
        waiting_limit: Optional[int] = None,
        position_limit: Optional[int] = None,
        now_ms: Optional[int] = None,
        lightweight: bool = False,
    ) -> Dict[str, Any]:
        """Snapshot thân thiện với UI cho setup chờ và vị thế đang mở.

        ``pnl_pct`` là biến động giá theo hướng vị thế, chưa nhân đòn bẩy.
        ``net_r_estimate`` dùng giá quan sát mới nhất và cost-R đã tính đến
        nến đóng gần nhất; vì vậy nó được ghi rõ là ước tính, không phải số dư
        tài khoản hay kết quả dùng để train.
        """
        if not bool(self.config.enabled):
            return {"enabled": False, "waiting": [], "long_positions": [], "short_positions": []}

        waiting_cap = max(
            1,
            int(
                waiting_limit
                if waiting_limit is not None
                else getattr(self.config, "board_waiting_limit", 15)
            ),
        )
        position_cap = max(
            1,
            int(
                position_limit
                if position_limit is not None
                else getattr(self.config, "board_position_limit", 20)
            ),
        )
        stale_seconds = max(
            30, int(getattr(self.config, "board_mark_stale_seconds", 900))
        )
        generated_ms = int(now_ms if now_ms is not None else _now_ms())
        current_marks = self._universe_mark_map(universe)
        from live_prices import price_snapshot, contract_id
        from config import LIVE_PRICES
        quotes, feed_health = price_snapshot(self.store)
        placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
        with self.store._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM paper_trades
                WHERE status IN ({placeholders})
                ORDER BY signal_time_ms DESC, paper_trade_id
                """,
                tuple(sorted(ACTIVE_STATUSES)),
            ).fetchall()
            latest_alert_rows = conn.execute(
                f"""
                SELECT a.*
                FROM paper_trades AS t JOIN paper_intrabar_alerts AS a
                ON a.alert_id=(SELECT MAX(alert_id) FROM paper_intrabar_alerts
                              WHERE paper_trade_id=t.paper_trade_id)
                WHERE t.status IN ({placeholders})
                """, tuple(sorted(ACTIVE_STATUSES))
            ).fetchall()

        latest_alert_by_trade: Dict[str, Dict[str, Any]] = {}
        for alert_row in latest_alert_rows:
            alert = dict(alert_row)
            alert["event_type"] = {
                "TP1_TOUCH": "INTRABAR_TP1_TOUCH",
                "STOP_TOUCH": "INTRABAR_STOP_TOUCH",
                "BOTH_TOUCH": "INTRABAR_BOTH_TOUCH",
            }.get(str(alert.get("alert_type")), "INTRABAR_TOUCH")
            alert["event_time_ms"] = alert["observed_at_ms"]
            alert["event_time_utc"] = _iso_ms(alert["observed_at_ms"])
            alert["provisional"] = alert.get("state") == "PROVISIONAL"
            try:
                alert["metadata"] = json.loads(alert.pop("metadata_json"))
            except (TypeError, json.JSONDecodeError):
                alert["metadata"] = {}
            latest_alert_by_trade[str(alert["paper_trade_id"])] = alert

        waiting: List[Dict[str, Any]] = []
        positions: List[Dict[str, Any]] = []
        for row in rows:
            exact = str(row["symbol"]).strip().upper()
            live = current_marks.get(exact) or current_marks.get(_canonical_symbol(exact))
            persisted_live = _number(row["live_mark_price"])
            if (persisted_live is not None and persisted_live > 0 and
                    (live is None or int(row["live_mark_time_ms"] or 0) > int(live.get("time_ms") or 0))):
                live = {
                    "price": persisted_live,
                    "time_ms": row["live_mark_time_ms"],
                    "source": row["live_mark_source"] or "ticker_last",
                }
            closed_mark = _number(row["last_mark_price"])
            quote = quotes.get((row['exchange'], contract_id(row['exchange'], exact)))
            if quote and (live is None or quote['event_ms'] >= int(live.get('time_ms') or 0)
                          or generated_ms-quote['event_ms'] <= LIVE_PRICES.stale_seconds*1000):
                live = {'price':quote['price'], 'time_ms':quote['event_ms'], 'source':quote['source']}
            if live is None and closed_mark is not None and closed_mark > 0:
                live = {
                    "price": closed_mark,
                    "time_ms": row["last_evaluated_ms"],
                    "source": "last_closed_candle",
                }
            signal_price = _number(row["current_price_at_signal"])
            if live is None and signal_price is not None and signal_price > 0:
                live = {
                    "price": signal_price,
                    "time_ms": row["signal_time_ms"],
                    "source": "signal_price",
                }
            if live is None:
                live = {
                    "price": float(row["planned_entry"]),
                    "time_ms": row["signal_time_ms"],
                    "source": "planned_entry",
                }

            mark = float(live["price"])
            mark_time_ms = _number(live.get("time_ms"))
            age_seconds = (
                max(0.0, (generated_ms - int(mark_time_ms)) / 1000.0)
                if mark_time_ms is not None
                else None
            )
            common = {
                "paper_trade_id": str(row["paper_trade_id"]),
                "exchange": str(row["exchange"]),
                "symbol": exact,
                "side": str(row["side"]),
                "status": str(row["status"]),
                "timeframe": str(row["timeframe"]),
                "signal_time_ms": int(row["signal_time_ms"]),
                "signal_time_utc": _iso_ms(row["signal_time_ms"]),
                "mark_price": mark,
                "mark_time_ms": int(mark_time_ms) if mark_time_ms is not None else None,
                "mark_time_utc": _iso_ms(mark_time_ms),
                "mark_source": str(live.get("source") or "unknown"),
                "mark_age_seconds": round(age_seconds, 1) if age_seconds is not None else None,
                "mark_stale": bool(age_seconds is None or age_seconds > (
                    LIVE_PRICES.stale_seconds if quote else stale_seconds)),
                "mark_live": bool(quote and live.get('source') in ('mark_ws','mark_rest')
                                  and age_seconds is not None and age_seconds <= LIVE_PRICES.stale_seconds),
                "mark_stale_after_seconds": LIVE_PRICES.stale_seconds if quote else stale_seconds,
                "setup_grade": row["setup_grade"],
                "setup_score": _number(row["setup_score"]),
                "funding_rate": _number(row["funding_rate"]),
                "economic_target_version": row["economic_target_version"],
                "economic_model_run_id": row["economic_model_run_id"],
                "economic_fill_probability": _number(
                    row["economic_fill_probability"]
                ),
                "economic_profit_probability": _number(
                    row["economic_profit_probability"]
                ),
                "economic_expected_net_r": _number(row["economic_expected_net_r"]),
                "economic_prediction_mode": row["economic_prediction_mode"],
                "fill_audit_status": row["fill_audit_status"],
                "fill_audit_observed_at_ms": row["fill_audit_observed_at_ms"],
                "fill_audit_latency_ms": row["fill_audit_latency_ms"],
                "fill_audit_spread_bps": _number(row["fill_audit_spread_bps"]),
                "fill_audit_execution": _json_dict(row["fill_audit_execution_json"]),
                "data_integrity_status": (
                    DATA_REPAIR_STATUS
                    if row["status"] == DATA_REPAIR_STATUS else "OK"
                ),
                "data_gap_expected_ms": row["data_gap_expected_ms"],
                "data_gap_repair_attempts": int(row["data_gap_repair_attempts"] or 0),
            }

            repair_pending = row["status"] == DATA_REPAIR_STATUS
            if row["status"] in WAITING_STATUSES or (
                repair_pending and row["fill_time_ms"] is None
            ):
                entry_low = float(row["entry_low"])
                entry_high = float(row["entry_high"])
                if entry_low <= mark <= entry_high:
                    distance_pct = 0.0
                    zone_position = "IN_ZONE"
                elif mark < entry_low:
                    distance_pct = (entry_low - mark) / mark * 100.0
                    zone_position = "BELOW_ZONE"
                else:
                    distance_pct = (mark - entry_high) / mark * 100.0
                    zone_position = "ABOVE_ZONE"
                mark_stale = bool(common["mark_stale"])
                persisted_status = str(row["status"])
                if repair_pending:
                    entry_stage = DATA_REPAIR_STATUS
                    entry_stage_label = "THIẾU NẾN · CHỜ BÙ DỮ LIỆU"
                    entry_stage_detail = (
                        "Tracker giữ nguyên setup và sẽ tự chạy lại sau khi nến thiếu được backfill."
                    )
                elif persisted_status == "WAIT_CONFIRMATION":
                    entry_stage = "WAIT_CONFIRMATION"
                    entry_stage_label = "ĐÃ CHẠM · CHỜ XÁC NHẬN"
                    entry_stage_detail = (
                        "Nến đóng đã chạm vùng; chưa khớp, đang chờ nến xác nhận."
                    )
                elif zone_position == "IN_ZONE" and mark_stale:
                    entry_stage = "STALE_MARK_IN_ZONE"
                    entry_stage_label = "GIÁ CŨ TRONG VÙNG"
                    entry_stage_detail = (
                        "Giá quan sát đã cũ; cần scanner cập nhật, chưa thể xác nhận khớp."
                    )
                elif zone_position == "IN_ZONE":
                    entry_stage = "LIVE_TOUCH_PENDING_CLOSE"
                    entry_stage_label = "LIVE CHẠM · CHỜ NẾN ĐÓNG"
                    entry_stage_detail = (
                        "Giá live đang trong vùng; chưa khớp cho tới khi nến đóng xác nhận."
                    )
                else:
                    entry_stage = "WAIT_ENTRY"
                    entry_stage_label = "CHỜ ENTRY"
                    entry_stage_detail = (
                        "Giá chưa vào vùng entry; chưa có fill paper."
                    )
                wait_bars = int(row["wait_bars"] or 0)
                waiting.append({
                    **common,
                    "entry_low": entry_low,
                    "entry_high": entry_high,
                    "planned_entry": float(row["planned_entry"]),
                    "stop_loss": float(row["stop_loss"]),
                    "take_profit_1": float(row["take_profit_1"]),
                    "take_profit_2": _number(row["take_profit_2"]),
                    "wait_bars": wait_bars,
                    "entry_bars_remaining": max(0, int(row["entry_expiry_bars"]) - wait_bars),
                    "entry_distance_pct": round(distance_pct, 4),
                    "entry_zone_position": zone_position,
                    # Ba tầng trạng thái tách biệt để UI không đánh đồng
                    # quan sát intrabar với một fill đã được xác nhận causal.
                    "entry_stage": entry_stage,
                    "entry_stage_label": entry_stage_label,
                    "entry_stage_detail": entry_stage_detail,
                    "live_in_entry_zone": zone_position == "IN_ZONE",
                    "entry_touch_confirmed": persisted_status == "WAIT_CONFIRMATION",
                    "entry_fill_confirmed": False,
                })
                continue

            if row["status"] not in OPEN_STATUSES and not (
                repair_pending and row["fill_time_ms"] is not None
            ):
                continue
            entry = _number(row["actual_entry_price"])
            if entry is None or entry <= 0:
                continue
            direction = 1.0 if row["side"] == "LONG" else -1.0
            risk = abs(entry - float(row["stop_loss"]))
            pnl_pct = direction * (mark - entry) / entry * 100.0
            current_r = direction * (mark - entry) / risk if risk > 0 else None
            gross_r_live = current_r
            if current_r is not None and row["status"] == "PARTIAL_OPEN":
                partial_fraction = max(
                    0.0, min(1.0, float(row["partial_tp_fraction"] or 0.0))
                )
                gross_r_live = (
                    float(row["partial_tp_r"] or 0.0) * partial_fraction
                    + current_r * (1.0 - partial_fraction)
                )
            cost_r = _number(row["cost_r"])
            net_r_estimate = (
                gross_r_live - cost_r
                if gross_r_live is not None and cost_r is not None
                else None
            )
            active_stop = _number(row["active_stop"], float(row["stop_loss"]))
            target = float(row["take_profit_1"])
            funding_rate = _number(row["funding_rate"])
            positions.append({
                **common,
                "latest_intrabar_alert": latest_alert_by_trade.get(
                    str(row["paper_trade_id"])
                ),
                "entry_price": entry,
                "stop_loss": float(row["stop_loss"]),
                "active_stop": active_stop,
                "take_profit_1": target,
                "take_profit_2": _number(row["take_profit_2"]),
                "holding_bars": int(row["holding_bars"] or 0),
                "pnl_pct": round(pnl_pct, 4),
                "gross_r_live": round(gross_r_live, 4) if gross_r_live is not None else None,
                "cost_r_through_last_close": round(cost_r, 4) if cost_r is not None else None,
                "net_r_estimate": round(net_r_estimate, 4) if net_r_estimate is not None else None,
                "distance_to_tp1_pct": round(direction * (target - mark) / mark * 100.0, 4),
                "distance_to_stop_pct": round(direction * (mark - active_stop) / mark * 100.0, 4),
                "funding_cashflow_next_pct": (
                    round(-direction * funding_rate * 100.0, 6)
                    if funding_rate is not None else None
                ),
                "mfe_r": _number(row["mfe_r"]),
                "mae_r": _number(row["mae_r"]),
            })

        waiting.sort(
            key=lambda item: (
                {
                    "WAIT_CONFIRMATION": 0,
                    "LIVE_TOUCH_PENDING_CLOSE": 1,
                    "STALE_MARK_IN_ZONE": 2,
                    "WAIT_ENTRY": 3,
                }.get(str(item.get("entry_stage")), 4),
                item["entry_distance_pct"],
                -item["signal_time_ms"],
            )
        )
        # Vị thế gần/thủng SL nằm trên cùng để người dùng nhìn thấy rủi ro trước.
        positions.sort(
            key=lambda item: (
                item["distance_to_stop_pct"],
                item["pnl_pct"],
                -item["signal_time_ms"],
            )
        )
        longs = [item for item in positions if item["side"] == "LONG"]
        shorts = [item for item in positions if item["side"] == "SHORT"]
        pnl_values = [float(item["pnl_pct"]) for item in positions]
        net_values = [
            float(item["net_r_estimate"])
            for item in positions
            if item["net_r_estimate"] is not None
        ]
        recent_limit = max(
            1, int(getattr(self.config, "board_recent_events_limit", 10))
        )
        recent_events = [] if lightweight else self.recent_events(recent_limit)
        for event in recent_events:
            event["event_age_seconds"] = round(
                max(0.0, (generated_ms - int(event["event_time_ms"])) / 1000.0),
                1,
            )
        board = {
            "enabled": True,
            "generated_at_ms": generated_ms,
            "price_feed": feed_health,
            "generated_at_utc": _iso_ms(generated_ms),
            "waiting_total": len(waiting),
            "waiting_confirmation_total": sum(
                item["entry_stage"] == "WAIT_CONFIRMATION" for item in waiting
            ),
            "waiting_live_touch_total": sum(
                item["entry_stage"] == "LIVE_TOUCH_PENDING_CLOSE" for item in waiting
            ),
            "waiting_stale_in_zone_total": sum(
                item["entry_stage"] == "STALE_MARK_IN_ZONE" for item in waiting
            ),
            "data_repair_waiting_total": sum(
                item["data_integrity_status"] == DATA_REPAIR_STATUS
                for item in waiting
            ),
            "data_repair_open_total": sum(
                item["data_integrity_status"] == DATA_REPAIR_STATUS
                for item in positions
            ),
            "long_open_total": len(longs),
            "short_open_total": len(shorts),
            "profitable_open": sum(value > 0 for value in pnl_values),
            "losing_open": sum(value < 0 for value in pnl_values),
            "flat_open": sum(value == 0 for value in pnl_values),
            "average_pnl_pct": round(sum(pnl_values) / len(pnl_values), 4)
            if pnl_values else None,
            "average_net_r_estimate": round(sum(net_values) / len(net_values), 4)
            if net_values else None,
            "recent_events": recent_events,
            "waiting": waiting[:waiting_cap],
            "long_positions": longs[:position_cap],
            "short_positions": shorts[:position_cap],
            "waiting_omitted": max(0, len(waiting) - waiting_cap),
            "long_open_omitted": max(0, len(longs) - position_cap),
            "short_open_omitted": max(0, len(shorts) - position_cap),
        }
        return self.portfolio.enrich_board(board, display_quotes=quotes)

    @staticmethod
    def _direction_summary(rows: Sequence[Any], side: str) -> Dict[str, Any]:
        selected = [row for row in rows if row["side"] == side]
        filled = [row for row in selected if row["fill_time_ms"] is not None]
        resolved_entries = [
            row for row in selected
            if row["fill_time_ms"] is not None or row["status"] in NO_FILL_STATUSES
        ]
        tp = sum(row["status"] in TP_STATUSES for row in selected)
        sl = sum(row["status"] in SL_STATUSES for row in selected)
        closed_filled = [row for row in filled if row["status"] in RESOLVED_EXIT_STATUSES]
        return {
            "total": len(selected),
            "active": sum(row["status"] in ACTIVE_STATUSES for row in selected),
            "filled": len(filled),
            "no_fill": sum(row["status"] in NO_FILL_STATUSES for row in selected),
            "tp": int(tp),
            "sl": int(sl),
            "fill_rate_pct": round(100.0 * len(filled) / len(resolved_entries), 2)
            if resolved_entries else 0.0,
            "tp_rate_after_fill_pct": round(100.0 * tp / len(closed_filled), 2)
            if closed_filled else 0.0,
        }

    def status(self) -> Dict[str, Any]:
        with self.store._connect() as conn:
            rows = conn.execute(
                """
                SELECT side, status, policy_version, strategy_version,
                       fill_time_ms, net_r, wait_bars, holding_bars
                FROM paper_trades ORDER BY signal_time_ms
                """
            ).fetchall()
            event_count = int(
                conn.execute("SELECT COUNT(*) AS n FROM paper_trade_events").fetchone()["n"]
            )
            intrabar_states = {
                str(row["state"]): int(row["n"])
                for row in conn.execute(
                    """
                    SELECT state, COUNT(*) AS n FROM paper_intrabar_alerts
                    GROUP BY state
                    """
                ).fetchall()
            }
            fill_audit_states = {
                str(row["fill_audit_status"] or "PENDING"): int(row["n"])
                for row in conn.execute(
                    """
                    SELECT fill_audit_status, COUNT(*) AS n
                    FROM paper_trades WHERE fill_time_ms IS NOT NULL
                    GROUP BY fill_audit_status
                    """
                ).fetchall()
            }
            economic_prediction_count = int(
                conn.execute(
                    """
                    SELECT COUNT(*) AS n FROM paper_trades
                    WHERE economic_prediction_mode='shadow'
                      AND economic_fill_probability IS NOT NULL
                      AND economic_profit_probability IS NOT NULL
                    """
                ).fetchone()["n"]
            )

        statuses = Counter(str(row["status"]) for row in rows)
        filled = [row for row in rows if row["fill_time_ms"] is not None]
        no_fill = [row for row in rows if row["status"] in NO_FILL_STATUSES]
        resolved_entries = filled + no_fill
        tp_count = sum(row["status"] in TP_STATUSES for row in rows)
        sl_count = sum(row["status"] in SL_STATUSES for row in rows)
        closed_filled = [row for row in filled if row["status"] in RESOLVED_EXIT_STATUSES]
        net_values = [float(row["net_r"]) for row in closed_filled if row["net_r"] is not None]
        positive_r = sum(value for value in net_values if value > 0)
        negative_r = -sum(value for value in net_values if value < 0)
        return {
            "enabled": bool(self.config.enabled),
            "timeframe": self.config.timeframe,
            "horizon_bars": int(self.config.horizon_bars),
            "policy_version": str(self.policy.policy_version),
            "plans_total": len(rows),
            "events_total": event_count,
            "intrabar_alerts": intrabar_states,
            "fill_execution_audit": fill_audit_states,
            "economic_shadow_predictions": economic_prediction_count,
            "active": sum(row["status"] in ACTIVE_STATUSES for row in rows),
            "waiting_entry": statuses["WAIT_ENTRY"] + statuses["WAIT_CONFIRMATION"],
            "open": statuses["OPEN"] + statuses["PARTIAL_OPEN"],
            "filled_total": len(filled),
            "no_fill_total": len(no_fill),
            "tp_total": int(tp_count),
            "sl_total": int(sl_count),
            "breakeven_total": sum(row["status"] in BREAKEVEN_STATUSES for row in rows),
            "time_exit_total": sum(row["status"] in TIME_EXIT_STATUSES for row in rows),
            "fill_rate_pct": round(100.0 * len(filled) / len(resolved_entries), 2)
            if resolved_entries else 0.0,
            "tp_rate_after_fill_pct": round(100.0 * tp_count / len(closed_filled), 2)
            if closed_filled else 0.0,
            "sl_rate_after_fill_pct": round(100.0 * sl_count / len(closed_filled), 2)
            if closed_filled else 0.0,
            "average_net_r_closed": round(sum(net_values) / len(net_values), 4)
            if net_values else 0.0,
            "profit_factor_net_r": round(positive_r / negative_r, 4)
            if negative_r > 0 else ("inf" if positive_r > 0 else 0.0),
            "status_counts": dict(sorted(statuses.items())),
            "policy_versions": dict(sorted(Counter(
                str(row["policy_version"]) for row in rows
            ).items())),
            "strategy_versions": dict(sorted(Counter(
                str(row["strategy_version"]) for row in rows
            ).items())),
            "by_side": {
                side: self._direction_summary(rows, side) for side in ("LONG", "SHORT")
            },
            "portfolio": self.portfolio.snapshot(),
        }

    def list_trades(
        self,
        *,
        status: Optional[str] = None,
        side: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if status:
            clauses.append("status=?")
            params.append(status.upper())
        if side:
            clauses.append("side=?")
            params.append(side.upper())
        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        params.append(max(1, min(500, int(limit))))
        with self.store._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM paper_trades {where}
                ORDER BY signal_time_ms DESC LIMIT ?
                """,
                params,
            ).fetchall()

        output = []
        for row in rows:
            record = dict(row)
            record.pop("feature_json", None)
            for field in (
                "signal_time_ms",
                "entry_touch_time_ms",
                "confirmation_time_ms",
                "fill_time_ms",
                "partial_time_ms",
                "exit_time_ms",
                "last_evaluated_ms",
            ):
                record[field.replace("_ms", "_utc")] = _iso_ms(record.get(field))
            output.append(record)
        return output

    def events(self, paper_trade_id: str) -> List[Dict[str, Any]]:
        with self.store._connect() as conn:
            rows = conn.execute(
                """
                SELECT event_type, event_time_ms, price, r_multiple, metadata_json
                FROM paper_trade_events WHERE paper_trade_id=?
                ORDER BY event_time_ms, event_id
                """,
                (paper_trade_id,),
            ).fetchall()
        output = []
        for row in rows:
            record = dict(row)
            record["event_time_utc"] = _iso_ms(record["event_time_ms"])
            try:
                record["metadata"] = json.loads(record.pop("metadata_json"))
            except (TypeError, json.JSONDecodeError):
                record["metadata"] = {}
            output.append(record)
        output.extend(
            self.intrabar_alerts(limit=200, paper_trade_id=paper_trade_id)
        )
        output.sort(key=lambda item: int(item.get("event_time_ms") or 0))
        return output
