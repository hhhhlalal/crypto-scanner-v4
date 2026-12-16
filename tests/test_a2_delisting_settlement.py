"""delisting-settlement-v1: a held contract that is delisted exits at a sourced
settlement price; without one it stays unknown, blocks certification and gets a
separate adverse scenario (P0.3, Agent 2 item 2)."""
import numpy as np
import pandas as pd
import pytest

from learning.portfolio import contract_settlement as cs
from learning.research.rule_paper import RulePaperTrial, TrialSpec
from learning.research.rule_portfolio import Costs, apply_settlements, evaluate_rules, load_panel, simulate
from learning.store import LearningStore
from learning.research.trend_research import evaluate_trend_rules, tradable_panel

DAY, HOUR, MIN = 86_400_000, 3_600_000, 60_000
T0 = 1735689600000  # 2025-01-01 00:00 UTC
A, B = "A/USDT:USDT", "B/USDT:USDT"


def _record(conn, symbol=B, at=T0 + 2 * DAY + 8 * HOUR, price=80.0, source="announcement", **kw):
    return cs.record_settlement(conn, "binance", symbol, settled_at_ms=at, price=price, source=source, **kw)


# -- the settlement table ------------------------------------------------------------
def test_a_settlement_needs_a_source_and_a_price(tmp_path):
    store = LearningStore(str(tmp_path / "db.sqlite"))
    with store._connect() as conn:
        with pytest.raises(ValueError):
            _record(conn, source="  ")
        with pytest.raises(ValueError):
            _record(conn, price=0.0)
        _record(conn)
        found = cs.settlements_for(conn, "binance", [B, "B/USDT", A])
    assert set(found) == {B, "B/USDT"}  # both spellings name the same contract
    assert found[B]["status"] == "known" and found[B]["price"] == 80.0


def test_sources_that_disagree_make_it_conflicting(tmp_path):
    store = LearningStore(str(tmp_path / "db.sqlite"))
    with store._connect() as conn:
        _record(conn)
        _record(conn, source="index archive", price=80.02)  # within 0.05%
        assert cs.settlements_for(conn, "binance", [B])[B]["status"] == "known"
        _record(conn, source="third party", price=81.0)
        assert cs.settlements_for(conn, "binance", [B])[B]["status"] == "conflicting"
        _record(conn, source="third party", price=80.0, at=T0 + 2 * DAY + 9 * HOUR)  # time off by 1h
        assert cs.settlements_for(conn, "binance", [B])[B]["status"] == "conflicting"


def test_index_average_needs_all_thirty_minutes():
    settled = T0 + 8 * HOUR
    rows = [(settled - (30 - i) * MIN, 100.0 + i) for i in range(30)]
    result = cs.index_twap(rows + [(settled, 999.0), (settled - 31 * MIN, 999.0)], settled)
    assert result["price"] == pytest.approx(np.mean([100.0 + i for i in range(30)]))
    assert result["minutes"] == 30
    assert cs.index_twap(rows[:-1], settled) is None


def test_derive_from_the_index_archive_across_midnight():
    import io
    import zipfile

    settled = T0 + DAY + 10 * MIN  # the window starts 20 minutes before midnight
    minutes = [settled - (30 - i) * MIN for i in range(30)]
    files = {}
    for day in ("2025-01-01", "2025-01-02"):
        start = T0 + (0 if day.endswith("01") else DAY)
        lines = "".join(f"{m},1,1,1,{2.0 if m < T0 + DAY else 4.0},0\n" for m in minutes if start <= m < start + DAY)
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w") as archive:
            archive.writestr("x.csv", "open_time,open,high,low,close,volume\n" + lines)
        files[f"https://example/daily/indexPriceKlines/BUSDT/1m/BUSDT-1m-{day}.zip"] = payload.getvalue()
    result = cs.derive_index_settlement("B/USDT", settled, fetch=files.get, base_url="https://example")
    assert result["status"] == "derived" and result["method"] == "index_twap_30m"
    assert result["price"] == pytest.approx((20 * 2.0 + 10 * 4.0) / 30)
    missing = cs.derive_index_settlement("B/USDT", settled, fetch=lambda url: None, base_url="https://example")
    assert missing["status"] == "missing_index_minutes"


def test_command_line_records_and_lists(tmp_path, capsys):
    db = str(tmp_path / "db.sqlite")
    assert cs.main(["--db", db, "record", "--symbol", "B/USDT", "--settled-at", "2025-01-03T08:00",
                    "--price", "80", "--source", "announcement"]) == 0
    assert cs.main(["--db", db, "list"]) == 0
    out = capsys.readouterr().out
    assert '"settled_at_ms": 1735891200000' in out and '"source": "announcement"' in out


# -- backtest simulator ----------------------------------------------------------------
def _panel():
    idx = T0 + np.arange(4) * DAY
    close = pd.DataFrame({"A": [100.0, 110.0, 120.0, 130.0], "B": [100.0, 90.0, np.nan, np.nan]}, index=idx)
    return idx, close


