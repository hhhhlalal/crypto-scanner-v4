"""Offline Alpha.45 design rehearsals cannot authorize a research period."""

import hashlib
import json

import pytest

from research.alpha45.design import Design, SyntheticReview, draft, example


def test_repeatable_digest_binds_fixture_program_and_predeclared_settings(monkeypatch):
    review, spec = example()
    result = draft(review, spec, data=b"one")
    assert result == draft(review, spec, data=b"one")
    assert result["status"] == "synthetic_draft_only"
    assert not any(result[k] for k in ("g1_locked", "g3_authorized", "auto_promote"))
    terms = result["inputs"]
    assert terms["controls"] == ["A", "K9_0"]
    assert terms["source_sha256"]["design.py"]
    assert terms["targets"]["min_funded_settlements"] == 200
    canonical = json.dumps(terms, sort_keys=True, separators=(",", ":")).encode()
    key = result["draft_sha256"]
    assert key == hashlib.sha256(canonical).hexdigest()
    assert key != draft(review, spec, data=b"two")["draft_sha256"]
    changed = spec.model_copy(update={"target_radius_ppm": 5000})
    assert key != draft(review, changed, data=b"one")["draft_sha256"]
    monkeypatch.setattr(
        "research.alpha45.design._sources", lambda: {"design.py": "0" * 64}
    )
    assert key != draft(review, spec, data=b"one")["draft_sha256"]


@pytest.mark.parametrize(
    "change",
    [
        {"status": "descriptive_only"},
        {"status": "stop"},
        {"status": "continue_precommitted"},
        {"source": "paper-g0-v1"},
        {"budget_days": 45},
        {"day": 28},
        {"observed_days": 30},
        {"pnl": 1},
        {"raw_decisions": []},
        {"base": ("K9_vs_A",) * 2},
    ],
)
def test_reject_early_real_or_unblinded_examples(change):
    review, _ = example()
    with pytest.raises(ValueError):
        SyntheticReview.model_validate({**review.model_dump(), **change})


@pytest.mark.parametrize(
    "change",
    [
        {"candidate": "K9_0"},
        {"candidate": "A"},
        {"candidate": ["K2", "K9"]},
        {"horizon_days": 29},
        {"delta0_milli": -1},
        {"delta1_milli": 5},
        {"delta1_milli": 4},
        {"margin_B_milli": None},
        {"calibration_seed": 450702},
        {"verification_seed": True},
        {"target_radius_ppm": 0},
        {"paths_per_cell": 0},
        {"paths_per_cell": 1.5},
        {"required": ("N1", "N2", "N4", "P1")},
        {"exploratory": ("N2",)},
        {"auto_promote": True},
        {"method": "trial-v1"},
        {"daily_costs": {}},
    ],
)
def test_precommit_rejects_contradictions_even_on_unvalidated_copy(change):
    review, spec = example()
    with pytest.raises(ValueError):
        draft(review, spec.model_copy(update=change), data=b"x")


@pytest.mark.parametrize("arm", ["base", "stress"])
@pytest.mark.parametrize("missing", ["K9_vs_A", "K9_vs_K9_0"])
def test_k9_requires_both_controls_on_both_sides(arm, missing):
    review, spec = example()
    remaining = tuple(k for k in review.base if k != missing)
    with pytest.raises(ValueError, match="contrast"):
        draft(review.model_copy(update={arm: remaining}), spec, data=b"x")


@pytest.mark.parametrize("name", ["K2", "T1", "K3"])
def test_one_comparator_only_and_extended_budget(name):
    review, spec = example()
    pairs = (f"{name}_vs_A",)
    later = review.model_copy(
        update={
            "day": 45,
            "observed_days": 45,
            "budget_days": 45,
            "base": pairs,
            "stress": pairs,
        }
    )
    costs = spec.daily_costs.model_copy(update={"B_extra_milli": None})
    fields = {
        **spec.model_dump(),
        "candidate": name,
        "margin_B_milli": None,
        "daily_costs": costs,
        "required": ("N1", "N2", "N4", "P1"),
    }
    updated = Design.model_validate(fields)
    assert draft(later, updated, data=b"x")["inputs"]["controls"] == ["A"]
    with pytest.raises(ValueError):
        draft(later, spec.model_copy(update={"candidate": name}), data=b"x")


def test_attempt_budget_and_stream_reuse_even_when_renamed():
    review, first = example()
    second = first.model_copy(update={"calibration_seed": 7, "verification_seed": 8})
    item = draft(review, second, data=b"x", failed=(first,))
    assert item["inputs"]["attempt"] == 2
    assert item["inputs"]["prior_design_sha256"]
    with pytest.raises(ValueError, match="reuse"):
        draft(
            review,
            second.model_copy(update={"verification_seed": first.calibration_seed}),
            data=b"x",
            failed=(first,),
        )
    with pytest.raises(ValueError, match="two failed"):
        draft(review, second, data=b"renamed", failed=(first, second))
    with pytest.raises(ValueError, match="fixture"):
        draft(review, first, data=b"")


@pytest.mark.parametrize("demote", [False, True])
def test_required_cell_survives_failure(demote):
    review, first = example()
    second = first.model_copy(
        update={
            "calibration_seed": 7,
            "verification_seed": 8,
            "required": first.required[:-1],
            "exploratory": first.exploratory + (("P2",) if demote else ()),
        }
    )
    with pytest.raises(ValueError, match="drop or demote"):
        draft(review, second, data=b"x", failed=(first,))


@pytest.mark.parametrize("cell", ["N3", "P3"])
def test_k9_cells_need_second_comparator(cell):
    _, spec = example()
    with pytest.raises(ValueError, match="second comparator"):
        Design.model_validate(
            {
                **spec.model_dump(),
                "candidate": "K2",
                "margin_B_milli": None,
                "daily_costs": {**spec.daily_costs.model_dump(), "B_extra_milli": None},
                "required": ("N1", "N2", "N4", "P1"),
                "exploratory": (cell,),
            }
        )
