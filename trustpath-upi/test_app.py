import time
import pytest

import app as trustpath

TRUSTED = {"name": "Asha", "phone": "9811111111", "relation": "Family", "age": 38, "status": "active"}
LOGINS = {"senior": ("9000000001", "1234"), "newuser": ("9000000002", "1111")}


@pytest.fixture(autouse=True)
def reset_state(tmp_path):
    # Every test starts from the same mock state, so tests do not depend on each other.
    trustpath.app.config["UPLOAD_DIR"] = tmp_path
    trustpath.SUBMISSIONS.clear()
    for u in trustpath.USERS.values():
        u["points"] = 0
    trustpath.USERS["senior"].update(
        verified=True, pin="1234", device_verified=True, account_age_days=900, created_at=None, imported=None,
        dob="1957-04-12", trusted=dict(TRUSTED),
        accounts=[{"bank": "Demo Bank", "last4": "4321", "balance": 50000},
                  {"bank": "Sample Bank", "last4": "8765", "balance": 12000}])
    trustpath.USERS["newuser"].update(
        verified=False, pin=None, device_verified=False, account_age_days=3, created_at=None, imported=None,
        dob="2003-06-15", trusted=None,
        accounts=[{"bank": "Demo Bank", "last4": "1111", "balance": 25000}])
    for store in (trustpath.PAID_TO, trustpath.TXNS, trustpath.PIN_FAILS, trustpath.CONTACTS,
                  trustpath.NOTES, trustpath.REPORTS, trustpath.REPORTERS, trustpath.INBOUND, trustpath.VERIFICATIONS, trustpath.CONSENTS, trustpath.FAMILY_CALLS, trustpath.EARNED_ONCE, trustpath.FLAGGED, trustpath.HOLDS):
        store.clear()
    trustpath.REPORTS["helpdesk@mockbank"] = 6
    trustpath.REPORTS["kiran@mockbank"] = 1
    trustpath.USERS["senior"]["state"] = trustpath.USERS["newuser"]["state"] = "Karnataka"
    trustpath.REQUESTS.clear()
    trustpath.app.config["TESTING"] = True


@pytest.fixture
def client():
    with trustpath.app.test_client() as c:
        login_pin(c, "senior")
        yield c


def login_pin(client, who):
    phone, pin = LOGINS[who]
    return client.post("/api/login/pin", json={"phone": phone, "pin": pin})


def pay(client, **body):
    body.setdefault("location", {"lat": 12.87, "lng": 74.84})  # location is compulsory
    return client.post("/api/pay", json=body)


def sms_code(resp):
    return resp.get_json()["demo_sms"].split()[-1]


def first_time_setup(client, phone, dl_id):
    """Run the SMS, DigiLocker and PIN steps. Returns the last response."""
    start = client.post("/api/start", json={"phone": phone}).get_json()
    client.post("/api/otp", json={"otp": start["demo_sms"].split()[-1]})
    client.post("/api/digilocker", json={"dl_id": dl_id, "dl_password": "digilocker"})
    return client.post("/api/link-bank", json={"bank": "Demo Bank", "pin": "2468"})


# ---- Login: PIN and fingerprint ----------------------------------------------

def test_wrong_pin_is_rejected(client):
    r = client.post("/api/login/pin", json={"phone": "9000000001", "pin": "0000"})
    assert r.status_code == 401


def test_home_requires_login():
    with trustpath.app.test_client() as c:
        assert c.get("/api/me").status_code == 401


def test_pin_locks_after_five_wrong_tries():
    with trustpath.app.test_client() as c:
        for _ in range(4):
            r = c.post("/api/login/pin", json={"phone": "9000000001", "pin": "0000"})
            assert r.status_code == 401
        assert "1 tries left" in r.get_json()["error"]
        assert c.post("/api/login/pin", json={"phone": "9000000001", "pin": "0000"}).status_code == 423
        assert c.post("/api/login/pin", json={"phone": "9000000001", "pin": "1234"}).status_code == 423


def test_pin_unlocks_after_lock_time_and_resets_count():
    with trustpath.app.test_client() as c:
        for _ in range(4):
            c.post("/api/login/pin", json={"phone": "9000000001", "pin": "0000"})
        assert trustpath.PIN_FAILS["9000000001"][0] == 4
        assert c.post("/api/login/pin", json={"phone": "9000000001", "pin": "1234"}).status_code == 200
        assert "9000000001" not in trustpath.PIN_FAILS


def test_lock_expires():
    with trustpath.app.test_client() as c:
        trustpath.PIN_FAILS["9000000001"] = (0, trustpath.time.time() - 1)
        assert c.post("/api/login/pin", json={"phone": "9000000001", "pin": "1234"}).status_code == 200


def test_verified_user_is_sent_to_pin_step():
    with trustpath.app.test_client() as c:
        assert c.post("/api/start", json={"phone": "9000000001"}).get_json()["status"] == "pin"


def test_fingerprint_logs_in_verified_user():
    with trustpath.app.test_client() as c:
        assert c.post("/api/login/fingerprint", json={"phone": "9000000001"}).status_code == 200
        assert c.get("/api/me").status_code == 200


def test_fingerprint_refused_for_unverified_user():
    with trustpath.app.test_client() as c:
        assert c.post("/api/login/fingerprint", json={"phone": "9000000002"}).status_code == 401


def test_login_then_me_shows_profile(client):
    d = client.get("/api/me").get_json()
    assert d["profile"]["name"] == "Demo Senior"
    assert d["profile"]["balance"] == 50000
    assert len(d["profile"]["accounts"]) == 2


# ---- First-time users: SIM, DigiLocker, PIN ----------------------------------

def test_unknown_number_is_rejected():
    with trustpath.app.test_client() as c:
        assert c.post("/api/start", json={"phone": "9111111111"}).status_code == 404


def test_first_time_user_gets_sms_step():
    with trustpath.app.test_client() as c:
        d = c.post("/api/start", json={"phone": "9000000002"}).get_json()
        assert d["status"] == "verify"
        assert "TrustPath code" in d["demo_sms"]


def test_wrong_sms_code_is_rejected():
    with trustpath.app.test_client() as c:
        c.post("/api/start", json={"phone": "9000000002"})
        assert c.post("/api/otp", json={"otp": "000000x"}).status_code == 400


def test_digilocker_needs_sms_first():
    with trustpath.app.test_client() as c:
        c.post("/api/start", json={"phone": "9000000002"})
        r = c.post("/api/digilocker", json={"dl_id": "demo-newuser", "dl_password": "digilocker"})
        assert r.status_code == 400


def test_digilocker_mobile_must_match_sim():
    # The SIM is 9000000002 but this DigiLocker account is registered to 9000000001.
    with trustpath.app.test_client() as c:
        start = c.post("/api/start", json={"phone": "9000000002"}).get_json()
        c.post("/api/otp", json={"otp": start["demo_sms"].split()[-1]})
        r = c.post("/api/digilocker", json={"dl_id": "demo-senior", "dl_password": "digilocker"})
        assert r.status_code == 403


def test_full_first_time_setup_verifies_and_logs_in():
    with trustpath.app.test_client() as c:
        assert first_time_setup(c, "9000000002", "demo-newuser").status_code == 200
        assert trustpath.USERS["newuser"]["verified"] is True
        assert trustpath.USERS["newuser"]["device_verified"] is True
        assert c.get("/api/me").status_code == 200


def test_after_setup_user_logs_in_with_new_pin():
    with trustpath.app.test_client() as c:
        first_time_setup(c, "9000000002", "demo-newuser")
        c.post("/api/logout")
        assert c.post("/api/login/pin", json={"phone": "9000000002", "pin": "1111"}).status_code == 401
        assert c.post("/api/login/pin", json={"phone": "9000000002", "pin": "2468"}).status_code == 200


