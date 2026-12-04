from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
import math
import numpy as np

from app.schemas import ScoreRequest

PURPOSE_CATEGORIES = (
    "family",
    "shopping",
    "bills",
    "investment",
    "police_govt",
    "courier_customs",
)

# Exact 24 features in 4 evidence families (Section 2 of spec)
FEATURE_NAMES: Tuple[str, ...] = (
    # Behaviour (b1-b7)
    "b1_amt_robust_z",
    "b2_first_time_payee",
    "b3_velocity_1h",
    "b4_value_24h_ratio",
    "b5_hour_rarity",
    "b6_liquidation_recent_mins",
    "b7_iforest_score",
    # Context (c1-c6) — null (NaN) when off or not consented
    "c1_on_call_unsaved",
    "c2_call_ended_secs_ago",
    "c3_call_duration_secs",
    "c4_screen_share_active",
    "c5_remote_access_app",
    "c6_hesitation_rhythm_ms",
    # Payee graph (g1-g7)
    "g1_payee_age_days",
    "g2_fan_in_24h",
    "g3_passthrough_ratio",
    "g4_community_mule_density",
    "g5_shared_device_count",
    "g6_mulehunter_score",
    "g7_fri_level",
    # Intent (i1-i4) — i1 one-hot encoded below as 6 columns, or compact index
    # Note: Spec lists 24 features (b1-b7, c1-c6, g1-g7, i1-i4) where i1 is categorical/one-hot.
    # For tabular XGBoost & TreeSHAP we encode i1 as 6 one-hot columns and aggregate SHAP back to family "intent".
    "i1_purpose_family",
    "i1_purpose_shopping",
    "i1_purpose_bills",
    "i1_purpose_investment",
    "i1_purpose_police_govt",
    "i1_purpose_courier_customs",
    "i2_authority_to_personal",
    "i3_calm_answer",
    "i4_outbreak_similarity",
)

FEATURE_FAMILY_MAP: Dict[str, str] = {
    "b1_amt_robust_z": "behaviour",
    "b2_first_time_payee": "behaviour",
    "b3_velocity_1h": "behaviour",
    "b4_value_24h_ratio": "behaviour",
    "b5_hour_rarity": "behaviour",
    "b6_liquidation_recent_mins": "behaviour",
    "b7_iforest_score": "behaviour",
    "c1_on_call_unsaved": "context",
    "c2_call_ended_secs_ago": "context",
    "c3_call_duration_secs": "context",
    "c4_screen_share_active": "context",
    "c5_remote_access_app": "context",
    "c6_hesitation_rhythm_ms": "context",
    "g1_payee_age_days": "payee_graph",
    "g2_fan_in_24h": "payee_graph",
    "g3_passthrough_ratio": "payee_graph",
    "g4_community_mule_density": "payee_graph",
    "g5_shared_device_count": "payee_graph",
    "g6_mulehunter_score": "payee_graph",
    "g7_fri_level": "payee_graph",
    "i1_purpose_family": "intent",
    "i1_purpose_shopping": "intent",
    "i1_purpose_bills": "intent",
    "i1_purpose_investment": "intent",
    "i1_purpose_police_govt": "intent",
    "i1_purpose_courier_customs": "intent",
    "i2_authority_to_personal": "intent",
    "i3_calm_answer": "intent",
    "i4_outbreak_similarity": "intent",
}

# Monotone constraints (+1 risk-increasing, 0 unconstrained):
# Spec: b1, b4, c2-recency (lower secs ago -> higher risk, so -1 on raw secs_ago), g2, g3, g4, g5, g7, i2
MONOTONE_CONSTRAINTS: Tuple[int, ...] = tuple(
    1 if name in {
        "b1_amt_robust_z",
        "b4_value_24h_ratio",
        "g2_fan_in_24h",
        "g3_passthrough_ratio",
        "g4_community_mule_density",
        "g5_shared_device_count",
        "g7_fri_level",
        "i2_authority_to_personal",
    } else (-1 if name == "c2_call_ended_secs_ago" else 0)
    for name in FEATURE_NAMES
)


@dataclass
class UserBaseline:
    median_90: float = 1500.0
    mad_90: float = 800.0
    median_daily_outflow: float = 2000.0
    velocity_1h: int = 0
    sent_24h: float = 0.0
    known_payees: Tuple[str, ...] = ()
    hour_bucket_counts: Tuple[int, ...] = (5, 5, 5, 5, 5, 5)  # 6 x 4-hour buckets
    liquidation_recent_mins: Optional[int] = None
    victim_mode: bool = False


