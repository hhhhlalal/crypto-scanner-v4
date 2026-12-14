"""Synthetic model round trips for supported sklearn and XGBoost versions."""
import json
import warnings

import numpy as np
import pytest

from learning.trainer import AdaptiveTrainer


def test_logistic_calibration_keeps_unit_regularization():
    from sklearn.linear_model import LogisticRegression

    raw = np.array([[.2, .3], [.4, .7], [.5, .3], [.8, .9], [.6, .4]])
    labels = np.array([0, 1, 1, 1, 0])
    weights = np.array([1., .3, .9, .2, 1.])
    with warnings.catch_warnings():
        warnings.simplefilter("error", FutureWarning)
        coef, intercept = AdaptiveTrainer._fit_calibration(LogisticRegression, raw, labels, weights)
    # Use the explicit unit penalty supported by the installed sklearn.
    unit = {"alpha": 1.0} if "alpha" in LogisticRegression().get_params() else {"C": 1.0}
    reference = LogisticRegression(solver="lbfgs", random_state=42, **unit)
    reference.fit(np.log(raw / (1 - raw)), labels, sample_weight=weights)
    np.testing.assert_array_equal(coef, reference.coef_[0])
    assert intercept == reference.intercept_[0]


@pytest.mark.parametrize("existing_format", ["json", "ubj"])
def test_sidecar_retains_extension_and_loads_existing_serializations(tmp_path, existing_format):
    import lightgbm as lgb
    import xgboost as xgb
    from learning.feature_schema import MODEL_FEATURE_ORDER
    from scoring.ml_predictor import MLTrendPredictor

    data = np.random.default_rng(11).normal(size=(50, len(MODEL_FEATURE_ORDER)))
    labels = (data[:, 0] > 0).astype(int)
    matrix = xgb.DMatrix(data, label=labels, nthread=1)
    head = xgb.train({"objective": "binary:logistic", "nthread": 1}, matrix, num_boost_round=3)
    base = lgb.train({"objective": "binary", "verbosity": -1, "num_threads": 1},
                     lgb.Dataset(data, label=labels), num_boost_round=3)
    model_path = tmp_path / "model.txt"
    sidecar = tmp_path / "model.txt.xgb"
    metadata = dict(feature_order=list(MODEL_FEATURE_ORDER), model_role="direction_probability",
                    calibration={"coef": [.5, .5], "intercept": 0.})
    (tmp_path / "model.txt.meta.json").write_text(json.dumps(metadata), encoding="utf-8")
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always", UserWarning)
        AdaptiveTrainer.EnsembleBooster(base, head).save_model(str(model_path))
        assert sidecar.read_bytes() == head.save_raw(raw_format="ubj")
        previous = head.save_raw(raw_format=existing_format)
        sidecar.write_bytes(previous)
        predictor = MLTrendPredictor(str(model_path))
        assert predictor.is_ready
        np.testing.assert_array_equal(predictor.model.predict(data)[:, 1], head.predict(matrix))
        assert sidecar.read_bytes() == previous
    assert not [str(w.message) for w in recorded if "file format" in str(w.message)
                or "UBJSON" in str(w.message)]
