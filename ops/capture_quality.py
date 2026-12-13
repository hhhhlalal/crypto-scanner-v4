"""Offline, read-only preflight for public-market-capture-v1 directories."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
from types import SimpleNamespace

from learning.execution_quotes import executable_quote
from learning.market_producers import METHODS
from learning.replay_inputs import rule_at
from learning.research_cohort import digest, encode, load_cohort
from live_prices import contract_id


def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _inspect(path):
    # Bind to the recorded configuration. This checks the input, not engine parity.
    manifest, events = load_cohort(path / "cohort", require_current_engine=False)
    contract = manifest["contract"]
    registration = json.loads((path / "capture-registration.json").read_text(encoding="utf-8"))
    receipt = json.loads((path / "receipt.json").read_text(encoding="utf-8"))
    symbols = registration["symbols"]
    start, end = registration["registered_at_ms"], contract["as_of_ms"]
    max_age = contract["configs"]["execution"]["quote_max_age_ms"]
    if (registration["format"] != "public-market-capture-v1"
            or not all(obj["source"] == "observed_feed" for obj in (registration, contract, receipt))
            or not isinstance(symbols, list) or not 1 <= len(symbols) <= 10
            or any(not isinstance(s, str) or not contract_id("binance", s) for s in symbols)
            or len({contract_id("binance", s) for s in symbols}) != len(symbols)
            or contract["scope"] != {"exchange": "binance", "symbols": symbols, "timeframe": "5m"}
            or not all(type(t) is int for t in (start, end, max_age))
            or not 0 < start <= end or not 100 <= max_age <= 15000
            or not 0 < len(events) <= registration["max_events"]):
        raise ValueError("invalid capture scope")
    if (digest(registration) != contract["capture_registration_hash"]
            or hashlib.sha256((path / "arrival.jsonl").read_bytes()).hexdigest() != manifest["dataset_hash"]
            or any(receipt[k] != manifest[k] for k in ("dataset_hash", "cohort_hash"))
            or receipt["received_start_ms"] != start or receipt["received_end_ms"] != end
            or receipt["paper_capital_changed"] is not False
            or receipt["prospective_economic_validation"] is not False):
        raise ValueError("inconsistent capture identities")

    config = SimpleNamespace(quote_max_age_ms=max_age, quote_future_tolerance_ms=0)
    issues = set(contract["capture_issues"]) | set(receipt["blocking_reasons"])
    if receipt["status"] != "captured":
        issues.add("incomplete_capture")
    stats = {s: dict(valid_quotes=0, invalid_quotes=0, first_received_ms=None, last_received_ms=None,
                     first_event_ms=None, last_event_ms=None, observation_received_ms=None,
                     post_observation_quotes=0) for s in symbols}
    details = {s: dict(observations=0, accepted=0, max_age_ms=0, max_spacing_ms=0,
                       missing_depth=0, unusable_rules=0) for s in symbols}
    last_id, seen = {}, set()
    candidates = {s: set() for s in symbols}
    previous = start
    for row in events:
        now = row["received_ms"]
        if type(now) is not int or not previous <= now <= end:
            raise ValueError("invalid receipt clock")
        previous = now
        kind = row["kind"]
        if kind == "gap":
            issues.add("recorded_gap")
            continue
        s, stamp = row["symbol"], row["event_ms"]
        if s not in stats or row["exchange"] != "binance" or kind not in ("quote", "opportunity"):
            raise ValueError("out of scope")
        if type(stamp) is not int or not 0 < stamp <= now:
            raise ValueError("invalid event clock")
        count, info = stats[s], details[s]
        if kind == "opportunity":
            meta = row["metadata"]
            if meta["source"] != "public_market_observation" or meta["observed_at_ms"] != stamp:
                issues.add("observation_origin:" + s)
            identity = (s, row["opportunity_id"], row["candidate_id"])
            if identity in seen or not all(identity):
                issues.add("duplicate_or_missing_identity:" + s)
            seen.add(identity)
            expected = digest(["binance", s, "5m", stamp])
            if (row["opportunity_id"] != expected or row["method"] not in METHODS or
                    row["candidate_id"] not in {digest([expected, row["method"], side])
                                               for side in ("LONG", "SHORT")}):
                issues.add("unexpected_identity:" + s)
            candidates[s].add((expected, row["candidate_id"]))
            if any(bar["event_time_ms"] + 300_000 > stamp for bar in row["history"]):
                issues.add("unclosed_history:" + s)
            info["observations"] += 1
            info["accepted"] += int(row["status"] == "accepted")
            count.update(observation_received_ms=now, post_observation_quotes=0)
            if not all(_positive(meta.get(side + "_depth_notional")) for side in ("ask", "bid")):
                info["missing_depth"] += 1
                if row["status"] == "accepted":
                    issues.add("accepted_without_depth:" + s)
            rule = meta.get("execution_rules") or {}
            if rule_at([dict(rule, kind="rule")], exchange="binance", symbol=s, as_of_ms=stamp)["reason"]:
                info["unusable_rules"] += 1
                if row["status"] == "accepted":
                    issues.add("accepted_without_visible_rule:" + s)
            if row["status"] == "accepted" and not row.get("plan"):
                issues.add("accepted_without_plan:" + s)
            continue
        seq = row["update_id"]
        if (row["source"] != "book_ws" or row["contract"] != contract_id("binance", s)
                or type(seq) is not int or seq <= 0 or not all(_positive(row[k]) for k in
                    ("bid", "ask", "bid_qty", "ask_qty")) or executable_quote(row, now, config) is None):
            issues.add("invalid_or_stale_quote:" + s)
            count["invalid_quotes"] += 1
            continue
        if s in last_id:
            if seq <= last_id[s] or stamp < count["last_event_ms"]:
                issues.add("duplicate_or_reordered_quote:" + s)
            info["max_spacing_ms"] = max(info["max_spacing_ms"], now - count["last_received_ms"])
        else:
            count.update(first_received_ms=now, first_event_ms=stamp)
        last_id[s] = seq
        info["max_age_ms"] = max(info["max_age_ms"], now - stamp)
        count.update(last_received_ms=now, last_event_ms=stamp)
        count["valid_quotes"] += 1
        if count["observation_received_ms"] is not None:
            count["post_observation_quotes"] += 1

    for s, count in stats.items():
        if (len(candidates[s]) != 2 * len(METHODS)
                or len({key for key, _ in candidates[s]}) != 1):
            issues.add("incomplete_candidate_set:" + s)
        if not details[s]["observations"] or not count["post_observation_quotes"]:
            issues.add("missing_observation_or_followup:" + s)
    if (stats != contract["quote_coverage"] or stats != receipt["quote_coverage"]
            or receipt["quotes"] != sum(c["valid_quotes"] for c in stats.values())
            or receipt["opportunities"] != sum(d["observations"] for d in details.values())):
        issues.add("coverage_mismatch")
    return dict(cohort_hash=manifest["cohort_hash"], dataset_hash=manifest["dataset_hash"],
                status="quarantine" if issues else "replay_input_only", blocking_reasons=sorted(issues),
                quote_max_age_ms=max_age, coverage=stats, observations=details)


def audit_capture(directory):
    try:
        result = _inspect(Path(directory))
    except (OSError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
        result = dict(status="quarantine", blocking_reasons=["invalid_or_unsealed_capture"])
    return dict(result, eligible_for_economic_evidence=False, funding_settlement_coverage="not_claimed")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    result = audit_capture(parser.parse_args(argv).directory)
    print(encode(result))
    return int(result["status"] != "replay_input_only")


if __name__ == "__main__":
    raise SystemExit(main())
