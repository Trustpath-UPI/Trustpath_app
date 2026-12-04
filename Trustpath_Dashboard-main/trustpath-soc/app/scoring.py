from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import numpy as np

from app.config import settings
from app.features import FEATURE_FAMILY_MAP, FEATURE_NAMES
from app.schemas import ReasonItem


REASON_CATALOG: Dict[str, Tuple[str, str]] = {
    "c4_screen_share_active": ("CTX_CALL_SCREENSHARE", "reason.ctx_call_screenshare"),
    "c1_on_call_unsaved": ("CTX_ON_CALL_UNSAVED", "reason.ctx_on_call_unsaved"),
    "c2_call_ended_secs_ago": ("CTX_RECENT_UNSAVED_CALL", "reason.ctx_recent_call"),
    "c5_remote_access_app": ("CTX_REMOTE_ACCESS", "reason.ctx_remote_access"),
    "i2_authority_to_personal": ("INT_AUTHORITY_TO_PERSONAL", "reason.int_authority_personal"),
    "i3_calm_answer": ("INT_COACHED_CALL", "reason.int_coached_call"),
    "i4_outbreak_similarity": ("INT_OUTBREAK_MATCH", "reason.int_outbreak_match"),
    "g3_passthrough_ratio": ("GRP_PASSTHROUGH", "reason.grp_passthrough"),
    "g2_fan_in_24h": ("GRP_HIGH_FAN_IN", "reason.grp_high_fan_in"),
    "g4_community_mule_density": ("GRP_MULE_COMMUNITY", "reason.grp_mule_community"),
    "g5_shared_device_count": ("GRP_SHARED_DEVICE", "reason.grp_shared_device"),
    "g7_fri_level": ("GRP_DOT_FRI", "reason.grp_dot_fri"),
    "b6_liquidation_recent_mins": ("BEH_LIQUIDATION_RECENT", "reason.beh_liquidation_recent"),
    "b1_amt_robust_z": ("BEH_AMOUNT_ANOMALY", "reason.beh_amount_anomaly"),
    "b4_value_24h_ratio": ("BEH_DAILY_OUTFLOW_SPIKE", "reason.beh_daily_outflow"),
    "b7_iforest_score": ("BEH_IFOREST_ANOMALY", "reason.beh_iforest"),
}


@dataclass
class Thresholds:
    t_mod: int = 30
    t_high: int = 60
    t_crit: int = 80


def _tier_cost(y: int, amount: float, tier: str) -> float:
    loss_map = {"low": 1.00, "moderate": 0.80, "high": 0.40, "critical": 0.05}
    friction_map = {"low": 0.0, "moderate": 2.0, "high": 15.0, "critical": 60.0 + 0.5 * 180.0}
    if y == 1:
        return amount * loss_map[tier]
    return friction_map[tier]


def optimize_thresholds(
    scores: np.ndarray,
    y_true: np.ndarray,
    amounts: np.ndarray,
) -> Thresholds:
    """
    Step 4: Grid-search t_mod (20-45), t_high (50-75), t_crit (70-95)
    minimising expected cost subject to false-hold rate <= 0.5% on genuine >= INR 10,000.
    """
    best_t = Thresholds()
    best_cost = float("inf")

    genuine_high_mask = (y_true == 0) & (amounts >= 10000.0)
    n_genuine_high = int(np.sum(genuine_high_mask))

    for t_crit in range(70, 96, 1):
        if n_genuine_high > 0:
            false_hold_rate = float(np.sum((scores >= t_crit) & genuine_high_mask)) / n_genuine_high
            if false_hold_rate > 0.005:
                continue
        for t_high in range(50, min(76, t_crit), 1):
            for t_mod in range(20, min(46, t_high), 1):
                cost = 0.0
                for s, y, amt in zip(scores, y_true, amounts):
                    if s >= t_crit:
                        tier = "critical"
                    elif s >= t_high:
                        tier = "high"
                    elif s >= t_mod:
                        tier = "moderate"
                    else:
                        tier = "low"
                    cost += _tier_cost(int(y), float(amt), tier)
                if cost < best_cost:
                    best_cost = cost
                    best_t = Thresholds(t_mod=t_mod, t_high=t_high, t_crit=t_crit)
    return best_t


