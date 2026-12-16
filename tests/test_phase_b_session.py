"""One connection across rotations. Replay never interprets a file boundary as settlement."""
import asyncio
from contextlib import closing
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from unittest.mock import patch

import pytest

from learning.capture.market_producers import observe_market
from learning.capture.market_session import SESSION, PartWriter, SessionEvents, read_json
from learning.research.cohort import digest, encode, engine_fingerprint
from learning.capture.session_replay import replay_session
from ops.capture_quality import audit_capture
from ops.research_capture import capture_public_market
from tests import test_a1_capital_efficiency as eff, test_p9_portfolio_replay as p
from tests.test_a2_phase_a_funding import _feed
from tests.test_research_capture import CaptureHarness, SYMBOLS


def fixture(path, size=6, rows=None):
    rows = rows or eff._events()
    contract = p.contract(rows)
    reg = dict(format=SESSION, session_id="fixture", source="synthetic_fixture",
               part_events=size, max_events=100, registered_at_ms=rows[0]["received_ms"],
               engine_hash=engine_fingerprint(), configs_hash=digest(contract["configs"]),
               stress=contract["stress"])
    path.mkdir()
    writer = PartWriter(path, reg)
    for row in rows:
        writer.append(row)
    writer.seal(contract)
    return path


@pytest.fixture(scope="module")
def public(tmp_path_factory):
    folder = tmp_path_factory.mktemp("socket") / "session"
    harness = CaptureHarness(messages=[("BTCUSDT", "100", .07), ("ETHUSDT", "100", .07)] * 13)
    with harness.patches(), patch("learning.capture.market_router.observe_market", observe_market):
        import aiohttp
        with patch.object(aiohttp, "ClientSession", wraps=aiohttp.ClientSession) as sessions:
            receipt = asyncio.run(capture_public_market(folder, SYMBOLS, duration_seconds=2,
                                                       part_events=1, observe_seconds=1))
            assert sessions.call_count == 1
    assert harness.socket_closed and harness.collector_closed and harness.public_only
    assert receipt["status"] == "captured"
    return folder


def test_two_observations_and_followups_across_rotations(public, tmp_path):
    audit = audit_capture(public)
    assert audit["status"] == "replay_input_only", audit
    assert audit["observed_ms"] >= 2000
    assert audit["parts"] == len(SessionEvents(public))
    for symbol in SYMBOLS:
        assert audit["observations"][symbol]["observation_groups"] == 2
        assert audit["observations"][symbol]["observations"] == 12
        assert audit["coverage"][symbol]["post_observation_quotes"] > 0
    out = tmp_path / "sổ tách biệt"
    replay = subprocess.run([sys.executable, "-m", "ops.phase_b_session", "replay", str(public),
                             "--output", str(out)], capture_output=True, text=True)
    assert replay.returncode == 0, (replay.stdout, replay.stderr)
    assert json.loads(replay.stdout)["ledgers"] == 24
    report = read_json(out / "report.json")
    assert "funding_settlement_not_verified" in report["blocking_reasons"]
    assert not report["eligible_for_economic_evidence"]
    assert all(not row["metrics"]["funded_fills"] and row["restart"]["ok"] for row in report["ledgers"])