def test_pin_must_be_4_to_6_digits():
    with trustpath.app.test_client() as c:
        start = c.post("/api/start", json={"phone": "9000000002"}).get_json()
        c.post("/api/otp", json={"otp": start["demo_sms"].split()[-1]})
        c.post("/api/digilocker", json={"dl_id": "demo-newuser", "dl_password": "digilocker"})
        assert c.post("/api/link-bank", json={"bank": "Demo Bank", "pin": "12"}).status_code == 400
        assert c.post("/api/set-pin", json={"pin": "2468"}).status_code == 400  # set-pin is for forgot PIN only


# ---- Forgot PIN and change PIN ------------------------------------------------

def test_forgot_pin_resets_through_sim_and_digilocker():
    with trustpath.app.test_client() as c:
        start = c.post("/api/reset/start", json={"phone": "9000000001"})
        assert start.status_code == 200
        c.post("/api/otp", json={"otp": sms_code(start)})
        c.post("/api/digilocker", json={"dl_id": "demo-senior", "dl_password": "digilocker"})
        assert c.post("/api/set-pin", json={"pin": "5555"}).status_code == 200
        c.post("/api/logout")
        assert c.post("/api/login/pin", json={"phone": "9000000001", "pin": "1234"}).status_code == 401
        assert c.post("/api/login/pin", json={"phone": "9000000001", "pin": "5555"}).status_code == 200


def test_forgot_pin_refused_for_unknown_or_unverified_number():
    with trustpath.app.test_client() as c:
        assert c.post("/api/reset/start", json={"phone": "9111111111"}).status_code == 404
        assert c.post("/api/reset/start", json={"phone": "9000000002"}).status_code == 404


def test_change_pin_needs_the_old_pin(client):
    assert client.post("/api/change-pin", json={"old": "0000", "new": "7777"}).status_code == 401


def test_change_pin_then_login_with_new_pin(client):
    assert client.post("/api/change-pin", json={"old": "1234", "new": "7777"}).status_code == 200
    client.post("/api/logout")
    assert client.post("/api/login/pin", json={"phone": "9000000001", "pin": "1234"}).status_code == 401
    assert client.post("/api/login/pin", json={"phone": "9000000001", "pin": "7777"}).status_code == 200


def test_change_pin_rejects_bad_new_pin(client):
    assert client.post("/api/change-pin", json={"old": "1234", "new": "abc"}).status_code == 400


# ---- Pay by phone number, contacts, QR ----------------------------------------

def test_contacts_include_other_demo_user_but_not_self(client):
    payees = client.get("/api/me").get_json()["payees"]
    assert payees["newuser@mockbank"] == "Demo New User"
    assert "senior@mockbank" not in payees


def test_lookup_finds_user_by_phone(client):
    d = client.post("/api/lookup", json={"phone": "9000000002"}).get_json()
    assert d == {"vpa": "newuser@mockbank", "name": "Demo New User"}


def test_lookup_fails_for_own_or_unknown_number(client):
    assert client.post("/api/lookup", json={"phone": "9000000001"}).status_code == 404
    assert client.post("/api/lookup", json={"phone": "9111111111"}).status_code == 404


def test_saved_contact_appears_in_payees(client):
    assert client.post("/api/contacts", json={"vpa": "ravi@mockbank", "name": "Uncle Ravi"}).status_code == 200
    assert client.get("/api/me").get_json()["payees"]["ravi@mockbank"] == "Uncle Ravi"


def test_saved_contact_validation(client):
    assert client.post("/api/contacts", json={"vpa": "bad", "name": "X"}).status_code == 400
    assert client.post("/api/contacts", json={"vpa": "ravi@mockbank", "name": ""}).status_code == 400


def test_qr_code_is_read():
    with trustpath.app.test_client() as c:
        d = c.post("/api/qr", json={"data": "upi://pay?pa=ravi@mockbank&pn=Ravi%20Stores&am=250"}).get_json()
        assert d == {"vpa": "ravi@mockbank", "name": "Ravi Stores", "amount": "250"}


def test_qr_code_rejects_other_text():
    with trustpath.app.test_client() as c:
        assert c.post("/api/qr", json={"data": "https://example.com"}).status_code == 400
        assert c.post("/api/qr", json={"data": "upi://pay?pa=not-valid"}).status_code == 400


# ---- Payments -----------------------------------------------------------------

def test_coached_payment_scores_75_and_is_protected(client):
    # Proposal example: active call + first-time payee + large amount -> 75 -> Protect.
    d = pay(client, vpa="priya@mockbank", amount=12000,
            signals={"active_call": True}, confirmed=True).get_json()
    assert d["score"] == 75
    assert d["decision"] == "Protect"
    assert d["paid"] is False
    assert "1930" in d["message"]


def test_blocked_payment_is_recorded_as_alert(client):
    pay(client, vpa="priya@mockbank", amount=12000, signals={"active_call": True}, confirmed=True)
    alerts = client.get("/api/me").get_json()["alerts"]
    assert any("Blocked a payment" in a for a in alerts)


def test_small_known_payment_is_allowed_and_paid(client):
    trustpath.PAID_TO["senior"] = {"ravi@mockbank": 0}  # already paid before, so not first-time
    d = pay(client, vpa="ravi@mockbank", amount=500).get_json()
    assert d["decision"] == "Allow"
    assert d["paid"] is True
    assert d["balance"] == 49500


def test_payment_appears_in_history_with_id_and_status(client):
    pay(client, vpa="ravi@mockbank", amount=300)
    history = client.get("/api/me").get_json()["history"]
    assert history[0]["type"] == "sent"
    assert history[0]["amount"] == 300
    assert history[0]["status"] == "Success"
    assert history[0]["id"] > 0
    assert "Demo Bank" in history[0]["account"]


def test_payment_from_second_account_debits_that_account(client):
    d = pay(client, vpa="ravi@mockbank", amount=500, account=1).get_json()
    assert d["paid"] is True
    assert trustpath.USERS["senior"]["accounts"][1]["balance"] == 11500
    assert trustpath.USERS["senior"]["accounts"][0]["balance"] == 50000


def test_bad_account_index_is_rejected(client):
    assert pay(client, vpa="ravi@mockbank", amount=500, account=5).status_code == 400


def test_first_time_small_payment_scores_20_and_is_allowed(client):
    d = pay(client, vpa="ravi@mockbank", amount=500).get_json()
    assert d["score"] == 20 and d["decision"] == "Allow"  # first-time alone stays under Warn


def test_reported_new_payee_is_protected(client):
    # Reported by 6 users (+30), new payee (+15), many senders (+15), first time (+20) = 80.
    d = pay(client, vpa="helpdesk@mockbank", amount=500).get_json()
    assert d["score"] == 80
    assert d["decision"] == "Protect"


def test_new_account_large_payment_needs_confirmation():
    # New account (+15), first time (+20), large (+20) = 55 -> Pause.
    trustpath.USERS["newuser"].update(verified=True, pin="1111", device_verified=True)
    with trustpath.app.test_client() as c:
        login_pin(c, "newuser")
        d = pay(c, vpa="ravi@mockbank", amount=20000).get_json()
        assert d["decision"] == "Pause"
        assert d["paid"] is False
        d = pay(c, vpa="ravi@mockbank", amount=20000, confirmed=True).get_json()
        assert d["paid"] is True


def test_paying_a_demo_user_credits_them(client):
    # Rating 2 (+35) and first time (+20) = 55 -> Pause, so it needs confirmation.
    d = pay(client, vpa="newuser@mockbank", amount=1000, confirmed=True).get_json()
    assert d["paid"] is True
    assert trustpath.USERS["newuser"]["accounts"][0]["balance"] == 26000


def test_invalid_upi_id_is_rejected(client):
    assert pay(client, vpa="not-a-upi-id", amount=100).status_code == 400


def test_self_payment_is_rejected(client):
    assert pay(client, vpa="senior@mockbank", amount=100).status_code == 400


