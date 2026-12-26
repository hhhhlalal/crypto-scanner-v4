"""Synthetic traces only, without scanner imports or real account data."""

import json
from dataclasses import replace

import pytest

from research.alpha45.simulation import PATTERNS, Bar, Signal, main, market, replay


def tape(*signals):
    return [
        Bar(i, 5_000, 5_000_000, signal=signals[i] if i < len(signals) else None)
        for i in range(96)
    ]


@pytest.mark.parametrize("pattern", PATTERNS)
def test_market_deterministic_common_tape_and_closed_cash(pattern):
    bars = market(45, 7, pattern)
    first = replay(bars)
    assert first == replay(market(45, 7, pattern))
    assert bars != market(46, 7, pattern)
    assert first["mode"] == "synthetic_execution_only"
    assert first["use_for_inference"] is False
    expected = {f"o{b.slot}" for b in bars if b.signal} - set(
        first["outside_admission"]
    )
    for result in first["scenarios"].values():
        for book, daily_cost in [("A", 10), ("C", 13), ("B", 11)]:
            fills = [a for a in result["allocations"] if a["book"] == book]
            events = [e for e in result["settlements"] if e["book"] == book]
            assert {r["opportunity"] for r in fills} == expected
            assert len(fills) == len(expected)
            funded = {r["opportunity"] for r in fills if r["lots"]}
            assert {e["opportunity"] for e in events} == funded
            assert len(events) == len(funded)
            if pattern == "quiet":
                assert events == fills == []
            cash = 100_000 - daily_cost * 7
            for row in events:
                net = sum(
                    row[k]
                    for k in (
                        "gross_milli",
                        "signed_fees_milli",
                        "signed_slip_milli",
                        "signed_funding_milli",
                    )
                )
                assert row["net_before_opex_milli"] == net
                cash += net
            assert cash == result["balances_milli"][book]


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("rate", [10, -10])
def test_funding_clock_two_sided_fees_and_adverse_slippage(side, rate):
    bars = tape(Signal(0, side, 2))
    bars[2] = replace(bars[2], funding_bps=rate)
    results = replay(bars)["scenarios"]
    for name, lag, fee, slip in [("base", 1, 21, 8), ("stress", 2, 25, 16)]:
        record = results[name]["allocations"][0]
        assert record["assessed"] == lag
        assert record["entry"] == 5000 + side * lag
        assert record["lots"] == 4
        event = results[name]["settlements"][0]
        assert event["gross_milli"] == 0
        assert event["signed_fees_milli"] == -fee
        assert event["signed_slip_milli"] == -slip
        # The stress position opens AFTER the funding tick.
        assert event["signed_funding_milli"] == (
            -side * 2 * rate if name == "base" else 0
        )
        assert event["occurred_utc"] == event["known_utc"]


def test_stress_reprices_at_delayed_quote_and_can_remove_a_fill():
    bars = tape(Signal(0, 1, 2))
    bars[2] = replace(bars[2], mid=5_100, depth=1_100_000)
    result = replay(bars)["scenarios"]
    b, s = [result[k]["allocations"][0] for k in ("base", "stress")]
    assert (b["lots"], b["mid"]) == (4, 5000)
    assert (s["lots"], s["mid"], s["depth"]) == (1, 5100, 550_000)
    assert result["stress"]["settlements"][0]["gross_milli"] == -100
    bars[2] = replace(bars[2], depth=1_000_000)
    stress = replay(bars)["scenarios"]["stress"]
    assert stress["allocations"][0]["reason"] == "depth"
    assert stress["settlements"] == []


def test_later_shared_actions_compete_for_different_remaining_capital():
    bars = tape(Signal(0, 1, 0), Signal(2, 1, 2), Signal(4, 1, 2))
    for scenario in replay(bars)["scenarios"].values():
        a, c = [[r for r in scenario["allocations"] if r["book"] == k] for k in "AC"]
        assert c[0]["reason"] == "filtered"
        assert [r["lots"] for r in a] == [4, 2, 0]
        assert [r["lots"] for r in c] == [0, 4, 2]
        assert a[2]["reason"] == "portfolio_margin"
        assert a[2]["open_before"] == [0, 1]
        assert c[2]["open_before"] == [1]


def test_no_pyramiding_and_correlated_symbol_cap_then_release():
    sig = Signal(0, 1, 2)
    bars = tape(sig, sig, Signal(1, -1, 2), None, sig)
    for scenario in replay(bars)["scenarios"].values():
        first, same, related, free = scenario["allocations"][:4]
        assert same["reason"] == "occupied_symbol"
        assert related["reason"] == "correlation"
        assert same["lots"] == related["lots"] == 0
        assert first["lots"] == free["lots"] == 4
        assert free["open_before"] == []


def test_future_gap_cannot_affect_previous_size_and_realizes_full_jump():
    bars = tape(Signal(0, 1, 2), Signal(2, 1, 2))
    initial = replay(bars)["scenarios"]
    bars[4] = replace(bars[4], mid=4000)
    changed = replay(bars)["scenarios"]
    for name, result in initial.items():

        def prefix(case):
            return [r for r in case["allocations"] if r["assessed"] < 4]

        assert prefix(result) == prefix(changed[name])
        event = changed[name]["settlements"][0]
        assert event["gross_milli"] == -4000
        assert event["occurred_utc"] == "2031-01-01T01:00:00Z"


def test_common_end_cutoff_and_rejections_recorded():
    bars = tape()
    bars[89] = replace(bars[89], signal=Signal(0, 1, 2))
    bars[90] = replace(bars[90], signal=Signal(2, -1, 2))
    report = replay(bars)
    assert report["outside_admission"] == ["o90"]
    for scenario in report["scenarios"].values():
        assert len(scenario["settlements"]) == 3
        assert all(e["opportunity"] == "o89" for e in scenario["settlements"])
    assert (
        report["scenarios"]["stress"]["settlements"][0]["known_utc"]
        == "2031-01-01T23:45:00Z"
    )


def test_fail_closed_on_gaps_bad_depth_or_ambiguous_signals():
    bars = tape()
    for bad in [bars[:-1], bars[::-1], [], [bars[1], *bars[1:]]]:
        with pytest.raises(ValueError):
            replay(bad)
    for change in [
        {"depth": 0},
        {"mid": 1},
        {"mid": 10},
        {"mid": 2499},
        {"mid": 10001},
        {"signal": Signal(0, True, 1)},
    ]:
        with pytest.raises(ValueError):
            replay([replace(bars[0], **change), *bars[1:]])
    for params in [
        (False, 3, "quiet"),
        (-1, 3, "quiet"),
        (2**32, 3, "quiet"),
        (4, 0, "rare"),
        (4, 3, "live"),
    ]:
        with pytest.raises(ValueError):
            market(*params)


def test_cli_only_reports_synthetic_activity(monkeypatch, capsys):
    monkeypatch.setattr(
        "sys.argv", ["sim", "--seed", "5", "--days", "3", "--pattern", "rare"]
    )
    main()
    report = json.loads(capsys.readouterr().out)
    assert (
        report["mode"] == "synthetic_execution_only" and not report["use_for_inference"]
    )
    assert set(report["scenarios"]) == {"base", "stress"}
    for row in report["scenarios"].values():
        assert set(row) == {"settled", "rejected"}
