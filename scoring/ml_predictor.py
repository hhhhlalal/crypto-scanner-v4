import json
import os
from pathlib import Path
from typing import Dict, Optional
import numpy as np
from utils.logger import get_logger
from market.technical import TAResult
from scoring.protocols import MLPredictorProtocol
from learning.feature_schema import MODEL_FEATURE_ORDER, schema_metadata, validate_schema, model_matrix, finite_feature
from learning.features.session import get_session_features
from learning.regime import classify_regime
try:
    import lightgbm as lgb
    import xgboost as xgb
    _ML_AVAILABLE = True
except ImportError:
    _ML_AVAILABLE = False

log = get_logger('ml_predictor')

def _clip(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def build_ml_features(ta_result: TAResult) -> Dict[str, float]:
    """Tạo vector feature causal, scale được giữa coin giá lớn và nhỏ."""
    tf1h = ta_result.per_tf.get("1h")
    close = tf1h.close if tf1h and tf1h.close else 0.0
    atr = tf1h.atr if tf1h else 0.0
    
    # VP Features
    vp = tf1h.volume_profile if tf1h else None
    distance_to_poc_atr = 0.0
    position_in_value_area = 0.5
    hvn_density = 0.0
    if vp and atr > 0:
        distance_to_poc_atr = (close - vp.poc_price) / atr
        if vp.value_area_high > vp.value_area_low:
            position_in_value_area = _clip((close - vp.value_area_low) / (vp.value_area_high - vp.value_area_low), 0.0, 1.0)
        hvn_density = float(sum(1 for hvn in vp.hvn_levels if abs(hvn - close) <= atr))

    # Session Features
    session_feats = get_session_features(ta_result.as_of_ms)
    
    # Base Features for Regime
    base_features = {
        "trend_score": float(ta_result.trend_score),
        "adx_1h": float(tf1h.adx if tf1h else 0.0),
        "bb_bandwidth_pctile_1h": float(tf1h.bb_bandwidth_pctile if tf1h else 50.0),
    }
    regime = classify_regime(base_features)
    trend_regime_map = {"TREND_UP": 1, "TREND_DOWN": -1, "RANGE": 0, "TRANSITION": 0, "UNKNOWN": 0}
    vol_regime_map = {"HIGH_VOL": 1, "LOW_VOL": -1, "NORMAL_VOL": 0, "UNKNOWN_VOL": 0}
    
    features = {
        "trend_score": float(ta_result.trend_score),
        "volume_score": float(ta_result.volume_score),
        "rsi_1h": float(tf1h.rsi if tf1h else 50.0),
        "macd_hist_pct_1h": float(tf1h.macd_hist / close * 100.0 if close else 0.0),
        "bb_bandwidth_1h": float(tf1h.bb_bandwidth if tf1h else 0.0),
        "bb_bandwidth_pctile_1h": float(tf1h.bb_bandwidth_pctile if tf1h else 50.0),
        "atr_pct_1h": float(atr / close * 100.0 if close else 0.0),
        "adx_1h": float(tf1h.adx if tf1h else 0.0),
        "relative_volume": float(ta_result.relative_volume),
        "volume_delta_ratio": float(ta_result.volume_delta_ratio),
        "buy_pressure_pct": float(ta_result.buy_pressure_pct),
        "large_trade_ratio": None,  # Direction snapshot: unavailable; setup enrichment is separate
        "taker_imbalance_ratio": None,  # Direction snapshot: unavailable; setup enrichment is separate
        "cumulative_volume_delta_1h": None,  # Direction snapshot: unavailable; setup enrichment is separate
        "confluence_ratio": float(
            ta_result.legacy_confluence_ratio
            if ta_result.legacy_confluence_ratio is not None
            else ta_result.confluence_ratio
        ),
        "short_medium_spread": float(ta_result.short_term_score - ta_result.medium_term_score),
        
        # New features
        "tf_divergence_score": float(ta_result.tf_divergence_score),
        "tf_trend_alignment": float(ta_result.tf_trend_alignment),
        "distance_to_poc_atr": float(distance_to_poc_atr),
        "position_in_value_area": float(position_in_value_area),
        "hvn_density": float(hvn_density),
        "session_id": float(session_feats["session_id"]),
        "session_hour_sin": float(session_feats["session_hour_sin"]),
        "session_hour_cos": float(session_feats["session_hour_cos"]),
        "trend_regime_encoded": float(trend_regime_map.get(regime.trend_regime, 0)),
        "volatility_regime_encoded": float(vol_regime_map.get(regime.volatility_regime, 0)),
        "interaction_rsi_adx": float(tf1h.rsi if tf1h else 50.0) * float(tf1h.adx if tf1h else 0.0),
        "interaction_vol_trend": float(ta_result.volume_delta_ratio) * float(ta_result.trend_score),
    }
    if tf1h is None:
        for name in ('rsi_1h', 'macd_hist_pct_1h', 'bb_bandwidth_1h', 'bb_bandwidth_pctile_1h',
                     'atr_pct_1h', 'adx_1h', 'interaction_rsi_adx'):
            features[name] = None
    if not vp or atr <= 0:
        for name in ('distance_to_poc_atr', 'position_in_value_area', 'hvn_density'):
            features[name] = None
    if regime.trend_regime == 'UNKNOWN':
        features['trend_regime_encoded'] = None
    if regime.volatility_regime == 'UNKNOWN_VOL':
        features['volatility_regime_encoded'] = None
    return {name: finite_feature(value) for name, value in features.items()}



def _active_model_path() -> str:
    from config import LEARNING

    return LEARNING.active_model_path


class MLTrendPredictor:
    """
    Wrapper LightGBM tùy chọn để nâng cấp scoring rule-based thành có học máy.

    Cách dùng ML thực tế:
      1. Thu thập dữ liệu lịch sử: với mỗi (symbol, thời điểm t), tính các
         feature giống FEATURE_ORDER bên dưới, gán nhãn y=1 nếu giá đóng
         cửa sau N nến tăng > ngưỡng (vd +2%), y=0 nếu không.
      2. Gọi MLTrendPredictor.train(X, y) để huấn luyện & lưu model.
      3. Ở lần chạy live tiếp theo, MLTrendPredictor.load() (tự động khi
         khởi tạo nếu file model tồn tại) sẽ dùng model đó để predict_proba().

    Nếu KHÔNG có lightgbm cài đặt, hoặc chưa có file model đã train,
    is_ready = False -> MultiFactorScorer tự động bỏ qua phần ML và chỉ
    dùng Total_Score rule-based (hệ thống vẫn chạy đầy đủ chức năng).
    """

    LEGACY_FEATURE_ORDER = [
        "trend_score",
        "volume_score",
        "derivatives_score",
        "sentiment_score",
        "rsi_1h",
        "macd_hist_1h",
        "bb_bandwidth_pctile_1h",
        "atr_pct_1h",
    ]
    FEATURE_ORDER = list(MODEL_FEATURE_ORDER)

    def __init__(
        self,
        model_path: Optional[str] = None,
        expected_strategy_version: Optional[str] = None,
    ):
        # None dùng LEARNING_ACTIVE_MODEL_PATH; chuỗi rỗng nghĩa là không nạp model.
        self.model_path = _active_model_path() if model_path is None else model_path
        self.expected_strategy_version = expected_strategy_version
        self.model = None
        self.metadata = {}
        self.feature_order = list(self.FEATURE_ORDER)
        self.calibration_coef = 1.0
        self.calibration_intercept = 0.0
        self.reload()

    def reload(self) -> bool:
        """Nạp lại active model sau khi learning pipeline thăng hạng candidate."""
        self.model = None
        self.metadata = {}
        self.feature_order = list(self.FEATURE_ORDER)
        self.calibration_coef = 1.0
        self.calibration_intercept = 0.0
        if not _ML_AVAILABLE:
            log.debug("Thư viện lightgbm/xgboost chưa cài đặt -> chỉ dùng rule-based scoring")
            return False
        if not self.model_path or not os.path.exists(self.model_path):
            return False
        try:
            class EnsemblePredictor:
                def __init__(self, lgb_model, xgb_model):
                    self.lgb = lgb_model
                    self.xgb = xgb_model
                def predict(self, x):
                    p1 = self.lgb.predict(x)
                    p2 = self.xgb.predict(xgb.DMatrix(x))
                    return np.column_stack((p1, p2))
            
            lgb_model = lgb.Booster(model_file=self.model_path)
            xgb_model = xgb.Booster()
            xgb_path = self.model_path + ".xgb"
            if os.path.exists(xgb_path):
                xgb_model.load_model(bytearray(Path(xgb_path).read_bytes()))
                model = EnsemblePredictor(lgb_model, xgb_model)
            else:
                model = lgb_model
            meta_path = f"{self.model_path}.meta.json"
            if os.path.exists(meta_path):
                with open(meta_path, "r", encoding="utf-8") as handle:
                    metadata = json.load(handle)
                validate_schema(metadata)
                self.metadata = metadata
                model_strategy = metadata.get("strategy_version")
                model_role = metadata.get("model_role")
                if model_role not in (None, "direction_probability"):
                    raise ValueError(
                        f"model_role={model_role!r} không phải model dự đoán hướng"
                    )
                if (
                    self.expected_strategy_version
                    and model_strategy
                    and model_strategy != self.expected_strategy_version
                ):
                    raise ValueError(
                        f"strategy_version model={model_strategy!r} không khớp "
                        f"scanner={self.expected_strategy_version!r}"
                    )
                self.feature_order = list(metadata.get("feature_order") or self.FEATURE_ORDER)
                calibration = metadata.get("calibration") or {}
                
                # Check if coef is a list (for Ensemble stacking) or a float
                coef_val = calibration.get("coef", 1.0)
                if isinstance(coef_val, list):
                    self.calibration_coef = coef_val
                else:
                    self.calibration_coef = float(coef_val)
                    
                self.calibration_intercept = float(calibration.get("intercept", 0.0))
            elif hasattr(model, "num_feature") and model.num_feature() == len(self.LEGACY_FEATURE_ORDER):
                self.feature_order = list(self.LEGACY_FEATURE_ORDER)

            num_feat = model.num_feature() if hasattr(model, "num_feature") else model.lgb.num_feature()
            if num_feat != len(self.feature_order):
                raise ValueError(
                    f"model có {num_feat} features nhưng metadata khai báo "
                    f"{len(self.feature_order)}"
                )
            heads = 2 if hasattr(model, "lgb") else 1
            coefficients = np.atleast_1d(np.asarray(self.calibration_coef, dtype=float))
            if (coefficients.shape != (heads,) or not np.isfinite(coefficients).all()
                    or not np.isfinite(self.calibration_intercept)):
                raise ValueError("Calibration does not match model heads")
            self.model = model
            log.info(f"Đã tải model LightGBM từ {self.model_path}")
            return True
        except Exception as e:
            log.warning(f"Không thể tải model LightGBM: {e}")
            self.model = None
            return False

    @property
    def is_ready(self) -> bool:
        return self.model is not None

    def predict_proba(self, features: Dict[str, float]) -> Optional[float]:
        """Trả về P(bullish) trong [0, 1], hoặc None nếu model chưa sẵn sàng."""
        if not self.is_ready:
            return None
        try:
            x = model_matrix([[finite_feature(features.get(f)) for f in self.feature_order]], self.metadata)
            proba = self.model.predict(x)
            
            # Handle Ensemble (2D probability) or LightGBM only (1D scalar probability)
            raw = np.clip(proba[0], 1e-7, 1 - 1e-7)
            logit = np.log(raw / (1.0 - raw))
            
            if isinstance(self.calibration_coef, list):
                calib = np.dot(logit, self.calibration_coef) + self.calibration_intercept
            else:
                calib = self.calibration_coef * logit + self.calibration_intercept
                
            calibrated = 1.0 / (1.0 + np.exp(-calib))
            return float(calibrated)
        except Exception as e:
            log.warning(f"Suy luận ML thất bại: {e}")
            return None

    @staticmethod
    def train(
        X: np.ndarray,
        y: np.ndarray,
        save_path: Optional[str] = None,
        params: Optional[Dict] = None,
    ):
        """
        Huấn luyện offline. X phải có các cột ĐÚNG THỨ TỰ FEATURE_ORDER.
        y là nhãn nhị phân (1 = giá tăng sau N nến, 0 = ngược lại).
        Đây là tiện ích chạy TÁCH BIỆT khỏi scanner live — dùng dữ liệu
        lịch sử tự thu thập & tự gán nhãn của bạn.
        """
        if save_path is None:
            save_path = _active_model_path()
        if not _ML_AVAILABLE:
            raise ImportError("Chưa cài lightgbm: pip install lightgbm")

        default_params = {
            "objective": "binary",
            "metric": "auc",
            "learning_rate": 0.05,
            "num_leaves": 31,
            "min_data_in_leaf": 20,
            "verbose": -1,
        }
        params = params or default_params
        train_set = lgb.Dataset(X, label=y)
        booster = lgb.train(params, train_set, num_boost_round=200)

        os.makedirs(os.path.dirname(save_path) or ".", exist_ok=True)
        booster.save_model(save_path)
        with open(f"{save_path}.meta.json", "w", encoding="utf-8") as handle:
            json.dump(schema_metadata(), handle, indent=2)
        log.info(f"Đã huấn luyện & lưu model tại {save_path}")
        return booster


# =============================================================================