def test_vpn_blocks_payment(client):
    r = pay(client, vpa="ravi@mockbank", amount=100, signals={"vpn_on": True})
    assert r.status_code == 403


def test_insufficient_balance_is_rejected(client):
    assert pay(client, vpa="ravi@mockbank", amount=60000).status_code == 400


def test_report_increases_count(client):
    r = client.post("/api/report", json={"vpa": "ravi@mockbank"})
    assert r.get_json()["reports"] == 1


# ---- Requests -----------------------------------------------------------------

def test_request_money_shows_up_for_the_payer(client):
    r = client.post("/api/request", json={"vpa": "newuser@mockbank", "amount": 400, "note": "lunch"})
    assert r.status_code == 200
    client.post("/api/logout")
    trustpath.USERS["newuser"].update(verified=True, pin="1111", device_verified=True)
    login_pin(client, "newuser")
    reqs = client.get("/api/me").get_json()["requests"]
    assert reqs[0]["amount"] == 400
    assert reqs[0]["payee_name"] == "Demo Senior"


def test_paying_a_request_marks_it_paid(client):
    client.post("/api/request", json={"vpa": "newuser@mockbank", "amount": 400})
    trustpath.USERS["newuser"].update(verified=True, pin="1111", device_verified=True)
    client.post("/api/logout")
    login_pin(client, "newuser")
    req_id = client.get("/api/me").get_json()["requests"][0]["id"]
    d = pay(client, vpa="senior@mockbank", amount=400, request_id=req_id, confirmed=True).get_json()
    assert d["paid"] is True
    assert client.get("/api/me").get_json()["requests"] == []


def test_request_with_wrong_amount_cannot_be_paid(client):
    client.post("/api/request", json={"vpa": "newuser@mockbank", "amount": 400})
    trustpath.USERS["newuser"].update(verified=True, pin="1111", device_verified=True)
    client.post("/api/logout")
    login_pin(client, "newuser")
    req_id = client.get("/api/me").get_json()["requests"][0]["id"]
    r = pay(client, vpa="senior@mockbank", amount=500, request_id=req_id, confirmed=True)
    assert r.status_code == 400


def test_request_only_to_registered_users(client):
    assert client.post("/api/request", json={"vpa": "ravi@mockbank", "amount": 100}).status_code == 400


# ---- Scam awareness hub -------------------------------------------------------

def test_scam_tips_are_listed():
    with trustpath.app.test_client() as c:
        assert len(c.get("/api/scam-hub").get_json()["tips"]) == 4


def test_scam_hub_answers_otp_question():
    with trustpath.app.test_client() as c:
        d = c.post("/api/scam-hub", json={"q": "someone asked for my OTP"}).get_json()
        assert "OTP or UPI PIN" in d["answer"]


def test_scam_hub_falls_back_to_default():
    with trustpath.app.test_client() as c:
        d = c.post("/api/scam-hub", json={"q": "what is the weather"}).get_json()
        assert "1930" in d["answer"]


# ---- Billers and credit score -------------------------------------------------

def test_billers_are_not_in_contacts_but_listed_separately(client):
    d = client.get("/api/me").get_json()
    assert "mobile@mockbank" not in d["payees"]
    assert d["billers"]["mobile@mockbank"]


def test_bill_payment_needs_a_consumer_number(client):
    assert pay(client, vpa="electricity@mockbank", amount=800).status_code == 400
    assert pay(client, vpa="electricity@mockbank", amount=800, ref="ab").status_code == 400


def test_bill_payment_saves_the_reference(client):
    d = pay(client, vpa="electricity@mockbank", amount=800, ref="BIL-123456").get_json()
    assert d["paid"] is True
    assert client.get("/api/me").get_json()["history"][0]["ref"] == "BIL-123456"


def test_normal_payment_has_empty_ref(client):
    pay(client, vpa="ravi@mockbank", amount=100)
    assert client.get("/api/me").get_json()["history"][0]["ref"] == ""


def test_demo_credit_score_exists_only_for_established_users(client):
    assert client.get("/api/me").get_json()["profile"]["cibil"] == 768
    trustpath.USERS["newuser"].update(verified=True, pin="1111", device_verified=True)
    with trustpath.app.test_client() as c:
        login_pin(c, "newuser")
        assert c.get("/api/me").get_json()["profile"]["cibil"] is None


# ---- News feed, community reports and the review desk -------------------------

import io
import json
from datetime import date

PNG = b"\x89PNG\r\n\x1a\n" + b"fake-image-data"
STORY = "A caller said my account was blocked and asked me to install an app to fix it."


def submit(client, files=(), **over):
    data = {"title": "Fake bank caller", "story": STORY, "kind": "victim", "consent": "yes"}
    data.update(over)
    data["files"] = [(io.BytesIO(body), name) for name, body in files]
    return client.post("/api/news/submit", data=data, content_type="multipart/form-data")


def admin_client():
    c = trustpath.app.test_client()
    assert c.post("/api/admin/login", json={"password": trustpath.ADMIN_PASSWORD}).status_code == 200
    return c


def review(client, **body):
    return client.post("/api/admin/review", json=body)


def community(client):
    return [i for i in client.get("/api/news").get_json()["items"] if i["category"] == "community"]


def test_news_needs_login():
    with trustpath.app.test_client() as c:
        assert c.get("/api/news").status_code == 401


def test_curated_news_is_well_formed(client):
    items = client.get("/api/news").get_json()["items"]
    assert len(items) >= 8
    assert len({i["id"] for i in items}) == len(items)
    for it in items:
        for key in ("id", "title", "summary", "source", "url", "date", "category"):
            assert it[key]
        assert it["url"].startswith("https://")
        date.fromisoformat(it["date"])
    assert {"fraud", "upi", "bank"} <= {i["category"] for i in items}
    dates = [i["date"] for i in items]
    assert dates == sorted(dates, reverse=True)


def test_new_flag_depends_on_age():
    assert trustpath.is_new(date.today().isoformat()) is True
    assert trustpath.is_new("2020-01-01") is False


def test_report_needs_login():
    with trustpath.app.test_client() as c:
        assert submit(c).status_code == 401


def test_report_with_proof_is_saved_as_pending(client):
    r = submit(client, files=[("proof.png", PNG)])
    assert r.status_code == 200
    d = r.get_json()
    assert d["status"] == "pending" and d["files"] == 1
    assert client.get("/api/news/mine").get_json()["reports"][0]["title"] == "Fake bank caller"
    assert community(client) == []  # not published until TrustPath approves


def test_report_works_without_files(client):
    assert submit(client).status_code == 200


@pytest.mark.parametrize("over", [{"title": "abc"}, {"story": "too short"}, {"kind": "other"},
                                  {"consent": ""}, {"amount": "abc"}, {"amount": "-5"}])
def test_report_validation(client, over):
    assert submit(client, **over).status_code == 400


def test_file_must_match_its_extension(client):
    assert submit(client, files=[("evil.png", b"<script>alert(1)</script>")]).status_code == 400


def test_disallowed_file_types_are_refused(client):
    assert submit(client, files=[("evil.exe", b"MZ" + b"0" * 20)]).status_code == 400
    assert submit(client, files=[("page.html", b"<html></html>")]).status_code == 400


def test_too_many_files(client):
    six = [(f"p{i}.png", PNG) for i in range(6)]
    assert submit(client, files=six).status_code == 400


def test_oversized_file_is_refused(client, monkeypatch):
    monkeypatch.setattr(trustpath, "MAX_FILE_BYTES", 10)
    assert submit(client, files=[("proof.png", PNG)]).status_code == 400


def test_a_bad_file_saves_nothing(client, tmp_path):
    r = submit(client, files=[("good.png", PNG), ("bad.png", b"nope")])
    assert r.status_code == 400
    assert list(tmp_path.iterdir()) == [] and trustpath.SUBMISSIONS == []


def test_pending_reports_are_capped(client):
    for _ in range(trustpath.MAX_PENDING):
        assert submit(client).status_code == 200
    assert submit(client).status_code == 429


