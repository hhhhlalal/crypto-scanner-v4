"""The only G0 export format. No free text, individual decisions or monetary fields."""

from .journal import DAY
from .opportunities import FIELDS, PAIRS

SCENARIOS = ("base", "stress")
COMPARISONS = tuple(f"{name}_vs_{control}" for name, control in PAIRS)
QUALITY = (
    "in_scope_total",
    "eligible",
    "immature",
    "verified",
    "unverified",
    "mature_missing_label",
    "late_bars",
    "unknown_class",
    "blocked_attempts",
    "wave_batches",
)
ISSUES = frozenset(
    (
        "missing_recorded_intervals",
        "invalid_snapshots",
        "invalid_blocked",
        "mismatched_decisions",
        "unverified",
        "missing_class_snapshots",
        "missing_days",
        "missing_observation_days",
        "observation_losses",
        "different_source",
        "incomplete_observations",
        "ledger_or_funding",
        "source_ledger",
        "baseline_mismatch",
        "book_integrity",
        "unverified_funding",
        "blocked_equity",
        "missing_contract_size",
        "missing_marks",
        "missing_blocker",
        "missing_path",
        "late_bars",
        "late_exit_bars",
        "invalid_snapshot",
        "unverified_expiry",
    )
)


def counts(row, fields):
    if any(type(row[k]) is not int or row[k] < 0 for k in fields):
        raise ValueError("Invalid G0 counts")
    return {k: row[k] for k in fields}


def pair(data, days):
    if [row["day"] for row in data["daily"]] != list(days):
        raise ValueError("Incomplete UTC calendar")
    rows = []
    for day, row in zip(days, data["daily"]):
        c = counts(row, FIELDS)
        if (
            c["opportunities"] != c["registered"] + c["blocked"]
            or c["opportunities"] != c["comparable"] + c["unverified"]
            or max(c.values()) > c["opportunities"]
            or c["control_funded"] != c["both_funded"] + c["lost_funding"]
            or c["candidate_funded"] != c["both_funded"] + c["gained_funding"]
        ):
            raise ValueError("Inconsistent opportunity accounting")
        rows.append({"day": day, **c})
    totals = counts(data["totals"], FIELDS)
    if any(totals[k] != sum(r[k] for r in rows) for k in FIELDS):
        raise ValueError("Inconsistent daily totals")
    return {"totals": totals, "daily": rows}


def blinded(data, start, day):
    days = range(start // DAY, start // DAY + day)
    result = {}
    cohort = None
    for label in SCENARIOS:
        raw = data["scenarios"][label]
        issues = sorted(
            {k if k in ISSUES else "invalid_evidence" for k in raw["issues"]}
        )
        registration = counts(raw["registration"], QUALITY)
        if (
            registration["in_scope_total"]
            != registration["eligible"] + registration["immature"]
            or registration["eligible"]
            != registration["verified"] + registration["unverified"]
        ):
            raise ValueError("Inconsistent registration counts")
        result[label] = {"issues": issues, "registration": registration}
        pairs = {}
        for name in COMPARISONS:
            item = pair(raw["pairs"][name], days)
            population = [(r["registered"], r["blocked"]) for r in item["daily"]]
            if cohort is not None and population != cohort:
                raise ValueError("Different daily cohorts")
            cohort = population
            pairs[name] = item
        if day != 14:
            result[label]["pairs"] = pairs
    if result["base"]["registration"] != result["stress"]["registration"]:
        raise ValueError("Different registration counts")
    status = "quality_only" if day == 14 else "observation"
    if any(row["issues"] for row in result.values()):
        status = "stop"
    return {"status": status, "scenarios": result}


def feasibility(scenarios, final):
    """A funded difference permits discussion only. K9_0 is a benchmark."""
    flags = {}
    for name in COMPARISONS:
        flags[name] = {}
        for label in SCENARIOS:
            c = scenarios[label]["pairs"][name]["totals"]
            flags[name][label] = {
                "action": bool(c["changed_action"]),
                "funded_difference": any(
                    c[k]
                    for k in (
                        "lost_funding",
                        "gained_funding",
                        "resized",
                        "changed_management",
                        "changed_exit",
                    )
                ),
            }

    def contrast(name):
        return all(x["action"] and x["funded_difference"] for x in flags[name].values())

    visible = any(contrast(k) for k in ("K2_vs_A", "T1_vs_A", "K3_vs_A")) or (
        contrast("K9_vs_K9_0") and contrast("K9_vs_A")
    )
    if not visible:
        status = "descriptive_only"
    else:
        status = "manual_design_review" if final else "continue_precommitted"
    return {"status": status, "diagnostics": flags}
