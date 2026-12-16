"""Read-only, offline input checks for R9 and the synthetic C handoff.

No network, database or scanner imports. The six-event sample is a data
contract, not an exchange book reconstruction or a capital approval.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Iterable, Mapping

from learning.sources.contract_identity import contract_identity, identity_mismatch

VERSION = "replay-inputs-v1"
NUMERIC_RULES = ("quantity_step", "price_tick", "min_quantity", "min_notional", "contract_size")
EVENTS = ("rule", "depth_snapshot", "depth_delta", "paper_fill", "funding", "delisting")


def _stamp(value):
    return type(value) is int and value >= 0


def _number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _positive(value):
    return _number(value) and value > 0


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def rule_at(rows: Iterable[Mapping[str, Any]], *, exchange: str, symbol: str, as_of_ms: int) -> dict:
    """Resolve one exact contract at decision time. Expiry is exclusive.

    Inputs are normalized rule observations. A broken revision or a disagreement
    at the winning effective timestamp cannot silently reactivate an older rule.
    """
    if not _stamp(as_of_ms) or not _text(exchange) or not _text(symbol):
        raise ValueError("Need exchange, symbol and a non-negative integer decision time")

    def blocked(reason, fields=(), sources=()):
        return dict(rule=None, reason=reason, fields=sorted(fields), sources=sorted(sources))

    # contract-identity-v1: one contract may be named binance or binanceusdm,
    # BTC/USDT or BTC/USDT:USDT. Spot, inverse, delivery and other venues never
    # match. A name the identity cannot read keeps the exact comparison.
    wanted = contract_identity(exchange, symbol)

    def same(row):
        if wanted is None:
            return row.get("exchange") == exchange and row.get("symbol") == symbol
        return identity_mismatch(wanted, contract_identity(row.get("exchange"), row.get("symbol"), row)) is None

    visible = []
    invalid = set()
    for row in rows:
        if row.get("kind") != "rule" or not same(row):
            continue
        received = row.get("received_ms")
        if not _stamp(received):
            invalid.add("received_ms")
            continue
        if received > as_of_ms:
            continue
        effective = row.get("effective_at_ms")
        if not _stamp(effective):
            invalid.add("effective_at_ms")
        elif effective <= as_of_ms:
            visible.append(row)
    if invalid:
        return blocked("invalid_rule", invalid)
    if not visible:
        return blocked("no_visible_rule")

    effective = max(row["effective_at_ms"] for row in visible)
    current = [row for row in visible if row["effective_at_ms"] == effective]
    for row in current:
        invalid.update(key for key in NUMERIC_RULES if not _positive(row.get(key)))
        if not _text(row.get("source")):
            invalid.add("source")
        if not _stamp(row.get("event_ms")) or row["event_ms"] > row["received_ms"]:
            invalid.add("event_ms")
        end = row.get("valid_until_ms")
        if end is not None and (not _stamp(end) or end <= effective):
            invalid.add("valid_until_ms")
    if invalid:
        return blocked("invalid_rule", invalid)
    sources = sorted({row["source"] for row in current})
    conflicts = [key for key in (*NUMERIC_RULES, "valid_until_ms")
                 if len({row.get(key) for row in current}) > 1]
    if conflicts:
        return blocked("conflicting_rules", conflicts, sources)
    first = min(current, key=lambda row: (row["received_ms"], row["event_ms"], row["source"]))
    end = first.get("valid_until_ms")
    if end is not None and end <= as_of_ms:
        return blocked("expired_rule", sources=sources)
    rule = {key: first[key] for key in (*NUMERIC_RULES, "exchange", "symbol", "source",
                                       "event_ms", "received_ms", "effective_at_ms")}
    rule.update(valid_until_ms=end, as_of_ms=as_of_ms)
    return dict(rule=rule, reason=None, fields=[], sources=sources)


def _depth_ok(row, snapshot):
    if not _stamp(row.get("update_id")):
        return False
    for key in ("bids", "asks"):
        levels = row.get(key)
        if not isinstance(levels, list) or (snapshot and not levels):
            return False
        for level in levels:
            if not (isinstance(level, list) and len(level) == 2 and _positive(level[0])
                    and _number(level[1]) and level[1] >= 0 and (not snapshot or level[1] > 0)):
                return False
    if snapshot:
        bids = [level[0] for level in row["bids"]]
        asks = [level[0] for level in row["asks"]]
        return max(bids) < min(asks) and len(bids) == len(set(bids)) and len(asks) == len(set(asks))
    return bool(row["bids"] or row["asks"])


def _reject_constant(value):
    raise ValueError(f"Invalid JSON constant {value}")


def inspect_file(path: Path) -> dict:
    """Inspect one six-event JSONL example, collecting all independent blockers."""
    data = Path(path).read_bytes().replace(b"\r\n", b"\n")
    blockers, rules, selections, seen = [], [], [], []
    contract = None
    last_received = -1
    depth_id = None

    def block(line, reason, **detail):
        blockers.append(dict(line=line, reason=reason, **detail))

    for line, raw in enumerate(data.splitlines(), 1):
        try:
            row = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        except ValueError:
            block(line, "invalid_json")
            continue
        if not isinstance(row, dict) or row.get("kind") not in EVENTS:
            block(line, "invalid_event")
            continue
        kind = row["kind"]
        seen.append(kind)
        identity = (row.get("exchange"), row.get("symbol"))
        if not all(_text(k) for k in identity) or (contract and contract != identity):
            block(line, "wrong_contract")
            continue
        contract = identity
        if not _text(row.get("source")):
            block(line, "missing_source")
        if not _stamp(row.get("sequence")) or row["sequence"] != line:
            block(line, "invalid_sequence")
        at, received = row.get("event_ms"), row.get("received_ms")
        if not (_stamp(at) and _stamp(received) and at <= received and last_received <= received):
            block(line, "invalid_clock")
            continue
        last_received = received
        if kind == "rule":
            rules.append(row)
        elif kind in ("depth_snapshot", "depth_delta"):
            snapshot = kind == "depth_snapshot"
            if not _depth_ok(row, snapshot):
                block(line, "invalid_depth")
                depth_id = None
            elif not snapshot and (depth_id is None or not _stamp(row.get("previous_id"))
                                   or row["previous_id"] != depth_id or row["update_id"] != depth_id + 1):
                block(line, "depth_gap", last_valid=depth_id, received=row["update_id"])
                depth_id = None
            else:
                depth_id = row["update_id"]
        elif kind == "paper_fill":
            if (not _text(row.get("paper_trade_id")) or row.get("side") not in ("LONG", "SHORT")
                    or not _positive(row.get("price")) or not _positive(row.get("quantity"))):
                block(line, "invalid_fill")
            # The example has no separate order decision. Never use a rule
            # learned between the fill event and its later receipt.
            selected = rule_at(rules, exchange=identity[0], symbol=identity[1], as_of_ms=at)
            trade_id = row.get("paper_trade_id")
            selections.append(dict(paper_trade_id=trade_id if _text(trade_id) else None, **selected))
            if selected["reason"]:
                block(line, selected["reason"], fields=selected["fields"])
        elif kind == "funding":
            if not _number(row.get("rate")) or not _positive(row.get("interval_hours")):
                block(line, "invalid_funding")
            if not _positive(row.get("mark_price")):
                block(line, "missing_funding_mark")
        elif not _positive(row.get("settlement_price")):
            block(line, "missing_settlement_price")
    missing = sorted(set(EVENTS) - set(seen))
    if missing:
        block(None, "missing_events", kinds=missing)
    elif tuple(seen) != EVENTS:
        block(None, "unexpected_event_order")
    return dict(version=VERSION, sha256=hashlib.sha256(data).hexdigest(), events=len(seen),
                ok=not blockers, market_evidence=False, blockers=blockers, rules_at_fills=selections)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", type=Path)
    result = inspect_file(parser.parse_args().sample)
    print(json.dumps(result, indent=2, allow_nan=False))
    raise SystemExit(0 if result["ok"] else 1)