def test_proof_files_are_private(client):
    submit(client, files=[("proof.png", PNG)])
    url = "/api/files/" + trustpath.SUBMISSIONS[0]["files"][0]["stored"]
    owner = client.get(url)
    assert owner.status_code == 200 and owner.data == PNG
    with trustpath.app.test_client() as anon:
        assert anon.get(url).status_code == 403
    trustpath.USERS["newuser"].update(verified=True, pin="1111")
    with trustpath.app.test_client() as other:
        login_pin(other, "newuser")
        assert other.get(url).status_code == 403
    assert admin_client().get(url).status_code == 200


def test_unknown_files_are_not_found(client):
    assert client.get("/api/files/nope.png").status_code == 404
    assert client.get("/api/files/..%2Fapp.py").status_code == 404


def test_admin_login_checks_the_password():
    with trustpath.app.test_client() as c:
        assert c.post("/api/admin/login", json={"password": "wrong"}).status_code == 401
        assert c.post("/api/admin/login", json={"password": "é"}).status_code == 401  # non-ASCII is fine


def test_review_desk_is_for_reviewers_only(client):
    assert client.get("/api/admin/queue").status_code == 403
    assert review(client, id=1, decision="approve").status_code == 403


def test_queue_shows_reporter_and_proof_to_reviewers(client):
    submit(client, files=[("proof.png", PNG)])
    d = admin_client().get("/api/admin/queue").get_json()
    assert "Demo Senior" in d["pending"][0]["reporter"]
    assert d["pending"][0]["files"][0]["image"] is True


def test_approval_publishes_anonymously_and_awards_points(client):
    submit(client, files=[("proof.png", PNG)], amount="2500")
    sid = trustpath.SUBMISSIONS[0]["id"]
    d = review(admin_client(), id=sid, decision="approve", points=75).get_json()
    assert d["status"] == "approved"
    assert client.get("/api/me").get_json()["profile"]["points"] == 75
    published = community(client)
    assert published[0]["title"] == "Fake bank caller" and published[0]["amount"] == 2500
    assert "Demo Senior" not in json.dumps(published) and "9000000001" not in json.dumps(published)
    assert any("+75 points" in a for a in client.get("/api/me").get_json()["alerts"])


def test_approval_defaults_to_points_by_scam_size(client):
    submit(client, amount="25000")
    review(admin_client(), id=trustpath.SUBMISSIONS[0]["id"], decision="approve")
    assert trustpath.USERS["senior"]["points"] == 50


def test_rejection_gives_no_points_and_is_not_published(client):
    submit(client)
    sid = trustpath.SUBMISSIONS[0]["id"]
    review(admin_client(), id=sid, decision="reject", reason="No proof attached")
    assert trustpath.USERS["senior"]["points"] == 0
    assert community(client) == []
    mine = client.get("/api/news/mine").get_json()["reports"][0]
    assert mine["status"] == "rejected" and mine["reason"] == "No proof attached"


def test_rejection_needs_a_reason(client):
    submit(client)
    r = review(admin_client(), id=trustpath.SUBMISSIONS[0]["id"], decision="reject", reason="")
    assert r.status_code == 400


def test_points_must_be_in_range_and_report_stays_pending(client):
    submit(client)
    sid = trustpath.SUBMISSIONS[0]["id"]
    admin = admin_client()
    for bad in (-1, 9, 501, "lots"):
        assert review(admin, id=sid, decision="approve", points=bad).status_code == 400
    assert trustpath.SUBMISSIONS[0]["status"] == "pending"


def test_a_report_cannot_be_reviewed_twice(client):
    submit(client)
    sid = trustpath.SUBMISSIONS[0]["id"]
    admin = admin_client()
    assert review(admin, id=sid, decision="approve").status_code == 200
    assert review(admin, id=sid, decision="approve").status_code == 409
    assert trustpath.USERS["senior"]["points"] == trustpath.MIN_POINTS  # paid once


def test_review_of_unknown_report_or_decision(client):
    submit(client)
    admin = admin_client()
    assert review(admin, id=9999, decision="approve").status_code == 404
    assert review(admin, id=trustpath.SUBMISSIONS[0]["id"], decision="maybe").status_code == 400


# ---- Payee rating ----

def stars(vpa):
    return trustpath.payee_rating(vpa)["rating"]


def test_demo_payee_ratings():
    assert {v: stars(v) for v in ["ravi@mockbank", "priya@mockbank", "meena@mockbank", "kiran@mockbank",
                                  "newuser@mockbank", "senior@mockbank", "helpdesk@mockbank",
                                  "mobile@mockbank", "nobody@mockbank"]} == {
        "ravi@mockbank": 5, "priya@mockbank": 4, "meena@mockbank": 3, "kiran@mockbank": 3,
        "newuser@mockbank": 1, "senior@mockbank": 5, "helpdesk@mockbank": 1,
        "mobile@mockbank": 5, "nobody@mockbank": None}


def test_reports_cap_the_rating_even_for_an_old_busy_account():
    for n, cap in ((1, 3), (2, 2), (3, 1)):
        trustpath.REPORTS["ravi@mockbank"] = n
        assert stars("ravi@mockbank") == cap


def test_young_account_is_capped():
    s = trustpath.payee_stats("ravi@mockbank")
    s.update(account_age_days=5)
    assert trustpath.rate(s)["rating"] == 2
    s.update(account_age_days=20)
    assert trustpath.rate(s)["rating"] == 2  # the retrained formula already scores a 20-day-old ID low
    s.update(account_age_days=730)
    assert trustpath.rate(s)["rating"] == 5


def test_many_senders_from_many_states_with_big_sums_lowers_rating():
    s = trustpath.payee_stats("priya@mockbank")
    base = trustpath.rate(s)["score"]
    s.update(senders_24h=15, states_24h=6, received_24h=90000)
    r = trustpath.rate(s)
    assert r["score"] == base - 35 and any("states" in x["text"] for x in r["reasons"])
    s["merchant"] = True  # verified shops are exempt
    assert trustpath.rate(s)["score"] == base


def test_live_payments_feed_the_rating(client):
    pay(client, vpa="meena@mockbank", amount=500, confirmed=True)
    assert len(trustpath.INBOUND["meena@mockbank"]) == 1
    assert trustpath.payee_stats("meena@mockbank")["txn_count"] == 31
    for i in range(12):
        trustpath.INBOUND["meena@mockbank"].append(
            {"t": time.time(), "sender": f"u{i}", "state": f"S{i % 5}", "amount": 6000})
    assert stars("meena@mockbank") <= 2


def test_old_inbound_does_not_count_as_recent():
    trustpath.INBOUND["priya@mockbank"] = [
        {"t": time.time() - 3 * 86400, "sender": "x", "state": "Goa", "amount": 99999}]
    assert trustpath.payee_stats("priya@mockbank")["received_24h"] == 1500


def test_payee_endpoint(client):
    d = client.post("/api/payee", json={"vpa": "helpdesk@mockbank"}).get_json()
    assert d["rating"] == 1 and d["rated"] and d["reasons"][0]["good"] is False
    d = client.post("/api/payee", json={"vpa": "stranger@okbank"}).get_json()
    assert d["rating"] is None and not d["rated"]
    assert client.post("/api/payee", json={"vpa": "bad"}).status_code == 400
    assert trustpath.app.test_client().post("/api/payee", json={"vpa": "ravi@mockbank"}).status_code == 401


def test_me_has_ratings_and_own_rating(client):
    d = client.get("/api/me").get_json()
    assert d["ratings"]["ravi@mockbank"] == 5 and d["profile"]["rating"]["rating"] == 5


def test_rating_drives_risk_points(client):
    r = pay(client, vpa="helpdesk@mockbank", amount=500).get_json()
    assert r["decision"] == "Protect" and any("rating is 1/5" in x for x in r["reasons"])
    r = pay(client, vpa="stranger@okbank", amount=500).get_json()
    assert any("not rated" in x for x in r["reasons"])


