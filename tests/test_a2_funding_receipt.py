"""Use historical receipt times only when explicitly replaying an ordered feed."""
import pytest

from learning.store import LearningStore
from tests import test_r2a_decision_time_ledger as r


def _rate(hour, mark=101.):
    return dict(funding_time_ms=r.NOW + hour * r.H, funding_rate=.001, mark_price=mark,
                funding_interval_hours=8)


def test_historical_receipt_controls_reconciliation_even_if_host_is_later(tmp_path, monkeypatch):
    tracker, symbol, _ = r._closed(tmp_path, mark=...)
    monkeypatch.setattr("learning.storage.market_data._now_ms", lambda: r.NOW + 40 * r.H)
    batch = [_rate(h) for h in (2, 10, 18, 26)]
    for count, when in [(4, r.RECONCILED), (0, r.RECONCILED + r.H)]:
        assert tracker.store.append_funding_rates(
            "binance", symbol, iter(batch), source="fixture", replay_received_ms=when) == count
    for step, expected in [(-1, 0), (0, 1), (1, 0)]:
        result = tracker.portfolio.sync(observe_at_ms=r.RECONCILED + step)
        assert result["funding_settlements"]["reconciled_positions"] == expected
    rows = [row for row in r._rows(tracker) if row["leg"].startswith("settlement:")]
    assert {row["known_at_ms"] for row in rows} == {r.RECONCILED}
    assert sorted(row["occurred_at_ms"] for row in rows) == [_rate(h)["funding_time_ms"] for h in (2, 10, 18)]


def test_supplement_and_conflict_keep_their_own_receipts(tmp_path):
    store = LearningStore(str(tmp_path / "sample.sqlite"))
    for i, mark in enumerate([None, 101., 102.]):
        store.append_funding_rates("binance", "A/USDT", [_rate(2, mark)], source=f"source-{i}",
                                   replay_received_ms=r.RECONCILED + i)
    with store._connect() as conn:
        assert conn.execute("SELECT ingested_at_ms FROM funding_rates").fetchone()[0] == r.RECONCILED
        assert conn.execute("SELECT MIN(recorded_at_ms) FROM funding_interval_observations").fetchone()[0] == r.RECONCILED
        assert conn.execute("SELECT MIN(known_at_ms) FROM funding_mark_supplements").fetchone()[0] == r.RECONCILED + 1
        assert conn.execute("SELECT recorded_at_ms FROM funding_conflicts").fetchone()[0] == r.RECONCILED + 2


def test_default_ingestion_ignores_untrusted_row_time(tmp_path, monkeypatch):
    store = LearningStore(str(tmp_path / "default.sqlite"))
    monkeypatch.setattr("learning.storage.market_data._now_ms", lambda: r.RECONCILED)
    store.append_funding_rates("binance", "A/USDT", [dict(_rate(2), received_ms=1, replay_received_ms=2)])
    with store._connect() as conn:
        assert conn.execute("SELECT ingested_at_ms FROM funding_rates").fetchone()[0] == r.RECONCILED


@pytest.mark.parametrize("when", [True, -1, 1.5, "100", 2**63, r.NOW + 4 * r.H])
def test_invalid_receipt_or_future_row_rejects_entire_replay_batch(tmp_path, when):
    store = LearningStore(str(tmp_path / "reject.sqlite"))
    with pytest.raises(ValueError):
        store.append_funding_rates("binance", "A/USDT", [_rate(2), _rate(10)], replay_received_ms=when)
    with store._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM funding_rates").fetchone()[0] == 0
