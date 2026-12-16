"""P0.6: margin of the part closed at a partial take-profit is freed then (margin-release-v1)."""

from dataclasses import replace

import pytest

from learning.portfolio import margin_release
from learning.portfolio.equity import get_reserved_margin
from learning.portfolio.reporting import snapshot
from tests.test_p05_partial_quantity import NOW, _quote, _register, _trade, _tracker


def _releases(tracker):
    with tracker.store._connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM paper_account_ledger WHERE kind='RELEASE' ORDER BY occurred_at_ms")]


def _partial_open(tmp_path, side="LONG"):
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, plan = _register(tracker, side)
    _quote(tracker, symbol, 100., 1, d)
    _quote(tracker, symbol, plan.take_profit, 4 * 3600, d)   # partial at +4 h
    tracker.portfolio.sync()
    return tracker, symbol, d, plan


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_partial_frees_its_share_once_and_not_before(tmp_path, side):
    tracker, *_ = _partial_open(tmp_path, side)
    trade, pos = _trade(tracker)
    assert trade["status"] == "PARTIAL_OPEN" and pos["allocation_status"] == "OPEN"
    fraction = trade["partial_fraction_applied"]
    assert 0 < fraction < 1
    margin = pos["margin_usdt"]

    rows = _releases(tracker)
    assert [r["leg"] for r in rows] == ["partial"]
    meta = __import__("json").loads(rows[0]["metadata_json"])
    assert rows[0]["occurred_at_ms"] == trade["partial_time_ms"]
    assert rows[0]["amount_usdt"] == 0
    assert meta["released_margin_usdt"] == pytest.approx(margin * fraction)
    assert meta["version"] == margin_release.MARGIN_RELEASE_VERSION

    with tracker.store._connect() as conn:
        # A decision before the partial still sees the whole margin held.
        assert get_reserved_margin(tracker.portfolio, conn, trade["partial_time_ms"] - 1) \
            == pytest.approx(margin)
        assert get_reserved_margin(tracker.portfolio, conn, trade["partial_time_ms"]) \
            == pytest.approx(margin * (1 - fraction))
    account = snapshot(tracker.portfolio)
    assert account["reserved_margin_usdt"] == pytest.approx(margin * (1 - fraction), abs=1e-6)

    tracker.portfolio.sync()
    assert len(_releases(tracker)) == 1   # a re-run books nothing more


def test_final_close_releases_only_the_rest(tmp_path):
    tracker, symbol, d, plan = _partial_open(tmp_path)
    _quote(tracker, symbol, plan.take_profit_2, 20 * 3600, d)
    tracker.portfolio.sync()
    trade, pos = _trade(tracker)
    assert pos["allocation_status"] == "CLOSED"
    rows = _releases(tracker)
    assert [r["leg"] for r in rows] == ["partial", ""]
    released = [__import__("json").loads(r["metadata_json"])["released_margin_usdt"] for r in rows]
    assert sum(released) == pytest.approx(pos["margin_usdt"])
    assert released[1] == pytest.approx(pos["margin_usdt"] * (1 - trade["partial_fraction_applied"]))
    with tracker.store._connect() as conn:
        assert get_reserved_margin(tracker.portfolio, conn) == 0


def test_rollback_keeps_margin_until_the_final_close(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    tracker.portfolio.config = replace(tracker.portfolio.config, release_margin_on_partial=False)
    symbol, d, plan = _register(tracker, "LONG")
    _quote(tracker, symbol, 100., 1, d)
    _quote(tracker, symbol, plan.take_profit, 4 * 3600, d)
    report = tracker.portfolio.sync()
    trade, pos = _trade(tracker)
    assert report["partial_margin_releases"] == 0 and not _releases(tracker)
    with tracker.store._connect() as conn:
        assert get_reserved_margin(tracker.portfolio, conn) == pytest.approx(pos["margin_usdt"])
    assert snapshot(tracker.portfolio)["reserved_margin_usdt"] \
        == pytest.approx(pos["margin_usdt"], abs=1e-6)


def test_no_partial_holds_the_whole_margin(tmp_path):
    tracker = _tracker(tmp_path, 0.0)
    symbol, d, plan = _register(tracker, "LONG")
    _quote(tracker, symbol, 100., 1, d)
    _quote(tracker, symbol, plan.take_profit, 4 * 3600, d)
    tracker.portfolio.sync()
    trade, pos = _trade(tracker)
    assert trade["partial_time_ms"] is None and not _releases(tracker)
    with tracker.store._connect() as conn:
        assert get_reserved_margin(tracker.portfolio, conn) == pytest.approx(pos["margin_usdt"])