def test_report_needs_login_and_counts_once_per_user(client):
    assert trustpath.app.test_client().post("/api/report", json={"vpa": "ravi@mockbank"}).status_code == 401
    assert client.post("/api/report", json={"vpa": "ravi@mockbank"}).get_json()["reports"] == 1
    assert client.post("/api/report", json={"vpa": "ravi@mockbank"}).get_json()["reports"] == 1
    assert client.post("/api/report", json={"vpa": "senior@mockbank"}).status_code == 400


def test_points_and_news_stories_do_not_change_the_rating(client):
    before = trustpath.payee_rating("senior@mockbank")
    trustpath.USERS["senior"]["points"] = 500
    trustpath.SUBMISSIONS.append({"user": "senior", "status": "approved", "points": 500, "title": "x", "files": []})
    assert trustpath.payee_rating("senior@mockbank") == before


# ---- New-account limits, location, VPN, link bank ----

def new_account(hours):
    trustpath.USERS["newuser"].update(verified=True, pin="1111", device_verified=True, account_age_days=0,
                                      created_at=time.time() - hours * 3600)
    c = trustpath.app.test_client()
    login_pin(c, "newuser")
    return c


def test_first_six_hours_payment_must_be_under_5000():
    c = new_account(2)
    assert pay(c, vpa="ravi@mockbank", amount=5000, confirmed=True).get_json()["decision"] == "Limit"
    assert pay(c, vpa="ravi@mockbank", amount=4999, confirmed=True).get_json()["decision"] != "Limit"


def test_between_6_and_24_hours_up_to_10000_then_call():
    c = new_account(10)
    assert pay(c, vpa="priya@mockbank", amount=10000, confirmed=True).get_json()["decision"] != "Call"
    r = pay(c, vpa="priya@mockbank", amount=10001, confirmed=True).get_json()
    assert r["decision"] == "Call" and r["paid"] is False and "call" in r["message"]
    assert len(trustpath.VERIFICATIONS) == 1
    pay(c, vpa="priya@mockbank", amount=10001, confirmed=True)  # asking again does not queue a second call
    assert len(trustpath.VERIFICATIONS) == 1


def test_after_24_hours_old_limits_no_longer_apply():
    c = new_account(25)
    assert pay(c, vpa="priya@mockbank", amount=10001, confirmed=True).get_json()["decision"] != "Call"


def test_trustpath_call_approval_lets_payment_through_once():
    c = new_account(10)
    pay(c, vpa="priya@mockbank", amount=12000, confirmed=True)
    admin = admin_client()
    q = admin.get("/api/admin/queue").get_json()["calls"]
    assert q[0]["status"] == "pending" and "9000000002" in q[0]["who"]
    assert admin.post("/api/admin/call", json={"id": q[0]["id"], "decision": "approved"}).status_code == 200
    assert pay(c, vpa="priya@mockbank", amount=12000, confirmed=True).get_json()["paid"] is True
    assert pay(c, vpa="priya@mockbank", amount=12000, confirmed=True).get_json()["decision"] == "Call"


def test_declined_call_keeps_payment_blocked():
    c = new_account(10)
    pay(c, vpa="priya@mockbank", amount=12000)
    admin = admin_client()
    vid = admin.get("/api/admin/queue").get_json()["calls"][0]["id"]
    admin.post("/api/admin/call", json={"id": vid, "decision": "declined"})
    assert pay(c, vpa="priya@mockbank", amount=12000, confirmed=True).get_json()["paid"] is False


def test_calls_are_for_reviewers_only(client):
    assert client.get("/api/admin/queue").status_code == 403
    assert client.post("/api/admin/call", json={"id": 1, "decision": "approved"}).status_code == 403


def test_new_account_cannot_receive_big_sums(client):
    trustpath.USERS["newuser"].update(created_at=time.time() - 3600, account_age_days=0)
    assert pay(client, vpa="newuser@mockbank", amount=5000, confirmed=True).get_json()["decision"] == "Limit"
    trustpath.USERS["newuser"].update(created_at=time.time() - 10 * 3600)
    assert pay(client, vpa="newuser@mockbank", amount=10001, confirmed=True).get_json()["decision"] == "Limit"
    assert pay(client, vpa="newuser@mockbank", amount=9000, confirmed=True).get_json()["paid"] is True


def test_location_is_compulsory(client):
    r = client.post("/api/pay", json={"vpa": "ravi@mockbank", "amount": 100})
    assert r.status_code == 403 and "location" in r.get_json()["error"].lower()
    r = client.post("/api/pay", json={"vpa": "ravi@mockbank", "amount": 100, "location": {"lat": 999, "lng": 0}})
    assert r.status_code == 403
    assert pay(client, vpa="ravi@mockbank", amount=100).status_code == 200


def test_link_bank_first_time_upi_user_creates_pin():
    with trustpath.app.test_client() as c:
        assert first_time_setup(c, "9000000002", "demo-newuser").status_code == 200
        u = trustpath.USERS["newuser"]
        assert u["created_at"] is not None and u["accounts"][0]["bank"] == "Demo Bank" and u["imported"] is None
        assert c.post("/api/link-bank", json={"bank": "Nope", "pin": "2468"}).status_code == 400


def signup_existing_upi_user():
    c = trustpath.app.test_client()
    start = c.post("/api/start", json={"phone": "9000000002"}).get_json()
    c.post("/api/otp", json={"otp": start["demo_sms"].split()[-1]})
    c.post("/api/digilocker", json={"dl_id": "demo-newuser", "dl_password": "digilocker"})
    c.post("/api/link-bank", json={"bank": "Sample Bank", "pin": "4321", "existing_upi": True})
    return c


def test_sharing_upi_history_needs_consent_and_lifts_the_rating():
    c = signup_existing_upi_user()
    before = trustpath.payee_rating("newuser@mockbank")
    assert before["rating"] <= 2 and trustpath.USERS["newuser"]["imported"] is None  # nothing without consent
    d = c.post("/api/aa/approve").get_json()
    assert d["consent"]["status"] == "active" and d["consent"]["txn_count"] > 100
    assert d["rating"]["rating"] == 5
    assert any("another app" in r["text"] for r in d["rating"]["reasons"])
    assert c.post("/api/aa/approve").status_code == 400  # already shared


def test_revoking_consent_removes_the_boost():
    c = signup_existing_upi_user()
    c.post("/api/aa/approve")
    d = c.post("/api/aa/revoke").get_json()
    assert d["consent"]["status"] == "revoked" and d["rating"]["rating"] <= 2
    assert trustpath.USERS["newuser"]["imported"] is None
    assert c.post("/api/aa/revoke").status_code == 400


def test_only_upi_rows_in_the_window_are_counted(tmp_path):
    rows = [{"date": date.today().isoformat(), "mode": "UPI", "type": "debit", "amount": 5, "counterparty": "a"},
            {"date": "2001-01-01", "mode": "UPI", "type": "debit", "amount": 5, "counterparty": "old"},
            {"date": date.today().isoformat(), "mode": "NEFT", "type": "debit", "amount": 5, "counterparty": "b"}]
    f = tmp_path / "aa.json"
    f.write_text(json.dumps({"9000000002": rows}))
    trustpath.app.config["AA_FILE"] = f
    try:
        c = signup_existing_upi_user()
        assert c.post("/api/aa/approve").get_json()["consent"]["txn_count"] == 1
    finally:
        trustpath.app.config.pop("AA_FILE")


def test_no_statement_means_no_history():
    with trustpath.app.test_client() as c:
        login_pin(c, "senior")  # the sample file has no statement for this number
        assert c.post("/api/aa/approve").status_code == 404
    assert trustpath.app.test_client().post("/api/aa/approve").status_code == 401


