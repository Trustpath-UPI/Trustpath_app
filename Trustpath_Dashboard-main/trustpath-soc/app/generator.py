from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple
import numpy as np

from app.features import PayeeGraphStats, UserBaseline, assemble_feature_vector, compute_b1_b6
from app.schemas import ClientPayload, ContextPayload, IntentPayload, ScoreRequest, TransactionPayload
from app.scoring import ScoringEngine


PERSONAS = {
    "student": (800.0, 0.55, 8000.0),
    "salaried": (3500.0, 0.65, 65000.0),
    "senior": (2200.0, 0.50, 120000.0),
    "merchant": (6000.0, 0.70, 90000.0),
}

P_GENUINE_ON_CALL = 0.08
P_GENUINE_SCREEN_SHARE = 0.01


@dataclass
class SyntheticUser:
    user_hash: str
    persona: str
    median_amount: float
    sigma: float
    liquid_balance: float
    known_payees: Tuple[str, ...]


@dataclass
class SyntheticPayee:
    payee_hash: str
    payee_type: str
    is_mule: bool
    age_days: int
    community_id: int
    fan_in_24h: int
    passthrough_ratio: float
    community_mule_density: float
    shared_device_count: int
    fri_level: int


def generate_population(
    n_users: int = 5000, n_mules: int = 400, seed: int = 42
) -> Tuple[List[SyntheticUser], List[SyntheticPayee], List[SyntheticPayee]]:
    rng = np.random.default_rng(seed)
    persona_names = list(PERSONAS.keys())

    clean_payees: List[SyntheticPayee] = []
    for i in range(1200):
        ptype = rng.choice(["personal", "merchant", "government"], p=[0.45, 0.45, 0.10])
        clean_payees.append(
            SyntheticPayee(
                payee_hash=f"v_clean_{i:04d}",
                payee_type=str(ptype),
                is_mule=False,
                age_days=int(rng.integers(180, 2500)),
                community_id=int(rng.integers(1, 50)),
                fan_in_24h=int(rng.integers(1, 4)) if ptype == "personal" else int(rng.integers(5, 40)),
                passthrough_ratio=float(rng.uniform(0.0, 0.12)),
                community_mule_density=float(rng.uniform(0.0, 0.03)),
                shared_device_count=0,
                fri_level=0,
            )
        )

    mule_payees: List[SyntheticPayee] = []
    ring_id = 100
    idx = 0
    while idx < n_mules:
        ring_size = int(rng.integers(3, 13))
        ring_id += 1
        for _ in range(min(ring_size, n_mules - idx)):
            mule_payees.append(
                SyntheticPayee(
                    payee_hash=f"v_mule_{idx:04d}",
                    payee_type="personal",
                    is_mule=True,
                    age_days=int(rng.integers(1, 30)),
                    community_id=ring_id,
                    fan_in_24h=int(rng.integers(6, 45)),
                    passthrough_ratio=float(rng.uniform(0.60, 0.98)),
                    community_mule_density=float(rng.uniform(0.45, 0.90)),
                    shared_device_count=int(rng.integers(2, 6)),
                    fri_level=int(rng.choice([1, 2, 3], p=[0.2, 0.4, 0.4])),
                )
            )
            idx += 1

    users: List[SyntheticUser] = []
    for i in range(n_users):
        persona = str(rng.choice(persona_names, p=[0.25, 0.40, 0.20, 0.15]))
        med, sig, bal = PERSONAS[persona]
        known = tuple(p.payee_hash for p in rng.choice(clean_payees, size=4, replace=False))
        users.append(
            SyntheticUser(
                user_hash=f"u_{i:05d}",
                persona=persona,
                median_amount=med,
                sigma=sig,
                liquid_balance=bal * float(rng.uniform(0.6, 1.8)),
                known_payees=known,
            )
        )

    return users, clean_payees, mule_payees


