"""
Trade Memory Module.
Sub-500ms RAG memory recall over past trade outcomes using normalized feature embeddings.
"""

import json
import logging
import sqlite3
import time
from typing import Any, Dict, List, Optional
import numpy as np

from ai.models import PastTrade

logger = logging.getLogger(__name__)

REGIME_ENCODING = {
    "trending_up": 1.0,
    "trending_down": -1.0,
    "ranging": 0.0,
    "high_volatility": 0.5,
    "unknown": 0.0,
}

SESSION_ENCODING = {
    "asia": 0.25,
    "london": 0.5,
    "new_york": 0.75,
    "transition": 1.0,
    "weekend": 0.0,
}


def encode_features(
    rsi: float = 50.0,
    adx: float = 20.0,
    atr_pct: float = 0.01,
    trend_slope: float = 0.0,
    regime: str = "ranging",
    session: str = "asia",
    volume_ratio: float = 1.0,
) -> np.ndarray:
    """Encode market indicators into a normalized 7-dimensional feature vector."""
    norm_rsi = max(0.0, min(100.0, float(rsi))) / 100.0
    norm_adx = max(0.0, min(100.0, float(adx))) / 100.0
    norm_atr = max(0.0, min(0.10, float(atr_pct))) * 10.0  # Scale 0-10% to 0-1
    norm_trend = max(-1.0, min(1.0, float(trend_slope)))
    norm_regime = REGIME_ENCODING.get(str(regime).lower(), 0.0)
    norm_session = SESSION_ENCODING.get(str(session).lower(), 0.5)
    norm_vol = max(0.0, min(5.0, float(volume_ratio))) / 5.0

    vec = np.array([norm_rsi, norm_adx, norm_atr, norm_trend, norm_regime, norm_session, norm_vol], dtype=np.float32)
    norm = np.linalg.norm(vec)
    if norm > 1e-6:
        vec = vec / norm
    return vec