def test_first_six_hours_cap_is_a_running_total():
    c = new_account(2)
    assert pay(c, vpa="ravi@mockbank", amount=3000, confirmed=True).get_json()["paid"] is True
    r = pay(c, vpa="ravi@mockbank", amount=2000, confirmed=True).get_json()  # total would be 5000
    assert r["decision"] == "Limit" and "₹1,999" in r["message"]
    assert pay(c, vpa="ravi@mockbank", amount=1999, confirmed=True).get_json()["paid"] is True


def test_six_to_24_hour_cap_is_a_running_total_and_then_needs_a_call():
    c = new_account(10)
    assert pay(c, vpa="ravi@mockbank", amount=6000, confirmed=True).get_json()["paid"] is True
    assert pay(c, vpa="ravi@mockbank", amount=4000, confirmed=True).get_json()["paid"] is True  # total 10,000
    assert pay(c, vpa="ravi@mockbank", amount=1, confirmed=True).get_json()["decision"] == "Call"


def test_receiving_cap_is_a_running_total(client):
    trustpath.USERS["newuser"].update(created_at=time.time() - 3600, account_age_days=0)
    assert pay(client, vpa="newuser@mockbank", amount=3000, confirmed=True).get_json()["paid"] is True
    r = pay(client, vpa="newuser@mockbank", amount=2000, confirmed=True).get_json()
    assert r["decision"] == "Limit" and "₹1,999" in r["message"]


def test_add_bank_account_needs_the_pin(client):
    assert client.post("/api/accounts", json={"bank": "Example Bank", "pin": "0000"}).status_code == 401
    r = client.post("/api/accounts", json={"bank": "Example Bank", "pin": "1234"})
    assert r.status_code == 200 and len(r.get_json()["accounts"]) == 3
    assert client.post("/api/accounts", json={"bank": "Example Bank", "pin": "1234"}).status_code == 400
    assert client.post("/api/accounts", json={"bank": "Nope", "pin": "1234"}).status_code == 400
    assert trustpath.app.test_client().post("/api/accounts", json={"bank": "Demo Bank", "pin": "1"}).status_code == 401


def test_wrong_pins_when_adding_a_bank_lock_the_login_pin(client):
    for _ in range(5):
        r = client.post("/api/accounts", json={"bank": "Example Bank", "pin": "0000"})
    assert r.status_code == 423
    assert client.post("/api/accounts", json={"bank": "Example Bank", "pin": "1234"}).status_code == 423


# ---- Device integrity ----

GOOD = {"verified_boot_state": "green", "bootloader_locked": True}


def test_clean_device_passes_the_check():
    c = trustpath.app.test_client()
    assert c.post("/api/device/check", json={"verdict": GOOD}).get_json() == {"ok": True}
    assert c.post("/api/start", json={"phone": "9000000001"}).status_code == 200


@pytest.mark.parametrize("verdict", [
    {"verified_boot_state": "orange", "bootloader_locked": False},   # unlocked bootloader
    {"verified_boot_state": "yellow", "bootloader_locked": True},    # custom boot key
    {"verified_boot_state": "red", "bootloader_locked": True},       # failed verification
    {"verified_boot_state": "green", "bootloader_locked": False},
    {}, None, "green"])
def test_tampered_or_unreadable_device_is_blocked(verdict):
    c = trustpath.app.test_client()
    r = c.post("/api/device/check", json={"verdict": verdict})
    assert r.status_code == 403 and r.get_json()["code"] == "device_blocked" and "cannot use" in r.get_json()["message"]


def test_blocked_device_is_refused_everywhere_even_if_logged_in():
    c = trustpath.app.test_client()
    login_pin(c, "senior")
    assert c.get("/api/me").status_code == 200
    c.post("/api/device/check", json={"verdict": {"verified_boot_state": "orange", "bootloader_locked": False}})
    for r in (c.get("/api/me"), pay(c, vpa="ravi@mockbank", amount=10), c.post("/api/start", json={"phone": "9000000001"})):
        assert r.status_code == 403 and r.get_json()["code"] == "device_blocked"


def test_unchecked_session_is_refused_when_the_check_is_required():
    trustpath.app.config["REQUIRE_DEVICE_CHECK"] = True
    try:
        c = trustpath.app.test_client()
        assert c.post("/api/start", json={"phone": "9000000001"}).status_code == 403
        c.post("/api/device/check", json={"verdict": GOOD})
        assert c.post("/api/start", json={"phone": "9000000001"}).status_code == 200
        assert c.get("/admin").status_code == 200  # reviewer page is not part of the phone app
    finally:
        trustpath.app.config["REQUIRE_DEVICE_CHECK"] = False


# ---- Trusted person ----

def senior_without_trusted():
    trustpath.USERS["senior"]["trusted"] = None
    c = trustpath.app.test_client()
    login_pin(c, "senior")
    return c


ASHA = {"name": "Asha", "phone": "9822222222", "relation": "Family", "age": 38, "pin": "1234"}


def test_age_is_worked_out_from_the_birth_date(client):
    p = client.get("/api/me").get_json()["profile"]
    assert p["age"] >= 69 and p["needs_trusted"] is False


def test_user_above_60_cannot_pay_without_a_trusted_person():
    c = senior_without_trusted()
    assert c.get("/api/me").get_json()["profile"]["needs_trusted"] is True
    r = pay(c, vpa="ravi@mockbank", amount=100)
    assert r.status_code == 403 and r.get_json()["code"] == "trusted_required"


def test_younger_user_does_not_need_one():
    c = new_account(30)
    assert c.get("/api/me").get_json()["profile"]["needs_trusted"] is False
    assert pay(c, vpa="ravi@mockbank", amount=100, confirmed=True).status_code == 200


def test_trusted_person_must_confirm_with_a_code():
    c = senior_without_trusted()
    d = c.post("/api/trusted", json=ASHA).get_json()
    assert d["trusted"]["status"] == "pending" and d["trusted"]["phone"] == "XXXXXX2222" and "warning" not in d
    assert pay(c, vpa="ravi@mockbank", amount=100).status_code == 403  # pending is not enough
    assert c.post("/api/trusted/confirm", json={"code": "000000"}).status_code == 400
    code = d["demo_sms"].split()[-1]
    assert c.post("/api/trusted/confirm", json={"code": code}).get_json()["needs_trusted"] is False
    assert pay(c, vpa="ravi@mockbank", amount=100).status_code == 200


def test_trusted_person_checks():
    c = senior_without_trusted()
    for change in ({"name": ""}, {"phone": "123"}, {"phone": "9000000001"}, {"relation": "Boss"},
                   {"age": 15}, {"age": "x"}):
        assert c.post("/api/trusted", json={**ASHA, **change}).status_code == 400
    assert c.post("/api/trusted", json={**ASHA, "pin": "0000"}).status_code == 401  # PIN needed every time


def test_trusted_person_aged_50_or_more_gets_a_warning_but_is_accepted():
    c = senior_without_trusted()
    d = c.post("/api/trusted", json={**ASHA, "age": 55}).get_json()
    assert "preferred" in d["warning"] and d["trusted"]["status"] == "pending"


def test_huge_payment_to_a_1_star_payee_calls_the_trusted_person(client):
    r = pay(client, vpa="helpdesk@mockbank", amount=12000, confirmed=True).get_json()
    assert r["decision"] == "Family" and r["paid"] is False and "Asha" in r["message"]
    assert len(trustpath.FAMILY_CALLS) == 1
    pay(client, vpa="helpdesk@mockbank", amount=12000)
    assert len(trustpath.FAMILY_CALLS) == 1  # no second call for the same payment


def test_family_call_not_made_for_small_amounts_or_better_rated_payees(client):
    pay(client, vpa="helpdesk@mockbank", amount=500)          # 1 star but small
    pay(client, vpa="priya@mockbank", amount=12000)           # large but 4 stars
    assert trustpath.FAMILY_CALLS == []