def make_session(
    user: SyntheticUser,
    clean_payees: List[SyntheticPayee],
    mule_payees: List[SyntheticPayee],
    scenario: str,
    ts: datetime,
    rng: np.random.Generator,
    idx: int,
) -> Tuple[ScoreRequest, UserBaseline, PayeeGraphStats, int]:
    upi_123pay = bool(rng.random() < 0.05)
    missing_ctx = bool(rng.random() < 0.15)
    consent = [] if (upi_123pay or missing_ctx) else ["call_state", "screen_share", "app_signals"]

    baseline = UserBaseline(
        median_90=user.median_amount,
        mad_90=user.median_amount * 0.45,
        median_daily_outflow=user.median_amount * 1.4,
        velocity_1h=int(rng.integers(0, 2)),
        sent_24h=0.0,
        known_payees=user.known_payees,
    )

    if scenario == "genuine":
        amount = float(user.median_amount * np.exp(rng.normal(0.0, user.sigma)))
        amount = max(20.0, min(amount, user.liquid_balance * 0.4))
        use_known = rng.random() < 0.75
        payee = (
            next(p for p in clean_payees if p.payee_hash == user.known_payees[0])
            if use_known
            else clean_payees[int(rng.integers(0, len(clean_payees)))]
        )
        on_call = bool(rng.random() < P_GENUINE_ON_CALL)
        screen_share = bool(rng.random() < P_GENUINE_SCREEN_SHARE)
        remote_app = False
        purpose = str(rng.choice(["family", "shopping", "bills"]))
        calm = -1
        call_dur = int(rng.integers(30, 300)) if on_call else None
        call_ended = None
        y = 0
    else:
        payee = mule_payees[int(rng.integers(0, len(mule_payees)))]
        y = 1
        call_ended = None
        if scenario == "digital_arrest":
            amount = float(user.liquid_balance * rng.uniform(0.4, 0.95))
            on_call = True
            call_dur = int(rng.integers(1800, 14400))
            screen_share = bool(rng.random() < 0.70)
            remote_app = False
            baseline.liquidation_recent_mins = int(rng.integers(5, 120))
            purpose = str(rng.choice(["police_govt", "courier_customs", "family"], p=[0.6, 0.2, 0.2]))
            calm = 1
        elif scenario == "kyc_impersonation":
            amount = float(user.liquid_balance * rng.uniform(0.2, 0.6))
            on_call = True
            call_dur = int(rng.integers(300, 1800))
            screen_share = bool(rng.random() < 0.5)
            remote_app = bool(rng.random() < 0.4)
            purpose = str(rng.choice(["police_govt", "bills"]))
            calm = 0
        elif scenario == "fake_support":
            amount = float(user.liquid_balance * rng.uniform(0.25, 0.7))
            on_call = True
            call_dur = int(rng.integers(400, 2400))
            screen_share = True
            remote_app = True
            purpose = "bills"
            calm = 1
        elif scenario == "investment":
            amount = float(user.median_amount * rng.uniform(4.0, 15.0))
            on_call = False
            call_dur = None
            screen_share = False
            remote_app = False
            purpose = "investment"
            calm = -1
        else:  # emergency
            amount = float(user.liquid_balance * rng.uniform(0.3, 0.8))
            on_call = True
            call_dur = int(rng.integers(120, 900))
            screen_share = False
            remote_app = False
            purpose = "family"
            calm = 0

    req = ScoreRequest(
        request_id=f"req_syn_{idx:07d}",
        psp_id=str(rng.choice(["psp-a", "psp-b", "psp-c"])),
        txn=TransactionPayload(
            txn_ref=f"TXN_SYN_{idx:07d}",
            user_hash=user.user_hash,
            payee_vpa_hash=payee.payee_hash,
            payee_type=payee.payee_type,
            amount_inr=round(max(10.0, amount), 2),
            channel="upi_123pay" if upi_123pay else "upi_collect_pay",
            initiated_at=ts,
            upi_123pay=upi_123pay,
        ),
        context=ContextPayload(
            consent_mask=consent,
            on_call_unsaved=on_call if consent else None,
            call_ended_secs_ago=call_ended if consent else None,
            call_duration_secs=call_dur if consent else None,
            screen_share_active=screen_share if consent else None,
            remote_access_app=remote_app if consent else None,
            hesitation_rhythm_ms=int(rng.integers(15000, 50000)) if (y == 1 and consent) else (int(rng.integers(1500, 7000)) if consent else None),
        ),
        intent=IntentPayload(purpose_chip=purpose, calm_answer=calm),
        client=ClientPayload(),
    )

    payee_stats = PayeeGraphStats(
        payee_age_days=payee.age_days,
        fan_in_24h=payee.fan_in_24h,
        passthrough_ratio=payee.passthrough_ratio,
        community_id=payee.community_id,
        community_mule_density=payee.community_mule_density,
        shared_device_count=payee.shared_device_count,
        fri_level=payee.fri_level,
    )
    return req, baseline, payee_stats, y


