"""Merge immutable WAVE write receipts across overlapping observation archives."""

import json
from collections import Counter, defaultdict


class Continuity:
    def __init__(self, scope, start, end):
        self.scope, self.start, self.end = scope, start, end
        self.receipts = defaultdict(dict)
        self.seals = {}

    def consume(self, db):
        # A first receipt beyond the window can attest to the previous
        # sequence number. Never read its decisions, features or outcomes.
        records = db.execute(
            """SELECT kind,stamp,payload FROM observations
            WHERE kind IN ('wave_receipt','wave_end','wave_conflict') AND stamp>=?""",
            (self.start,),
        )
        for kind, stamp, raw in records:
            data = json.loads(raw)
            if data["scope"] != self.scope:
                continue
            if kind == "wave_conflict":
                if stamp < self.end:
                    raise ValueError("Conflicting versions of one observation")
                continue
            run, seq = data["run"], data["seq"]
            if not run or type(seq) is not int or seq < 1:
                raise ValueError("Invalid observation sequence")
            if kind == "wave_end":
                if stamp < self.end and self.seals.setdefault(run, (seq, stamp)) != (seq, stamp):
                    raise ValueError("Conflicting observation seals")
                continue
            previous = data["previous_ms"]
            if stamp >= self.end and (previous is None or not self.start <= previous < self.end):
                continue
            event = (stamp, previous, data["batch_id"])
            if self.receipts[run].setdefault(seq, event) != event:
                raise ValueError("Conflicting observation receipts")

    def report(self, seen):
        issues = Counter()
        covered = set()
        for run in self.receipts.keys() | self.seals.keys():
            events = self.receipts[run]
            last = None
            for seq, (stamp, previous, batch_id) in sorted(events.items()):
                if last is None:
                    # A run can legitimately start before this window.
                    if seq != 1 and (previous is None or previous >= self.start):
                        issues["missing_prefix"] += 1
                elif (seq - 1, previous) != last:
                    issues["sequence_gap"] += 1
                if (seq == 1) != (previous is None) or (previous is not None and stamp < previous):
                    issues["invalid_sequence_clock"] += 1
                last = (seq, stamp)
                if stamp < self.end:
                    if batch_id not in seen or seen[batch_id][0] != stamp:
                        issues["missing_batch"] += 1
                    covered.add(batch_id)
            if run in self.seals:
                if self.seals[run] != last:
                    issues["incomplete_tail"] += 1
            elif last is None or last[1] < self.end:
                issues["unsealed_run"] += 1
        if seen.keys() - covered:
            issues["untraced_batches"] = len(seen.keys() - covered)
        return {"runs": len(self.receipts.keys() | self.seals.keys()), "issues": dict(issues)}
