"""Regression cases for the Alpha.41 offline WAVE observation window."""

import sqlite3
from contextlib import closing

import pytest

from learning.paper_lab.books import run_books
from learning.paper_lab.cohort import select_wave
from learning.paper_lab.experiments import ml
from learning.wave.snapshot import snapshot, verified
from learning.wave.training import verified_walk
from tests.test_paper_lab import END, IV, NOW, POLICY, STRATEGY, database, journal


def select(store, start=NOW, end=END, exchange="binance"):
    return select_wave(store, STRATEGY, POLICY, start, end, exchange)


def test_books_and_ml_share_exchange_before_split(tmp_path):
    path = database(tmp_path)
    obs = journal(tmp_path, path)
    with snapshot(path, fingerprint=True) as store:
        clean = ml(store, obs, NOW, END, STRATEGY, POLICY)
        assert clean["execution"]["eligible_rows"] == 1

    # A valid, fully labelled second exchange at a different decision time.
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        for table in ("paper_trades", "paper_signal_decisions", "bars"):
            for record in db.execute(f"SELECT * FROM {table}").fetchall():
                row = dict(record, exchange="bybit")
                if table != "bars":
                    row["paper_trade_id"] = "foreign"
                    row["signal_decided_at_ms"] -= 1
                    if table == "paper_signal_decisions":
                        row["intent_id"] = "foreign"
                marks = ",".join("?" for _ in row)
                db.execute(f"INSERT INTO {table} VALUES ({marks})", tuple(row.values()))
    with snapshot(path, fingerprint=True) as store:
        assert len(verified(store, STRATEGY, POLICY, END)[0]) == 2
        assert [c.key for c in select(store, exchange="bybit")[0]] == ["foreign"]
        report = run_books(store, obs, STRATEGY, POLICY, NOW, END, only="K2")
        output = ml(store, obs, NOW, END, STRATEGY, POLICY)
        assert output["execution"] == clean["execution"]
        assert output["scope"]["in_scope_total"] == 1
        assert all(report["scope"][k] == v for k, v in output["scope"].items())
        with pytest.raises(ValueError, match="scopes differ"):
            ml(store, obs, NOW, END, STRATEGY, POLICY, exchange="bybit")
        with pytest.raises(ValueError, match="scopes differ"):
            ml(store, obs, NOW + 1, END, STRATEGY, POLICY)


def test_half_open_decisions_and_wrong_timeframe(tmp_path):
    path = database(tmp_path)
    with snapshot(path) as store:
        case, = select(store)[0]
        decision = case.row["signal_decided_at_ms"]
        assert select(store, start=decision)[1]["in_scope_total"] == 1
        assert select(store, start=decision + 1)[1]["in_scope_total"] == 0
        assert select(store, end=decision)[1]["in_scope_total"] == 0
        with store._connect() as db:
            db.execute("UPDATE paper_trades SET timeframe='1h'")
        assert select(store)[1]["in_scope_total"] == 0


@pytest.mark.parametrize("statement,reason", [
    ("UPDATE paper_trades SET status='OPEN'", "not_terminal"),
    (f"UPDATE paper_trades SET terminal_known_at_ms={END + 1}", "late_label"),
    (f"UPDATE paper_trades SET updated_at_ms={END + 1}", "late_label"),
    (f"UPDATE bars SET ingested_at_ms={END + 1} WHERE event_time_ms={NOW}", "late_bars"),
    ("UPDATE bars SET ingested_at_ms=event_time_ms", "invalid_bar_clock"),
    (f"DELETE FROM bars WHERE event_time_ms={NOW}", "missing_or_invalid_bars"),
])
def test_due_but_unverifiable_stays_in_denominator(tmp_path, statement, reason):
    with snapshot(database(tmp_path)) as store:
        with store._connect() as db:
            db.execute(statement)
        cases, scope, _ = select(store)
        assert not cases
        assert scope["eligible"] == scope["unverified"] == 1
        assert scope["immature"] == 0
        assert scope["excluded"] == {reason: 1}
        assert scope["mature_missing_label"] == int(reason in ("not_terminal", "late_label"))
        assert scope["late_bars"] == int(reason == "late_bars")


@pytest.mark.parametrize("still_open", [False, True])
def test_maturity_is_independent_of_early_exit(tmp_path, still_open):
    with snapshot(database(tmp_path)) as store:
        if still_open:
            with store._connect() as db:
                db.execute("UPDATE paper_trades SET status='OPEN'")
        cases, scope, _ = select(store, end=NOW + IV)
        assert not cases and scope["immature"] == 1
        assert scope["eligible"] == scope["unverified"] == 0


def test_receipt_at_fold_boundary_is_purged(tmp_path):
    from learning.paper_lab.books import tracker_for

    with snapshot(database(tmp_path)) as store:
        # A bar was backfilled after the nominal label time. Enough decision
        # timestamps exercise the real first walk-forward boundary (55%).
        times = [NOW + i * 6 * IV for i in range(20)]
        cutoff = times[11]
        with store._connect() as db:
            db.execute("UPDATE bars SET ingested_at_ms=? WHERE event_time_ms=?", (cutoff, NOW))
        cases, scope, _ = select(store)
        assert scope["verified"] == 1
        assert cases[0].row["_evidence_available_ms"] == cutoff
        result = verified_walk(tracker_for(store), cases, STRATEGY, POLICY, False, times)
        assert result["folds"][0]["purged_training_rows"] == 1
        assert result["folds"][0]["training_rows"] == 0
        assert result["folds"][1]["training_rows"] == 1
