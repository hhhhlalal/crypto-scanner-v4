"""Offline acceptance for observation-only PAPER changes."""
from contextlib import closing
from types import SimpleNamespace as Obj
import json
import sqlite3

import pytest
from tests.test_alpha34_integrity import paper
from tests.test_vps_snapshot import scan, bars, NOW, GRACE, IV


def test_repeated_scan_preserves_decisions_and_balance(tmp_path, monkeypatch):
    def exercise(name):
        folder = tmp_path / name
        folder.mkdir()
        tracker = paper(folder)
        with closing(tracker.store):
            for delay in (5000, 5000, 7000):
                scan(tracker, NOW + GRACE, NOW + delay)
            bars(tracker, 60)
            with tracker.store._connect() as db:
                return [[tuple(r) for r in db.execute(sql)] for sql in (
                    "SELECT paper_trade_id,fill_time_ms,actual_entry_price,exit_time_ms,stop_loss,take_profit_1,net_r FROM paper_trades",
                    "SELECT paper_trade_id,quantity,allocation_status,net_pnl_usdt FROM paper_portfolio_positions",
                    "SELECT kind,leg,amount_usdt FROM paper_account_ledger ORDER BY rowid",
                    "SELECT realized_balance_usdt FROM paper_accounts")]
    monkeypatch.delenv("PAPER_OBSERVATION_PATH", raising=False)
    original = exercise("control")
    path = tmp_path / "study.db"
    monkeypatch.setenv("PAPER_OBSERVATION_PATH", str(path))
    assert exercise("trial") == original
    from learning.capture import paper_observer as obs
    obs.flush()
    attempts = list(obs.read(path, "wave"))
    assert len(attempts) == 2
    assert [a["rows"][0]["outcome"] for a in attempts] == ["registered", "duplicate"]
    assert original[1] and original[2]
    monkeypatch.setenv("PAPER_OBSERVATION_PATH", str(tmp_path / "missing" / "fail.db"))
    assert exercise("failure") == original
    obs.flush()
    assert obs.losses["write"] > 0


def test_depth_out_of_order_and_gaps():
    from ops.paper_depth import Depth
    depth = Depth({"AAAUSDT": "AAA/USDT"})
    msg = dict(e="depthUpdate", s="AAAUSDT", U=9, u=10, pu=8, E=NOW, T=NOW,
               a=[["101", "2"], ["102", "4"]], b=[["100", "3"], ["99", "2"]])
    assert depth.accept(msg, NOW+2)["kind"] == "depth"
    assert depth.accept(msg, NOW+3)["reason"] == "reordered"
    assert depth.accept(dict(msg, U=14, u=15, pu=13), NOW+4)["reason"] == "sequence_gap"
    assert depth.accept(dict(msg, U=16, u=17, pu=15, a=[]), NOW+5)["reason"] == "invalid_levels"


