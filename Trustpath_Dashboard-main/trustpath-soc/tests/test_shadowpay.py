from datetime import datetime, timedelta, timezone
import math
import unittest
from fastapi.testclient import TestClient

from app.features import PayeeGraphStats, UserBaseline, assemble_feature_vector
from app.generator import evaluate_red_team_suite, generate_dataset
from app.main import app, outbreak_detector, stores
from app.outbreak import OutbreakDetector
from app.schemas import ContextPayload, IntentPayload, ScoreRequest, TransactionPayload
from app.scoring import ScoringEngine
from app.security import hmac_sha256_bytes


class ShadowpayMVPTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)
        stores._mem_users.clear()
        stores._mem_payees.clear()
        outbreak_detector.sessions.clear()
        outbreak_detector.active_outbreaks.clear()

    def test_hmac_32_bytes(self) -> None:
        digest = hmac_sha256_bytes("  Alice@OKICICI ", "pepper-secret")
        self.assertEqual(len(digest), 32)
        self.assertEqual(digest, hmac_sha256_bytes("alice@okicici", "pepper-secret"))

    def test_null_on_no_consent_and_123pay(self) -> None:
        now = datetime(2026, 11, 12, 19, 34, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        req = ScoreRequest(
            request_id="req_123pay",
            txn=TransactionPayload(
                txn_ref="TXN_123",
                user_hash="u_1",
                payee_vpa_hash="v_1",
                amount_inr=1200,
                channel="upi_123pay",
                initiated_at=now,
                upi_123pay=True,
            ),
            context=ContextPayload(
                consent_mask=["call_state", "screen_share"],
                on_call_unsaved=True,
                screen_share_active=True,
            ),
            intent=IntentPayload(purpose_chip="family"),
        )
        _, fdict = assemble_feature_vector(req, UserBaseline(), PayeeGraphStats(), 0.2, 0.0)
        self.assertTrue(math.isnan(fdict["c1_on_call_unsaved"]))
        self.assertTrue(math.isnan(fdict["c4_screen_share_active"]))

    def test_two_family_gating_caps_single_family_at_59(self) -> None:
        now = datetime(2026, 11, 12, 19, 34, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        req = ScoreRequest(
            request_id="req_gate",
            txn=TransactionPayload(
                txn_ref="TXN_GATE",
                user_hash="u_gate",
                payee_vpa_hash="v_clean",
                amount_inr=2000,
                initiated_at=now,
            ),
            context=ContextPayload(
                consent_mask=["call_state", "screen_share", "app_signals"],
                on_call_unsaved=True,
                screen_share_active=True,
                remote_access_app=True,
            ),
            intent=IntentPayload(purpose_chip="family"),
        )
        user = UserBaseline(median_90=2000, mad_90=800, known_payees=("v_clean",))
        payee = PayeeGraphStats(payee_age_days=1000, fan_in_24h=1)
        vec, fdict = assemble_feature_vector(req, user, payee, 0.1, 0.0)
        res = ScoringEngine().predict(vec, fdict)
        self.assertLessEqual(res["score"], 59)
        self.assertNotEqual(res["tier"], "critical")

    def test_score_and_duress_endpoints(self) -> None:
        # Genuine sister payment
        stores._mem_users["u_3f9a51c2"] = UserBaseline(
            median_90=20000, mad_90=5000, median_daily_outflow=25000, known_payees=()
        )
        stores._mem_payees["v_sister"] = PayeeGraphStats(payee_age_days=2190, fan_in_24h=2)
        gen_resp = self.client.post(
            "/v1/score",
            json={
                "request_id": "req_gen_1",
                "psp_id": "demo-psp",
                "txn": {
                    "txn_ref": "TXN_GEN_1",
                    "user_hash": "u_3f9a51c2",
                    "payee_vpa_hash": "v_sister",
                    "payee_type": "personal",
                    "amount_inr": 50000,
                    "channel": "upi_collect_pay",
                    "initiated_at": "2026-11-12T19:34:01+05:30",
                },
                "context": {"consent_mask": ["call_state"], "on_call_unsaved": False},
                "intent": {"purpose_chip": "family", "calm_answer": -1},
            },
        )
        self.assertEqual(gen_resp.status_code, 200)
        self.assertIn(gen_resp.json()["tier"], ("low", "moderate"))

        # Critical digital arrest scenario
        stores._mem_users["u_victim"] = UserBaseline(
            median_90=3000, mad_90=1000, median_daily_outflow=3500, liquidation_recent_mins=9
        )
        stores._mem_payees["v_b71c0e9d"] = PayeeGraphStats(
            payee_age_days=3,
            fan_in_24h=41,
            passthrough_ratio=0.92,
            community_id=105,
            community_mule_density=0.75,
            shared_device_count=3,
            fri_level=3,
        )
        crit_resp = self.client.post(
            "/v1/score",
            json={
                "request_id": "req_01JD4K8M2Q",
                "psp_id": "demo-psp",
                "txn": {
                    "txn_ref": "TXN20261112193401",
                    "user_hash": "u_victim",
                    "payee_vpa_hash": "v_b71c0e9d",
                    "payee_type": "personal",
                    "amount_inr": 50000,
                    "channel": "upi_collect_pay",
                    "initiated_at": "2026-11-12T19:34:01+05:30",
                },
                "context": {
                    "consent_mask": ["call_state", "screen_share", "app_signals"],
                    "on_call_unsaved": True,
                    "call_duration_secs": 2460,
                    "screen_share_active": True,
                    "remote_access_app": False,
                    "hesitation_rhythm_ms": 41200,
                },
                "intent": {"purpose_chip": "police_govt", "calm_answer": 1},
            },
        )
        self.assertEqual(crit_resp.status_code, 200)
        crit_data = crit_resp.json()
        self.assertEqual(crit_data["tier"], "critical")
        self.assertEqual(crit_data["action"], "recommend_shadow_hold")
        self.assertEqual(crit_data["client_screen"], "standard_processing")
        self.assertGreaterEqual(len(crit_data["families_fired"]), 2)

        # Duress endpoint
        duress_resp = self.client.post(
            "/v1/duress",
            json={
                "request_id": "req_01JD4KC7ZT",
                "txn_ref": "TXN20261112194012",
                "user_hash": "u_3f9a51c2",
                "payee_vpa_hash": "v_b71c0e9d",
                "amount_inr": 50000,
                "trigger": "app_lock_duress_pin",
                "context": {"on_call_unsaved": True, "screen_share_active": True},
                "triggered_at": "2026-11-12T19:40:12+05:30",
            },
        )
        self.assertEqual(duress_resp.status_code, 200)
        ddata = duress_resp.json()
        self.assertEqual(ddata["score"], 100)
        self.assertEqual(ddata["tier"], "critical")
        self.assertEqual(ddata["client_screen"], "standard_processing")
        self.assertEqual(ddata["guardian_alert"], "queued_silent")

    def test_outbreak_clustering(self) -> None:
        det = OutbreakDetector()
        now = datetime(2026, 11, 12, 19, 30, tzinfo=timezone.utc)
        for i in range(6):
            det.record_scored_session(
                txn_ref=f"TXN_OB_{i}",
                user_hash=f"u_{i}",
                psp_id="psp-a" if i < 3 else "psp-b",
                community_id=77,
                purpose_chip="police_govt",
                amount_inr=48000,
                hour=19,
                on_call_unsaved=True,
                screen_share_active=True,
                remote_access_app=False,
                score=90,
                ts=now - timedelta(minutes=i),
            )
        outbreaks = det.run_clustering(now=now)
        self.assertEqual(len(outbreaks), 1)
        sim = det.max_similarity("police_govt", 77, 50000, True, True, False, 19, now=now)
        self.assertGreater(sim, 0.9)

    def test_synthetic_generator_and_red_team(self) -> None:
        X, y, amts, days = generate_dataset(n_sessions=300, fraud_rate=0.05, seed=7)
        self.assertEqual(X.shape[0], 300)
        self.assertEqual(X.shape[1], 29)
        rt = evaluate_red_team_suite(ScoringEngine(), n_per_case=25, seed=7)
        for case_id, rate in rt.items():
            self.assertGreaterEqual(rate, 0.9, f"{case_id} pass rate too low: {rate}")


if __name__ == "__main__":
    unittest.main()