def test_held_coin_exits_at_the_settlement_price():
    idx, close = _panel()
    weights = pd.DataFrame({"A": 0.5, "B": 0.5}, index=idx)
    zero = close.fillna(0.0) * 0
    before = simulate(weights, close, zero, Costs(0, 0))
    assert bool(before["exit_price_missing"].iloc[1]) is True
    # B is delisted during day 2 at 80: the bar opened on day 2 closes at 80.
    after = simulate(weights, close, zero, Costs(0, 0),
                     settlements={"B": {"settled_at_ms": int(idx[2]) + 8 * HOUR, "price": 80.0}})
    assert not after["exit_price_missing"].any()
    assert after.loc[idx[1], "gross"] == pytest.approx(0.5 * (120 / 110 - 1) + 0.5 * (80 / 90 - 1))
    assert after["settled_exits"].sum() == 1


def test_settled_coin_cannot_be_held_and_closing_it_is_a_trade():
    idx, close = _panel()
    weights = pd.DataFrame({"A": 0.5, "B": 0.5}, index=idx)
    after = simulate(weights, close, close.fillna(0.0) * 0, Costs(5, 0),
                     settlements={"B": {"settled_at_ms": int(idx[2]) + 8 * HOUR, "price": 80.0}})
    # From the settlement bar on only A is held; the closing of B pays the usual cost.
    assert after.loc[idx[2], "gross"] == pytest.approx(0.5 * (130 / 120 - 1))
    assert after.loc[idx[2], "turnover"] > 0.0


def test_untraded_bars_after_settlement_are_not_prices():
    idx = T0 + np.arange(5) * DAY
    close = pd.DataFrame({"A": [100.0] * 5, "B": [100.0, 90.0, 85.0, 85.0, 85.0]}, index=idx)
    settled, closed, applied = apply_settlements(close, {"B": {"settled_at_ms": int(idx[2]) + HOUR,
                                                                  "price": 84.0}})
    assert settled["B"].tolist()[:3] == [100.0, 90.0, 84.0] and settled["B"].iloc[3:].isna().all()
    assert closed["B"].tolist() == [False, False, True, True, True] and applied == ["B"]
    assert settled.attrs["bars_after_settlement"] == {"B": 2}


def test_settlement_on_a_bar_boundary_closes_the_bar_before():
    idx, close = _panel()
    settled, closed, _ = apply_settlements(close, {"B": {"settled_at_ms": int(idx[2]), "price": 80.0}})
    assert settled["B"].iloc[1] == 80.0 and bool(closed["B"].iloc[1])


def test_unknown_exit_gets_an_adverse_scenario_and_still_blocks():
    rng = np.random.default_rng(2)
    idx = T0 + np.arange(200) * DAY
    close = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0.001, 0.02, (200, 2)), axis=0)), index=idx,
                         columns=["X", "Y"])
    close.loc[idx[170]:, "Y"] = np.nan
    rules = evaluate_rules(close, close * 0, split_ms=int(idx[120]), bar_ms=DAY, grid={"hold": [{}]})
    oos = rules["families"]["hold"]["out_of_sample"]
    assert oos["exit_price_missing_bars"] == 1
    adverse = oos["unknown_exit_adverse"]
    assert adverse["move"] == 1.0 and adverse["total_return_pct"] < oos["total_return_pct"]
    trend = evaluate_trend_rules(close, close * 0, split_ms=int(idx[120]), bar_ms=DAY, grid={"hold": [{}]})
    family = trend["families"]["hold"]
    assert family["checks"]["oos_exit_prices_known"]["pass"] is False
    assert family["out_of_sample"]["unknown_exit_adverse"]["total_return_pct"] < \
        family["out_of_sample"]["total_return_pct"]
    # With a sourced settlement the same exit is known.
    close.attrs["contract_settlements"] = {"Y": {"settled_at_ms": int(idx[170]) + HOUR, "price": 50.0}}
    trend = evaluate_trend_rules(close, close * 0, split_ms=int(idx[120]), bar_ms=DAY, grid={"hold": [{}]})
    assert trend["families"]["hold"]["checks"]["oos_exit_prices_known"]["pass"] is True
    assert trend["families"]["hold"]["out_of_sample"]["settled_exits"] == 1
    assert "unknown_exit_adverse" not in trend["families"]["hold"]["out_of_sample"]
    assert trend["contract_settlements"]["Y"]["price"] == 50.0


# -- from the store ------------------------------------------------------------------
def _bars(store, symbol, timeframe, step, opens, closes=None, start=T0, volume=1.0):
    closes = opens if closes is None else closes
    index = pd.to_datetime([start + i * step for i in range(len(opens))], unit="ms", utc=True)
    frame = pd.DataFrame({"open": opens, "high": np.maximum(opens, closes), "low": np.minimum(opens, closes),
                          "close": closes, "volume": volume}, index=index, dtype=float)
    store.append_bars("binance", symbol, timeframe, frame)


def _funding(store, symbol, hours):
    store.append_funding_rates("binance", symbol, [
        {"funding_time_ms": T0 + h * HOUR, "funding_rate": 0.0001, "mark_price": 1.0} for h in hours])