def test_r6_keeps_decision_ranking_peers_and_features_fixed(monkeypatch, tmp_path):
    import pandas as pd
    from learning.capture import paper_observer as obs
    from learning.evaluation.paper_observations import r6
    from tests.test_p07b_decision_funnel import _swing
    path = tmp_path / "wave.db"
    monkeypatch.setenv("PAPER_OBSERVATION_PATH", str(path))
    tracker = paper(tmp_path)
    with closing(tracker.store):
        candidates = [_swing("AAA/USDT"), Obj(symbol="BBB/USDT", verdict="NEUTRAL")]
        candidates[0].ml_features = {"quality": 3}
        candidates[0]._paper_book_rank = 2
        for i, (first, second) in enumerate(((100., 100.), (102., 101.))):
            at = NOW+i*48*IV
            ta, bundles = {}, {}
            for score, price in zip(candidates, (first, second)):
                frame = pd.DataFrame({"close": [price]}, index=pd.to_datetime([at-IV], unit="ms", utc=True))
                frame.attrs["paper_received_ms"] = at+2000
                bundles[score.symbol] = Obj(ohlcv={"15m": frame}, paper_asset="COIN", as_of_ms=at+1000)
                ta[score.symbol] = Obj(as_of_ms=at, atr_primary=1.)
            obs.wave(tracker, candidates, ta, [], "binance", "15m", "unit", at+4000, bundles, at+1000)
            candidates[0].ml_features["quality"] = 88
            candidates[0]._paper_book_rank = 1
    obs.flush()
    scans = list(obs.read(path, "wave"))
    before = json.dumps(scans[0])
    row = scans[0]["rows"][0]
    assert row["book_rank"] == 2 and row["features"]["quality"] == 3
    result = r6(scans)
    assert result["direction"]["signal_weighted_bps"] == pytest.approx(200)
    assert result["vs_neutral"]["day_weighted_bps"] == pytest.approx(100)
    assert result["vs_short"]["day_weighted_bps"] == pytest.approx(400)
    scans[1]["rows"][1]["invalid"] = "missing_clock"
    assert r6(scans)["vs_neutral"] is None
    scans[1]["rows"][0]["price"] = 85
    assert r6(scans)["direction"]["signal_weighted_bps"] == pytest.approx(-1500)
    assert json.dumps(scans[0]) == before
    frame.attrs["paper_received_ms"] = at+5000
    assert obs._row(candidates[1], ta["BBB/USDT"], bundles["BBB/USDT"], "15m", at+4000, {}, None)["invalid"]


def test_sidecar_bounds_and_rollback(tmp_path, monkeypatch):
    import queue
    from learning.capture import paper_observer as obs
    path = tmp_path / "observer.db"
    for i in range(11):
        obs.write(path, "test", str(i), i, {"n": i}, retain_ms=9)
    assert [r["n"] for r in obs.read(path, "test")] == list(range(1, 11))
    monkeypatch.setenv("PAPER_OBSERVATION_PATH", str(path))
    monkeypatch.setattr(obs._pending, "put_nowait", lambda _: (_ for _ in ()).throw(queue.Full))
    dropped = obs.losses["queue"]
    obs.emit("test", "fail", 12, {})
    assert obs.losses["queue"] == dropped+1
    with pytest.raises(sqlite3.OperationalError, match="full"):
        obs.write(path, "test", "full", 12, {"x": "a"*2_000_000}, limit_mb=1)
    assert len(list(obs.read(path, "test"))) == 10
    paper_file = tmp_path / "paper.db"
    with closing(sqlite3.connect(paper_file)) as db:
        db.execute("CREATE TABLE paper_trades(id)")
    raw = paper_file.read_bytes()
    with pytest.raises(ValueError, match="dedicated"):
        obs.write(paper_file, "cycle", "1", NOW, {})
    assert raw == paper_file.read_bytes()


def test_latency_report_scoped_to_minute_and_load(tmp_path):
    from learning.capture.paper_observer import write
    from learning.evaluation.paper_observations import report, compare_load
    path = tmp_path / "observe.db"
    tracker = paper(tmp_path)
    with closing(tracker.store):
        for i in range(20):
            stamp = 1800000000000+i*IV
            write(path, "cycle", str(i), stamp, dict(stamp=stamp, symbols=10, phases=dict(total=i+1),
                  ta_cache=dict(total=10, reused=7), losses={}, refresh={"lost_confirmation": 1}, scalp={}))
        write(path, "quote_timing", "quotes", stamp, dict(samples=[[stamp, 4, 5, 9]]))
    item = report(path, tmp_path/"paper.db")
    json.dumps(item, allow_nan=False)
    timing = item["timings_ms"]
    assert timing["by_minute"][0]["total"]["p95"] == 19
    assert timing["by_minute"][0]["quote_queue"]["p99"] == 4
    assert timing["symbols_and_cache"][0]["reuse_share"] == .7
    assert timing["refresh"]["lost_confirmation"] == 20
    assert compare_load(timing["by_load"], {"zero:10": dict(n=20, p95=15)})["zero:10"]["stop"]
    assert compare_load(timing["by_load"], {})["zero:10"] is None