@pytest.mark.parametrize("fault", ["missing", "extra", "copy", "edit", "receipt", "unsealed", "config"])
def test_never_replay_damaged_sources(public, tmp_path, fault):
    path = shutil.copytree(public, tmp_path / "broken")
    part = path / "part-000003.jsonl"
    if fault == "missing":
        part.unlink()
    elif fault == "extra":
        shutil.copyfile(part, path / "part-999999.jsonl")
    elif fault == "copy":
        shutil.copyfile(path / "part-000002.jsonl", part)
    elif fault == "edit":
        part.write_bytes(part.read_bytes() + b" ")
    elif fault == "receipt":
        (path / "receipt.json").unlink()
    elif fault == "unsealed":
        (path / "session.json").unlink()
    else:
        file = path / "capture-registration.json"
        file.write_text(encode(dict(read_json(file), observe_seconds=88)), encoding="utf-8")
    assert audit_capture(path)["status"] == "quarantine"
    with pytest.raises((OSError, ValueError)):
        replay_session(path, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_missing_followup_blocks_even_with_new_consistent_hashes(public, tmp_path):
    src = SessionEvents(public)
    reg = src.registration
    path = tmp_path / "rehashed"
    path.mkdir()
    writer = PartWriter(path, reg)
    contract = src.manifest["contract"]
    second = contract["observation_times_ms"][1]
    receipt = read_json(public / "receipt.json")
    for row in src:
        if row["kind"] == "quote" and row["symbol"] == SYMBOLS[0] and row["received_ms"] < second:
            receipt["quotes"] -= 1
            continue
        writer.append(row)
    manifest = writer.seal(contract)
    receipt.update({key: manifest[key] for key in ("cohort_hash", "dataset_hash")})
    (path / "receipt.json").write_text(encode(receipt), encoding="utf-8")
    assert "missing_observation_or_followup:BTC/USDT" in audit_capture(path)["blocking_reasons"]


@pytest.mark.parametrize("drop", [False, True])
def test_disconnect_or_budget_exhaustion_records_a_gap(tmp_path, drop):
    folder = tmp_path / "incomplete"
    harness = CaptureHarness(messages=[("BTCUSDT", "100", 0)] * 5, disconnect=drop)
    with harness.patches():
        receipt = asyncio.run(capture_public_market(folder, SYMBOLS, duration_seconds=1,
                                                   part_events=2, max_events=100 if drop else 4))
    assert receipt["status"] == "incomplete_capture"
    events = SessionEvents(folder)
    assert events[-1]["kind"] == "gap"
    assert ("ConnectionError" if drop else "capture_event_budget_exhausted") in events[-1]["reasons"]
    assert audit_capture(folder)["status"] == "quarantine"


def test_one_ledger_per_scenario_across_all_splits(tmp_path):
    original = eff._events()
    reference = p.replay(tmp_path, original)["branches"]["baseline"]
    curve_hash = hashlib.sha256("".join(encode(row) + "\n" for row in reference["equity_curve"]).encode())
    hashes = None
    for size in (8, 6, 1):
        source = fixture(tmp_path / f"in-{size}", size, original)
        out = tmp_path / f"out-{size}"
        report = replay_session(source, out)
        assert len(report["ledgers"]) == len(list(out.glob("capital-*/ledger.db"))) == 24
        assert not report["eligible_for_economic_evidence"] and report["reconciled"]
        current = [row["result_hash"] for row in report["ledgers"]]
        assert hashes is None or hashes == current
        hashes = current
        assert all(row["restart"]["ok"] and row["partial_exit"]["ok"] for row in report["ledgers"])
        assert report["ledgers"][0]["opportunities"] == {"filled_not_funded": 2}
        base = report["ledgers"][-6]
        assert base["curve"]["sha256"] == curve_hash.hexdigest()
        assert base["metrics"] == reference["metrics"]
        assert base["ledger_hash"] == reference["ledger_hash"]
        assert base["metrics"]["closed_positions"] == 2
        assert base["partial_exit"]["positions_with_partial"] == 2
        final = base["curve"]["final"]
        assert final["reserved_margin_usdt"] == 0
        assert final["realized_balance_usdt"] == pytest.approx(103.699578, rel=0, abs=1e-6)
        assert read_json(source / "session.json")["contract"]["configs"] == p.contract(original)["configs"]
        assert len({row["identity"]["derived_hash"] for row in report["ledgers"]}) == 4


def test_process_death_mid_position_recovers_without_reusing_uncommitted_rows(tmp_path):
    source = fixture(tmp_path / "source")
    out = tmp_path / "result"
    code = """
import os, sys
from learning.research import economic_portfolio as engine
from learning.capture.session_replay import replay_session
original = engine.update_with_live_prices
calls = 0
def interrupt(*args, **kwargs):
    global calls
    result = original(*args, **kwargs)
    calls += 1
    if calls == 18 * 6 + 4:
        os._exit(73)
    return result
engine.update_with_live_prices = interrupt
replay_session(sys.argv[1], sys.argv[2])
"""
    run = subprocess.run([sys.executable, "-c", code, str(source), str(out)], capture_output=True, text=True)
    assert run.returncode == 73, run.stderr
    assert len(list(out.glob("capital-*/checkpoint.json"))) == 18
    assert not (out / "report.json").exists()
    broken, = out.glob("unfinished-*/ledger.db")
    with closing(sqlite3.connect(broken)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM paper_portfolio_positions WHERE allocation_status='OPEN'").fetchone()[0] == 2
    report = replay_session(source, out, resume=True)
    assert report == replay_session(source, tmp_path / "independent")
    assert replay_session(source, out, resume=True) == report
    with pytest.raises(FileExistsError):
        replay_session(source, out)
    db = out / "capital-100-0-baseline" / "ledger.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE paper_accounts SET realized_balance_usdt=42")
        conn.commit()
    with pytest.raises(ValueError, match="ledger integrity"):
        replay_session(source, out, resume=True)


@pytest.mark.parametrize("mark", [101., 150.])
def test_cross_file_funding_same_receipt_and_late_correction(tmp_path, mark):
    rows = _feed("acb", mark=mark, lag=1)
    control = p.replay(tmp_path, rows)["branches"]["baseline"]
    result = replay_session(fixture(tmp_path / "in", 1, rows), tmp_path / "out")
    branch = result["ledgers"][-6]
    assert branch["ledger_hash"] == control["ledger_hash"]
    assert branch["metrics"] == control["metrics"]
    assert ("funding_source_conflict" in branch["blocking_reasons"]) == (mark == 150.)
    assert branch["restart"]["ok"]


def test_end_of_stream_never_force_closes_or_frees_the_remaining_margin(tmp_path):
    rows = eff._events()[:6]
    report = replay_session(fixture(tmp_path / "in", 1, rows), tmp_path / "out")
    branch = report["ledgers"][-6]
    assert branch["metrics"]["open_positions"] == 2
    assert branch["curve"]["final"]["reserved_margin_usdt"] > 0
    assert branch["restart"]["reopened_balance_usdt"] == pytest.approx(99.9562, rel=0, abs=1e-6)
    assert "unsettled_funded_positions" in report["blocking_reasons"]


def test_same_ms_does_not_authorize_sorting_or_repairing_a_rewind(tmp_path):
    rows = eff._events()
    rows[1]["received_ms"] = rows[0]["received_ms"] - 1
    with pytest.raises(ValueError, match="Invalid arrival"):
        replay_session(fixture(tmp_path / "in", 1, rows), tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_unverified_funding_is_never_reported_as_a_settlement(tmp_path):
    from tests.a2_money_audit import funding_feed
    rows = funding_feed("coverage")
    rows[3].pop("mark_price")
    report = replay_session(fixture(tmp_path / "in", 1, rows), tmp_path / "out")
    funding = report["ledgers"][-6]["funding"]
    assert funding["settled_trade_ids"] == []
    assert len(funding["unverified_trade_ids"]) == 1
    assert "runtime_funding_is_context_estimate" in report["blocking_reasons"]
