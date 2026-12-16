"""Independent re-open checks for the four-capital paper report."""

import sqlite3
from contextlib import closing

import pytest

from learning.research.capital_efficiency import branch_efficiency, capital_efficiency_report
from tests import test_a1_capital_efficiency as fixture
from tests import test_p9_portfolio_replay as replay


def _verify(branch, path, **kwargs):
    report = branch_efficiency(branch, capital_usdt=100, as_of_ms=fixture._events()[-1]["received_ms"],
                               database_path=path, **kwargs)
    return report["reconciliation"]


@pytest.fixture(scope="module")
def closed(tmp_path_factory):
    return fixture._branch(tmp_path_factory.mktemp("closed"))


@pytest.mark.parametrize("kind", ["no_path", "missing", "empty", "malformed"])
def test_unavailable_book_never_passes_or_creates_a_database(tmp_path, closed, kind):
    branch, _, _ = closed
    path = tmp_path / "missing.db"
    if kind in ("empty", "malformed"):
        path.write_bytes(b"" if kind == "empty" else b"invalid database")
    before = path.read_bytes() if path.exists() else None
    check = _verify(branch, None if kind == "no_path" else path)
    assert check["money_ok"] is True
    assert check["ok"] is False and check["restart"]["checked"] is False
    assert (path.read_bytes() if path.exists() else None) == before


def test_zero_trade_book_uses_the_locked_account_and_validates_starting_balance(tmp_path):
    events = fixture._events()[6:]
    contract = replay.contract(events)
    contract["configs"]["portfolio"]["account_id"] = "quiet-test"
    directory = tmp_path / "sổ trắng"
    result = capital_efficiency_report(events, contract, [100], output_directory=directory)
    assert result["reconciled"] is True
    assert result["levels"][0]["coverage"]["eligible_for_economic_evidence"] is False
    assert "synthetic_source" in result["levels"][0]["coverage"]["blocking_reasons"]
    for branch in result["levels"][0]["branches"].values():
        restart = branch["reconciliation"]["restart"]
        assert restart["checked"] and restart["ok"]
        assert restart["reopened_balance_usdt"] == 100
    empty = replay.replay(tmp_path, events, locked=contract)["branches"]["baseline"]
    db = directory / "capital_100" / "base" / "baseline" / "ledger.db"
    assert _verify(empty, db, account_id="quiet-test")["ok"]
    assert not _verify(empty, db, account_id="another")["ok"]
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("UPDATE paper_accounts SET initial_balance_usdt=99")
    assert not _verify(empty, db, account_id="quiet-test")["ok"]


def test_no_trades_requires_no_ledger_activity_even_when_amount_is_zero(tmp_path):
    events = fixture._events()[6:]
    report = replay.replay(tmp_path, events, locked=replay.contract(events))
    branch = report["branches"]["baseline"]
    path = tmp_path / "run" / "base" / "baseline" / "ledger.db"
    account = report["effective_configs"]["portfolio"]["account_id"]
    with closing(sqlite3.connect(path)) as con, con:
        con.execute("""INSERT INTO paper_account_ledger
            (entry_id,account_id,paper_trade_id,kind,source,occurred_at_ms,known_at_ms,unit,version)
            VALUES ('x',?,'orphan','FILL','fixture',1,1,'USDT','test')""", (account,))
    assert not _verify(branch, path, account_id=account)["ok"]


def test_wrong_book_or_incomplete_report_cannot_reconcile(closed):
    branch, path, _ = closed
    assert _verify(branch, path)["ok"] is True
    assert not _verify(branch, path, account_id="another")["ok"]
    assert not _verify({**branch, "ledger": branch["ledger"][:1]}, path)["ok"]


def test_backup_missing_a_zero_amount_fill_is_not_reconciled(tmp_path, closed):
    branch, original, _ = closed
    copy = tmp_path / "truncated.db"
    # Construct a partial restore in a separate file, leaving the source intact.
    with closing(sqlite3.connect(copy, uri=True)) as con, con:
        con.execute("ATTACH DATABASE ? AS src", (original.resolve().as_uri() + "?mode=ro",))
        con.execute("CREATE TABLE paper_accounts AS SELECT * FROM src.paper_accounts")
        con.execute("CREATE TABLE paper_portfolio_positions AS SELECT * FROM src.paper_portfolio_positions")
        con.execute("CREATE TABLE paper_account_ledger AS SELECT * FROM src.paper_account_ledger WHERE kind!='FILL'")
    check = _verify(branch, copy)
    assert not check["ok"]
    assert any(issue.get("kind") == "FILL" for issue in check["restart"]["problems"])


@pytest.mark.parametrize("level", [float("inf"), float("nan")])
def test_nonfinite_capital_is_rejected_before_replay(tmp_path, level):
    events = fixture._events()
    with pytest.raises(ValueError, match="capital levels"):
        capital_efficiency_report(events, replay.contract(events), [level], output_directory=tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("offset", [1, 9])
def test_same_millisecond_fill_and_exit_keep_the_reserve_and_release(tmp_path, offset):
    # At 9 ms the release id sorts before the reserve id. At 1 ms it sorts after.
    events = [fixture._setup(), replay.quote(100, offset),
              dict(replay.quote(99, offset), update_id=offset + 1)]
    contract = replay.contract(events)
    contract["configs"]["portfolio"]["account_id"] = "default-usdt"
    report = replay.replay(tmp_path, events, locked=contract)
    for name, branch in report["branches"].items():
        (trade,) = branch["ledger"]
        assert trade["allocation_status"] == "CLOSED"
        assert trade["fill_time_ms"] == trade["exit_time_ms"] == replay.STAMP + offset
        tranches = trade["margin_tranches"]
        assert tranches["releases"] == [[tranches["reserved_at_ms"], tranches["margin_usdt"]]]
        db = tmp_path / "run" / "base" / name / "ledger.db"
        assert _verify(branch, db)["ok"]
