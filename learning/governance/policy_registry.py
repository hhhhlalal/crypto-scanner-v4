"""SQLite registry and append-only transition ledger for shadow policies."""
from __future__ import annotations

import json
from dataclasses import asdict
from functools import cached_property
from typing import Any

from learning.execution.replay import ENGINE_VERSION, ExecutionScenario, fingerprint, policy_snapshot
from learning.governance.kernel import publish_with_audit, restore_target


def encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def registry_key(strategy, lifecycle):
    """Keep the original trade ID namespace separate from the immutable experiment."""
    return "gov-v2-" + fingerprint([strategy, ENGINE_VERSION, policy_snapshot(lifecycle)])


class PolicyRegistry:
    def __init__(self, store: Any, strategy: str, lifecycle=None):
        self.store, self.strategy = store, strategy
        # Legacy rows stay addressable and untouched. Every new configuration
        # starts its own prospective window, even if its version label is reused.
        self._source = None if lifecycle is None else dict(vars(lifecycle))
        with store._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS shadow_policies (
                    policy_id TEXT PRIMARY KEY, strategy TEXT NOT NULL,
                    name TEXT NOT NULL, payload_json TEXT NOT NULL,
                    created_at_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS shadow_policy_state (
                    strategy TEXT PRIMARY KEY, source_policy_version TEXT NOT NULL,
                    champion_id TEXT NOT NULL REFERENCES shadow_policies(policy_id),
                    challenger_id TEXT REFERENCES shadow_policies(policy_id),
                    previous_id TEXT REFERENCES shadow_policies(policy_id),
                    phase TEXT NOT NULL CHECK(phase IN ('idle','shadow','canary','monitoring')),
                    epoch INTEGER NOT NULL, phase_started_at_ms INTEGER NOT NULL,
                    gates_json TEXT NOT NULL, regime_json TEXT NOT NULL,
                    updated_at_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS shadow_policy_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    strategy TEXT NOT NULL, event_type TEXT NOT NULL,
                    event_time_ms INTEGER NOT NULL, epoch INTEGER NOT NULL,
                    details_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS shadow_policy_pairs (
                    strategy TEXT NOT NULL, epoch INTEGER NOT NULL,
                    paper_trade_id TEXT NOT NULL REFERENCES paper_trades(paper_trade_id),
                    baseline_id TEXT NOT NULL REFERENCES shadow_policies(policy_id),
                    candidate_id TEXT NOT NULL REFERENCES shadow_policies(policy_id),
                    assigned_id TEXT NOT NULL REFERENCES shadow_policies(policy_id),
                    signal_time_ms INTEGER NOT NULL, mature_at_ms INTEGER NOT NULL,
                    plan_json TEXT NOT NULL, regime TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    baseline_json TEXT, candidate_json TEXT,
                    evaluated_at_ms INTEGER,
                    PRIMARY KEY(strategy, epoch, paper_trade_id)
                );
                CREATE INDEX IF NOT EXISTS ix_shadow_pairs_pending
                    ON shadow_policy_pairs(strategy, epoch, status, signal_time_ms);
                CREATE INDEX IF NOT EXISTS ix_shadow_events
                    ON shadow_policy_events(strategy, event_id);
                CREATE INDEX IF NOT EXISTS ix_paper_shadow_enrollment
                    ON paper_trades(strategy_version, policy_version, signal_time_ms, paper_trade_id);
            """)

    @cached_property
    def key(self):
        # Do not validate a disabled research policy on the scanner startup path.
        return self.strategy if self._source is None else registry_key(self.strategy, self._source)

    def state(self, conn):
        row = conn.execute("SELECT * FROM shadow_policy_state WHERE strategy=?", (self.key,)).fetchone()
        return dict(row) if row else None

    def event(self, conn, state, kind, now, details):
        conn.execute("""INSERT INTO shadow_policy_events
            (strategy,event_type,event_time_ms,epoch,details_json) VALUES (?,?,?,?,?)""",
            (self.key, kind, now, state["epoch"], encode(details)))

    def add_policy(self, conn, name, policy, scenario, source_version, now):
        payload = {"engine_version": ENGINE_VERSION, "policy": policy_snapshot(policy),
                   "scenario": asdict(scenario), "source_policy_version": source_version,
                   "strategy": self.strategy}
        if self._source is not None:
            payload["registry_key"] = self.key
        policy_id = "shadow-" + fingerprint(payload)
        conn.execute("INSERT OR IGNORE INTO shadow_policies VALUES (?,?,?,?,?)",
                     (policy_id, self.key, name, encode(payload), now))
        return policy_id

    def policy(self, conn, policy_id):
        row = conn.execute("SELECT * FROM shadow_policies WHERE policy_id=? AND strategy=?",
                           (policy_id, self.key)).fetchone()
        if not row:
            raise ValueError("Missing frozen policy")
        payload = json.loads(row["payload_json"])
        legacy = self._source is None and payload.get("engine_version") == "execution-replay-v1"
        if (not legacy and payload["engine_version"] != ENGINE_VERSION) or "shadow-" + fingerprint(payload) != policy_id:
            raise ValueError("Policy artifact integrity/version mismatch")
        if payload["strategy"] != self.strategy or payload.get("registry_key", self.strategy) != self.key:
            raise ValueError("Policy strategy mismatch")
        if self._source is not None and payload["source_policy_version"] != self._source["policy_version"]:
            raise ValueError("Registry source policy mismatch")
        ExecutionScenario(**payload["scenario"])
        policy_snapshot(payload["policy"])
        return payload

    def ensure(self, lifecycle, scenario, gates, regime_config, now):
        if self._source is not None and self.key != registry_key(self.strategy, lifecycle):
            raise ValueError("Registry source policy mismatch")
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            state = self.state(conn)
            if state:
                if state["source_policy_version"] != lifecycle.policy_version:
                    raise ValueError("Registry source policy mismatch")
                return state
            champion = self.add_policy(conn, "initial_champion", lifecycle, scenario, lifecycle.policy_version, now)
            conn.execute("INSERT INTO shadow_policy_state VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (self.key, lifecycle.policy_version, champion, None, None, "idle", 0,
                 now, encode(asdict(gates)), encode(asdict(regime_config)), now))
            state = self.state(conn)
            self.event(conn, state, "initialized", now, {"champion_id": champion})
            return state

    def change(self, conn, state, phase, champion, challenger, previous, now, kind, reason):
        def write_state():
            conn.execute("""UPDATE shadow_policy_state SET phase=?, champion_id=?, challenger_id=?,
                previous_id=?, epoch=epoch+1, phase_started_at_ms=?, updated_at_ms=?
                WHERE strategy=? AND epoch=?""",
                (phase, champion, challenger, previous, now, now, self.key, state["epoch"]))
            return self.state(conn)

        return publish_with_audit(write_state=write_state,
            append_event=lambda updated: self.event(conn, updated, kind, now,
                {"reason": reason, "before": state, "after_champion_id": champion,
                 "after_challenger_id": challenger}))

    def register(self, name, policy, now):
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            state = self.state(conn)
            baseline = self.policy(conn, state["champion_id"])
            overrides = dict(policy if isinstance(policy, dict) else vars(policy))
            # Lab candidates append a label to the source version. That label
            # must not disable the source engine's confirmation/exit rules.
            source = state["source_policy_version"]
            version = overrides.pop("policy_version", source)
            if version != source and not str(version).startswith(source + "__"):
                raise ValueError("Challenger source policy mismatch")
            candidate_policy = {**baseline["policy"], **overrides, "policy_version": source}
            candidate = self.add_policy(conn, name, candidate_policy, ExecutionScenario(**baseline["scenario"]),
                                        state["source_policy_version"], now)
            if candidate == state["challenger_id"]:
                return state
            if state["phase"] != "idle":
                raise ValueError("An experiment is already active; finish or rollback it first")
            if candidate == state["champion_id"]:
                raise ValueError("Challenger must differ from champion")
            return self.change(conn, state, "shadow", state["champion_id"], candidate, None,
                               now, "registered", name)

    def rollback(self, conn, state, now, reason):
        if state["phase"] == "idle":
            return state
        champion = state["previous_id"] if state["phase"] == "monitoring" else state["champion_id"]
        if not champion:
            raise ValueError("No rollback target")
        # Verify the target exists before moving the pointer. Its frozen
        # artifact remains available even after a process restart.
        def validate(target):
            if not conn.execute("SELECT 1 FROM shadow_policies WHERE policy_id=?", (target,)).fetchone():
                raise ValueError("Missing rollback artifact")

        return restore_target(champion, validate=validate,
            publish=lambda target: self.change(conn, state, "idle", target, None, None,
                                               now, "rollback", reason))