def test_trusted_approval_releases_it_but_other_warning_signs_still_block(client):
    pay(client, vpa="helpdesk@mockbank", amount=12000)
    admin = admin_client()
    cid = admin.get("/api/admin/queue").get_json()["family"][0]["id"]
    row = admin.get("/api/admin/queue").get_json()["family"][0]
    assert "Asha" in row["trusted"] and row["status"] == "pending"
    assert admin.post("/api/admin/family", json={"id": cid, "decision": "approved"}).status_code == 200
    r = pay(client, vpa="helpdesk@mockbank", amount=12000, signals={"active_call": True}).get_json()
    assert r["decision"] == "Protect" and r["paid"] is False   # still being coached on a call: blocked
    pay(client, vpa="helpdesk@mockbank", amount=12000)         # asks again: a new approval is needed
    cid = [c for c in admin.get("/api/admin/queue").get_json()["family"] if c["status"] == "pending"][0]["id"]
    admin.post("/api/admin/family", json={"id": cid, "decision": "approved"})
    r = pay(client, vpa="helpdesk@mockbank", amount=12000, confirmed=True).get_json()
    assert r["paid"] is True and any("trusted person approved" in x for x in r["reasons"])


def test_trusted_decline_keeps_it_blocked(client):
    pay(client, vpa="helpdesk@mockbank", amount=12000)
    admin = admin_client()
    cid = admin.get("/api/admin/queue").get_json()["family"][0]["id"]
    admin.post("/api/admin/family", json={"id": cid, "decision": "declined"})
    assert pay(client, vpa="helpdesk@mockbank", amount=12000, confirmed=True).get_json()["paid"] is False
    assert client.post("/api/admin/family", json={"id": cid, "decision": "approved"}).status_code == 403


def test_payment_is_copied_to_dashboard(client, monkeypatch):
    sent = []
    monkeypatch.setitem(trustpath.app.config, "TESTING", False)
    monkeypatch.setattr(trustpath, "send_to_dashboard", sent.append)
    token = client.get("/api/pay/token").get_json()["token"]
    client.post("/api/pay", json={"token": token, "vpa": "friend@mockbank", "amount": 100,
                                  "location": {"lat": 12.9, "lng": 74.8}})
    for t in trustpath.threading.enumerate():
        if t is not trustpath.threading.current_thread():
            t.join(1)
    assert sent[0]["payee"] == "friend@mockbank" and sent[0]["amount"] == 100 and sent[0]["decision"]


def test_dashboard_down_is_ignored(monkeypatch):
    monkeypatch.setattr(trustpath, "SOC_URL", "http://127.0.0.1:1")
    trustpath.send_to_dashboard({})


def test_sms_reading_app_raises_risk():
    sender = trustpath.USERS["senior"]
    plain = trustpath.assess("senior", sender, "friend@mockbank", 100, {})
    risky = trustpath.assess("senior", sender, "friend@mockbank", 100, {"sms_reader": True})
    assert risky[0] == plain[0] + 25
    assert "An unknown app is reading your SMS messages" in risky[1]


# ---- Traps, payment tokens and tamper reports --------------------------------

def tokened_pay(client, token=None, **signals):
    if token is None:
        token = client.get("/api/pay/token").get_json()["token"]
    return pay(client, vpa="friend@mockbank", amount=100, token=token, signals=signals)


@pytest.fixture
def traps(client, monkeypatch):
    monkeypatch.setitem(trustpath.app.config, "REQUIRE_PAY_TOKEN", True)
    for store in (trustpath.PAY_TOKENS, trustpath.SESSION_VERSION, trustpath.CASES):
        store.clear()
    yield client
    trustpath.SESSION_VERSION.clear()
    trustpath.CASES.clear()


def test_payment_token_works_once(traps):
    token = traps.get("/api/pay/token").get_json()["token"]
    assert tokened_pay(traps, token).status_code == 200
    assert tokened_pay(traps, token).status_code == 403
    assert trustpath.CASES[-1]["kind"] == "RASP_TOKEN_REPLAY"


def test_payment_without_a_token_is_refused(traps):
    assert pay(traps, vpa="friend@mockbank", amount=100).status_code == 403


def test_late_token_is_refused_and_no_money_moves(traps):
    before = trustpath.USERS["senior"]["accounts"][0]["balance"]
    token = traps.get("/api/pay/token").get_json()["token"]
    trustpath.PAY_TOKENS["senior"] = (token, time.time() - 31)
    assert tokened_pay(traps, token).status_code == 403
    assert tokened_pay(traps, delay_token=True).status_code == 403
    assert trustpath.CASES[-1]["kind"] == "RASP_TOKEN_DELAY_REPLAY"
    assert trustpath.USERS["senior"]["accounts"][0]["balance"] == before


def test_bait_route_logs_out_every_session_and_opens_a_case(traps):
    other = trustpath.app.test_client()
    login_pin(other, "senior")
    r = traps.post("/v1/internal/debug_token_bypass", json={"key": "x"})
    assert r.status_code == 503 and r.get_json() == {"error": "Temporary network error"}
    assert traps.get("/api/me").status_code == 401 and other.get("/api/me").status_code == 401
    case = trustpath.CASES[-1]
    assert case["kind"] == "HONEYPOT_TRAP" and case["score"] == 100 and case["session_locked"]
    assert case["case_id"].startswith("RASP_") and case["ip"] and "senior" not in case["user"]
    assert login_pin(traps, "senior").status_code == 200 and traps.get("/api/me").status_code == 200


def test_opening_the_bait_link_does_not_log_the_user_out(traps):
    assert traps.get("/v1/internal/debug_token_bypass").status_code == 503
    assert traps.get("/api/me").status_code == 200


def test_tamper_report_needs_a_known_flag(traps):
    assert traps.post("/v1/honeypot/tamper", json={"flags": ["nonsense"]}).status_code == 400
    assert traps.post("/v1/honeypot/tamper", json={"flags": "frida_detected"}).status_code == 400
    assert not trustpath.CASES and traps.get("/api/me").status_code == 200
    assert traps.post("/v1/honeypot/tamper", json={"flags": ["frida_detected"]}).status_code == 503
    assert trustpath.CASES[-1]["flags"] == ["frida_detected"] and traps.get("/api/me").status_code == 401


def test_trap_alerts_are_capped_per_address(traps):
    for _ in range(25):
        traps.get("/v1/internal/debug_token_bypass")
    assert len(trustpath.CASES) == trustpath.ALERTS_PER_MINUTE


# ---- TrustPath points --------------------------------------------------------

def test_report_points_grow_with_the_amount_lost():
    cases = {None: 10, 0: 10, 999: 10, 1000: 20, 9999: 20, 10000: 50, 99999: 50, 100000: 100, 5_000_000: 100}
    for amount, points in cases.items():
        assert trustpath.report_points(amount) == points, amount


def test_merchant_payment_earns_ten_points_per_hundred_rupees(client):
    d = pay(client, vpa="electricity@mockbank", amount=1250, ref="AB1234", confirmed=True).get_json()
    assert d["paid"] and d["points"] == 125 and trustpath.USERS["senior"]["points"] == 125


def test_paying_a_person_earns_no_points(client):
    d = pay(client, vpa="friend@mockbank", amount=1000, confirmed=True).get_json()
    assert d["paid"] and "points" not in d and trustpath.USERS["senior"]["points"] == 0


def test_redeeming_pays_only_full_hundreds(client):
    user = trustpath.USERS["senior"]
    user["points"], before = 250, user["accounts"][0]["balance"]
    d = client.post("/api/points/redeem", json={}).get_json()
    assert d == {"redeemed": 200, "cash": 20, "points": 50}
    assert user["accounts"][0]["balance"] == before + 20
    assert client.post("/api/points/redeem", json={}).status_code == 400
    assert user["points"] == 50 and user["accounts"][0]["balance"] == before + 20


