"""Append-only arrival parts for one connection. Never join independent captures."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from learning.research_cohort import FORMAT, digest, encode, engine_fingerprint

SESSION = "public-market-capture-v2"


def session_code_hash():
    root = Path(__file__).resolve().parents[1]
    files = ("learning/market_session.py", "learning/session_replay.py", "learning/capital_efficiency.py",
             "ops/capture_quality.py", "ops/research_capture.py", "ops/phase_b_session.py")
    return digest({name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in files})


def write_json(path, value):
    # No success marker if a write or flush fails.
    with path.open("x", encoding="utf-8") as stream:
        stream.write(encode(value))
        stream.flush()
        os.fsync(stream.fileno())


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _part(index, offset, first, last, count, sha, previous, reason):
    def clocks(row):
        return [row.get("event_ms"), row["received_ms"]]

    return dict(index=index, offset=offset, events=count, first=clocks(first), last=clocks(last),
                sha256=sha, previous=previous, reason=reason)


class PartWriter:
    """Only a closed, synced part can appear in the final manifest."""

    def __init__(self, path, registration):
        self.path = Path(path)
        self.registration = registration = dict(registration, session_code_hash=session_code_hash())
        self.limit = registration["part_events"]
        if type(self.limit) is not int or self.limit < 1:
            raise ValueError("Invalid part size")
        self.parts = []
        self.stream = None
        self.dataset = hashlib.sha256()
        self.previous = digest(registration)
        self.count = 0
        self.last = None
        write_json(self.path / "capture-registration.json", registration)

    def append(self, event):
        if self.stream is None:
            self.first, self.start = event, self.count
            self.hash = hashlib.sha256()
            self.stream = (self.path / f"part-{len(self.parts):06d}.jsonl").open("xb")
        data = (encode(event) + "\n").encode()
        self.stream.write(data)
        self.stream.flush()
        self.dataset.update(data)
        self.hash.update(data)
        self.last = event
        self.count += 1
        if self.count - self.start == self.limit:
            self.close_part("rotation")

    def close_part(self, reason):
        if self.stream is None:
            return
        with self.stream:
            os.fsync(self.stream.fileno())
        self.stream = None
        part = _part(len(self.parts), self.start, self.first, self.last, self.count - self.start,
                     self.hash.hexdigest(), self.previous, reason)
        self.parts.append(part)
        self.previous = digest(part)

    def seal(self, contract):
        self.close_part("end")
        contract = dict(contract, parts=self.parts, capture_registration_hash=digest(self.registration))
        manifest = dict(format=FORMAT, registered_at_ms=self.registration["registered_at_ms"],
                        events=self.count, contract=contract, contract_hash=digest(contract),
                        engine_hash=self.registration["engine_hash"], dataset_hash=self.dataset.hexdigest())
        manifest["cohort_hash"] = digest(manifest)
        write_json(self.path / "session.json", manifest)
        return manifest


class SessionEvents:
    """Repeatable disk stream. Verify actual byte order and boundaries on every pass."""

    def __init__(self, directory):
        self.path = Path(directory)
        self.registration = reg = read_json(self.path / "capture-registration.json")
        self.manifest = m = read_json(self.path / "session.json")
        contract = m["contract"]
        if (reg["format"] != SESSION or m["format"] != FORMAT or reg["session_code_hash"] != session_code_hash()
                or not reg["session_id"] or m["engine_hash"] != reg["engine_hash"]
                or m["engine_hash"] != engine_fingerprint()
                or m["cohort_hash"] != digest({k: v for k, v in m.items() if k != "cohort_hash"})
                or m["contract_hash"] != digest(contract) or contract["capture_registration_hash"] != digest(reg)
                or reg["source"] != contract["source"] or reg["registered_at_ms"] != m["registered_at_ms"]
                or reg["configs_hash"] != digest(contract["configs"])
                or reg["stress"] != contract.get("stress", {})
                or type(m["events"]) is not int or type(reg["max_events"]) is not int
                or not 0 < m["events"] <= reg["max_events"] or type(reg["part_events"]) is not int
                or reg["part_events"] < 1 or not contract["parts"]):
            raise ValueError("Invalid session registration, engine or manifest")
        self.first = self.last = None
        for row in self:
            if self.first is None:
                self.first = row
            self.last = row

    def __len__(self):
        return self.manifest["events"]

    def __getitem__(self, index):
        if index == 0:
            return self.first
        if index == -1:
            return self.last
        raise IndexError(index)

    def __iter__(self):
        contract = self.manifest["contract"]
        parts = contract["parts"]
        limit = self.registration["part_events"]
        expected = {f"part-{i:06d}.jsonl" for i in range(len(parts))}
        if {p.name for p in self.path.glob("part-*")} != expected:
            raise ValueError("Missing or extra session part")
        stamp = self.registration["registered_at_ms"]
        previous = digest(self.registration)
        offset = 0
        dataset = hashlib.sha256()
        for i, part in enumerate(parts):
            sha = hashlib.sha256()
            count = 0
            first = last = None
            with (self.path / f"part-{i:06d}.jsonl").open("rb") as stream:
                for line in stream:
                    row = json.loads(line)
                    if (type(row["received_ms"]) is not int
                            or not stamp <= row["received_ms"] <= contract["as_of_ms"]
                            or (encode(row) + "\n").encode() != line or count >= limit):
                        raise ValueError(f"Invalid arrival in part {i}")
                    stamp = row["received_ms"]
                    sha.update(line)
                    dataset.update(line)
                    if first is None:
                        first = row
                    last = row
                    count += 1
                    yield row
            if not count or (i < len(parts) - 1 and count != limit) or part != _part(
                    i, offset, first, last, count, sha.hexdigest(), previous,
                    "rotation" if count == limit else "end"):
                raise ValueError(f"Session part {i} failed integrity check")
            previous = digest(part)
            offset += count
        if offset != len(self) or dataset.hexdigest() != self.manifest["dataset_hash"]:
            raise ValueError("Session count or dataset mismatch")
