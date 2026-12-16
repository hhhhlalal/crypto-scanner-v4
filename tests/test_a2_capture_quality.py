"""Read-only checks against the isolated public capture producer and re-sealed mutations."""
import asyncio
import json
import shutil
from unittest.mock import patch

import pytest

from learning.capture.market_producers import observe_market
from learning.research.cohort import encode, freeze_cohort, load_cohort
from ops.capture_quality import audit_capture, main
from ops.research_capture import capture_public_market
from tests.test_r9_capital_rules import FULL
from tests.test_research_capture import CaptureHarness, SYMBOLS


@pytest.fixture(scope="module")
def original(tmp_path_factory):
    path = tmp_path_factory.mktemp("public") / "batch"
    with CaptureHarness().patches(), patch("learning.capture.market_router.observe_market", observe_market):
        receipt = asyncio.run(capture_public_market(path, SYMBOLS, duration_seconds=1))
    assert receipt["status"] == "captured"
    return path


@pytest.fixture
def batch(original, tmp_path):
    return shutil.copytree(original, tmp_path / "batch")


def test_input_is_not_economic_evidence(original, capsys):
    assert main([str(original)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "replay_input_only"
    assert report["eligible_for_economic_evidence"] is False
    for symbol, details in report["observations"].items():
        assert details["observations"] == details["missing_depth"] == details["unusable_rules"] == 6
        assert details["accepted"] == 0
        assert report["coverage"][symbol]["post_observation_quotes"] > 0


@pytest.mark.parametrize("name", ["arrival.jsonl", "capture-registration.json", "cohort/events.jsonl",
                                  "cohort/manifest.json", "receipt.json"])
def test_incomplete_or_tampered_files_fail_closed(batch, name, capsys):
    path = batch / name
    path.write_bytes(path.read_bytes() + b"corrupt")
    assert main([str(batch)]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "quarantine"


@pytest.mark.parametrize("mutation,reason", [
    ("sequence", "duplicate_or_reordered_quote"), ("stale", "invalid_or_stale_quote"),
    ("future", "invalid_or_unsealed_capture"), ("source", "invalid_or_stale_quote"),
    ("wrong_contract", "invalid_or_stale_quote"), ("coverage", "coverage_mismatch"),
    ("duplicate", "duplicate_or_missing_identity"), ("quantity", "invalid_or_stale_quote"),
    ("valid", None), ("accepted", "accepted_without_visible_rule"), ("future_bar", "unclosed_history"),
    ("partial", "incomplete_candidate_set"), ("gap", "recorded_gap"), ("missing_followup", "missing_observation_or_followup"),
])
def test_semantic_checks_even_with_consistent_hashes(batch, mutation, reason):
    manifest, events = load_cohort(batch / "cohort")
    receipt = json.loads((batch / "receipt.json").read_text())
    first, last = [e for e in events if e["kind"] == "quote" and e["symbol"] == "BTC/USDT"]
    if mutation == "sequence":
        last["update_id"] = first["update_id"]
    elif mutation == "stale":
        last["event_ms"] -= 16000
    elif mutation == "future":
        last["event_ms"] = last["received_ms"] + 1
    elif mutation == "source":
        last["source"] = "fixture"
    elif mutation == "wrong_contract":
        last["contract"] = "ETHUSDT"
    elif mutation == "coverage":
        receipt["quotes"] += 1
    elif mutation == "duplicate":
        items = [e for e in events if e["kind"] == "opportunity"]
        items[1]["candidate_id"] = items[0]["candidate_id"]
    elif mutation in ("valid", "accepted", "future_bar", "partial"):
        item = next(e for e in events if e["kind"] == "opportunity")
        if mutation == "valid":
            stamp = item["event_ms"]
            item.update(status="accepted", plan={"side": "LONG", "entry": 100,
                                                 "stop_loss": 99, "take_profit": 102})
            item["metadata"].update(ask_depth_notional=500, bid_depth_notional=500,
                execution_rules=dict(FULL, exchange="binance", symbol=item["symbol"],
                                     event_ms=stamp, received_ms=stamp, effective_at_ms=stamp))
        elif mutation == "accepted":
            item["status"] = "accepted"
        elif mutation == "future_bar":
            item["history"] = [{"event_time_ms": item["event_ms"]}]
        else:
            events.remove(item)
            receipt["opportunities"] -= 1
    elif mutation == "quantity":
        last["bid_qty"] = False
    elif mutation == "gap":
        events.append(dict(kind="gap", received_ms=events[-1]["received_ms"]))
    else:
        events[:] = [e for e in events if e["kind"] != "quote" or e["symbol"] != "BTC/USDT"]
    shutil.rmtree(batch / "cohort")
    updated = freeze_cohort(events, manifest["contract"], batch / "cohort")
    shutil.copyfile(batch / "cohort/events.jsonl", batch / "arrival.jsonl")
    receipt.update({key: updated[key] for key in ("dataset_hash", "cohort_hash")})
    (batch / "receipt.json").write_text(encode(receipt))
    result = audit_capture(batch)
    if mutation == "valid":
        assert result["status"] == "replay_input_only"
        assert result["observations"][item["symbol"]]["accepted"] == 1
        assert result["eligible_for_economic_evidence"] is False
        return
    assert result["status"] == "quarantine"
    assert any(r.startswith(reason) for r in result["blocking_reasons"])


def test_missing_directory(tmp_path):
    assert audit_capture(tmp_path)["status"] == "quarantine"