def test_panel_carries_the_settlement_and_owes_no_funding_after_it(tmp_path):
    store = LearningStore(str(tmp_path / "db.sqlite"))
    _bars(store, A, "1d", DAY, [100.0 + i for i in range(10)])
    _bars(store, B, "1d", DAY, [100.0 - i for i in range(10)])  # flat archive bars keep coming
    _funding(store, A, range(0, 10 * 24, 8))
    _funding(store, B, range(0, 5 * 24 + 1, 8))  # last settlement day 5 00:00
    close, funding = load_panel(store, "binance", [A, B], "1d")
    assert funding[B].iloc[5:].isna().all()  # unknown before the delisting is known
    with store._connect() as conn:
        _record(conn, at=T0 + 5 * DAY + 4 * HOUR, price=93.0)  # 4h after the last settlement
    close, funding = load_panel(store, "binance", [A, B], "1d")
    assert close.attrs["contract_settlements"][B]["price"] == 93.0
    assert (funding[B].iloc[5:] == 0.0).all()
    clean = tradable_panel(close, funding)
    assert clean.attrs["contract_settlements"] == close.attrs["contract_settlements"]


def test_conflicting_settlement_is_not_used(tmp_path):
    store = LearningStore(str(tmp_path / "db.sqlite"))
    _bars(store, B, "1d", DAY, [100.0] * 5)
    with store._connect() as conn:
        _record(conn)
        _record(conn, source="other", price=70.0)
    close, _ = load_panel(store, "binance", [B], "1d")
    assert close.attrs["contract_settlements"] == {}
    assert close.attrs["contract_settlement_conflicts"] == [B]


# -- forward paper trial ----------------------------------------------------------------
def _paper_store(tmp_path, b_days):
    store = LearningStore(str(tmp_path / "db.sqlite"))
    _bars(store, A, "1d", DAY, [100.0 + i for i in range(30)])
    _bars(store, B, "1d", DAY, [100.0 + 2 * i for i in range(b_days)])
    _bars(store, A, "1h", HOUR, [100.0 + i / 24 for i in range(30 * 24)])
    _bars(store, B, "1h", HOUR, [100.0 + i / 12 for i in range(b_days * 24)])
    _funding(store, A, range(0, 30 * 24, 8))
    _funding(store, B, range(0, b_days * 24, 8))
    return store


def _trial(store):
    spec = TrialSpec("t1", "hold", {}, [A, B], "1d", T0)
    return RulePaperTrial(store, spec, costs=Costs(0, 0))


def test_paper_exit_after_delisting_fills_at_the_settlement(tmp_path):
    store = _paper_store(tmp_path, b_days=12)  # B's last hourly bar opens day 11 23:00
    trial = _trial(store)
    trial.step(T0 + 10 * DAY + 30 * MIN)  # hold A and B, fills day 10 01:00
    trial.step(T0 + 13 * DAY + 30 * MIN)  # B is gone; its exit fill never arrives
    report = trial.report(now_ms=T0 + 14 * DAY)
    assert report["forward"]["periods_price_pending"] == 1
    assert report["settlement_rule"] == "delisting-settlement-v1"
    settled_at = T0 + 11 * DAY + 23 * HOUR  # 7h after B's last funding settlement (day 11 16:00)
    with store._connect() as conn:
        _record(conn, at=settled_at, price=150.0)
    periods = trial.periods()
    row = periods.iloc[0]
    assert row["settled_exits"] == [B] and row["status"] == "settled"
    entry = 100.0 + (10 * 24 + 1) / 12
    a_entry, a_exit = 100.0 + (10 * 24 + 1) / 24, 100.0 + (13 * 24 + 1) / 24
    assert row["gross"] == pytest.approx(0.5 * (a_exit / a_entry - 1) + 0.5 * (150.0 / entry - 1))
    fills = trial.fills().set_index(["signal_bar_ms", "symbol"])
    assert fills.loc[(T0 + 12 * DAY, B), "fill_source"] == "settlement"
    assert int(fills.loc[(T0 + 12 * DAY, B), "fill_time_ms"]) == settled_at


def test_paper_funding_unknown_when_a_settlement_was_due_before_delisting(tmp_path):
    store = _paper_store(tmp_path, b_days=12)
    trial = _trial(store)
    trial.step(T0 + 10 * DAY + 30 * MIN)
    trial.step(T0 + 13 * DAY + 30 * MIN)
    with store._connect() as conn:
        _record(conn, at=T0 + 12 * DAY + 2 * HOUR, price=150.0)  # one was due at day 12 00:00, not stored
    row = trial.periods().iloc[0]
    assert row["settled_exits"] == [B] and row["status"] == "funding_pending"


def test_paper_decisions_after_delisting_ignore_untraded_bars(tmp_path):
    store = _paper_store(tmp_path, b_days=30)  # the archive keeps publishing B
    with store._connect() as conn:
        _record(conn, at=T0 + 12 * DAY + 2 * HOUR, price=150.0)
    trial = _trial(store)
    trial.step(T0 + 20 * DAY + 30 * MIN)
    weights = trial.decisions().set_index("symbol")["weight"].to_dict()
    assert weights == {A: 1.0, B: 0.0}
