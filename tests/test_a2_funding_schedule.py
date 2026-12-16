"""funding-schedule-v1: per-contract funding schedule with listing, delisting,
interval changes and a separate state for conflicting data (P0.4, Agent 2 item 3)."""

from types import SimpleNamespace as Obj

import pytest

from learning.sources import funding_schedule
from learning.storage.datasets import (
    FUNDING_COMPLETE, FUNDING_CONFLICTING, FUNDING_INCOMPLETE, FUNDING_NO_HISTORY,
    attach_realized_funding, funding_coverage, realized_funding_between)
from learning.sources.binance_vision import parse_funding
from learning.portfolio.funding_settlement import covered_settlements
from learning.store import LearningStore

H = 3_600_000
T = 1_767_225_600_000  # 2026-01-01 00:00 UTC, on the 8h grid
EX, SYM = "binance", "BTC/USDT"


@pytest.fixture
def store(tmp_path):
    return LearningStore(str(tmp_path / "funding.db"))


def settle(store, hours, *, rate=0.0001, interval=None, source="binance_vision", symbol=SYM):
    rows = [{"funding_time_ms": T + h * H, "funding_rate": rate, "mark_price": 100.0,
             **({"funding_interval_hours": interval} if interval else {})} for h in hours]
    return store.append_funding_rates(EX, symbol, rows, source=source)


def life(store, listed=None, delisted=None, source="exchange_metadata"):
    with store._connect() as conn:
        funding_schedule.record_lifecycle(conn, EX, SYM, listed_at_ms=listed, delisted_at_ms=delisted,
                                          source=source, now_ms=T)


def sum_between(store, start_h, end_h, interval=8.0):
    record = {"exchange": EX, "symbol": SYM, "start": T + start_h * H, "end": T + end_h * H,
              "funding_interval_hours": interval}
    attach_realized_funding(store, [record], "start", "end")
    return record["realized_funding_status"], record["realized_funding_rate_sum_long"]


# --- conflicting data -------------------------------------------------------

def test_restated_rate_is_a_conflict_not_a_silent_ignore(store):
    settle(store, [0, 8, 16, 24])
    assert sum_between(store, 1, 17) == (FUNDING_COMPLETE, pytest.approx(0.0002))
    settle(store, [8], rate=0.0003, source="exchange_api")
    status, total = sum_between(store, 1, 17)
    assert (status, total) == (FUNDING_CONFLICTING, None)
    # The stored row is unchanged; the disagreement is on record with both values.
    with store._connect() as conn:
        (row,) = conn.execute("SELECT kind, detail_json FROM funding_conflicts").fetchall()
    assert row["kind"] == "rate_disagrees" and '"incoming_rate": 0.0003' in row["detail_json"]
    # A window that does not reach the disputed settlement is still a number.
    assert sum_between(store, 9, 25) == (FUNDING_COMPLETE, pytest.approx(0.0002))


def test_same_rate_from_a_second_source_is_not_a_conflict(store):
    settle(store, [0, 8, 16])
    settle(store, [8], source="exchange_api")
    assert sum_between(store, 1, 9)[0] == FUNDING_COMPLETE


def test_two_interval_values_for_one_settlement_conflict(store):
    settle(store, [0, 8, 16], interval=8)
    settle(store, [8], interval=4, source="exchange_api")
    assert sum_between(store, 1, 9) == (FUNDING_CONFLICTING, None)


# --- interval changes -------------------------------------------------------

def test_interval_change_is_followed_per_settlement(store):
    # 8h until hour 16, then the exchange moves the contract to 4h.
    settle(store, [0, 8, 16], interval=8)
    settle(store, [20, 28, 32], interval=4)  # hour 24 is missing
    status, total = sum_between(store, 1, 29)
    assert (status, total) == (FUNDING_INCOMPLETE, None)
    with store._connect() as conn:
        sched = funding_schedule.schedule_for(conn, EX, [SYM], T, T + 40 * H)
        stamps = [int(r[0]) for r in conn.execute("SELECT funding_time_ms FROM funding_rates")]
    coverage = funding_coverage(stamps, T + H, T + 29 * H, 8.0, schedule=sched)
    assert coverage["missing_ms"] == [T + 24 * H] and coverage["basis"] == "observed_intervals"
    # Without the observed intervals the 8h assumption cannot see the gap.
    assert funding_coverage(stamps, T + H, T + 29 * H, 8.0)["status"] == FUNDING_COMPLETE
    settle(store, [24], interval=4)
    assert sum_between(store, 1, 29) == (FUNDING_COMPLETE, pytest.approx(5 * 0.0001))


def test_extra_settlement_off_the_observed_schedule_conflicts(store):
    settle(store, [0, 8, 16], interval=8)
    settle(store, [12], interval=8)  # says its period was 8h, but 8 is stored 4h before
    assert sum_between(store, 1, 17)[0] == FUNDING_CONFLICTING


def test_missing_interval_on_one_settlement_falls_back_to_the_old_rule(store):
    settle(store, [0, 8], interval=8)
    settle(store, [16])
    status, total = sum_between(store, 1, 17)
    assert (status, total) == (FUNDING_COMPLETE, pytest.approx(0.0002))


# --- listing and delisting ---------------------------------------------------