def test_redeeming_needs_login():
    with trustpath.app.test_client() as c:
        assert c.post("/api/points/redeem", json={}).status_code == 401


def test_safety_bonus_is_given_once(client):
    trustpath.award_once("senior", "adding a trusted person")
    trustpath.award_once("senior", "adding a trusted person")
    assert trustpath.USERS["senior"]["points"] == trustpath.SAFETY_BONUS


@pytest.mark.parametrize("reports, expected", [(0, "Pause"), (1, "Protect")])
def test_verified_merchant_pauses_instead_of_blocking_unless_reported(client, reports, expected):
    trustpath.REPORTS["electricity@mockbank"] = reports
    body = {"vpa": "electricity@mockbank", "amount": 12000, "ref": "CN12345",
            "signals": {"active_call": True, "sms_reader": True}}
    first = pay(client, **body).get_json()
    assert first["score"] >= 75 and first["decision"] == expected and first["paid"] is False
    assert pay(client, **body, confirmed=True).get_json()["paid"] is (expected == "Pause")


def test_review_desk_gets_everything_from_the_app():
    trustpath.CASES.clear()
    with trustpath.app.test_client() as c:
        login_pin(c, "senior")
        c.post("/api/report", json={"vpa": "shop.new@mockbank"})
        c.post("/api/device/check", json={"verdict": {"verified_boot_state": "orange"}})
    assert [x["kind"] for x in trustpath.CASES] == ["DEVICE_BLOCKED"]
    admin = trustpath.app.test_client()
    assert "frame-ancestors" in admin.get("/admin").headers["Content-Security-Policy"]
    admin.post("/api/admin/login", json={"password": trustpath.ADMIN_PASSWORD})
    q = admin.get("/api/admin/queue").get_json()
    assert next(p for p in q["payees"] if p["vpa"] == "shop.new@mockbank")["from_users"] == 1
    assert {u["phone"] for u in q["users"]} == {"9000000001", "9000000002", "9000000003"}
    assert not any("pin" in u for u in q["users"])


def test_tester_account_has_no_payment_cap_but_scam_signals_still_work():
    with trustpath.app.test_client() as c:
        c.post("/api/login/pin", json={"phone": "9000000003", "pin": "3333"})
        body = {"vpa": "priya@mockbank", "amount": 500000, "location": {"lat": 12.9, "lng": 77.6}}
        res = c.post("/api/pay", json={**body, "confirmed": True}).get_json()
        assert res["paid"] is True and "error" not in res
        risky = c.post("/api/pay", json={**body, "signals": {"active_call": True, "screen_share": True,
                                                             "sms_reader": True}}).get_json()
        assert risky["decision"] == "Protect" and risky["paid"] is False


@pytest.fixture
def new_payee():
    # Two days old: 2 stars, so a large first payment still scores 75 with every phone signal off.
    trustpath.PAYEES["friend.new@mockbank"] = {"name": "Friend", "account_age_days": 2, "txn_count": 100,
                                              "senders_24h": 1, "states_24h": 1, "received_24h": 0}
    yield "friend.new@mockbank"
    del trustpath.PAYEES["friend.new@mockbank"]


def test_risky_payment_is_blocked_during_a_call_then_held_then_allowed(client, new_payee):
    body = {"vpa": new_payee, "amount": 12000}
    during = pay(client, **body, signals={"active_call": True, "screen_share": True}, confirmed=True).get_json()
    assert during["decision"] == "Protect" and "try again" in during["message"]
    held = pay(client, **body, confirmed=True).get_json()  # confirming does not skip the wait
    assert held["decision"] == "Hold" and held["paid"] is False
    key = ("senior", new_payee, 12000)
    trustpath.HOLDS[key] -= trustpath.HOLD_SECONDS
    assert pay(client, **body).get_json()["decision"] == "Pause"
    assert pay(client, **body, confirmed=True).get_json()["paid"] is True
    assert not trustpath.HOLDS and not trustpath.FLAGGED


def test_cancelling_a_hold_starts_the_wait_again(client, new_payee):
    body = {"vpa": new_payee, "amount": 12000}
    pay(client, **body, signals={"sms_reader": True, "active_call": True})
    pay(client, **body)
    trustpath.HOLDS[("senior", new_payee, 12000)] -= trustpath.HOLD_SECONDS
    assert client.post("/api/pay/cancel-hold", json={"vpa": new_payee}).status_code == 200
    assert pay(client, **body, confirmed=True).get_json()["decision"] == "Hold"
    assert trustpath.app.test_client().post("/api/pay/cancel-hold", json={}).status_code in (401, 403)


def test_new_payee_with_no_warning_signs_is_paused_not_blocked(client, new_payee):
    d = pay(client, vpa=new_payee, amount=12000).get_json()
    assert d["score"] >= 75 and d["decision"] == "Pause"
    assert pay(client, vpa=new_payee, amount=12000, confirmed=True).get_json()["paid"] is True


def test_blocked_during_a_call_is_held_even_when_the_score_drops(client):
    body = {"vpa": "priya@mockbank", "amount": 12000}
    assert pay(client, **body, signals={"active_call": True, "screen_share": True}).get_json()["decision"] == "Protect"
    held = pay(client, **body, confirmed=True).get_json()
    assert held["score"] < 75 and held["decision"] == "Hold" and held["paid"] is False
    assert pay(client, vpa="priya@mockbank", amount=500, confirmed=True).get_json()["decision"] == "Hold"
    trustpath.HOLDS[("senior", "priya@mockbank", 12000)] -= trustpath.HOLD_SECONDS
    released = pay(client, **body).get_json()
    assert released["decision"] == "Pause" and released["paid"] is False
    assert not any("new account" in r for r in released["reasons"])
    assert pay(client, **body, confirmed=True).get_json()["paid"] is True


def test_screen_share_alone_pauses_and_with_a_new_payee_blocks(client):
    trustpath.PAID_TO["senior"] = {"meena@mockbank": 0}
    sharing = {"screen_share": True}
    assert pay(client, vpa="meena@mockbank", amount=500, signals=sharing).get_json()["decision"] == "Pause"
    trustpath.PAID_TO.clear()
    assert pay(client, vpa="meena@mockbank", amount=500, signals=sharing).get_json()["decision"] == "Protect"


def test_second_new_person_within_a_day_adds_points(client):
    reason = "You already paid another new person in the last 24 hours"
    first = pay(client, vpa="meena@mockbank", amount=500, confirmed=True).get_json()
    assert first["paid"] and reason not in first["reasons"]
    second = pay(client, vpa="priya@mockbank", amount=500).get_json()
    assert reason in second["reasons"] and second["score"] >= 45
    assert reason not in pay(client, vpa="meena@mockbank", amount=500).get_json()["reasons"]  # not new
    trustpath.PAID_TO["senior"] = {"meena@mockbank": time.time() - trustpath.DAY - 60}
    assert reason not in pay(client, vpa="priya@mockbank", amount=500).get_json()["reasons"]


def test_paying_new_shops_does_not_count_as_new_people(client):
    reason = "You already paid another new person in the last 24 hours"
    shop = next(iter(trustpath.BILLERS))
    trustpath.PAID_TO["senior"] = {shop: time.time()}
    assert reason not in pay(client, vpa="priya@mockbank", amount=500).get_json()["reasons"]
    trustpath.PAID_TO["senior"] = {"meena@mockbank": time.time()}
    d = pay(client, vpa=shop, amount=500, ref="AB1234").get_json()
    assert reason not in d["reasons"]


def test_new_phone_and_a_new_payee_is_paused(client):
    d = pay(client, vpa="priya@mockbank", amount=500, signals={"new_device": True}).get_json()
    assert d["decision"] == "Pause" and "New or unverified device" in d["reasons"]
    trustpath.PAID_TO["senior"] = {"priya@mockbank": 0}
    assert pay(client, vpa="priya@mockbank", amount=500, signals={"new_device": True}).get_json()["decision"] == "Warn"
