import base64
import io
from pathlib import Path

import pytest

import app as trustpath
import face
from test_app import first_time_setup, login_pin, reset_state  # noqa: F401  (reset_state is an autouse fixture)

JPEG = b"\xff\xd8\xff" + b"x" * 20
FRAME = {"image": "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()}
YAW = {"center": 0.0, "left": 0.6, "right": -0.6}


@pytest.fixture(autouse=True)
def face_on(tmp_path, monkeypatch, reset_state):  # noqa: F811
    monkeypatch.setitem(trustpath.app.config, "REQUIRE_FACE", True)
    monkeypatch.setitem(trustpath.app.config, "ID_PHOTO_DIR", tmp_path)
    monkeypatch.delenv("TRUSTPATH_FACE", raising=False)
    trustpath.FACE_PENDING.clear()
    trustpath.FACE_FAILS.clear()
    (tmp_path / "9000000001_aadhaar.jpg").write_bytes(JPEG + b"id")
    return tmp_path


@pytest.fixture
def ai(monkeypatch):
    """A pretend model: the test says what the camera sees and how alike it is to the ID."""
    state = {"pose": "center", "score": 0.8, "turn_score": 0.8, "count": 1}

    def analyse(data):
        return {"count": state["count"], "width": 0.4, "yaw": YAW[state["pose"]], "feature": "id" if data.endswith(b"id") else state["pose"]}

    monkeypatch.setattr(face, "ready", lambda: True)
    monkeypatch.setattr(face, "analyse", analyse)
    monkeypatch.setattr(face, "similarity",
                        lambda a, b: state["turn_score"] if b in ("left", "right") else state["score"])
    return state


def look(c, ai, started):
    for step in started["steps"]:
        ai["pose"] = step
        reply = c.post("/api/face/frame", json=FRAME).get_json()
    return reply


def logged_in(c):
    return c.get("/api/me").status_code == 200


def reviewer():
    a = trustpath.app.test_client()
    a.post("/api/admin/login", json={"password": trustpath.ADMIN_PASSWORD})
    return a


def test_pin_alone_does_not_log_in_and_a_match_does(ai):
    with trustpath.app.test_client() as c:
        started = login_pin(c, "senior").get_json()
        assert started["status"] == "face" and sorted(started["steps"]) == ["center", "left", "right"]
        assert not logged_in(c)
        assert c.post("/api/login/fingerprint", json={"phone": "9000000001"}).get_json()["status"] == "face"
        started = login_pin(c, "senior").get_json()
        assert look(c, ai, started)["status"] == "approved"
        assert logged_in(c) and not trustpath.FACE_PENDING


def test_head_must_turn_the_way_asked_with_one_face(ai):
    with trustpath.app.test_client() as c:
        login_pin(c, "senior")
        c.post("/api/face/frame", json=FRAME)
        reply = c.post("/api/face/frame", json=FRAME).get_json()  # still looking straight
        assert reply["done"] == 1 and reply["hint"] == "hold"
        ai["count"] = 2
        assert c.post("/api/face/frame", json=FRAME).get_json()["hint"] == "many"
        assert c.post("/api/face/frame", json={"image": "data:text/plain;base64,aGk="}).status_code == 400


def test_clear_mismatch_is_rejected_then_locked(ai):
    ai["score"] = 0.1
    with trustpath.app.test_client() as c:
        for _ in range(3):
            assert look(c, ai, login_pin(c, "senior").get_json())["status"] == "rejected"
        assert not logged_in(c)
        assert login_pin(c, "senior").status_code == 423


def pending(admin):
    return admin.get("/api/admin/faces").get_json()["waiting"][0]


def decide(admin, decision):
    return admin.post("/api/admin/face", json={"id": pending(admin)["id"], "decision": decision})


@pytest.mark.parametrize("change", [{"score": 0.3}, {"turn_score": 0.05}])
def test_unsure_gets_in_without_payments_until_approved(ai, change):
    ai.update(change)
    admin = reviewer()
    with trustpath.app.test_client() as c:
        assert look(c, ai, login_pin(c, "senior").get_json())["status"] == "review"
        me = c.get("/api/me").get_json()
        assert me["profile"]["face_pending"] is True
        for path in trustpath.FACE_LOCKED:
            reply = c.post(path, json={})
            assert reply.status_code == 403 and reply.get_json()["code"] == "face_pending", path
        assert set(pending(admin)["frames"]) == {"center", "left", "right"}
        assert c.post("/api/admin/face", json={"id": pending(admin)["id"], "decision": "approved"}).status_code == 403
        assert decide(admin, "approved").status_code == 200
        assert c.get("/api/me").get_json()["profile"]["face_pending"] is False
        assert c.post("/api/trusted", json={}).get_json().get("code") != "face_pending"


def test_declined_logs_out_and_no_model_means_no_payments(monkeypatch):
    monkeypatch.setattr(face, "ready", lambda: False)
    admin = reviewer()
    with trustpath.app.test_client() as c:
        login_pin(c, "senior")
        for _ in range(3):
            reply = c.post("/api/face/frame", json=FRAME).get_json()
        assert reply["status"] == "review" and c.post("/api/pay", json={}).status_code == 403
        decide(admin, "declined")
        gone = c.get("/api/me")
        assert gone.status_code == 401 and "could not verify" in gone.get_json()["error"]
        assert not logged_in(c)


@pytest.mark.parametrize("lose", ["expired", "forgotten"])
def test_a_waiting_session_never_unlocks_by_itself(ai, lose):
    ai["score"] = 0.3
    with trustpath.app.test_client() as c:
        look(c, ai, login_pin(c, "senior").get_json())
        if lose == "expired":
            next(iter(trustpath.FACE_PENDING.values()))["expires"] = 0
        else:
            trustpath.FACE_PENDING.clear()  # for example after a restart
        assert c.post("/api/pay", json={}).status_code == 401 and not logged_in(c)


@pytest.mark.parametrize("decision", ["approved", "declined"])
def test_first_time_setup_waiting_for_review(ai, face_on, decision):
    with trustpath.app.test_client() as c:
        started = first_time_setup(c, "9000000002", "demo-newuser").get_json()
        assert started["status"] == "face" and trustpath.USERS["newuser"]["verified"] is False
        assert look(c, ai, started)["status"] == "review"  # no ID photo for this person
        assert logged_in(c) and trustpath.USERS["newuser"]["verified"] is True
        admin = reviewer()
        assert decide(admin, "approved").status_code == 400  # nothing to compare with yet
        if decision == "approved":
            (face_on / "9000000002_pan.jpg").write_bytes(JPEG)
        assert decide(admin, decision).status_code == 200
        assert logged_in(c) is (decision == "approved")
        assert trustpath.USERS["newuser"]["verified"] is (decision == "approved")


def test_a_pin_reset_waits_for_approval(ai):
    ai["score"] = 0.3
    with trustpath.app.test_client() as c:
        start = c.post("/api/reset/start", json={"phone": "9000000001"}).get_json()
        c.post("/api/otp", json={"otp": start["demo_sms"].split()[-1]})
        c.post("/api/digilocker", json={"dl_id": "demo-senior", "dl_password": "digilocker"})
        look(c, ai, c.post("/api/set-pin", json={"pin": "5555"}).get_json())
        assert trustpath.USERS["senior"]["pin"] == "1234"
        decide(reviewer(), "approved")
        assert trustpath.USERS["senior"]["pin"] == "5555"


def test_only_a_reviewer_can_set_the_id_photo(ai, face_on):
    def form():
        return {"phone": "9000000001", "doc": "pan", "photo": (io.BytesIO(JPEG), "me.jpg")}

    with trustpath.app.test_client() as c:
        assert c.post("/api/admin/idphoto", data=form()).status_code == 403
    admin = reviewer()
    assert admin.post("/api/admin/idphoto", data=form()).status_code == 200
    assert (face_on / "9000000001_pan.jpg").is_file()
    assert admin.post("/api/admin/idphoto", data={**form(), "phone": "../../x"}).status_code == 400


def test_real_model_on_a_sample_photo():
    matplotlib = pytest.importorskip("matplotlib")
    if not face.ready():
        pytest.skip("face models not downloaded")
    seen = face.analyse((Path(matplotlib.get_data_path()) / "sample_data" / "grace_hopper.jpg").read_bytes())
    assert seen["count"] == 1 and face.similarity(seen["feature"], seen["feature"]) > 0.99
    assert face.analyse(b"not a picture") is None


def test_pose_and_verdict_lines():
    assert [face.pose(y) for y in (0.0, 0.5, -0.5, 0.25)] == ["center", "left", "right", None]
    assert [face.verdict(s) for s in (0.6, 0.3, 0.1)] == ["match", "unsure", "no_match"]