def test_window_after_delisting_is_a_confirmed_zero(store):
    settle(store, [0, 8, 16])
    life(store, listed=T - 100 * H, delisted=T + 16 * H)
    assert sum_between(store, 40, 60) == (FUNDING_COMPLETE, 0.0)


def test_window_before_listing_is_zero_even_without_history(store):
    life(store, listed=T + 100 * H)
    assert sum_between(store, 0, 30) == (FUNDING_COMPLETE, 0.0)
    # Unknown listed life: no history stays no history.
    other = {"exchange": EX, "symbol": "ETH/USDT", "start": T, "end": T + 30 * H}
    attach_realized_funding(store, [other], "start", "end")
    assert other["realized_funding_status"] == FUNDING_NO_HISTORY


def test_hold_across_delisting_needs_no_settlement_after_it(store):
    settle(store, [0, 8, 16])
    # Before the delisting is known the window looks cut short.
    assert sum_between(store, 1, 30)[0] == FUNDING_INCOMPLETE
    life(store, listed=T - 100 * H, delisted=T + 16 * H)
    assert sum_between(store, 1, 30) == (FUNDING_COMPLETE, pytest.approx(0.0002))


def test_settlement_after_delisting_conflicts(store):
    settle(store, [0, 8, 16, 24])
    life(store, listed=T - 100 * H, delisted=T + 16 * H)
    assert sum_between(store, 1, 30)[0] == FUNDING_CONFLICTING


def test_sources_that_disagree_on_the_listed_life_conflict(store):
    settle(store, [0, 8, 16])
    life(store, listed=T - 100 * H, delisted=T + 16 * H)
    life(store, listed=T - 100 * H, delisted=T + 400 * H, source="manual_review")
    assert sum_between(store, 1, 9)[0] == FUNDING_CONFLICTING


def test_listing_keeps_the_first_time_and_delisting_can_be_announced_later(store):
    life(store, listed=T)
    life(store, listed=T + 5 * H, delisted=T + 50 * H)
    with store._connect() as conn:
        row = conn.execute("SELECT listed_at_ms, delisted_at_ms FROM contract_lifecycle").fetchone()
    assert (row[0], row[1]) == (T, T + 50 * H)


@pytest.mark.parametrize("delivery,expected", [(4133404800000, None), (T + 50 * H, T + 50 * H), (None, None)])
def test_lifecycle_from_binance_metadata(delivery, expected):
    market = {"info": {"onboardDate": str(T), "deliveryDate": delivery, "status": "TRADING"}}
    result = funding_schedule.lifecycle_from_market(market)
    assert result == {"listed_at_ms": T, "delisted_at_ms": expected, "contract_status": "TRADING"}


def test_scan_records_the_listed_life(store):
    bundle = Obj(ohlcv={}, funding_history=[], contract_lifecycle={
        "listed_at_ms": T, "delisted_at_ms": T + 50 * H, "contract_status": "SETTLING"})
    store.record_universe(EX, {"BTC/USDT:USDT": bundle})
    with store._connect() as conn:
        sched = funding_schedule.schedule_for(conn, EX, ["BTC/USDT:USDT"], T, T + 60 * H)
        assert funding_schedule.summary(conn)["delisted"] == 1
    assert (sched["listed_at_ms"], sched["delisted_at_ms"]) == (T, T + 50 * H)


# --- sources -----------------------------------------------------------------

def test_archive_rows_carry_their_interval():
    rows = parse_funding([[str(T + 15), "4", "0.0001"], [str(T + 4 * H), "", "0.0002"]])
    assert rows[0]["funding_interval_hours"] == 4.0
    assert "funding_interval_hours" not in rows[1]


def test_old_databases_without_the_new_tables_keep_the_old_rule(store):
    settle(store, [0, 8, 16])
    with store._connect() as conn:
        conn.executescript("DROP TABLE contract_lifecycle; DROP TABLE funding_interval_observations;"
                           " DROP TABLE funding_conflicts;")
    assert realized_funding_between(store, EX, SYM, T + H, T + 9 * H, 8.0) == pytest.approx(0.0001)


# --- paper ledger reconciliation ---------------------------------------------

def _trade(fill_h, exit_h):
    return {"exchange": EX, "symbol": "BTC/USDT:USDT", "fill_time_ms": T + fill_h * H,
            "exit_time_ms": T + exit_h * H, "funding_interval_hours": 8.0}


def test_ledger_keeps_the_estimate_when_a_settlement_is_disputed(store):
    settle(store, [0, 8, 16, 24])
    with store._connect() as conn:
        assert len(covered_settlements(conn, _trade(1, 17))) == 2
    settle(store, [16], rate=0.0009, source="exchange_api")
    with store._connect() as conn:
        assert covered_settlements(conn, _trade(1, 17)) is None


def test_ledger_reconciles_a_hold_that_ended_at_delisting(store):
    settle(store, [0, 8, 16])
    with store._connect() as conn:
        assert covered_settlements(conn, _trade(1, 16)) is None  # no settlement after the exit
    life(store, listed=T - 100 * H, delisted=T + 16 * H)
    with store._connect() as conn:
        assert [int(r["funding_time_ms"]) for r in covered_settlements(conn, _trade(1, 16))] == [
            T + 8 * H, T + 16 * H]