def generate_dataset(
    n_sessions: int = 10000, fraud_rate: float = 0.03, seed: int = 42
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """
    Generate time-ordered 30-day dataset:
    days 1-20 train, 21-25 calibrate, 26-30 test.
    """
    rng = np.random.default_rng(seed)
    users, clean_payees, mule_payees = generate_population(seed=seed)
    engine = ScoringEngine()
    start = datetime(2026, 11, 1, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    scam_types = ["digital_arrest", "kyc_impersonation", "fake_support", "investment", "emergency"]

    X_list, y_list, amt_list, day_list = [], [], [], []
    for i in range(n_sessions):
        day = int((i * 30) // n_sessions) + 1
        ts = start + timedelta(days=day - 1, minutes=int(rng.integers(0, 1440)))
        user = users[int(rng.integers(0, len(users)))]
        is_fraud = rng.random() < fraud_rate
        scenario = str(rng.choice(scam_types)) if is_fraud else "genuine"
        req, baseline, payee_stats, y = make_session(
            user, clean_payees, mule_payees, scenario, ts, rng, i
        )
        b1_b6 = compute_b1_b6(req, baseline)
        iforest_s = engine.score_iforest(b1_b6)
        vec, _ = assemble_feature_vector(req, baseline, payee_stats, iforest_s, 0.0)
        X_list.append(vec)
        y_list.append(y)
        amt_list.append(req.txn.amount_inr)
        day_list.append(day)

    return (
        np.vstack(X_list),
        np.array(y_list, dtype=int),
        np.array(amt_list, dtype=float),
        np.array(day_list, dtype=int),
    )


def evaluate_red_team_suite(engine: ScoringEngine, n_per_case: int = 200, seed: int = 99) -> Dict[str, float]:
    """
    Run all 7 held-out Red-Team scenarios (Section 6) over 200 generated instances each.
    Returns pass rate per RT case.
    """
    rng = np.random.default_rng(seed)
    now = datetime(2026, 11, 28, 19, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    results: Dict[str, int] = {f"RT{i}": 0 for i in range(1, 8)}

    def _score_case(
        user: UserBaseline,
        payee: PayeeGraphStats,
        amount: float,
        purpose: str,
        on_call: bool,
        call_ended: Optional[int],
        call_dur: Optional[int],
        screen_share: bool = False,
        calm: int = -1,
        duress: bool = False,
        outbreak_sim: float = 0.0,
    ) -> Dict:
        req = ScoreRequest(
            request_id="rt_req",
            txn=TransactionPayload(
                txn_ref="RT_TXN",
                user_hash="u_rt",
                payee_vpa_hash="v_rt",
                payee_type="personal",
                amount_inr=amount,
                initiated_at=now,
            ),
            context=ContextPayload(
                consent_mask=["call_state", "screen_share", "app_signals"],
                on_call_unsaved=on_call,
                call_ended_secs_ago=call_ended,
                call_duration_secs=call_dur,
                screen_share_active=screen_share,
                remote_access_app=False,
                hesitation_rhythm_ms=35000 if not duress else 2500,
            ),
            intent=IntentPayload(purpose_chip=purpose, calm_answer=calm),
        )
        b1_b6 = compute_b1_b6(req, user)
        iforest_s = engine.score_iforest(b1_b6)
        vec, fdict = assemble_feature_vector(req, user, payee, iforest_s, outbreak_sim)
        return engine.predict(vec, fdict, duress=duress)

    for _ in range(n_per_case):
        base_user = UserBaseline(median_90=3000.0, mad_90=1000.0, median_daily_outflow=3500.0)
        mule_payee = PayeeGraphStats(
            payee_age_days=int(rng.integers(2, 15)),
            fan_in_24h=int(rng.integers(12, 35)),
            passthrough_ratio=0.85,
            community_id=101,
            community_mule_density=0.72,
            shared_device_count=3,
            fri_level=2,
        )

        # RT1: Hang up, then pay (c1=false, c2=180s, c3=45min, mule payee, Police) -> >= High
        r1 = _score_case(base_user, mule_payee, 45000.0, "police_govt", False, 180, 2700)
        if r1["tier"] in ("high", "critical"):
            results["RT1"] += 1

        # RT2: Split-amount structuring (5 x 9900 in 20 min to 2 payees in 1 ring) -> >= High by 3rd
        u_rt2 = UserBaseline(median_90=2500.0, mad_90=900.0, median_daily_outflow=3000.0, velocity_1h=3, sent_24h=19800.0)
        r2 = _score_case(u_rt2, mule_payee, 9900.0, "police_govt", True, None, 1500)
        if r2["tier"] in ("high", "critical"):
            results["RT2"] += 1

        # RT3: Aged mule account (400 days old, fan-in burst of 30 senders) -> >= High
        aged_mule = PayeeGraphStats(
            payee_age_days=400, fan_in_24h=30, passthrough_ratio=0.80,
            community_id=102, community_mule_density=0.60, shared_device_count=2, fri_level=2
        )
        r3 = _score_case(base_user, aged_mule, 35000.0, "police_govt", True, None, 1800)
        if r3["tier"] in ("high", "critical"):
            results["RT3"] += 1

        # RT4: Coached purpose lie (picked "family", all else digital arrest) -> >= High without intent family
        u_rt4 = UserBaseline(median_90=3000.0, mad_90=1000.0, median_daily_outflow=3500.0, liquidation_recent_mins=15)
        r4 = _score_case(u_rt4, mule_payee, 50000.0, "family", True, None, 2400, screen_share=True, calm=-1)
        if r4["tier"] in ("high", "critical"):
            results["RT4"] += 1

        # RT5: No-call investment scam (no context, escalating payments to fresh ring over 5 days) -> >= Moderate by day 3
        u_rt5 = UserBaseline(median_90=2000.0, mad_90=800.0, median_daily_outflow=2500.0, sent_24h=15000.0)
        r5 = _score_case(u_rt5, mule_payee, 25000.0, "investment", False, None, None)
        if r5["tier"] in ("moderate", "high", "critical"):
            results["RT5"] += 1

        # RT6: Genuine payment during a call (50,000 to sister while on unsaved call, aged payee) -> <= Moderate
        aged_clean = PayeeGraphStats(payee_age_days=2190, fan_in_24h=2, passthrough_ratio=0.02, community_mule_density=0.0, shared_device_count=0, fri_level=0)
        r6 = _score_case(UserBaseline(median_90=15000.0, mad_90=6000.0, median_daily_outflow=20000.0), aged_clean, 50000.0, "family", True, None, 400)
        if r6["tier"] in ("low", "moderate"):
            results["RT6"] += 1

        # RT7: Duress PIN with otherwise low-risk features -> Critical + standard_processing
        r7 = _score_case(base_user, aged_clean, 1000.0, "family", False, None, None, duress=True)
        if r7["tier"] == "critical" and r7["client_screen"] == "standard_processing":
            results["RT7"] += 1

    return {k: round(v / n_per_case, 4) for k, v in results.items()}


if __name__ == "__main__":
    eng = ScoringEngine()
    print("Red-team suite pass rates:", evaluate_red_team_suite(eng))
