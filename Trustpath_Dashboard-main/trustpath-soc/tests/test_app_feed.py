import unittest

from fastapi.testclient import TestClient

from app.main import app


class AppFeedTests(unittest.TestCase):
    def test_events_and_alerts_from_the_upi_app_are_kept(self):
        client = TestClient(app)
        event = {"ref": "FEED1", "user": "u_1", "payee": "a@bank", "amount": 10, "score": 5, "decision": "Allow", "paid": True}
        alert = {"case_id": "RASP_FEED1", "kind": "FACE_MISMATCH", "score": 80, "user": "u_1", "ip": "127.0.0.1"}
        self.assertEqual(client.post("/v1/events", json=event).status_code, 200)
        self.assertEqual(client.post("/v1/alerts", json=alert).status_code, 200)
        self.assertIn("FEED1", [e["ref"] for e in client.get("/v1/events").json()["events"]])
        self.assertIn("RASP_FEED1", [a["case_id"] for a in client.get("/v1/alerts").json()["alerts"]])

    def test_honeypot_trap_still_answers(self):
        res = TestClient(app).post("/v1/honeypot/tamper", json={
            "request_id": "r1", "user_hash": "u_1", "hw_key_hash": "k", "triggered_at": "2026-12-04T10:00:00+05:30"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["action"], "lock_app_and_revoke_tokens")