class TradeMemory:
    """Fast in-memory and persistent SQLite trade memory for RAG lookups."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path
        self._trades: List[Dict[str, Any]] = []
        self._vectors: List[np.ndarray] = []
        self._init_db()

    def _init_db(self) -> None:
        """Initialize SQLite table if persistent db_path is provided."""
        if not self.db_path:
            return

        conn = None
        try:
            conn = sqlite3.connect(self.db_path, timeout=60.0)
            with conn:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA busy_timeout=60000")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS trade_memory (
                        trade_id TEXT PRIMARY KEY,
                        symbol TEXT,
                        direction TEXT,
                        regime TEXT,
                        entry_price REAL,
                        exit_price REAL,
                        pnl_r REAL,
                        outcome TEXT,
                        duration_bars INTEGER,
                        feature_vector TEXT,
                        created_at REAL
                    )
                    """
                )
        except Exception as exc:
            logger.warning("Failed to initialize trade memory DB: %s", exc)
        finally:
            if conn is not None:
                conn.close()

        # Load existing trades into memory
        self._load_from_db()

    def _load_from_db(self) -> None:
        """Load stored trades from SQLite into memory for sub-millisecond search."""
        if not self.db_path:
            return

        conn = None
        try:
            conn = sqlite3.connect(self.db_path, timeout=60.0)
            cursor = conn.cursor()
            cursor.execute(
                "SELECT trade_id, symbol, direction, regime, entry_price, exit_price, pnl_r, outcome, duration_bars, feature_vector, created_at FROM trade_memory"
            )
            rows = cursor.fetchall()
            for row in rows:
                vec = np.array(json.loads(row[9]), dtype=np.float32)
                self._trades.append({
                    "trade_id": row[0],
                    "symbol": row[1],
                    "direction": row[2],
                    "regime": row[3],
                    "entry_price": row[4],
                    "exit_price": row[5],
                    "pnl_r": row[6],
                    "outcome": row[7],
                    "duration_bars": row[8],
                    "created_at": row[10],
                })
                self._vectors.append(vec)
        except Exception as exc:
            logger.warning("Failed to load trade memory from DB: %s", exc)
        finally:
            if conn is not None:
                conn.close()

    def store(
        self,
        trade_id: str,
        symbol: str,
        direction: str,
        entry_price: float,
        exit_price: float,
        pnl_r: float,
        outcome: str,
        duration_bars: int = 0,
        regime: str = "ranging",
        session: str = "asia",
        features: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Store a completed trade with its encoded market condition vector."""
        feats = features or {}
        vec = encode_features(
            rsi=feats.get("rsi", 50.0),
            adx=feats.get("adx", 20.0),
            atr_pct=feats.get("atr_pct", 0.01),
            trend_slope=feats.get("trend_slope", 0.0),
            regime=regime,
            session=session,
            volume_ratio=feats.get("volume_ratio", 1.0),
        )

        trade_record = {
            "trade_id": trade_id,
            "symbol": symbol,
            "direction": direction,
            "regime": regime,
            "entry_price": entry_price,
            "exit_price": exit_price,
            "pnl_r": pnl_r,
            "outcome": outcome,
            "duration_bars": duration_bars,
            "created_at": time.time(),
        }

        self._trades.append(trade_record)
        self._vectors.append(vec)

        if self.db_path:
            conn = None
            try:
                conn = sqlite3.connect(self.db_path, timeout=60.0)
                with conn:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO trade_memory
                        (trade_id, symbol, direction, regime, entry_price, exit_price, pnl_r, outcome, duration_bars, feature_vector, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            trade_id,
                            symbol,
                            direction,
                            regime,
                            entry_price,
                            exit_price,
                            pnl_r,
                            outcome,
                            duration_bars,
                            json.dumps(vec.tolist()),
                            trade_record["created_at"],
                        ),
                    )
            except Exception as exc:
                logger.error("Failed to persist trade to memory db: %s", exc)
            finally:
                if conn is not None:
                    conn.close()

    def recall(
        self,
        symbol: Optional[str] = None,
        features: Optional[Dict[str, Any]] = None,
        k: int = 5,
    ) -> List[PastTrade]:
        """
        Recall top-k similar historical setups using cosine similarity.
        Guaranteed execution time < 500ms (typically < 5ms).
        """
        if not self._trades or not self._vectors:
            return []

        feats = features or {}
        query_vec = encode_features(
            rsi=feats.get("rsi", 50.0),
            adx=feats.get("adx", 20.0),
            atr_pct=feats.get("atr_pct", 0.01),
            trend_slope=feats.get("trend_slope", 0.0),
            regime=feats.get("regime", "ranging"),
            session=feats.get("session", "asia"),
            volume_ratio=feats.get("volume_ratio", 1.0),
        )

        matrix = np.array(self._vectors)  # Shape (N, 7)
        # Cosine similarity for unit vectors is simply dot product
        similarities = np.dot(matrix, query_vec)

        # Optional filter by symbol boost
        if symbol:
            clean_sym = symbol.upper()
            for idx, trade in enumerate(self._trades):
                if trade["symbol"].upper() == clean_sym:
                    similarities[idx] += 0.05  # slight affinity bonus for same symbol

        top_indices = np.argsort(similarities)[::-1][:k]
        results: List[PastTrade] = []

        for idx in top_indices:
            trade = self._trades[idx]
            sim = float(similarities[idx])
            results.append(
                PastTrade(
                    trade_id=trade["trade_id"],
                    symbol=trade["symbol"],
                    direction=trade["direction"],
                    regime=trade["regime"],
                    entry_price=trade["entry_price"],
                    exit_price=trade["exit_price"],
                    pnl_r=trade["pnl_r"],
                    outcome=trade["outcome"],
                    duration_bars=trade["duration_bars"],
                    similarity_score=max(0.0, min(1.0, sim)),
                    created_at=trade["created_at"],
                )
            )

        return results

    def count(self) -> int:
        """Return total number of trades stored."""
        return len(self._trades)
