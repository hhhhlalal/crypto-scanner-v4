import pytest

from tests.test_p9_portfolio_replay import STAMP, quote, replay
from tests.test_replay_policy import narrow


@pytest.mark.parametrize("side,breach", [("LONG", 99.7), ("SHORT", 100.3)])
def test_invalidation_does_not_reopen_on_minute_59(tmp_path, side, breach):
    events = [narrow(side), quote(breach, 50), quote(100, 59*60_000)]
    a, b = replay(tmp_path, events, candidate={"entry_filter": "cancel_on_stop"})["branches"].values()
    assert a["metrics"]["funded_fills"] == 1
    assert b["metrics"]["funded_fills"] == b["metrics"]["open_positions"] == 0
    assert b["rejections"]["stop_before_fill"] == 1
    assert b["virtual_outcomes"][0]["terminal_at_ms"] == STAMP + 50


def bar(offset, close):
    return dict(kind="bar", symbol="BTC/USDT", exchange="binance", timeframe="1m",
                event_ms=STAMP + offset - 60_000, received_ms=STAMP + offset,
                open=100., high=100.2, low=99.8, close=close, volume=10.)


def trigger(side):
    return {**narrow(side), "method": "scalp_rsi", "candle_close_ms": {"1m": STAMP},
            "data_as_of_ms": STAMP}


@pytest.mark.parametrize("side,closed", [("LONG", 100.3), ("SHORT", 99.7)])
def test_next_bar_only_then_new_quote(tmp_path, side, closed):
    confirm = {**bar(60_000, closed), "high": 100.4, "low": 99.6, "received_ms": STAMP + 60_005}
    events = [bar(0, 100.), trigger(side), quote(100., 500), confirm, quote(100., 60_006)]
    a, b = replay(tmp_path, events, candidate={"entry_filter": "next_1m_break"})["branches"].values()
    assert a["virtual_outcomes"][0]["fill_time_ms"] == STAMP + 500
    assert b["virtual_outcomes"][0]["fill_time_ms"] == STAMP + 60_006
    assert b["virtual_outcomes"][0]["fill_eligible_at_ms"] == STAMP + 60_005


@pytest.mark.parametrize("offset,reason", [(60_000, "no_confirmation"), (120_000, "missing_confirmation_bar")])
def test_wick_or_gap_cannot_confirm(tmp_path, offset, reason):
    events = [bar(0, 100.), trigger("LONG"), {**bar(offset, 100.), "high": 101.}, quote(100., offset+15)]
    b = replay(tmp_path, events, candidate={"entry_filter": "next_1m_break"})["branches"]["candidate"]
    assert b["metrics"]["funded_fills"] == 0
    assert b["rejections"][reason] == 1
    assert (reason in b["coverage"]["blocking_reasons"]) == reason.startswith("missing")