def test_indicator_probe_recomputes_after_correction_or_gap():
    import pandas as pd
    from learning.research.indicator_reuse import FrameProbe
    prices = [100+i*.05 for i in range(320)]
    frame = pd.DataFrame(dict(open=prices, close=prices, high=[p+1 for p in prices],
                              low=[p-1 for p in prices], volume=20.),
                         index=pd.date_range("2025-01-01", periods=320, freq="15min", tz="UTC"))
    probe = FrameProbe()
    assert probe.check("AAA", "15m", frame)["valid"]
    again = probe.check("AAA", "15m", frame.copy())
    assert again["reused"] and again["equal"]
    frame.iloc[-5, 1] += .5
    for changed in (frame, frame.drop(frame.index[-8])):
        result = probe.check("AAA", "15m", changed)
        assert result["equal"] and not result["reused"]


def test_depth_wait_to_funding_and_no_clock_inference(tmp_path):
    from learning.evaluation.paper_observations import scalp
    from tests.test_paper_eligibility import tracker_at, register, quote, NOW as start
    tracker = tracker_at(tmp_path)
    with closing(tracker.store):
        assert register(tracker, 1)["registered"] == 1
        assert quote(tracker, 1)["filled"] == 0
        with tracker.store._connect() as db:
            before = scalp(db, start, start+1)
        assert before["depth_wait_to_state"] == {"WAIT_ENTRY": 1}
        assert quote(tracker, 2, quantity=500.)["filled"] == 1
        with tracker.store._connect() as db:
            after = scalp(db, start, start+1)
        assert after["depth_wait_to_state"] == {"OPEN": 1}
        assert after["allocation_by_account"] == {"OPEN": 1}


def test_public_depth_disconnect_is_visible(tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from ops import paper_depth
    from learning.capture.paper_observer import read

    path = tmp_path / "l2.db"
    session = MagicMock()
    socket = session.ws_connect.return_value.__aenter__.return_value
    socket.send_json = AsyncMock()
    socket.receive = AsyncMock(side_effect=ConnectionError())
    monkeypatch.setattr(paper_depth.aiohttp, "ClientSession", lambda **kw: MagicMock(
        __aenter__=AsyncMock(return_value=session)))
    result = asyncio.run(paper_depth.capture(path, ["BTC/USDT:USDT"], 1))
    assert result == {"disconnect": 1}
    gap = next(read(path, "l2"))["rows"][0]
    assert gap["kind"] == "gap" and not {"bids", "asks"}.intersection(gap)


def test_first_snapshot_unchanged_and_blocking_intent_identified(tmp_path, monkeypatch):
    from tests.test_p07b_decision_funnel import _swing
    from learning.capture.paper_observer import flush, read
    from learning.evaluation.paper_observations import report
    path = tmp_path / "evidence.db"
    monkeypatch.setenv("PAPER_OBSERVATION_PATH", str(path))
    tracker = paper(tmp_path)
    with closing(tracker.store):
        score = _swing()
        score.rr_snapshot = dict(minimum=1.2, stop_loss=98)
        score.setup_features, score.setup_rejection_reasons = {}, []
        for i in range(3):
            stamp = NOW + (i//2)*IV
            monkeypatch.setattr("learning.tracking.setup_registration._now_ms", lambda: stamp+5000+i)
            score.rr_snapshot["stop_loss"] = 98-i
            tracker.register_setups(exchange="binance", setups=[score], strategy_version="swing-v1", timeframe="15m",
                                    ta_by_symbol={score.symbol: Obj(as_of_ms=stamp)})
        with tracker.store._connect() as db:
            raw, = db.execute("SELECT snapshot_json FROM paper_rr_opportunities ORDER BY signal_time_ms").fetchone()
            assert json.loads(raw)["stop_loss"] == 98
        flush()
    attempts = [scan["rows"][0] for scan in read(path, "wave")]
    assert [a["outcome"] for a in attempts] == ["registered", "duplicate", "blocked_active"]
    assert attempts[-1]["blocking_ids"] == [attempts[0]["intent_id"]]
    evaluation, = report(path, tmp_path/"paper.db")["wave"].values()
    assert evaluation["funnel"]["registered_ids"] == 1 and evaluation["r6"]["direction"] is None
