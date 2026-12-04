import unittest

from fastapi.testclient import TestClient

from app import trail
from app.main import app


def pay(ref, minute, sender, receiver, amount, channel="UPI"):
    return {"ref": ref, "time": f"2026-12-01T10:{minute:02d}:00", "from": sender, "from_bank": "A",
            "to": receiver, "to_bank": "B", "amount": amount, "channel": channel}


class MoneyTrailTests(unittest.TestCase):
    def test_sample_trail_adds_up(self):
        t = trail.trace(trail.load(), "633801000002")
        self.assertEqual((t["lost"], t["still_held"], t["gone"]), (50000, 15000, 35000))
        self.assertEqual(t["freeze"][0]["account"], "newshop.2211@sample")
        self.assertNotIn("old.supplier@sample", [s["to"] for s in t["steps"]])  # paid before the fraud

    def test_only_the_stolen_part_is_followed_and_loops_end(self):
        t = trail.trace([
            pay("1", 0, "victim", "a", 100),
            pay("2", 1, "a", "b", 500),      # more than was stolen
            pay("3", 2, "b", "a", 100),      # back round
            pay("4", 3, "a", "victim", 40),
        ], "1")
        self.assertEqual([s["stolen"] for s in t["steps"]], [100, 100, 100, 40])
        self.assertEqual((t["still_held"], t["returned"], t["gone"]), (60, 40, 0))

    def test_route(self):
        client = TestClient(app)
        self.assertEqual(client.get("/v1/trail", params={"ref": " 633801000009 "}).json()["still_held"], 12000)
        self.assertEqual(client.get("/v1/trail", params={"ref": "nope"}).status_code, 404)