@dataclass
class PayeeGraphStats:
    payee_age_days: int = 365
    fan_in_24h: int = 1
    passthrough_ratio: float = 0.0
    community_id: int = 0
    community_mule_density: float = 0.0
    shared_device_count: int = 0
    mulehunter_score: Optional[float] = None
    fri_level: int = 0


def compute_b1_b6(
    req: ScoreRequest,
    user: UserBaseline,
) -> Dict[str, float]:
    amount = float(req.txn.amount_inr)
    b1 = (amount - user.median_90) / (1.4826 * user.mad_90 + 1.0)
    b1 = max(-20.0, min(20.0, b1))

    b2 = 0.0 if req.txn.payee_vpa_hash in user.known_payees else 1.0
    b3 = float(user.velocity_1h)
    b4 = (user.sent_24h + amount) / max(user.median_daily_outflow, 1.0)

    hour_bucket = req.txn.initiated_at.hour // 4
    counts = list(user.hour_bucket_counts) if len(user.hour_bucket_counts) == 6 else [1] * 6
    total = sum(counts) + 6.0  # Laplace smoothing
    p_hour = (counts[hour_bucket] + 1.0) / total
    b5 = 1.0 - p_hour

    b6 = float(user.liquidation_recent_mins) if user.liquidation_recent_mins is not None else math.nan

    return {
        "b1_amt_robust_z": b1,
        "b2_first_time_payee": b2,
        "b3_velocity_1h": b3,
        "b4_value_24h_ratio": b4,
        "b5_hour_rarity": b5,
        "b6_liquidation_recent_mins": b6,
    }


def _opt_bool(val: Optional[bool], consented: bool) -> float:
    if not consented or val is None:
        return math.nan
    return 1.0 if val else 0.0


def _opt_num(val: Optional[float], consented: bool) -> float:
    if not consented or val is None:
        return math.nan
    return float(val)


def assemble_feature_vector(
    req: ScoreRequest,
    user: UserBaseline,
    payee: PayeeGraphStats,
    iforest_score: float,
    outbreak_similarity: float,
) -> Tuple[np.ndarray, Dict[str, Any]]:
    b1_b6 = compute_b1_b6(req, user)

    consent = set(req.context.consent_mask)
    is_123pay = req.txn.upi_123pay or req.txn.channel.lower() == "upi_123pay"
    allow_call = (not is_123pay) and ("call_state" in consent)
    allow_screen = (not is_123pay) and ("screen_share" in consent)
    allow_apps = (not is_123pay) and ("app_signals" in consent)

    purpose = req.intent.purpose_chip
    purpose_one_hot = {
        f"i1_purpose_{cat}": (1.0 if purpose == cat else 0.0)
        for cat in PURPOSE_CATEGORIES
    }
    i2 = (
        1.0
        if (purpose in ("police_govt", "courier_customs") and req.txn.payee_type == "personal")
        else 0.0
    )
    i3 = float(req.intent.calm_answer) if req.intent.calm_answer is not None else -1.0

    feat_dict: Dict[str, float] = {
        **b1_b6,
        "b7_iforest_score": float(iforest_score),
        "c1_on_call_unsaved": _opt_bool(req.context.on_call_unsaved, allow_call),
        "c2_call_ended_secs_ago": _opt_num(req.context.call_ended_secs_ago, allow_call),
        "c3_call_duration_secs": _opt_num(req.context.call_duration_secs, allow_call),
        "c4_screen_share_active": _opt_bool(req.context.screen_share_active, allow_screen),
        "c5_remote_access_app": _opt_bool(req.context.remote_access_app, allow_apps),
        "c6_hesitation_rhythm_ms": _opt_num(req.context.hesitation_rhythm_ms, allow_apps or allow_call),
        "g1_payee_age_days": float(payee.payee_age_days),
        "g2_fan_in_24h": float(payee.fan_in_24h),
        "g3_passthrough_ratio": float(payee.passthrough_ratio),
        "g4_community_mule_density": float(payee.community_mule_density),
        "g5_shared_device_count": float(payee.shared_device_count),
        "g6_mulehunter_score": float(payee.mulehunter_score) if payee.mulehunter_score is not None else math.nan,
        "g7_fri_level": float(payee.fri_level),
        **purpose_one_hot,
        "i2_authority_to_personal": i2,
        "i3_calm_answer": i3,
        "i4_outbreak_similarity": float(outbreak_similarity),
    }

    vec = np.array([feat_dict[name] for name in FEATURE_NAMES], dtype=np.float32)
    return vec, feat_dict
