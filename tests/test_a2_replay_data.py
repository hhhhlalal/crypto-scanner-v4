"""Offline handoff for C. These artificial records are never exchange evidence."""
import hashlib
import json
from pathlib import Path

import pytest

from learning.portfolio import contract_settlement
from learning.store import LearningStore

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "examples" / "replay_c"


def test_manifest_matches_repository_contents():
    lines = (DATA / "SHA256SUMS").read_text().splitlines()
    assert {line.split()[1] for line in lines} == {
        "examples/scalp_replay.jsonl", "examples/replay_c/complete.jsonl", "examples/replay_c/missing.jsonl"}
    for line in lines:
        digest, path = line.split()
        raw = (ROOT / path).read_bytes().replace(b"\r\n", b"\n")
        assert hashlib.sha256(raw).hexdigest() == digest, path


@pytest.mark.parametrize("name", ["complete", "missing"])
def test_replay_inputs_and_delisting(tmp_path, name):
    rows = [json.loads(line) for line in (DATA / (name + ".jsonl")).read_text().splitlines()]
    assert [r["sequence"] for r in rows] == list(range(1, 7))
    assert [r["kind"] for r in rows] == [
        "rule", "depth_snapshot", "depth_delta", "paper_fill", "funding", "delisting"]
    assert all(r["source"] == "synthetic-c-v1" and r["exchange"] == "fixture"
               and r["event_ms"] <= r["received_ms"] for r in rows)
    assert rows == sorted(rows, key=lambda r: (r["received_ms"], r["sequence"]))
    rule, book, update, fill, funding, close = rows
    complete = name == "complete"
    fields = {"effective_at_ms", "min_quantity", "min_notional", "price_tick", "quantity_step", "contract_size"}
    assert (fields <= rule.keys()) == complete
    assert (update["previous_id"] == book["update_id"]) == complete
    assert (funding["mark_price"] is not None) == complete
    assert (close["settlement_price"] is not None) == complete
    if complete:
        assert rule["effective_at_ms"] <= fill["event_ms"]
        assert rule["received_ms"] <= fill["received_ms"]
        assert fill["price"] * fill["quantity"] * rule["contract_size"] >= rule["min_notional"]
        assert -fill["quantity"] * funding["mark_price"] * funding["rate"] == pytest.approx(-.00202)
    store = LearningStore(str(tmp_path / "case.sqlite"))
    with store._connect() as conn:
        symbol = close["symbol"]
        if close["settlement_price"] is not None:
            contract_settlement.record_settlement(
                conn, close["exchange"], symbol, settled_at_ms=close["event_ms"],
                now_ms=close["received_ms"], price=close["settlement_price"], source=close["source"])
        found = contract_settlement.settlements_for(conn, close["exchange"], [symbol])
        if complete:
            assert found[symbol]["status"] == "known" and found[symbol]["price"] == 98
        else:
            assert not found
