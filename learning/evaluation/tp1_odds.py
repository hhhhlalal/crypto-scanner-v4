"""Bootstrap odds that a paper plan reaches TP1 before its stop. Watch-only.

Idea credit: the "trader-timemachine" Monte Carlo replay in day-trader-skill
(MIT licence). This is an independent re-implementation; no code was copied.

For each paper plan, the bars that had closed before the signal are cut into
per-bar moves relative to the previous close (close, high and low). Blocks of
consecutive moves are resampled into many paths that start at the planned
entry, and each path is walked bar by bar. A bar that touches both the stop and
TP1 counts as the stop, the same conservative rule the paper tracker uses.

The odds are logged to their own table and reported with a calibration check
against resolved paper trades. No score, gate, size or trade plan reads them.
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional

import numpy as np

from learning.storage.data_quality import _index_to_epoch_ms, timeframe_to_milliseconds

VERSION = "tp1-odds-bootstrap-v1"
SL_FIRST_STATUSES = ("SL", "SL_CONSERVATIVE", "SL_GAP")
RESOLVED_STATUSES = (
    "TP1", "SL", "SL_CONSERVATIVE", "SL_GAP", "SL_AFTER_PARTIAL", "SL_GAP_AFTER_PARTIAL",
    "BREAKEVEN", "BREAKEVEN_AFTER_PARTIAL", "TIME_STOP", "TIME_STOP_AFTER_PARTIAL",
    "OPEN_EXPIRED", "OPEN_EXPIRED_PARTIAL",
)


def _env_int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


@dataclass(frozen=True)
class Tp1OddsConfig:
    enabled: bool = os.getenv("TP1_ODDS_ENABLED", "true").strip().lower() == "true"
    history_bars: int = _env_int("TP1_ODDS_HISTORY_BARS", 500)
    min_history_bars: int = _env_int("TP1_ODDS_MIN_HISTORY_BARS", 120)
    paths: int = _env_int("TP1_ODDS_PATHS", 2000)
    block_bars: int = _env_int("TP1_ODDS_BLOCK_BARS", 6)
    max_horizon_bars: int = _env_int("TP1_ODDS_MAX_HORIZON_BARS", 200)
    seed: int = _env_int("TP1_ODDS_SEED", 7)
    min_resolved_for_calibration: int = _env_int("TP1_ODDS_MIN_RESOLVED", 30)

    def validate(self) -> None:
        if not 20 <= self.min_history_bars <= self.history_bars <= 5000:
            raise ValueError("TP1_ODDS_MIN_HISTORY_BARS/HISTORY_BARS phải thỏa 20 <= min <= history <= 5000")
        if not 100 <= self.paths <= 50_000:
            raise ValueError("TP1_ODDS_PATHS phải nằm trong [100, 50000]")
        if not 1 <= self.block_bars <= 48:
            raise ValueError("TP1_ODDS_BLOCK_BARS phải nằm trong [1, 48]")
        if not 1 <= self.max_horizon_bars <= 2000:
            raise ValueError("TP1_ODDS_MAX_HORIZON_BARS phải nằm trong [1, 2000]")
        if self.min_resolved_for_calibration < 1:
            raise ValueError("TP1_ODDS_MIN_RESOLVED phải >= 1")


def bar_moves(ohlc) -> np.ndarray:
    """(open, high, low, close) columns to rows of log close, high and low moves vs the previous close."""
    o, h, l, c = (np.asarray(x, dtype=float) for x in ohlc)
    prev = c[:-1]
    moves = np.column_stack([np.log(c[1:] / prev), np.log(h[1:] / prev), np.log(l[1:] / prev)])
    ok = np.isfinite(moves).all(axis=1) & (moves[:, 1] >= moves[:, 2])
    return moves[ok]


def bootstrap_tp1_first(
    moves: np.ndarray,
    *,
    side: str,
    entry: float,
    stop: float,
    tp1: float,
    horizon_bars: int,
    paths: int = 2000,
    block_bars: int = 6,
    seed: int = 7,
) -> Dict[str, Any]:
    side = str(side).upper()
    if side not in {"LONG", "SHORT"}:
        raise ValueError("side must be LONG or SHORT")
    if not all(math.isfinite(float(x)) and float(x) > 0 for x in (entry, stop, tp1)):
        raise ValueError("entry, stop and tp1 must be positive numbers")
    if side == "LONG" and not stop < entry < tp1 or side == "SHORT" and not tp1 < entry < stop:
        raise ValueError("stop and TP1 must sit on opposite sides of entry")
    moves = np.asarray(moves, dtype=float)
    n = len(moves)
    if n < 2:
        raise ValueError("need at least 2 bar moves")
    horizon = int(horizon_bars)
    block = max(1, min(int(block_bars), n))
    rng = np.random.default_rng(seed)
    blocks = -(-horizon // block)
    starts = rng.integers(0, n, size=(paths, blocks))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]) % n  # circular blocks
    idx = idx.reshape(paths, blocks * block)[:, :horizon]
    sampled = moves[idx]  # paths x horizon x 3
    log_entry = math.log(entry)
    log_close = log_entry + np.cumsum(sampled[:, :, 0], axis=1)
    prev = np.concatenate([np.full((paths, 1), log_entry), log_close[:, :-1]], axis=1)
    high = prev + sampled[:, :, 1]
    low = prev + sampled[:, :, 2]
    if side == "LONG":
        hit_stop, hit_tp = low <= math.log(stop), high >= math.log(tp1)
    else:
        hit_stop, hit_tp = high >= math.log(stop), low <= math.log(tp1)
    never = horizon + 1
    first_stop = np.where(hit_stop.any(axis=1), hit_stop.argmax(axis=1), never)
    first_tp = np.where(hit_tp.any(axis=1), hit_tp.argmax(axis=1), never)
    tp_first = first_tp < first_stop  # same bar counts as the stop
    sl_first = (first_stop <= first_tp) & (first_stop < never)
    return {
        "p_tp1_first": float(tp_first.mean()),
        "p_sl_first": float(sl_first.mean()),
        "p_neither": float(1.0 - tp_first.mean() - sl_first.mean()),
        "paths": int(paths),
        "horizon_bars": horizon,
        "moves": int(n),
        "block_bars": block,
    }


class Tp1OddsWatch:
    def __init__(self, store, config: Optional[Tp1OddsConfig] = None):
        self.store = store
        self.config = config or Tp1OddsConfig()
        self.config.validate()
        with store._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tp1_odds_watch (
                    paper_trade_id TEXT NOT NULL,
                    version TEXT NOT NULL,
                    signal_time_ms INTEGER NOT NULL,
                    computed_at_ms INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    p_tp1_first REAL,
                    p_sl_first REAL,
                    p_neither REAL,
                    detail_json TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY (paper_trade_id, version)
                );
                """
            )

    def _pending(self, as_of_ms: int, limit: int) -> List[Dict[str, Any]]:
        with self.store._connect() as conn:
            rows = conn.execute(
                """SELECT t.paper_trade_id, t.exchange, t.symbol, t.timeframe, t.signal_time_ms,
                          t.side, t.planned_entry, t.stop_loss, t.take_profit_1,
                          t.tracking_horizon_bars
                   FROM paper_trades t
                   LEFT JOIN tp1_odds_watch w
                     ON w.paper_trade_id=t.paper_trade_id AND w.version=?
                   WHERE w.paper_trade_id IS NULL AND t.signal_time_ms<=?
                   ORDER BY t.signal_time_ms LIMIT ?""",
                (VERSION, int(as_of_ms), int(limit)),
            ).fetchall()
        return [dict(r) for r in rows]

    def score_trade(self, trade: Dict[str, Any]) -> Dict[str, Any]:
        tf_ms = timeframe_to_milliseconds(trade["timeframe"])
        signal = int(trade["signal_time_ms"])
        frame = self.store.load_bars(
            trade["exchange"], trade["symbol"], trade["timeframe"],
            start_ms=signal - (self.config.history_bars + 2) * tf_ms, end_ms=signal,
        )
        if frame is None or frame.empty:
            return {"status": "no_history", "bars": 0}
        opens_ms = np.asarray(_index_to_epoch_ms(frame.index), dtype=np.int64)
        closed = frame.loc[opens_ms + tf_ms <= signal].tail(self.config.history_bars)
        moves = bar_moves((closed["open"], closed["high"], closed["low"], closed["close"]))
        if len(moves) < self.config.min_history_bars:
            return {"status": "thin_history", "bars": int(len(closed)), "moves": int(len(moves))}
        horizon = min(int(trade.get("tracking_horizon_bars") or self.config.max_horizon_bars),
                      self.config.max_horizon_bars)
        try:
            odds = bootstrap_tp1_first(
                moves, side=trade["side"], entry=trade["planned_entry"], stop=trade["stop_loss"],
                tp1=trade["take_profit_1"], horizon_bars=max(horizon, 1), paths=self.config.paths,
                block_bars=self.config.block_bars, seed=self.config.seed,
            )
        except ValueError as exc:
            return {"status": "invalid_plan", "detail": str(exc)[:200]}
        return {"status": "ok", **odds}

    def run(self, *, as_of_ms: Optional[int] = None, limit: int = 500) -> Dict[str, Any]:
        if not self.config.enabled:
            return {"status": "disabled", "used_for_scoring": False}
        now = int(time.time() * 1000) if as_of_ms is None else int(as_of_ms)
        counts: Dict[str, int] = {}
        for trade in self._pending(now, limit):
            result = self.score_trade(trade)
            counts[result["status"]] = counts.get(result["status"], 0) + 1
            with self.store._connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO tp1_odds_watch VALUES (?,?,?,?,?,?,?,?,?)",
                    (trade["paper_trade_id"], VERSION, int(trade["signal_time_ms"]), now,
                     result["status"], result.get("p_tp1_first"), result.get("p_sl_first"),
                     result.get("p_neither"), json.dumps(result, sort_keys=True)),
                )
        return {"version": VERSION, "computed_at_ms": now, "scored": counts,
                "watch_only": True, "used_for_scoring": False}

    def calibration(self) -> Dict[str, Any]:
        placeholders = ",".join("?" for _ in RESOLVED_STATUSES)
        with self.store._connect() as conn:
            rows = conn.execute(
                f"""SELECT w.p_tp1_first AS p, t.status AS status
                    FROM tp1_odds_watch w JOIN paper_trades t USING (paper_trade_id)
                    WHERE w.version=? AND w.status='ok' AND t.fill_time_ms IS NOT NULL
                      AND t.status IN ({placeholders})""",
                (VERSION, *RESOLVED_STATUSES),
            ).fetchall()
        if not rows:
            return {"status": "no_resolved_trades", "resolved": 0}
        p = np.asarray([float(r["p"]) for r in rows])
        y = np.asarray([1.0 if r["status"] == "TP1" else 0.0 for r in rows])
        base = float(y.mean())
        brier = float(np.mean((p - y) ** 2))
        brier_base = float(np.mean((base - y) ** 2))
        buckets = []
        edges = [0.0, 0.2, 0.4, 0.6, 0.8, 1.0001]
        for lo, hi in zip(edges[:-1], edges[1:]):
            mask = (p >= lo) & (p < hi)
            if mask.any():
                buckets.append({"range": f"{lo:.1f}-{min(hi, 1.0):.1f}", "trades": int(mask.sum()),
                                "mean_odds": round(float(p[mask].mean()), 3),
                                "tp1_rate": round(float(y[mask].mean()), 3)})
        enough = len(rows) >= self.config.min_resolved_for_calibration
        return {
            "status": "ok" if enough else "too_few_resolved",
            "resolved": int(len(rows)),
            "tp1_rate": round(base, 3),
            "brier": round(brier, 4),
            "brier_base_rate": round(brier_base, 4),
            "beats_base_rate": bool(enough and brier < brier_base),
            "buckets": buckets,
        }

    def status(self) -> Dict[str, Any]:
        with self.store._connect() as conn:
            counts = {r["status"]: int(r["n"]) for r in conn.execute(
                "SELECT status, COUNT(*) AS n FROM tp1_odds_watch WHERE version=? GROUP BY status",
                (VERSION,),
            ).fetchall()}
        return {"version": VERSION, "watch_only": True, "used_for_scoring": False,
                "enabled": self.config.enabled, "scored": counts,
                "calibration": self.calibration(), "config": asdict(self.config)}
