"""Read Alpha.37B observations from a single consistent snapshot, without upgrades."""

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from learning.capture.paper_observer import APP, wave_digest
from learning.evaluation.paper_observations import DAY

from learning.wave.health import BUCKET

from .continuity import Continuity

TRADFI = {
    "TRADFI",
    "EQUITY",
    "STOCK",
    "STOCKS",
    "COMMODITY",
    "COMMODITIES",
    "METAL",
    "FOREX",
    "ETF",
    "EQUITIES",
    "STOCK_INDEX",
}


def market_class(value):
    if value in TRADFI:
        return "TRADFI"
    if value in ("COIN", "CRYPTO", "CRYPTOCURRENCY"):
        return "CRYPTO"
    return "UNKNOWN"


class Observations:
    def __init__(self, path, strategy, policy, exchange, start, end, *, features=False):
        self.scope = f"{exchange}:{strategy}:{policy}:15m"
        self.window = (start, end)
        self.registered = {}
        self.blocked = []
        self.attempts = set()
        self.losses = {}
        self.scans = []
        self.invalid = 0
        self.count = 0
        self.days = set()
        self.scan_buckets = set()
        self.unusable = set()
        audit = Continuity(self.scope, start, end)
        seen = {}
        for source in path if isinstance(path, list) else [path]:
            self._consume(source, start, end, features, seen, audit)
        self.continuity = audit.report(seen)
        self.fingerprint = hashlib.sha256(
            json.dumps(sorted(seen.items())).encode()
        ).hexdigest()
        if features:
            self.scans.sort(
                key=lambda x: (
                    x["rows"][0]["decision_ms"] if x["rows"] else 0,
                    x.get("scan_id", ""),
                )
            )

    def _consume(self, path, start, end, features, seen, audit):
        uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute("BEGIN")
            if db.execute("PRAGMA application_id").fetchone()[0] != APP:
                raise ValueError("Expected an Alpha.37B observation database")
            audit.consume(db)
            for batch_id, stamp, raw in db.execute(
                """SELECT id,stamp,payload FROM observations WHERE kind='wave'
                 AND stamp>=? AND stamp<? ORDER BY stamp,id""",
                (start, end),
            ):
                scan = json.loads(raw)
                if scan["scope"] != self.scope:
                    continue
                digest = (stamp, wave_digest(stamp, scan))
                if batch_id in seen:
                    if seen[batch_id] != digest:
                        raise ValueError("Conflicting versions of one observation")
                    continue
                seen[batch_id] = digest
                self.count += 1
                self.days.add(stamp // DAY)
                scan_id = scan.get("scan_id") or ""
                prefix, _, suffix = scan_id.rpartition(":")
                if prefix == self.scope and suffix.isdecimal():
                    cutoff = int(suffix)
                    if cutoff <= stamp:
                        self.scan_buckets.add(cutoff // BUCKET * BUCKET)
                self.losses.update({k: v for k, v in scan["losses"].items() if v})
                for r in scan["rows"]:
                    key = r.get("intent_id")
                    if r["decision_ms"] != stamp:
                        raise ValueError("Inconsistent decision clock")
                    if r["outcome"] == "registered":
                        if r.get("invalid"):
                            self.unusable.add(key)
                        self.registered.setdefault(
                            key, (stamp, market_class(r.get("asset")))
                        )
                    if r["outcome"] == "blocked_active":
                        self.attempts.add((stamp, key))
                        if r.get("invalid") or not r.get("replacement"):
                            self.invalid += 1
                        else:
                            self.blocked.append((stamp, key, r["replacement"]))
                    if features:
                        for name in ("features", "inputs", "cost", "replacement"):
                            r.pop(name, None)
                if features:
                    self.scans.append(scan)
