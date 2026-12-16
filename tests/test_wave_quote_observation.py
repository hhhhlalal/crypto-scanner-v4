"""Post-confirmation WAVE order books are diagnostics only."""
import json

import pytest

from config.execution import EXECUTION
from learning.tracking.intrabar_audit import wave_quote_observation
from market.liquidity import analyze_order_book


def _book(at=20_000):
    return analyze_order_book("AAA/USDT", dict(timestamp=at, bids=[[99.99, .5], [99.98, 1]],
                                              asks=[[100.01, .5], [100.02, 1]]))


def _request(**changes):
    return dict(dict(side="LONG", entry_low=99.9, entry_high=100.1, actual_entry_price=100.,
                     signal_decided_at_ms=2_000, confirmation_time_ms=10_000,
                     fill_time_ms=10_000, allocated_quantity=1., exchange_rules_json='{"contract_size":1}'),
                **changes)


@pytest.mark.parametrize("side, touch, avg", [("LONG", 100.01, 100.015), ("SHORT", 99.99, 99.985)])
def test_visible_quantity_uses_correct_side_and_separate_clocks(side, touch, avg):
    observation = wave_quote_observation(_request(side=side), _book(), 20_050)
    assert observation["audit_only"] and observation["status"] == "full_visible"
    assert observation["touch_price"] == touch
    assert observation["adverse_move_bps"] == pytest.approx(1.)
    assert observation["average_price"] == pytest.approx(avg)
    assert observation["book_age_ms"] == 50 and observation["delay_after_confirmation_ms"] == 10_000


def test_invalid_or_preconfirmation_book_cannot_supply_execution_evidence():
    for stamp in (9_999, 20_001):
        assert wave_quote_observation(_request(), _book(stamp), 20_000)["status"] == "invalid_clock_order"
    assert wave_quote_observation(_request(), _book(), 20_001 + EXECUTION.quote_max_age_ms)[
        "status"] == "stale_or_invalid_quote"
    assert wave_quote_observation(_request(signal_decided_at_ms=None), _book(), 20_001)[
        "status"] == "missing_clock"
    crossed = _book()
    crossed.best_bid = 101.0
    assert wave_quote_observation(_request(), crossed, 20_001)["status"] == "stale_or_invalid_quote"


def test_zone_restricts_levels_and_missing_inputs_are_not_full_fills():
    assert wave_quote_observation(_request(entry_high=100.), _book(), 20_010)["status"] == "outside_zone"
    depth = wave_quote_observation(_request(entry_high=100.015), _book(), 20_010)
    assert depth["status"] == "insufficient_depth" and depth["visible_fraction"] == pytest.approx(.5)
    for changes, status in [({"allocated_quantity": None}, "no_allocated_size"),
                            ({"exchange_rules_json": "{}"}, "unverified_depth_units")]:
        assert wave_quote_observation(_request(**changes), _book(), 20_010)["status"] == status


def test_trade_stores_quote_diagnostics_without_changing_fill_or_money():
    from tests import test_economic_learning as fixtures
    case = fixtures.EconomicLearningTests()
    case.setUp()
    try:
        trade_id = case._register(case._score("BTC/USDT", "SHORT"))["new_setups"][0]["paper_trade_id"]
        stamp = case.start_ms + 3_600_000
        with case.store._connect() as conn:
            conn.execute("""UPDATE paper_trades SET status='OPEN', signal_decided_at_ms=?,
                            confirmation_time_ms=?,fill_time_ms=?,actual_entry_price=100
                            WHERE paper_trade_id=?""", (stamp-1_000, stamp, stamp, trade_id))
        pending = case.tracker.pending_fill_execution_audits(now_ms=stamp+100)
        assert pending[0]["strategy_type"] == "WAVE"
        result = case.tracker.record_fill_execution_audits(
            pending, {"BTC/USDT": _book(stamp+100)}, observed_at_ms=stamp+110)
        assert result["audited"] == 1 and not result["portfolio_rewritten"]
        with case.store._connect() as conn:
            row = conn.execute("SELECT * FROM paper_trades WHERE paper_trade_id=?", (trade_id,)).fetchone()
            quote = json.loads(row["fill_audit_execution_json"])["wave_quote"]
            assert quote["status"] == "no_allocated_size" and quote["touch_price"] == 99.99
            assert row["actual_entry_price"] == 100 and row["fill_time_ms"] == stamp
            assert not conn.execute("SELECT 1 FROM paper_account_ledger WHERE paper_trade_id=?",
                                    (trade_id,)).fetchone()
        assert not case.tracker.pending_fill_execution_audits(now_ms=stamp+120)
    finally:
        case.tearDown()
