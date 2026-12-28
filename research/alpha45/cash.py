"""Synthetic UTC cash ledger for one paired Alpha.45 scenario, in milli-USDT."""

import re
from collections.abc import Iterable, Mapping
from datetime import date, datetime

BOOKS = ("A", "C", "B")
_COSTS = ("common_milli", *(f"{book}_extra_milli" for book in BOOKS))
_LEGS = (
    "gross_milli",
    "signed_fees_milli",
    "signed_slip_milli",
    "signed_funding_milli",
)
_NET = "net_before_opex_milli"
_IDS = ("event", "book", "opportunity", "position", "kind")
_CALENDAR = {"date_utc", "evidence", *_COSTS}
_EVENT = {*_IDS, "occurred_utc", "known_utc", *_LEGS, _NET}


def _milli(value):
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"0|-?[1-9][0-9]*", value):
        return int(value)
    raise ValueError("Expected integer milli-USDT")


def _day(value):
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError("Expected YYYY-MM-DD")
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError("Expected YYYY-MM-DD")
    return day


def _utc(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError("Expected UTC seconds ending in Z")
    stamp = datetime.fromisoformat(value[:-1])
    if stamp.tzinfo is not None or stamp.isoformat(timespec="seconds") + "Z" != value:
        raise ValueError("Expected YYYY-MM-DDTHH:MM:SSZ")
    return stamp


def _records(rows):
    # Reject empty strings and mappings as well. Only a record sequence
    # can assert that a scenario had zero settlements.
    if isinstance(rows, (str, bytes, Mapping)) or not isinstance(rows, Iterable):
        raise TypeError("Expected an iterable of cash records")
    return rows


def _days(calendar, start, end):
    if end <= start:
        raise ValueError("Empty cash window")
    days = {}
    for row in _records(calendar):
        if (
            not isinstance(row, Mapping)
            or row.keys() != _CALENDAR
            or row["evidence"] != "complete"
        ):
            raise ValueError("Incomplete calendar evidence or costs")
        day = _day(row["date_utc"])
        if not start <= day < end or day in days:
            raise ValueError("Outside or duplicate calendar day")
        costs = {key: _milli(row[key]) for key in _COSTS}
        if min(costs.values()) < 0:
            raise ValueError("Operating costs must be nonnegative")
        result = {"date_utc": day.isoformat()}
        for book in BOOKS:
            result[f"n_{book}"] = 0
            result[book] = -costs["common_milli"] - costs[f"{book}_extra_milli"]
        days[day] = result
    if len(days) != (end - start).days:
        raise ValueError("Missing calendar day")
    return days


def _events(settlements, start, end):
    events = {}
    for row in _records(settlements):
        if not isinstance(row, Mapping) or row.keys() != _EVENT:
            raise ValueError("Incomplete or unexpected settlement fields")
        for key in _IDS:
            value = row[key]
            if not isinstance(value, str) or not value or value != value.strip():
                raise ValueError(f"Invalid {key}")
        if row["book"] not in BOOKS or row["kind"] not in ("SETTLE", "FUNDING_DELTA"):
            raise ValueError("Unknown book or event kind")
        occurred = _utc(row["occurred_utc"])
        known = _utc(row["known_utc"])
        if occurred.date() < start or occurred > known or known.date() >= end:
            raise ValueError("Unresolved, out-of-window or early-known event")
        money = {key: _milli(row[key]) for key in (*_LEGS, _NET)}
        if money[_NET] != sum(money[key] for key in _LEGS):
            raise ValueError("Net does not reconcile to the signed legs")
        if row["kind"] == "FUNDING_DELTA" and any(money[key] for key in _LEGS[:-1]):
            raise ValueError("Funding adjustment contains other legs")
        event = {**row, **money, "occurred_utc": occurred, "known_utc": known}
        if events.setdefault(event["event"], event) != event:
            raise ValueError("Conflicting event ID")
    # Corrections tied at the same second follow the original settlement.
    return sorted(
        events.values(), key=lambda e: (e["known_utc"], e["kind"] != "SETTLE")
    )


def daily_cash(calendar, settlements, *, start: str, end: str) -> list[dict]:
    """Return A/C/B and C-A/C-B by UTC calendar day for a closed synthetic window.

    Inputs are mappings with the fields in docs/ALPHA_45B.md. Provide explicit
    ISO dates [start, end). Inconsistent evidence aborts the entire calculation.
    """
    first, stop = _day(start), _day(end)
    days = _days(calendar, first, stop)
    settled = {}
    opportunities = set()
    adjustments = set()
    for event in _events(settlements, first, stop):
        book = event["book"]
        key = book, event["position"]
        source = book, event["opportunity"]
        origin = event["opportunity"], event["occurred_utc"]
        day = days[event["known_utc"].date()]
        if event["kind"] == "SETTLE":
            if key in settled or source in opportunities:
                raise ValueError("Duplicate position or opportunity settlement")
            settled[key] = origin
            opportunities.add(source)
            day[f"n_{book}"] += 1
        else:
            correction = key, event["known_utc"]
            if settled.get(key) != origin or correction in adjustments:
                raise ValueError("Orphan, mismatched or duplicate funding adjustment")
            adjustments.add(correction)
        day[book] += event[_NET]

    rows = [days[key] for key in sorted(days)]
    for day in rows:
        day["C_minus_A"] = day["C"] - day["A"]
        day["C_minus_B"] = day["C"] - day["B"]
    return rows
