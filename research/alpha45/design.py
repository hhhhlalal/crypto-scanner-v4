"""Draft Alpha.45 experiments on synthetic fixtures only. No live G0 or approval path."""

import hashlib
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Seed = Annotated[int, Field(ge=0, lt=2**32)]
Milli = Annotated[int, Field(ge=0)]
Policy = Literal["K2", "T1", "K3", "K9"]
Pair = Literal["K2_vs_A", "T1_vs_A", "K3_vs_A", "K9_vs_A", "K9_vs_K9_0"]
Cell = Literal[
    "N1",
    "N2",
    "N3",
    "N4",
    "N5",
    "N6",
    "N7",
    "N8",
    "N9",
    "N10",
    "P1",
    "P2",
    "P3",
    "P4",
    "P5",
    "M1",
    "M2",
]
MECHANISM = {
    "K2": "cost_or_tick",
    "T1": "identified_tradfi",
    "K3": "exit_management",
    "K9": "replace_pending",
}


class _Record(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, revalidate_instances="always"
    )


class SyntheticReview(_Record):
    """Only fabricated, final, blinded flags. Never import a PAPER receipt."""

    source: Literal["synthetic-review-example"]
    budget_days: int = Field(ge=30, le=60)
    day: int
    observed_days: int
    status: Literal["manual_design_review"]
    # Include a pair only when both action and funded differences were observed.
    base: tuple[Pair, ...]
    stress: tuple[Pair, ...]

    @model_validator(mode="after")
    def final(self):
        if self.day != self.budget_days or self.observed_days != (
            28 if self.day == 30 else self.day
        ):
            raise ValueError("Expected a final review of the precommitted window")
        for pairs in (self.base, self.stress):
            if tuple(sorted(set(pairs))) != pairs:
                raise ValueError("Use sorted unique pair IDs")
        return self


class Costs(_Record):
    common_milli: Milli
    A_extra_milli: Milli
    C_extra_milli: Milli
    B_extra_milli: Milli | None


class Design(_Record):
    """One synthetic candidate, daily economics in thousandths of a USDT."""

    candidate: Policy
    horizon_days: int = Field(ge=30)
    delta0_milli: Milli
    delta1_milli: Milli
    margin_B_milli: Milli | None
    daily_costs: Costs
    required: tuple[Cell, ...]
    exploratory: tuple[Cell, ...]
    calibration_seed: Seed
    verification_seed: Seed
    paths_per_cell: int = Field(gt=0, le=100_000)
    target_radius_ppm: int = Field(gt=0, lt=1_000_000)

    @model_validator(mode="after")
    def consistent(self):
        if self.delta1_milli <= self.delta0_milli:
            raise ValueError("Delta1 must exceed Delta0")
        if self.calibration_seed == self.verification_seed:
            raise ValueError("Separate calibration and verification")
        k9 = self.candidate == "K9"
        if any(
            (x is not None) != k9
            for x in (self.margin_B_milli, self.daily_costs.B_extra_milli)
        ):
            raise ValueError("Only K9 requires K9_0 margin and costs")
        cells = self.required + self.exploratory
        if len(set(cells)) != len(cells):
            raise ValueError("Duplicate or overlapping cells")
        minimum = {"N1", "N2", "N4", "P1"}
        if k9:
            minimum.add("N3")
        elif {"N3", "P3"}.intersection(cells):
            raise ValueError("K9 comparison cells require the second comparator")
        if not minimum.issubset(self.required):
            raise ValueError("Missing boundary or power example")
        return self


def _digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _sources():
    root = Path(__file__).resolve().parent
    return {
        p.name: hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        for p in sorted(root.glob("*.py"))
    }


def draft(review: SyntheticReview, design: Design, *, data: bytes, failed=()):
    """Describe a rehearsal. Prior failures are supplied by the caller, not authenticated."""
    review = SyntheticReview.model_validate(review)
    design = Design.model_validate(design)
    if type(data) is not bytes or not data:
        raise ValueError("Supply nonempty synthetic fixture bytes")
    if type(failed) is not tuple or len(failed) >= 2:
        raise ValueError("Stop after two failed designs on the same example")
    if failed:
        previous = Design.model_validate(failed[0])
        if previous.candidate != design.candidate:
            raise ValueError("Do not switch the candidate after a failure")
        if not set(previous.required).issubset(design.required):
            raise ValueError("Do not drop or demote required cells")
        if {previous.calibration_seed, previous.verification_seed} & {
            design.calibration_seed,
            design.verification_seed,
        }:
            raise ValueError("Do not reuse development streams across attempts")

    controls = ["A", "K9_0"] if design.candidate == "K9" else ["A"]
    pairs = {f"{design.candidate}_vs_{control}" for control in controls}
    if not pairs.issubset(set(review.base) & set(review.stress)):
        raise ValueError("Missing action and funded contrast in base or stress")

    inputs = {
        "version": "synthetic-alpha45-draft-v1",
        "review": review.model_dump(mode="json"),
        "design": design.model_dump(mode="json"),
        "mechanism": MECHANISM[design.candidate],
        "controls": controls,
        "scenarios": ["base", "stress"],
        "unit": "milli-USDT per UTC calendar day",
        "capital_milli": 100_000,
        "missing_day": "block",
        "inactive_day": "charge_daily_costs",
        "method": "development_diagnostics_only",
        "precision_evaluated": False,
        "targets": {
            "max_type1_pct": 5,
            "min_joint_power_pct": 80,
            "min_funded_settlements": 200,
            "min_settlement_days": 30,
            "max_drawdown_pct": 10,
            "max_cvar95_pct": 5,
        },
        "attempt": 1 + len(failed),
        "prior_design_sha256": _digest(previous.model_dump(mode="json"))
        if failed
        else None,
        "fixture_sha256": hashlib.sha256(data).hexdigest(),
        "source_sha256": _sources(),
    }
    return {
        "status": "synthetic_draft_only",
        "g1_locked": False,
        "g3_authorized": False,
        "auto_promote": False,
        "inputs": inputs,
        "draft_sha256": _digest(inputs),
    }


def example():
    """Toy numbers from the paired-day teaching example, never operational defaults."""
    pairs = ("K9_vs_A", "K9_vs_K9_0")
    review = SyntheticReview(
        source="synthetic-review-example",
        day=30,
        observed_days=28,
        budget_days=30,
        status="manual_design_review",
        base=pairs,
        stress=pairs,
    )
    design = Design(
        candidate="K9",
        horizon_days=84,
        delta0_milli=5,
        delta1_milli=15,
        margin_B_milli=0,
        daily_costs=Costs(
            common_milli=10, A_extra_milli=0, C_extra_milli=3, B_extra_milli=1
        ),
        required=("N1", "N2", "N3", "N4", "P1", "P2"),
        exploratory=("N6", "N7", "N8", "N9"),
        calibration_seed=450701,
        verification_seed=450702,
        paths_per_cell=2048,
        target_radius_ppm=10_000,
    )
    return review, design


if __name__ == "__main__":
    print(
        json.dumps(
            draft(*example(), data=b"toy paired example v1"), indent=2, sort_keys=True
        )
    )
