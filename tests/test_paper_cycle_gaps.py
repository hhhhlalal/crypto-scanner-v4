"""A scan may span a 15m boundary; never synthesize bars or repair book quotes."""

from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock

from config import DATA_QUALITY
from learning.tracking.recovery import PaperRecovery
from tests.test_a2_hybrid_scalp_registration import _scanner, _run
from tests.test_p05_partial_quantity import NOW, _tracker, _trade
from tests.test_p07b_decision_funnel import SYMBOL, _scalp, _swing
from utils.rate_limiter import AsyncRateLimiter

IV = 900_000
GRACE = DATA_QUALITY.candle_close_grace_ms


def test_recovery_never_leases_candle_repairs_for_book_ticker(tmp_path):
    tracker = _tracker(tmp_path, .5)
    tracker.register_scalp_setups(exchange="binance", scalp_signals=[_scalp()],
        ta_by_symbol={SYMBOL: Obj(as_of_ms=NOW)}, now_ms=NOW)
    assert _trade(tracker)[0]["execution_model"] == "bid-ask-single-entry-v1"
    assert not PaperRecovery(tracker).requests("binance", NOW + 4*IV)


def test_crossing_a_boundary_is_not_a_missing_bar_until_next_cutoff(tmp_path):
    tracker = _tracker(tmp_path, .5)
    tracker.register_setups(exchange="binance", setups=[_swing()], timeframe="15m",
        ta_by_symbol={SYMBOL: Obj(as_of_ms=NOW)}, strategy_version="paper")
    cutoff = NOW + IV - 30_000
    now = cutoff + 61_000
    result = tracker.update_active(now_ms=now, collection_cutoff_ms=cutoff)
    assert result["current_status"] == {"WAIT_ENTRY": 1}
    assert result["deferred_tail"] == 1 and result["data_gap"] == 0
    assert not _trade(tracker)[0]["fill_time_ms"]
    assert not _trade(tracker)[0]["data_gap_repair_attempts"]
    due = tracker.update_active(now_ms=now+1, collection_cutoff_ms=NOW + IV + GRACE)
    assert due["current_status"] == {"DATA_REPAIR_PENDING": 1}
    assert due["data_gap"] == 1 and due["deferred_tail"] == 0
    # Even a regressing cutoff cannot clear a previously observed hole.
    still = tracker.update_active(now_ms=now+2, collection_cutoff_ms=cutoff)
    assert still["current_status"] == {"DATA_REPAIR_PENDING": 1}
    assert not _trade(tracker)[0]["fill_time_ms"]


def test_slow_scanner_passes_frozen_cutoff_and_logs_phases(tmp_path, monkeypatch):
    tracker = _tracker(tmp_path, .5)
    scanner = _scanner(tracker, [])
    scanner.learning.paper_recovery = Obj(run=AsyncMock(return_value={"requested": 2}))
    scanner.learning.record_cycle = Mock(wraps=scanner.learning.record_cycle)
    scanner.collector._limiter = AsyncRateLimiter()
    async def collect(*args, **kwargs):
        scanner.collector._limiter.pause(10, "http_429")
        return {}
    scanner.collector.fetch_universe = collect
    log = Mock()
    monkeypatch.setattr("scanner.core.log", log)
    result = _run(monkeypatch, scanner, trading_mode="HYBRID")
    assert scanner.learning.paper_recovery.run.await_args.kwargs["now_ms"] == NOW
    assert scanner.learning.record_cycle.call_args.kwargs["collection_cutoff_ms"] == NOW
    assert {"universe", "collect", "ta", "score", "derivatives", "books",
            "scalp", "recovery", "learning", "fill_audit"} <= set(result.phase_ms)
    assert all(v >= 0 for v in result.phase_ms.values())
    assert result.rate_limit_pauses == {"http_429": 1}
    assert "phase_ms" in str(log.info.call_args_list)


def test_scalp_only_logs_own_phases(tmp_path, monkeypatch):
    scanner = _scanner(_tracker(tmp_path, .5), [])
    scanner.collector.get_top_n_usdt_pairs = AsyncMock(return_value=[SYMBOL])
    result = _run(monkeypatch, scanner, trading_mode="SCALP_ONLY")
    assert {"universe", "collect", "ta", "scalp", "learning"} <= set(result.phase_ms)
