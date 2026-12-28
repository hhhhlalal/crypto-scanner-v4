"""Offline Alpha.45B round-one synthetic fixtures, in milli-USDT."""

import pytest

from research.alpha45.cash import daily_cash

START, END = "2031-01-01", "2031-01-08"


def calendar():
    return [
        {
            "date_utc": f"2031-01-0{i}",
            "evidence": "complete",
            "common_milli": 10,
            "A_extra_milli": 0,
            "C_extra_milli": 3,
            "B_extra_milli": 1,
        }
        for i in range(1, 8)
    ]


def settlements():
    rows = []
    for books, n, occurred, known, gross, fees, slip, funding in [
        ("ACB", 1, "02T23:59:59", "03T00:00:01", 500, -21, -10, -15),
        ("AB", 2, "03T12:00:00", "03T12:00:00", -200, -12, -6, 0),
        ("C", 3, "04T09:00:00", "04T09:00:01", -310, -12, -7, 3),
        ("AB", 4, "04T20:00:00", "04T20:00:00", 160, -8, -4, 0),
        ("C", 4, "04T20:00:00", "04T20:00:00", 80, -4, -2, 0),
        ("ACB", 5, "02T23:59:59", "05T10:00:00", 0, 0, 0, 7),
        ("ACB", 6, "06T06:00:00", "06T06:00:00", -150, -5, -3, -2),
    ]:
        for book in books:
            position = 1 if n == 5 else n
            rows.append(
                {
                    "event": f"{book.lower()}{n}",
                    "book": book,
                    "opportunity": f"o{position}",
                    "position": f"{book.lower()}0{position}",
                    "occurred_utc": f"2031-01-{occurred}Z",
                    "known_utc": f"2031-01-{known}Z",
                    "kind": "FUNDING_DELTA" if n == 5 else "SETTLE",
                    "gross_milli": gross,
                    "signed_fees_milli": fees,
                    "signed_slip_milli": slip,
                    "signed_funding_milli": funding,
                    "net_before_opex_milli": gross + fees + slip + funding,
                }
            )
    return rows


def test_full_week_exact_cash_and_late_funding():
    # Same reference as the cross-review fixture. Inputs can be CSV strings.
    strings = [{k: str(v) for k, v in row.items()} for row in reversed(settlements())]
    days = daily_cash(reversed(calendar()), strings, start=START, end=END)
    fields = ["date_utc", "n_A", "A", "n_C", "C", "n_B", "B", "C_minus_A", "C_minus_B"]
    expected = [
        ("2031-01-01", 0, -10, 0, -13, 0, -11, -3, -2),
        ("2031-01-02", 0, -10, 0, -13, 0, -11, -3, -2),
        ("2031-01-03", 2, 226, 1, 441, 2, 225, 215, 216),
        ("2031-01-04", 1, 138, 2, -265, 1, 137, -403, -402),
        ("2031-01-05", 0, -3, 0, -6, 0, -4, -3, -2),
        ("2031-01-06", 1, -170, 1, -173, 1, -171, -3, -2),
        ("2031-01-07", 0, -10, 0, -13, 0, -11, -3, -2),
    ]
    assert days == [dict(zip(fields, row)) for row in expected]


def test_closed_prefix_excludes_later_adjustments():
    cutoff = "2031-01-05"
    events = [r for r in reversed(settlements()) if r["known_utc"][:10] < cutoff]
    prefix = daily_cash(calendar()[:4], events, start=START, end=cutoff)
    assert prefix == daily_cash(calendar(), settlements(), start=START, end=END)[:4]
    with pytest.raises(ValueError, match="out-of-window"):
        daily_cash(calendar()[:4], settlements(), start=START, end=cutoff)


def test_quiet_days_common_cost_cancels_and_extras_remain():
    days = daily_cash(calendar(), [], start=START, end=END)
    assert len(days) == 7
    assert all(
        d["n_A"] == d["n_C"] == d["n_B"] == 0 and d["C_minus_A"] == -3 for d in days
    )
    shared = [dict(r, C_extra_milli=0, B_extra_milli=0) for r in calendar()]
    for d in daily_cash(shared, [], start=START, end=END):
        assert d["C_minus_A"] == d["C_minus_B"] == 0
        assert d["A"] == d["C"] == d["B"] == -10


