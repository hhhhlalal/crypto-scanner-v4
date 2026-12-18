"""One-way research shutdown. Decisions only observe evidence already available."""

from collections import Counter, deque

from learning.wave.optimizer.entry import anchors


class Guard:
    WINDOW = 50
    MIN_FILLS = 20
    LOSS_STREAK = 5
    MIN_DELTA = -0.15

    def __init__(self):
        self.recent = deque(maxlen=self.WINDOW)
        self.streak = 0
        self.trip = None
        self.settings = None
        self.blocked = Counter()
        self.observations = 0

    def block(self, row):
        ctx, _ = anchors(row)
        blocks = ctx.get("shadow_blocks")
        settings = ctx.get("settings_sha256")
        reason = None
        if not isinstance(blocks, list) or not settings:
            reason = "missing_health"
        elif blocks:
            reason = "health_" + str(blocks[0])
        elif ctx.get("ledger_ok") is not True or ctx.get("pending_gap") is not False:
            reason = "unverified_ledger_or_gap"
        elif self.settings is not None and settings != self.settings:
            reason = "settings_changed"
        else:
            self.settings = settings
        if reason:
            self.blocked[reason] += 1
        return reason

    def observe(self, at, path, base):
        if self.trip or path is None or path["plan_status"] == "UNKNOWN":
            return
        filled = path["fill_time_ms"] is not None
        net = path["net_r"]
        if filled:
            self.streak = self.streak + 1 if net < 0 else 0
        self.recent.append((filled, net, net - base["net_r"]))
        self.observations += 1
        reason = None
        if self.streak >= self.LOSS_STREAK:
            reason = "loss_streak"
        elif len(self.recent) == self.WINDOW:
            fills = sum(obs[0] for obs in self.recent)
            if sum(obs[2] for obs in self.recent) / self.WINDOW <= self.MIN_DELTA:
                reason = "lagging_E0"
            elif fills >= self.MIN_FILLS and sum(obs[1] for obs in self.recent) <= 0:
                reason = "nonpositive_net"
        if reason:
            self.trip = {"known_at_ms": at, "reason": reason, "observations": self.observations}

    def report(self):
        return {
            "paused": self.trip is not None,
            "trip": self.trip,
            "blocked": dict(self.blocked),
            "observations": self.observations,
            "settings_sha256": self.settings,
            "thresholds": {
                "window": self.WINDOW,
                "min_fills": self.MIN_FILLS,
                "losses": self.LOSS_STREAK,
                "delta_r_per_setup": self.MIN_DELTA,
            },
        }


def integrity(coverage, report):
    # Final audit never alters earlier decisions, even for a failed source reconciliation.
    reasons = []
    if coverage["source_ledger"]["status"] != "ok":
        reasons.append("source_ledger_unverified")
    if report["parity"].get("cash", {}).get("status") == "different":
        reasons.append("cash_parity")
    if report["parity"]["discrepancies"]:
        reasons.append("E0_discrepancy")
    for name in ("baseline_book", "book"):
        book = report[name]
        if report["paired_setups"] and (not book.get("reconciled") or book["status"] != "shadow"):
            reasons.append(name + "_unverified")
    return reasons
