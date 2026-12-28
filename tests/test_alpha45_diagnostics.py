"""Independent checks for the development-only statistical counterexamples."""

import json
import math
from collections import Counter
from fractions import Fraction
from itertools import product

import numpy as np
import pytest

from research.alpha45 import diagnostics as d


@pytest.mark.parametrize("copy_pct", [0, 60])
def test_week_weights_include_previous_week(copy_pct):
    for last in (None, 0, 1):
        expected = Counter()
        for outcomes in product((0, 1), repeat=7):
            weight, previous = 1, last
            for loss in outcomes:
                # Either copy the previous result or draw independently.
                chance = 5 if loss else 95
                if previous is not None:
                    chance = (100 - copy_pct) * chance // 100 + copy_pct * (
                        previous == loss
                    )
                weight *= chance
                previous = loss
            expected[outcomes[-1], sum(outcomes)] += weight
        assert sum(expected.values()) == 100**7
        assert d._week(last, copy_pct) == expected


@pytest.mark.parametrize(
    "days,copy_pct,rejection,flat",
    [
        (84, 0, 0.059471450276, 0.013451959781),
        (84, 60, 0.122505633412, 0.177618373081),
        (175, 0, 0.020843790555, 0.000126366200),
        (175, 60, 0.086134218199, 0.028252753203),
    ],
)
def test_rare_includes_degenerate_paths(days, copy_pct, rejection, flat):
    r, f = d.rare_tail(days, copy_pct)
    assert float(r) == pytest.approx(rejection, abs=5e-13)
    assert float(f) == pytest.approx(flat, abs=5e-13)
    assert r + f <= 1


def test_block_statistic_rejects_only_strictly_positive_nonflat_tail():
    values = np.repeat([[1, 1], [-2, -1], [0, 1], [1, 2]], 7, axis=1)
    rejected, flat = d._test(values, 1.0)
    assert rejected.tolist() == [False, False, False, True]
    assert flat.tolist() == [True, False, False, False]


def test_count_only_ceiling_matches_binomial_complement():
    for days in (84, 175):
        failed_count = sum(
            math.comb(days, i) * 3**i * 2 ** (days - i) for i in range(67)
        )
        assert d.count_ceiling(days) == 1 - Fraction(failed_count, 5**days)
    assert d.count_ceiling(84) < Fraction(1, 10_000)
    assert d.count_ceiling(175) > Fraction(999, 1_000)


def test_paired_gates_keep_all_paths_and_same_draws_across_worlds():
    paths = 513  # Exercise a partial final batch.
    report = d.diagnostic_report(paths=paths)
    assert report["status"] == "synthetic_diagnostic_only"
    assert not report["g3_authorized"] and not report["auto_promote"]
    assert report["paths_per_cell"] == paths
    assert report["mc_family_size"] == 264
    radius = math.sqrt(math.log(2 * 264 / 0.05) / (2 * paths))
    assert report["simultaneous_radius_95"] == pytest.approx(radius)
    assert len(report["cells"]) == 36
    counts = {}
    for row in report["cells"]:
        n = row["counts"]
        assert all(0 <= count <= paths for count in n.values())
        if "joint_statistics" not in n:
            assert n["reject"] + n["inconclusive"] <= paths
            continue
        assert n["joint_with_counts"] <= n["joint_statistics"]
        assert n["joint_with_counts"] + n["insufficient_counts"] <= paths
        assert n["joint_statistics"] + n["any_inconclusive"] <= paths
        for scenario in ("base", "stress"):
            for kind in ("absolute", "vs_A", "vs_B"):
                assert n["joint_statistics"] <= n[f"{scenario}_{kind}"]
        key = row["phase"], row["days"]
        assert (
            counts.setdefault(key, n["insufficient_counts"]) == n["insufficient_counts"]
        )
    assert counts["verification", 84] > 0.99 * paths
    assert counts["verification", 175] < 0.01 * paths


def test_report_is_reproducible_and_phases_are_separate(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    report = d.diagnostic_report(paths=64)
    assert json.loads(json.dumps(report, allow_nan=False)) == d.diagnostic_report(
        paths=64
    )
    changed = d.diagnostic_report(paths=64, verification_seed=111)

    def phase(result, name):
        return [x for x in result["cells"] if x["phase"] == name]

    assert phase(report, "calibration") == phase(changed, "calibration")
    assert phase(report, "verification") != phase(changed, "verification")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"paths": 0},
        {"paths": 100_001},
        {"paths": True},
        {"paths": 1.0},
        {"calibration_seed": 1, "verification_seed": 1},
        {"calibration_seed": -1},
        {"verification_seed": 2**32},
        {"verification_seed": False},
    ],
)
def test_invalid_inputs_fail_before_sampling(kwargs):
    with pytest.raises(ValueError):
        d.diagnostic_report(**kwargs)


def test_only_published_synthetic_cases_are_accepted():
    with pytest.raises(ValueError):
        d.count_ceiling(0)
    with pytest.raises(ValueError):
        d.rare_tail(175.0, 0)
    with pytest.raises(ValueError):
        d.rare_tail(175, 50)


def test_stress_boundary_cannot_borrow_base_effect_and_all_null_is_paired():
    result = d.diagnostic_report(paths=1000)
    assert not result["illustrative_precision"]["enough_paths"]
    target = result["illustrative_precision"]["paths_required_per_cell"]
    assert target - 1 < math.log(2 * result["mc_family_size"] / 0.05) / 0.0002 <= target
    truth = result["paired_expectations_usdt_per_day"]
    assert truth["stress_A_null"]["base"] == truth["alternative"]["base"]
    assert truth["stress_A_null"]["stress"] == truth["A_margin_null"]["stress"]
    for scenario in ("base", "stress"):
        assert truth["all_null"][scenario] == result["paired_margins_usdt_per_day"]
    for phase in ("calibration", "verification"):
        for days in (84, 175):
            cells = {
                r["model"]: r["counts"]
                for r in result["cells"]
                if r["days"] == days and r["phase"] == phase
            }
            mixed = cells["stress_A_null"]
            for name in ("absolute", "vs_A", "vs_B"):
                assert mixed["base_" + name] == cells["alternative"]["base_" + name]
                assert (
                    mixed["stress_" + name] == cells["A_margin_null"]["stress_" + name]
                )
