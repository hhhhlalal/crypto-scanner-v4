"""Cohort locks reject input mutations; coverage audits never alter a ledger."""
import json
import sqlite3

import pytest

from learning.research import cohort as research_cohort
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore


@pytest.fixture
def contract(monkeypatch):
    monkeypatch.setattr(research_cohort, "engine_fingerprint", lambda: "test-engine")
    return {"source": "synthetic_fixture", "as_of_ms": 1000,
            "scope": {"exchange": "binance", "symbols": ["BTC/USDT"]},
            "configs": {"portfolio": {"initial_balance_usdt": 100}}}


def test_roundtrip_retains_arrival_order_and_manifest(tmp_path, contract):
    events = [{"kind": "quote", "received_ms": 200, "event_ms": 150},
              {"kind": "quote", "received_ms": 201, "event_ms": 140}]
    frozen = research_cohort.freeze_cohort(events, contract, tmp_path / "cohort")
    loaded, actual = research_cohort.load_cohort(tmp_path / "cohort")
    assert loaded == frozen
    assert actual == events


@pytest.mark.parametrize("stamps", [[201, 200], [200, 1001], [True, 200], [200.0, 201]])
def test_invalid_arrivals_do_not_create_a_cohort(tmp_path, contract, stamps):
    with pytest.raises(ValueError):
        research_cohort.freeze_cohort([{"received_ms": stamp} for stamp in stamps], contract, tmp_path / "cohort")
    assert not (tmp_path / "cohort").exists()


def test_existing_cohort_is_never_replaced(tmp_path, contract):
    path = tmp_path / "cohort"
    research_cohort.freeze_cohort([], contract, path)
    before = (path / "manifest.json").read_bytes()
    with pytest.raises(FileExistsError):
        research_cohort.freeze_cohort([{"received_ms": 500}], contract, path)
    assert (path / "manifest.json").read_bytes() == before


@pytest.mark.parametrize("target", ["events.jsonl", "manifest.json"])
def test_dataset_or_contract_mutations_are_rejected(tmp_path, contract, target):
    path = tmp_path / "cohort"
    research_cohort.freeze_cohort([{"received_ms": 200}], contract, path)
    if target == "events.jsonl":
        (path / target).write_text('{"received_ms":201}\n', encoding="utf-8")
    else:
        manifest = json.loads((path / target).read_text(encoding="utf-8"))
        manifest["contract"]["configs"]["portfolio"]["initial_balance_usdt"] = 1000
        (path / target).write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="integrity"):
        research_cohort.load_cohort(path)


def test_engine_change_blocks_replay_but_allows_historical_inspection(tmp_path, contract, monkeypatch):
    path = tmp_path / "cohort"
    research_cohort.freeze_cohort([], contract, path)
    monkeypatch.setattr(research_cohort, "engine_fingerprint", lambda: "new-engine")
    with pytest.raises(ValueError, match="Engine changed"):
        research_cohort.load_cohort(path)
    assert research_cohort.load_cohort(path, require_current_engine=False)[1] == []


def test_audit_reports_missing_samples_and_does_not_write(tmp_path):
    store = LearningStore(str(tmp_path / "audit.db"))
    tracker = PaperTradeTracker(store)
    with store._connect() as conn:
        before = dict(conn.execute("SELECT * FROM paper_accounts").fetchone())
    report = research_cohort.audit_database(store.database_path)
    assert report["read_only"] is True
    assert report["economic_evidence_passed"] is False
    assert "no_mature_single_entry_scalp_cohort" in report["blocking_reasons"]
    assert report["accounts"][0]["unexplained_balance_delta_usdt"] == 0
    with store._connect() as conn:
        assert dict(conn.execute("SELECT * FROM paper_accounts").fetchone()) == before
    assert tracker.portfolio.account_id == before["account_id"]


@pytest.mark.parametrize("balance, expected_delta", [(97.5, 0), (95, -2.5)])
def test_audit_reconciles_runtime_settlements_and_detects_missing_cash(tmp_path, balance, expected_delta):
    database = tmp_path / "ledger.db"
    with sqlite3.connect(database) as conn:
        conn.execute("CREATE TABLE paper_accounts(account_id TEXT, initial_balance_usdt REAL, realized_balance_usdt REAL)")
        conn.execute("CREATE TABLE paper_portfolio_events(account_id TEXT, event_type TEXT, amount_usdt REAL)")
        conn.execute("INSERT INTO paper_accounts VALUES ('test',100,?)", (balance,))
        conn.executemany("INSERT INTO paper_portfolio_events VALUES ('test',?,?)", [
            ("POSITION_OPENED", 50), ("POSITION_SETTLED", -2.5), ("POSITION_VOIDED", 0),
        ])
    report = research_cohort.audit_database(database)
    assert report["accounts"][0]["unexplained_balance_delta_usdt"] == expected_delta
    assert ("ledger_reconciliation" in report["blocking_reasons"]) == (expected_delta != 0)