def test_identical_replay_is_idempotent_but_changed_event_rejected():
    events = settlements()
    once = daily_cash(calendar(), events, start=START, end=END)
    assert daily_cash(calendar(), events + events, start=START, end=END) == once
    changed = dict(events[0], gross_milli=501, net_before_opex_milli=455)
    with pytest.raises(ValueError, match="Conflicting"):
        daily_cash(calendar(), events + [changed], start=START, end=END)


@pytest.mark.parametrize(
    "change",
    [
        lambda rows: rows.pop(2),
        lambda rows: rows.append(rows[-1]),
        lambda rows: rows[-1].update(evidence="missing"),
        lambda rows: rows[2].pop("C_extra_milli"),
        lambda rows: rows[1].update(common_milli=-1),
        lambda rows: rows[1].update(A_extra_milli=False),
        lambda rows: rows[0].update(common_milli="0.1"),
        lambda rows: rows[1].update(extra_cost_milli=5),
        lambda rows: rows[2].update(date_utc=END),
    ],
)
def test_bad_calendar_or_costs_abort_whole_window(change):
    rows = calendar()
    change(rows)
    with pytest.raises(ValueError):
        daily_cash(rows, [], start=START, end=END)


@pytest.mark.parametrize(
    ("target", "mutation"),
    [
        ("a1", {"book": "T"}),
        ("a1", {"position": " "}),
        ("a1", {"kind": "PARTIAL"}),
        ("a1", {"gross_milli": 500.0}),
        ("a1", {"signed_fees_milli": "-21.0"}),
        ("a1", {"occurred_utc": "2030-12-31T23:59:59Z"}),
        ("a1", {"known_utc": "2031-01-02T23:59:58Z"}),
        ("a1", {"known_utc": "2031-01-03T00:00:01"}),
        ("a1", {"known_utc": "2031-01-03T00:00:01+07:00Z"}),
        ("a2", {"position": "a01"}),
        ("a2", {"opportunity": "o1"}),
        ("c3", {"occurred_utc": END + "T00:00:00Z", "known_utc": END + "T00:00:00Z"}),
        ("c4", {"net_before_opex_milli": 75}),
        ("c5", {"known_utc": END + "T00:00:00Z"}),
        ("c5", {"known_utc": "2031-01-03T00:00:00Z"}),
        ("c5", {"gross_milli": 7, "signed_funding_milli": 0}),
        ("c5", {"opportunity": "o4"}),
        ("c5", {"occurred_utc": "2031-01-02T23:59:58Z"}),
    ],
)
def test_bad_settlements_abort_whole_window(target, mutation):
    events = settlements()
    next(r for r in events if r["event"] == target).update(mutation)
    with pytest.raises(ValueError):
        daily_cash(calendar(), events, start=START, end=END)


def test_missing_settlement_or_renamed_duplicate_adjustment():
    events = settlements()
    delta = next(r for r in events if r["event"] == "c5")
    for rows in (
        [r for r in events if r["event"] != "c1"],
        events + [dict(delta, event="other")],
    ):
        with pytest.raises(ValueError, match="funding adjustment"):
            daily_cash(calendar(), rows, start=START, end=END)


@pytest.mark.parametrize("invalid", [None, "", {}, 0])
def test_an_empty_non_sequence_is_not_a_quiet_week(invalid):
    with pytest.raises(TypeError, match="cash records"):
        daily_cash(calendar(), invalid, start=START, end=END)


def test_left_boundary_and_same_second_correction():
    event = dict(
        settlements()[0],
        occurred_utc=START + "T00:00:00Z",
        known_utc=START + "T00:00:00Z",
    )
    adjustment = dict(
        event,
        event="adjust",
        kind="FUNDING_DELTA",
        gross_milli=0,
        signed_fees_milli=0,
        signed_slip_milli=0,
        signed_funding_milli=7,
        net_before_opex_milli=7,
    )
    first = daily_cash(calendar(), [adjustment, event], start=START, end=END)[0]
    assert first["A"] == 454 + 7 - 10 and first["n_A"] == 1
