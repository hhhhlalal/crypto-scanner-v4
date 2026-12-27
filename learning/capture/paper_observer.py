"""Optional, lossy PAPER telemetry. No writes to the scanner's database."""

import atexit
import hashlib
import json
import logging
import os
import queue
import sqlite3
import threading
import time
import uuid
from collections import Counter
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from learning.tracking.helpers import _number

_pending = queue.Queue(maxsize=32)
_lock = threading.Lock()
_worker = None
_wave_runs = {}
_cycle_runs = {}
losses = Counter()
APP = 0x50333742


def enabled():
    return bool(os.getenv("PAPER_OBSERVATION_PATH", "").strip())


def measure():
    return enabled() or bool(os.getenv("PAPER_METRICS_PATH", "").strip())


def wave_digest(stamp, payload):
    data = json.dumps([stamp, payload], sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def _record_wave(db, key, stamp, encoded, trace):
    # Keep the first payload. Record collisions durably, including both time
    # windows if the writer tried to move an existing identity across a cutoff.
    previous = db.execute(
        "SELECT stamp,payload FROM observations WHERE kind='wave' AND id=?", (key,)
    ).fetchone()
    if previous:
        old = json.loads(previous[1])
        new = json.loads(encoded)
        if wave_digest(previous[0], old) != wave_digest(stamp, new):
            for when, body in ((previous[0], old), (stamp, new)):
                evidence = json.dumps({"batch_id": key, "scope": body.get("scope")})
                db.execute(
                    "INSERT OR IGNORE INTO observations VALUES ('wave_conflict',?,?,?)",
                    (json.dumps([key, when, body.get("scope")]), when, evidence),
                )
            return False
    else:
        db.execute("INSERT INTO observations VALUES ('wave',?,?,?)", (key, stamp, encoded))
    if trace is not None:
        receipt = dict(trace, batch_id=key, written_ms=time.time_ns() // 1_000_000)
        db.execute(
            "INSERT INTO observations VALUES ('wave_receipt',?,?,?)",
            (f"{trace['run']}:{trace['seq']}", stamp, json.dumps(receipt)),
        )
    return True


def write(path, kind, key, stamp, payload, *, limit_mb=None, retain_ms=35*86400000, trace=None):
    """One immutable batch per scan. Refuse unrelated SQLite files."""
    if limit_mb is None:
        limit_mb = 512 if kind == "l2" else int(os.getenv("PAPER_OBSERVATION_MAX_MIB", "4096"))
    if type(limit_mb) is not int or not 1 <= limit_mb <= 65536:
        raise ValueError("Expected a PAPER observation limit of 1..65536 MiB")
    limit_bytes = limit_mb * 1024**2
    encoded = json.dumps(payload, allow_nan=False, separators=(",", ":"))
    conflict = False
    with closing(sqlite3.connect(path, timeout=.2)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        app = db.execute("PRAGMA application_id").fetchone()[0]
        if app != APP:
            if app or db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                raise ValueError("Expected a dedicated PAPER observation database")
            db.execute(f"PRAGMA application_id={APP}")
            db.execute("""CREATE TABLE IF NOT EXISTS observations(
                kind TEXT, id TEXT, stamp INTEGER, payload TEXT, PRIMARY KEY(kind,id))""")
            db.execute("CREATE INDEX IF NOT EXISTS obs_stamp ON observations(stamp)")
        # Only change a dedicated journal. SQLite switches modes outside a
        # transaction, once per new or legacy file, before the first batch.
        if kind != "l2" and db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            db.commit()
            if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise sqlite3.OperationalError("PAPER observation WAL unavailable")
            db.execute("BEGIN IMMEDIATE")
        page = db.execute("PRAGMA page_size").fetchone()[0]
        pages = limit_bytes // page
        if db.execute(f"PRAGMA max_page_count={pages}").fetchone()[0] != pages:
            raise sqlite3.OperationalError("PAPER observation database exceeds limit")
        # A reader can pin WAL frames even while retention reuses database pages.
        if kind != "l2":
            filename = db.execute("PRAGMA database_list").fetchone()[2]
            if os.stat(filename + "-wal").st_size >= limit_bytes:
                raise sqlite3.OperationalError("PAPER observation WAL full")
        # Reclaim pages before appending at the size limit. A reused WAVE
        # identity must still be checked before retention can remove it.
        if kind == "wave":
            db.execute("DELETE FROM observations WHERE stamp<? AND NOT (kind='wave' AND id=?)",
                       (stamp-retain_ms, key))
            conflict = not _record_wave(db, key, stamp, encoded, trace)
        else:
            db.execute("DELETE FROM observations WHERE stamp<?", (stamp-retain_ms,))
            db.execute("INSERT OR IGNORE INTO observations VALUES(?,?,?,?)", (kind, key, stamp, encoded))
    # Raise only after committing the evidence, even when this was the final batch.
    if conflict:
        raise ValueError("Conflicting versions of one observation")


def read(path, kind):
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for row in db.execute("SELECT payload FROM observations WHERE kind=? ORDER BY stamp,id", (kind,)):
            yield json.loads(row[0])


def _loss(reason, count=1):
    with _lock:
        first = not losses[reason]
        losses[reason] += count
        total = losses[reason]
    if first or (reason == "write" and total in (10, 100, 1000)):
        logging.getLogger(__name__).warning("PAPER observation loss %s=%d", reason, total)


def _batch_loss(reason, kind, payload):
    _loss(reason)
    if kind == "quote_timing" and isinstance(payload, dict):
        samples = payload.get("samples")
        if isinstance(samples, list) and samples:
            _loss("quote_sample", len(samples))


def _drain():
    while True:
        item = _pending.get()
        try:
            path, kind, key, stamp, payload, trace = item
            write(path, kind, key, stamp, payload, trace=trace)
        except Exception:
            _batch_loss("write", kind, payload)
        finally:
            _pending.task_done()


def flush():
    _pending.join()


def finish_runs():
    """Seal attempted sequence numbers at orderly shutdown, after draining."""
    with _lock:
        runs = list(_wave_runs.items())
        _wave_runs.clear()
        cycles = list(_cycle_runs.items())
        _cycle_runs.clear()
    flush()
    for (path, scope), (run, seq, stamp) in runs:
        try:
            if Path(path).is_file():
                write(path, "wave_end", run, stamp, dict(run=run, scope=scope, seq=seq))
        except Exception:
            # An absent seal is itself a coverage failure on the reader.
            _loss("seal")
    # Both OFF and ON need the counters *after* the worker and WAVE seals.
    # The payload of the final cycle predates its own write.
    for (path, run), summary in cycles:
        try:
            if Path(path).is_file():
                from learning.capture.aa_identity import setting_hashes
                write(path, "cycle_end", run, summary["last_ms"],
                      dict(summary, losses=dict(losses), settings=setting_hashes()))
        except Exception:
            _loss("seal")


def emit(kind, key, stamp, payload):
    global _worker
    path = os.getenv("PAPER_OBSERVATION_PATH", "").strip()
    if not path and kind == "cycle":
        path = os.getenv("PAPER_METRICS_PATH", "").strip()
    if not path:
        return
    try:
        with _lock:
            if kind == "cycle":
                run = payload["aa_run"]
                summary = _cycle_runs.setdefault(
                    (path, run), dict(aa_run=run, first_ms=stamp, attempted=0,
                                      recording=payload["recording"])
                )
                # Count the attempt even when startup or enqueue fails.
                summary["attempted"] += 1
                summary["last_ms"] = stamp
                payload = dict(payload, cycle_seq=summary["attempted"])
            if _worker is None:
                thread = threading.Thread(target=_drain, name="paper-observer", daemon=True)
                thread.start()
                _worker = thread
                atexit.register(finish_runs)
            trace = None
            if kind == "wave":
                scope = payload["scope"]
                state = _wave_runs.get((path, scope))
                run, seq, previous = state or (uuid.uuid4().hex, 0, None)
                # Advance BEFORE enqueue. Both a full queue and a failed SQLite
                # write leave a detectable hole, including a dropped last item.
                _wave_runs[path, scope] = (run, seq + 1, stamp)
                trace = dict(run=run, seq=seq + 1, previous_ms=previous, scope=scope)
            _pending.put_nowait((path, kind, key, stamp, payload, trace))
    except queue.Full:
        _batch_loss("queue", kind, payload)
    except Exception:
        _batch_loss("start", kind, payload)


def _row(score, ta, bundle, timeframe, now, decision, selected_rank):
    plan = getattr(score, "trade_plan", None)
    frame = (getattr(bundle, "ohlcv", None) or {}).get(timeframe)
    close = price = received = None
    if frame is not None and len(frame):
        from learning.storage.data_quality import timeframe_to_milliseconds
        step = timeframe_to_milliseconds(timeframe)
        close = int(frame.index[-1].timestamp()*1000) + step
        price = _number(frame.iloc[-1]["close"])
        received = frame.attrs.get("paper_received_ms")
    feature = _number(getattr(ta, "as_of_ms", None))
    atr = _number(getattr(ta, "atr_primary", None))
    cutoff = _number(getattr(bundle, "as_of_ms", None))
    reason = None
    if not close or not price or price <= 0 or not atr or atr <= 0:
        reason = "missing_bar_or_atr"
    elif not received or not feature or not cutoff:
        reason = "missing_clock"
    elif not close == feature <= cutoff <= now or not close <= received <= now:
        reason = "clock_mismatch"
    clocks = {}
    if not reason:
        for name, signal in (getattr(ta, "per_tf", None) or {}).items():
            candle = bundle.ohlcv.get(name)
            if candle is None or not len(candle) or not candle.attrs.get("paper_received_ms"):
                reason = "missing_input_clock"
                break
            opened = int(candle.index[-1].timestamp()*1000)
            closed = opened + timeframe_to_milliseconds(name)
            seen = candle.attrs["paper_received_ms"]
            clocks[name] = dict(close_ms=closed, received_ms=seen)
            if (opened != getattr(signal, "event_time_ms", None)
                    or closed > cutoff or not closed <= seen <= now):
                reason = "input_clock_mismatch"
                break
    snapshot = getattr(score, "rr_snapshot", None) or {}
    side = getattr(plan, "side", None)
    verdict = getattr(score, "verdict", None)
    rejection = ",".join(getattr(score, "setup_rejection_reasons", None) or [])
    gate = getattr(score, "wave_gate", None)
    return dict(symbol=score.symbol, side=side, verdict=verdict, gate=gate,
                asset=getattr(bundle, "paper_asset", None), close_ms=close, received_ms=received,
                feature_ms=feature, cutoff_ms=cutoff, inputs=clocks, decision_ms=now, invalid=reason,
                price=price, atr=atr, atr_bucket=int(atr/price*100) if not reason else None,
                score=_number(getattr(score, "total_score", None)),
                setup_score=_number(getattr(score, "setup_score", None)),
                features={k: _number(v) for k, v in (getattr(score, "ml_features", None) or {}).items()},
                cost={k: _number(snapshot.get(k)) for k in
                      ("fee", "slippage", "decision_spread_bps", "decision_funding_cost_pct")},
                funding_rate=_number(getattr(score, "funding_rate", None)),
                entry=_number(getattr(plan, "entry", None)), stop=_number(getattr(plan, "stop_loss", None)),
                target=_number(getattr(plan, "take_profit_1", None)),
                intent_id=decision.get("intent_id"), blocking_ids=decision.get("blocking_ids", []),
                selected_rank=selected_rank, rank=getattr(score, "_paper_rank", None),
                book_rank=getattr(score, "_paper_book_rank", None),
                eligible_ms=now if decision.get("outcome") == "registered" and cutoff is not None else None,
                outcome=decision.get("outcome", "not_selected"),
                reason=decision.get("reason") if decision else rejection or gate or "no_plan_or_rank")


def wave(tracker, candidates, ta, decisions, exchange, tf, strategy, now, universe, scan_ms):
    """Freeze values before returning to the scanner. Never enqueue mutable scores or frames."""
    key = None
    try:
        scope = f"{exchange}:{strategy}:{tracker.policy.policy_version}:{tf}"
        key = f"{scope}:{scan_ms or now}"
        selected = {d["symbol"]: (i, d) for i, d in enumerate(decisions, 1)}
        rows = []
        symbols = {s.symbol for s in candidates}
        missing = [SimpleNamespace(symbol=k, wave_gate="no_score" if k in ta else "missing_ta")
                   for k in (universe or {}) if k not in symbols]
        for s in [*candidates, *missing]:
            rank, decision = selected.get(s.symbol.upper(), (None, {}))
            bundle = tracker._universe_bundle(universe, s.symbol.upper())
            try:
                row = _row(s, ta.get(s.symbol), bundle, tf, now, decision, rank)
            except (ValueError, AttributeError, TypeError, IndexError, KeyError, OverflowError):
                row = dict(symbol=s.symbol, side=decision.get("side"), invalid="invalid_input",
                           decision_ms=now, close_ms=None, feature_ms=None, selected_rank=rank,
                           intent_id=decision.get("intent_id"), outcome=decision.get("outcome", "not_selected"),
                           reason=decision.get("reason") or "invalid_input")
            if not row["intent_id"] and row["side"] and row["feature_ms"]:
                row["intent_id"] = tracker._trade_id(exchange, row["symbol"].upper(), tf, int(row["feature_ms"]),
                                                     strategy, str(tracker.policy.policy_version), row["side"])
            if decision.get("replacement"):
                row["replacement"] = decision["replacement"]
            rows.append(row)
        # Persist per-scan preparation errors only. Queue and storage losses
        # are measured by receipts, not a cumulative process counter.
        missing = sum(d.get("outcome") == "blocked_active" and not d.get("replacement")
                      for d in decisions)
        errors = {"blocked": missing} if missing else {}
        emit("wave", key, now, dict(scan_id=key, scope=scope, rows=rows, losses=errors))
    except Exception:
        _loss("wave")
        if key is not None:
            emit("wave", key, now, dict(scan_id=key, scope=scope, rows=[], losses={"wave": 1}))


def cycle(result, scanner, limiter_ms):
    try:
        stamp = int(result.as_of_ms or time.time()*1000)
        phases = dict(result.phase_ms, total=result.duration_seconds*1000)
        phases.update(getattr(scanner, "_paper_phases", {}))
        phases["api_wait_sum"] = max(0, getattr(getattr(scanner.collector, "_limiter", None), "wait_ms", 0) - limiter_ms)
        from learning.capture.aa_identity import RUN_ID, identity
        emit("cycle", str(stamp), stamp, dict(stamp=stamp, phases=phases,
             aa=identity(), aa_run=RUN_ID, recording=enabled(),
             symbols=len(getattr(scanner, "last_universe", None) or result.scores),
             ta_cache=getattr(scanner, "_paper_ta", None), scalp=dict(scanner.last_scalp_funnel),
             refresh=result.learning_summary.get("scalp_refresh", {}), losses=dict(losses)))
    except Exception:
        _loss("cycle")


def blocked(
    tracker, conn, decision, plan, score, liquidity, bundle, partial, tf, active
):
    """Freeze a rejected replacement intent. Never reserve a position or release its blocker."""
    try:
        policy = tracker.policy
        stamp = decision["signal_decided_at_ms"]
        placeholders = ",".join("?" for _ in active)
        blockers = [
            dict(r)
            for r in conn.execute(
                f"""SELECT paper_trade_id,side,status,
          entry_touch_time_ms,fill_time_ms,last_evaluated_ms,signal_time_ms,entry_expiry_bars,timeframe
          FROM paper_trades WHERE exchange=? AND symbol=? AND status IN ({placeholders})
          ORDER BY paper_trade_id""",
                (decision["exchange"], decision["symbol"], *sorted(active)),
            )
        ]
        decision["blocking_ids"] = [b["paper_trade_id"] for b in blockers]
        fields = (
            "entry_expiry_bars",
            "confirmation_max_bars",
            "partial_tp_fraction",
            "break_even_trigger_r",
            "time_stop_bars",
            "time_stop_min_mfe_r",
            "require_retest_confirmation",
        )
        row = {
            k: decision[k]
            for k in (
                "symbol",
                "exchange",
                "strategy_version",
                "policy_version",
                "side",
                "signal_decided_at_ms",
            )
        }
        row.update({k: getattr(policy, k) for k in fields})
        row.update(
            {
                k: _number(getattr(score, k, None))
                for k in (
                    "funding_rate",
                    "funding_rate_mean",
                    "next_funding_time_ms",
                    "funding_interval_hours",
                    "setup_score",
                )
            }
        )
        row.update(
            {
                k: _number(getattr(plan, k, None))
                for k in (
                    "entry_low",
                    "entry_high",
                    "stop_loss",
                    "take_profit_1",
                    "take_profit_2",
                )
            }
        )
        row["entry_low"], row["entry_high"] = sorted(
            (row["entry_low"], row["entry_high"])
        )
        from learning.execution.partial_exit import PARTIAL_EXIT_POLICY_VERSION

        row.update(
            paper_trade_id=decision["intent_id"],
            timeframe=tf,
            strategy_type="WAVE",
            signal_time_ms=decision["feature_available_at_ms"],
            created_at_ms=stamp,
            updated_at_ms=stamp,
            tracking_horizon_bars=tracker.config.horizon_bars,
            fill_eligible_at_ms=stamp,
            planned_entry=plan.entry,
            partial_tp_r=partial,
            status="WAIT_ENTRY",
            active_stop=plan.stop_loss,
            exchange_rules_json=json.dumps(
                getattr(bundle, "execution_rules", {}) or {}, allow_nan=False
            ),
            max_leverage_at_signal=getattr(score, "max_leverage", None)
            or getattr(bundle, "max_leverage", None),
            best_bid_at_signal=_number(getattr(liquidity, "best_bid", None)),
            best_ask_at_signal=_number(getattr(liquidity, "best_ask", None)),
            depth_ladder_json=json.dumps(
                getattr(liquidity, "depth_ladder", {}) or {}, allow_nan=False
            ),
            order_book_observed_at_ms=getattr(liquidity, "observed_at_ms", None),
            decision_snapshot_version=1,
            exit_policy_version=PARTIAL_EXIT_POLICY_VERSION,
            decision_spread_bps=getattr(liquidity, "spread_bps", None),
            decision_funding_cost_pct=getattr(plan, "funding_cost_pct", None),
            decision_bid_depth=getattr(liquidity, "bid_notional", None),
            decision_ask_depth=getattr(liquidity, "ask_notional", None),
        )
        payload = dict(row=row, blockers=blockers)
        json.dumps(payload, allow_nan=False)
        decision["replacement"] = payload
    except Exception as exc:
        _loss("blocked_" + type(exc).__name__)
