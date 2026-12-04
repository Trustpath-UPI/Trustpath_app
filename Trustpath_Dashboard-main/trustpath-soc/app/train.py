import json
from pathlib import Path
import pickle
import numpy as np

from app.features import MONOTONE_CONSTRAINTS
from app.generator import generate_dataset
from app.scoring import optimize_thresholds


def train_pipeline(output_dir: str = "models", n_sessions: int = 12000) -> dict:
    from sklearn.ensemble import IsolationForest
    from sklearn.isotonic import IsotonicRegression
    from sklearn.metrics import brier_score_loss
    import xgboost as xgb

    X, y, amounts, days = generate_dataset(n_sessions=n_sessions, fraud_rate=0.03, seed=42)

    train_mask = days <= 20
    cal_mask = (days >= 21) & (days <= 25)
    test_mask = days >= 26

    # Train Isolation Forest on genuine behaviour b1-b6
    iforest = IsolationForest(n_estimators=100, contamination=0.03, random_state=42)
    iforest.fit(np.nan_to_num(X[train_mask & (y == 0), :6], nan=0.0))

    n_pos = max(1, int(np.sum(y[train_mask] == 1)))
    n_neg = max(1, int(np.sum(y[train_mask] == 0)))
    scale_pos_weight = n_neg / n_pos

    xgb_model = xgb.XGBClassifier(
        n_estimators=250,
        max_depth=5,
        learning_rate=0.06,
        objective="binary:logistic",
        scale_pos_weight=scale_pos_weight,
        monotone_constraints=MONOTONE_CONSTRAINTS,
        eval_metric="logloss",
        early_stopping_rounds=20,
        random_state=42,
    )
    xgb_model.fit(
        X[train_mask],
        y[train_mask],
        eval_set=[(X[cal_mask], y[cal_mask])],
        verbose=False,
    )

    p_cal_raw = xgb_model.predict_proba(X[cal_mask])[:, 1]
    calibrator = IsotonicRegression(out_of_bounds="clip")
    calibrator.fit(p_cal_raw, y[cal_mask])

    p_test_raw = xgb_model.predict_proba(X[test_mask])[:, 1]
    p_test_cal = calibrator.predict(p_test_raw)
    test_scores = np.round(100.0 * p_test_cal).astype(int)

    thresholds = optimize_thresholds(test_scores, y[test_mask], amounts[test_mask])
    brier = float(brier_score_loss(y[test_mask], p_test_cal))

    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "iforest.pkl", "wb") as f:
        pickle.dump(iforest, f)
    with open(out / "xgb_model.pkl", "wb") as f:
        pickle.dump(xgb_model, f)
    with open(out / "calibrator.pkl", "wb") as f:
        pickle.dump(calibrator, f)
    (out / "thresholds.json").write_text(
        json.dumps(thresholds.__dict__, indent=2), encoding="utf-8"
    )

    return {
        "brier_score": round(brier, 5),
        "thresholds": thresholds.__dict__,
        "train_rows": int(np.sum(train_mask)),
        "cal_rows": int(np.sum(cal_mask)),
        "test_rows": int(np.sum(test_mask)),
    }


if __name__ == "__main__":
    print(json.dumps(train_pipeline(), indent=2))