class ScoringEngine:
    """
    Hybrid scoring engine:
    - Primary mode: loads trained IsolationForest, XGBClassifier, IsotonicRegression,
      and shap.TreeExplainer from MODEL_DIR.
    - Fallback mode (when models aren't trained yet or optional ML libs absent):
      uses calibrated log-odds additive model matching the 4 evidence families.
    """

    def __init__(self, model_dir: Optional[str] = None) -> None:
        self.model_dir = Path(model_dir or settings.model_dir)
        self.iforest: Any = None
        self.xgb_model: Any = None
        self.calibrator: Any = None
        self.explainer: Any = None
        self.thresholds = Thresholds()
        self.loaded_ml = False
        self._try_load()

    def _try_load(self) -> None:
        thresh_path = self.model_dir / "thresholds.json"
        if thresh_path.exists():
            data = json.loads(thresh_path.read_text(encoding="utf-8"))
            self.thresholds = Thresholds(
                t_mod=int(data.get("t_mod", 30)),
                t_high=int(data.get("t_high", 60)),
                t_crit=int(data.get("t_crit", 80)),
            )
        try:
            import pickle
            import shap

            iforest_p = self.model_dir / "iforest.pkl"
            xgb_p = self.model_dir / "xgb_model.pkl"
            cal_p = self.model_dir / "calibrator.pkl"
            if iforest_p.exists() and xgb_p.exists() and cal_p.exists():
                with open(iforest_p, "rb") as f:
                    self.iforest = pickle.load(f)
                with open(xgb_p, "rb") as f:
                    self.xgb_model = pickle.load(f)
                with open(cal_p, "rb") as f:
                    self.calibrator = pickle.load(f)
                self.explainer = shap.TreeExplainer(self.xgb_model)
                self.loaded_ml = True
        except Exception:
            self.loaded_ml = False

    def score_iforest(self, b1_b6: Dict[str, float]) -> float:
        vals = np.array(
            [
                b1_b6["b1_amt_robust_z"],
                b1_b6["b2_first_time_payee"],
                b1_b6["b3_velocity_1h"],
                b1_b6["b4_value_24h_ratio"],
                b1_b6["b5_hour_rarity"],
                0.0 if math.isnan(b1_b6["b6_liquidation_recent_mins"]) else b1_b6["b6_liquidation_recent_mins"],
            ],
            dtype=np.float32,
        ).reshape(1, -1)
        if self.iforest is not None:
            # decision_function: higher = more normal; invert to [0, 1] anomaly score
            raw = float(-self.iforest.decision_function(vals)[0])
            return float(1.0 / (1.0 + math.exp(-3.0 * raw)))
        z = max(0.0, float(b1_b6["b1_amt_robust_z"])) * 0.12 + max(0.0, float(b1_b6["b4_value_24h_ratio"]) - 1.0) * 0.08
        if not math.isnan(b1_b6["b6_liquidation_recent_mins"]) and b1_b6["b6_liquidation_recent_mins"] <= 120:
            z += 0.45
        return float(min(1.0, 1.0 / (1.0 + math.exp(-(z - 0.5)))))

    def _fallback_logodds(self, feat_dict: Dict[str, float]) -> Dict[str, float]:
        """Deterministic per-feature log-odds contributions when trained XGBoost is absent."""
        phi: Dict[str, float] = {name: 0.0 for name in FEATURE_NAMES}

        # Behaviour
        b1 = feat_dict["b1_amt_robust_z"]
        if b1 > 1.5:
            phi["b1_amt_robust_z"] = min(1.2, 0.14 * (b1 - 1.0))
        if feat_dict["b2_first_time_payee"] > 0.5:
            phi["b2_first_time_payee"] = 0.25
        if feat_dict["b3_velocity_1h"] >= 3:
            phi["b3_velocity_1h"] = min(0.9, 0.2 * feat_dict["b3_velocity_1h"])
        if feat_dict["b4_value_24h_ratio"] > 3.0:
            phi["b4_value_24h_ratio"] = min(1.1, 0.12 * (feat_dict["b4_value_24h_ratio"] - 2.0))
        b6 = feat_dict["b6_liquidation_recent_mins"]
        if not math.isnan(b6) and b6 <= 120:
            phi["b6_liquidation_recent_mins"] = 1.05
        if feat_dict["b7_iforest_score"] > 0.65:
            phi["b7_iforest_score"] = 0.45

        # Context
        c1 = feat_dict["c1_on_call_unsaved"]
        c2 = feat_dict["c2_call_ended_secs_ago"]
        c4 = feat_dict["c4_screen_share_active"]
        c5 = feat_dict["c5_remote_access_app"]
        if not math.isnan(c1) and c1 > 0.5:
            phi["c1_on_call_unsaved"] = 0.85
        elif not math.isnan(c2) and c2 <= 300:
            phi["c2_call_ended_secs_ago"] = 0.75
        if not math.isnan(c4) and c4 > 0.5:
            phi["c4_screen_share_active"] = 1.25
        if not math.isnan(c5) and c5 > 0.5:
            phi["c5_remote_access_app"] = 1.35

        # Payee graph
        if feat_dict["g1_payee_age_days"] < 30:
            phi["g1_payee_age_days"] = 0.45
        if feat_dict["g2_fan_in_24h"] >= 5:
            phi["g2_fan_in_24h"] = min(1.2, 0.08 * feat_dict["g2_fan_in_24h"])
        if feat_dict["g3_passthrough_ratio"] >= 0.4:
            phi["g3_passthrough_ratio"] = 1.12 * feat_dict["g3_passthrough_ratio"]
        if feat_dict["g4_community_mule_density"] >= 0.2:
            phi["g4_community_mule_density"] = 1.4 * feat_dict["g4_community_mule_density"]
        if feat_dict["g5_shared_device_count"] >= 2:
            phi["g5_shared_device_count"] = min(0.9, 0.25 * feat_dict["g5_shared_device_count"])
        if feat_dict["g7_fri_level"] >= 2:
            phi["g7_fri_level"] = 0.35 * feat_dict["g7_fri_level"]

        # Intent
        if feat_dict["i2_authority_to_personal"] > 0.5:
            phi["i2_authority_to_personal"] = 1.41
        if feat_dict["i3_calm_answer"] == 1.0:
            phi["i3_calm_answer"] = 0.95
        if feat_dict["i4_outbreak_similarity"] >= 0.7:
            phi["i4_outbreak_similarity"] = 0.90 * feat_dict["i4_outbreak_similarity"]

        return phi

    def predict(
        self,
        feat_vec: np.ndarray,
        feat_dict: Dict[str, float],
        victim_mode: bool = False,
        duress: bool = False,
        skip_shap: bool = False,
    ) -> Dict[str, Any]:
        if self.loaded_ml and self.xgb_model is not None and self.calibrator is not None:
            p_raw = float(self.xgb_model.predict_proba(feat_vec.reshape(1, -1))[0, 1])
            p_cal = float(self.calibrator.predict([p_raw])[0])
            if not skip_shap and p_raw >= settings.shap_skip_raw_threshold and self.explainer is not None:
                shap_vals = self.explainer.shap_values(feat_vec.reshape(1, -1))[0]
                phi = {name: float(val) for name, val in zip(FEATURE_NAMES, shap_vals)}
            else:
                phi = {name: 0.0 for name in FEATURE_NAMES}
        else:
            phi = self._fallback_logodds(feat_dict)
            total_logodds = -2.2 + sum(phi.values())
            p_raw = 1.0 / (1.0 + math.exp(-max(-15.0, min(15.0, total_logodds))))
            p_cal = p_raw

        # Step 2: Two-family gating
        family_sums: Dict[str, float] = {
            "behaviour": 0.0,
            "context": 0.0,
            "payee_graph": 0.0,
            "intent": 0.0,
        }
        for name, val in phi.items():
            fam = FEATURE_FAMILY_MAP[name]
            family_sums[fam] += max(0.0, val)

        families_fired = [fam for fam, total in family_sums.items() if total >= settings.gating_delta]

        # Step 3: Calibrated score + gating cap + duress override
        score = int(round(100.0 * p_cal))
        if len(families_fired) < 2:
            score = min(score, 59)
        if duress:
            score = 100

        t_mod = self.thresholds.t_mod
        t_high = max(t_mod + 1, self.thresholds.t_high - (15 if victim_mode else 0))
        t_crit = max(t_high + 1, self.thresholds.t_crit - (15 if victim_mode else 0))

        if score >= t_crit:
            tier = "critical"
            action = "recommend_shadow_hold"
            client_screen = "standard_processing"
            hold_window_mins = 180
        elif score >= t_high:
            tier = "high"
            action = "calm_screen"
            client_screen = "calm_check"
            hold_window_mins = 0
        elif score >= t_mod:
            tier = "moderate"
            action = "warn"
            client_screen = "soft_warning"
            hold_window_mins = 0
        else:
            tier = "low"
            action = "allow"
            client_screen = "standard_processing"
            hold_window_mins = 0

        # Top 3 positive log-odds reasons
        positive_items = sorted(
            ((name, val) for name, val in phi.items() if val > 0.05 and name in REASON_CATALOG),
            key=lambda kv: kv[1],
            reverse=True,
        )[:3]
        reasons = [
            ReasonItem(
                code=REASON_CATALOG[name][0],
                logodds=round(val, 2),
                text_key=REASON_CATALOG[name][1],
            )
            for name, val in positive_items
        ]

        return {
            "score": score,
            "tier": tier,
            "families_fired": families_fired,
            "action": action,
            "client_screen": client_screen,
            "hold_window_mins": hold_window_mins,
            "reasons": reasons,
            "p_raw": p_raw,
        }
