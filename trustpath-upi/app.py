"""TrustPath UPI: a mock UPI app that checks risk before money moves.

Simulated here: SMS delivery, the DigiLocker service, the fingerprint sensor, the
camera-free QR parsing, bank accounts and money. A real app uses an SMS gateway on
the registered SIM, the DigiLocker API, the phone's secure hardware, and bank rails.
"""
import base64
import hmac
import itertools
import json
import os
import random
import re
import threading
import time
import urllib.request
import uuid
from collections import deque
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from flask import Flask, jsonify, render_template, request, send_from_directory, session
from werkzeug.utils import secure_filename

import bot
import face

app = Flask(__name__)
app.secret_key = "demo-only-change-me"  # shortcut: demo secret, use a real one before any deployment

USERS = {
    "senior": {"name": "Demo Senior", "phone": "9000000001", "pin": "1234", "verified": True,
               "vpa": "senior@mockbank",
               "accounts": [{"bank": "Demo Bank", "last4": "4321", "balance": 50000},
                            {"bank": "Sample Bank", "last4": "8765", "balance": 12000}],
               "account_age_days": 900, "device_verified": True, "cibil": 768, "points": 0,
               "history_txns": 300, "state": "Karnataka", "created_at": None, "imported": None,
               "dob": "1957-04-12", "trusted": None},
    "newuser": {"name": "Demo New User", "phone": "9000000002", "pin": None, "verified": False,
                "vpa": "newuser@mockbank",
                "accounts": [{"bank": "Demo Bank", "last4": "1111", "balance": 25000}],
                "account_age_days": 3, "device_verified": False, "cibil": None, "points": 0,  # new user: no credit history
                "history_txns": 0, "state": "Karnataka", "created_at": None, "imported": None,
                "dob": "2003-06-15", "trusted": None},
    # For trying the scam demo controls: old verified account, no per-payment cap. The risk score still applies.
    "tester": {"name": "Demo Tester", "phone": "9000000003", "pin": "3333", "verified": True,
               "vpa": "tester@mockbank",
               "accounts": [{"bank": "Demo Bank", "last4": "3333", "balance": 100000000}],
               "account_age_days": 900, "device_verified": True, "cibil": 750, "points": 0,
               "history_txns": 300, "state": "Karnataka", "created_at": None, "imported": None,
               "dob": "1995-01-01", "trusted": None, "no_limits": True},
}

# Dummy DigiLocker accounts. The mobile number here must match the registered SIM.
DIGILOCKER = {
    "demo-senior": {"password": "digilocker", "name": "Demo Senior", "dob": "12-04-1957",
                    "mobile": "9000000001", "address": "Sample Street, Karnataka"},
    "demo-newuser": {"password": "digilocker", "name": "Demo New User", "dob": "15-06-2003",
                     "mobile": "9000000002", "address": "Sample Road, Karnataka"},
}

# Seed history for payees that are not demo users. senders_24h, states_24h and received_24h are
# the last-day picture (rupees); merchant=True exempts a verified shop or biller from the spread check.
PAYEES = {
    "ravi@mockbank": {"name": "Ravi Stores", "account_age_days": 1200, "txn_count": 3000,
                      "senders_24h": 40, "states_24h": 3, "received_24h": 20000, "merchant": True},
    "priya@mockbank": {"name": "Priya", "account_age_days": 600, "txn_count": 40,
                       "senders_24h": 3, "states_24h": 1, "received_24h": 1500},
    "meena@mockbank": {"name": "Meena", "account_age_days": 400, "txn_count": 30,
                       "senders_24h": 2, "states_24h": 1, "received_24h": 1000},
    "kiran@mockbank": {"name": "Kiran Traders", "account_age_days": 500, "txn_count": 150,
                       "senders_24h": 5, "states_24h": 2, "received_24h": 8000},
    "helpdesk@mockbank": {"name": "Help Desk Services", "account_age_days": 2, "txn_count": 400,
                          "senders_24h": 320, "states_24h": 12, "received_24h": 800000},
}

# Demo billers for recharges and bills. Kept out of the contacts grid; they need a consumer number.
BILLERS = {vpa: {"name": name, "account_age_days": 1500, "txn_count": 5000, "senders_24h": 60,
                 "states_24h": 10, "received_24h": 200000, "merchant": True} for vpa, name in {
    "mobile@mockbank": "Demo Mobile Recharge",
    "dth@mockbank": "Demo DTH / Cable TV",
    "electricity@mockbank": "Demo Electricity Board",
    "fastag@mockbank": "Demo FASTag Recharge",
    "postpaid@mockbank": "Demo Postpaid Mobile",
    "broadband@mockbank": "Demo Broadband / Landline",
    "appstore@mockbank": "Demo App Store Recharge",
    "creditcard@mockbank": "Demo Credit Card Bill",
}.items()}

SCAM_TIPS = [
    "Your bank and UPI apps never ask for your UPI PIN or OTP.",
    "Do not share your screen or install remote-access apps for a caller.",
    "Refunds never need you to pay money or scan a code.",
    "Do not install apps sent over WhatsApp or SMS. Use the official app store.",
]
# username -> last few assistant messages, and how many AI questions were used (cost cap).
CHATS = {}
AI_USED = {}
AI_LIMIT = 30

# Reports from users about a payee (scam awareness). Two or more is a warning sign.
REPORTS = {"helpdesk@mockbank": 6, "kiran@mockbank": 1}
# vpa -> usernames who reported it (one report per user)
REPORTERS = {}
# vpa -> money received on this app: {t, sender, state, amount}
INBOUND = {}
DAY = 24 * 3600

# sender username -> {payee VPA: when first paid}. Used to tell first-time payees apart.
PAID_TO = {}

# username -> list of transactions, newest first.
TXNS = {}
# username -> saved contacts {vpa: name}
CONTACTS = {}
# payment requests: {id, payer (username), payee_vpa, payee_name, amount, note, status}
REQUESTS = []
# username -> alert texts, newest first
NOTES = {}

# phone -> (wrong PIN count, locked until epoch seconds). Only the PIN path locks; fingerprint does not.
PIN_FAILS = {}
MAX_PIN_TRIES = 5
LOCK_SECONDS = 15 * 60

IDS = itertools.count(1)
VPA_RE = re.compile(r"^[a-zA-Z0-9.\-_]{2,256}@[a-zA-Z]{2,64}$")
REF_RE = re.compile(r"^[A-Za-z0-9\-]{4,30}$")  # consumer or mobile number for bills
MAX_TXN = 100000  # rupees; whole rupees only (shortcut: paise not supported, fine for a demo)
LARGE = 10000
NEW_ACCOUNT_DAYS = 30
# New TrustPath accounts: payments below FIRST_CAP for the first 6 hours, up to SECOND_CAP until 24 hours.
# A larger payment in hours 6-24 needs a TrustPath verification call. Receiving follows the same caps.
FIRST_HOURS, FIRST_CAP = 6, 5000
SECOND_HOURS, SECOND_CAP = 24, 10000
SENIOR_AGE = 60       # users above this age must have a trusted person
PREFERRED_MAX_AGE = 50  # the trusted person should preferably be younger than this
FAMILY_CALLS = []     # calls to a trusted person: {id, user, vpa, amount, status, created}
BANKS = ["Demo Bank", "Sample Bank", "Example Bank"]
# Mock Account Aggregator: with the user's consent, read their UPI history from a sample bank statement.
# shortcut: a real one goes through an RBI-licensed aggregator that sends the statement after consent.
AA_FILE = Path(__file__).parent / "aa_statements.json"
AA_MONTHS, AA_EXPIRY_DAYS = 24, 90
CONSENTS = {}  # username -> {status, approved, expires, txn_count, age_days}
VERIFICATIONS = []  # TrustPath verification calls: {id, user, vpa, amount, status, created}
# A risky payment is slowed down, not refused for ever. Both are in memory: a restart clears them.
HOLD_SECONDS = int(os.environ.get("TRUSTPATH_HOLD_SECONDS", 3600))
FLAG_SECONDS = 24 * 3600
LIVE_SIGNALS = ("active_call", "screen_share", "sms_reader")
FLAGGED = {}  # (username, vpa) -> when a risky payment was stopped with a live signal on
HOLDS = {}  # (username, vpa, amount) -> when the hold started


def log_in(name):
    session.pop("face", None)
    session["user"] = name
    session["sv"] = SESSION_VERSION.get(name, 0)


def current_user():
    name = session.get("user")
    return USERS.get(name) if name else None


def user_by_phone(phone):
    for name, u in USERS.items():
        if u["phone"] == phone:
            return name, u
    return None, None


def username_for_vpa(vpa):
    for name, u in USERS.items():
        if u["vpa"] == vpa:
            return name
    return None


def primary(u):
    return u["accounts"][0]


def rupees(n):
    return f"₹{n:,}"


def now_str():
    return datetime.now().strftime("%d %b %Y, %H:%M")


def notify(name, text):
    NOTES.setdefault(name, []).insert(0, f"{now_str()} · {text}")


def record(name, entry):
    TXNS.setdefault(name, []).insert(0, entry)


# ---- TrustPath points ----------------------------------------------------------

REDEEM_BLOCK, REDEEM_RUPEES = 100, 10  # 100 points = ₹10
MERCHANT_PER_100 = 10  # points per ₹100 paid to a merchant (worth ₹1, so 1% back)
SAFETY_BONUS = 20  # once each: adding a trusted person, sharing UPI history
EARNED_ONCE = set()  # (username, reason) bonuses already given
REDEEM_LOCK = threading.Lock()


def award(name, points, why):
    if points > 0:
        USERS[name]["points"] += points
        notify(name, f"+{points} TrustPath points for {why}")


def award_once(name, why):
    if (name, why) not in EARNED_ONCE:
        EARNED_ONCE.add((name, why))
        award(name, SAFETY_BONUS, why)


def account_hours(u):
    """Hours since the TrustPath account was created. Older demo accounts count from their age in days."""
    if u.get("created_at") is None:
        return u["account_age_days"] * 24
    return (time.time() - u["created_at"]) / 3600


def volume(name, kind):
    """Rupees sent or received since this account was created (kind: 'sent' or 'received')."""
    since = USERS[name].get("created_at") or 0
    return sum(t["amount"] for t in TXNS.get(name, []) if t["type"] == kind and t.get("t", 0) >= since)


def limit_rule(name, amount, kind):
    """New-account limits on the running total. Returns None, 'block' (over the cap for now) or 'call'
    (over the 24-hour cap, needs a TrustPath call). The cap covers everything since the account was created."""
    h = account_hours(USERS[name])
    total = volume(name, kind) + amount
    if h < FIRST_HOURS:
        return "block" if total >= FIRST_CAP else None
    if h < SECOND_HOURS:
        return "call" if total > SECOND_CAP else None
    return None


def room(name, kind):
    """Most this new account can still send or receive right now, in whole rupees."""
    cap = FIRST_CAP - 1 if account_hours(USERS[name]) < FIRST_HOURS else SECOND_CAP
    return max(0, cap - volume(name, kind))


def payee_info(vpa):
    recipient = username_for_vpa(vpa)
    if recipient:
        return {"name": USERS[recipient]["name"]}
    return {"name": (PAYEES.get(vpa) or BILLERS.get(vpa) or {"name": "Unknown payee"})["name"]}


def payee_stats(vpa):
    """Seed history plus what this app has seen. None if the UPI ID is not a TrustPath account."""
    recipient = username_for_vpa(vpa)
    if recipient:
        u = USERS[recipient]
        imp = u.get("imported") or {}
        s = {"account_age_days": max(u["account_age_days"], imp.get("age_days", 0)),
             "txn_count": u["history_txns"] + imp.get("txn_count", 0) + len(TXNS.get(recipient, [])),
             "senders_24h": 0, "states_24h": 0, "received_24h": 0, "merchant": False,
             "imported": bool(imp)}
    elif vpa in PAYEES or vpa in BILLERS:
        s = dict(PAYEES.get(vpa) or BILLERS.get(vpa))
        s["txn_count"] += len(INBOUND.get(vpa, []))
    else:
        return None
    cutoff = time.time() - DAY
    recent = [e for e in INBOUND.get(vpa, []) if e["t"] >= cutoff]
    s["senders_24h"] += len({e["sender"] for e in recent})
    s["states_24h"] = max(s["states_24h"], len({e["state"] for e in recent}))
    s["received_24h"] += sum(e["amount"] for e in recent)
    s["reports"] = REPORTS.get(vpa, 0)
    return s


def rate(s):
    """1-5 stars. Reports weigh most: they cap the stars no matter how old or busy the account is."""
    if s is None:
        return {"rating": None, "label": "Not rated", "score": None,
                "reasons": [{"text": "Not a TrustPath account, so no history to rate", "good": None}]}
    age, txns, reports = s["account_age_days"], s["txn_count"], s["reports"]
    # Weights fitted on RBIH data: payee ID age predicts fraud far more than traffic (rbih_analysis/rating_fit.py)
    score = 20 + min(age / 730, 1) * 70 + min(txns / 100, 1) * 10 - 25 * min(reports, 3)
    reasons = []
    if reports:
        reasons.append({"text": f"Reported by {reports} user{'s' if reports > 1 else ''}", "good": False})
    spread = s["states_24h"] >= 4 and s["senders_24h"] >= 10
    huge = s["received_24h"] >= 50000
    if not s.get("merchant") and (spread or huge):
        score -= 35 if spread and huge else 10
        if spread:
            reasons.append({"text": f"Money from {s['senders_24h']} senders in {s['states_24h']} states in the last day", "good": False})
        if huge:
            reasons.append({"text": f"{rupees(s['received_24h'])} received in the last day", "good": False})
    reasons.append({"text": f"Account is {age} days old" if age >= 30 else f"New account ({age} days old)",
                    "good": age >= 730 or (False if age < 30 else None)})
    reasons.append({"text": f"{txns} transactions" if txns >= 20 else f"Only {txns} transactions",
                    "good": txns >= 100 or (False if txns < 20 else None)})
    if s.get("merchant"):
        reasons.append({"text": "Verified merchant", "good": True})
    if s.get("imported"):
        reasons.append({"text": "UPI history from another app was verified", "good": True})
    if reports == 0:
        reasons.insert(0, {"text": "No reports", "good": True})
    stars = 5 if score >= 85 else 4 if score >= 70 else 3 if score >= 50 else 2 if score >= 30 else 1
    for limit, cap in ((reports >= 3, 1), (reports == 2, 2), (reports == 1, 3), (age < 7, 2), (age < 30, 3)):
        if limit:
            stars = min(stars, cap)
    labels = {5: "Highly trusted", 4: "Trusted", 3: "Some caution", 2: "Be careful", 1: "High risk"}
    return {"rating": stars, "label": labels[stars], "score": round(score), "reasons": reasons}


def payee_rating(vpa):
    return rate(payee_stats(vpa))


def is_person(vpa):
    return vpa not in BILLERS and not (payee_stats(vpa) or {}).get("merchant")


def assess(sender_name, sender, vpa, amount, signals):
    """Each signal adds points to a 0-100 risk score, with a plain-words reason."""
    payee = payee_info(vpa)
    rating = payee_rating(vpa)
    paid = PAID_TO.get(sender_name, {})
    first_time = vpa not in paid
    # people only: paying several new shops in a day is ordinary
    another_new = first_time and is_person(vpa) and any(
        time.time() - t < DAY and is_person(other) for other, t in paid.items())
    stars = rating["rating"]
    rating_pts = 15 if stars is None else {1: 60, 2: 35, 3: 10}.get(stars, 0)
    if signals.get("family_ok"):  # the trusted person approved: the rating counts for less, other signals still do
        rating_pts = min(rating_pts, 10)
    bad = [r["text"] for r in rating["reasons"] if r["good"] is False][:2]
    rating_text = ("Payee is not rated" if stars is None
                   else f"Payee rating is {stars}/5" + (": " + "; ".join(bad) if bad else ""))
    checks = [
        (signals.get("active_call"), 35, "A call is open during this payment"),
        (signals.get("screen_share"), 55, "A screen-share app is running"),
        (signals.get("sms_reader"), 25, "An unknown app is reading your SMS messages"),
        (first_time, 20, "First payment to this payee"),
        (another_new, 25, "You already paid another new person in the last 24 hours"),
        (amount >= LARGE, 20, "Large amount"),
        (signals.get("rushed_typing"), 10, "Typing was unusually fast"),
        (sender["account_age_days"] < NEW_ACCOUNT_DAYS, 15, "Your account is new"),
        (signals.get("new_device") or not sender["device_verified"], 35, "New or unverified device"),
        (rating_pts, rating_pts, rating_text),
    ]
    reasons = [text for hit, _, text in checks if hit]
    if signals.get("family_ok"):
        reasons.append("Your trusted person approved this payment")
    score = min(100, sum(pts for hit, pts, _ in checks if hit))
    return score, reasons, payee


def decide(score, sender, amount):
    if score >= 75:
        return "Protect"
    if score >= 55:
        return "Pause"
    if score >= 30:
        return "Warn"
    if sender["account_age_days"] < NEW_ACCOUNT_DAYS and amount > LARGE:
        return "Pause"  # new-account limit: phone-call confirmation
    return "Allow"


def age_of(u):
    b = date.fromisoformat(u["dob"])
    t = date.today()
    return t.year - b.year - ((t.month, t.day) < (b.month, b.day))


def needs_trusted(u):
    """Users above SENIOR_AGE must have a confirmed trusted person before they can pay."""
    return age_of(u) > SENIOR_AGE and not (u["trusted"] and u["trusted"]["status"] == "active")


def trusted_view(u):
    t = u["trusted"]
    if not t:
        return None
    return {"name": t["name"], "phone": "XXXXXX" + t["phone"][-4:], "relation": t["relation"],
            "age": t["age"], "status": t["status"]}


def check_pin(u, pin):
    """None if the UPI PIN is right, else an error response. Wrong tries share the login lockout."""
    now = time.time()
    count, locked_until = PIN_FAILS.get(u["phone"], (0, 0))
    if locked_until > now:
        return jsonify(error=lock_message(locked_until - now)), 423
    if str(pin).strip() != u["pin"]:
        count += 1
        if count >= MAX_PIN_TRIES:
            PIN_FAILS[u["phone"]] = (0, now + LOCK_SECONDS)
            return jsonify(error=lock_message(LOCK_SECONDS)), 423
        PIN_FAILS[u["phone"]] = (count, 0)
        return jsonify(error=f"Wrong UPI PIN. {MAX_PIN_TRIES - count} tries left"), 401
    PIN_FAILS.pop(u["phone"], None)
    return None


def profile_of(name, u):
    return {"username": name, "name": u["name"], "phone": u["phone"], "vpa": u["vpa"],
            "accounts": u["accounts"], "balance": primary(u)["balance"],
            "account_age_days": u["account_age_days"], "device_verified": u["device_verified"],
            "cibil": u["cibil"], "points": u["points"], "rating": payee_rating(u["vpa"]),
            "history": CONSENTS.get(name), "age": age_of(u), "trusted": trusted_view(u),
            "needs_trusted": needs_trusted(u),
            "face_pending": bool(session.get("face")) and session.get("user") == name}


def body_of():
    return request.get_json(force=True, silent=True) or {}


def parse_amount(raw, top=MAX_TXN):
    try:
        amount = int(raw)
    except (TypeError, ValueError):
        raise ValueError("Enter the amount in whole rupees")
    if not 1 <= amount <= top:
        raise ValueError(f"Amount must be between ₹1 and ₹{top:,}")
    return amount


def lock_message(seconds):
    return f"Too many wrong PINs. Try again in {int(seconds // 60) + 1} minutes"


def start_verification(phone, name, reset=False):
    """Send a demo SMS code to the phone and remember that the SIM step is pending."""
    otp = f"{random.randint(0, 999999):06d}"
    session["pending"] = {"phone": phone, "otp": otp, "sim_ok": False, "dl_ok": False, "reset": reset}
    # shortcut: the demo shows the SMS on screen; a real app sends it only to the registered SIM
    return jsonify(status="verify", name=name, demo_sms=f"Your TrustPath code is {otp}")


@app.get("/")
def index():
    return render_template("index.html")


# ---- Login: returning users (PIN or fingerprint) ------------------------------

@app.post("/api/start")
def start():
    """Step 1 for everyone: check the mobile number and decide which path to take."""
    phone = str(body_of().get("phone", "")).strip()
    name, u = user_by_phone(phone)
    if u is None:
        return jsonify(error="No TrustPath account for this mobile number"), 404
    if u["verified"]:
        session.pop("pending", None)
        return jsonify(status="pin", name=u["name"])
    return start_verification(phone, u["name"])


@app.post("/api/login/pin")
def login_pin():
    body = body_of()
    phone = str(body.get("phone", "")).strip()
    now = time.time()
    count, locked_until = PIN_FAILS.get(phone, (0, 0))
    if locked_until > now:
        return jsonify(error=lock_message(locked_until - now)), 423
    name, u = user_by_phone(phone)
    if u is None or not u["verified"] or u["pin"] != str(body.get("pin", "")).strip():
        count += 1
        if count >= MAX_PIN_TRIES:
            PIN_FAILS[phone] = (0, now + LOCK_SECONDS)
            return jsonify(error=lock_message(LOCK_SECONDS)), 423
        PIN_FAILS[phone] = (count, 0)
        return jsonify(error=f"Wrong mobile number or PIN. {MAX_PIN_TRIES - count} tries left"), 401
    PIN_FAILS.pop(phone, None)
    return finish_login(name)


@app.post("/api/login/fingerprint")
def login_fingerprint():
    # shortcut: the demo sensor always passes; a real phone checks the finger on-device and reports back
    name, u = user_by_phone(str(body_of().get("phone", "")).strip())
    if u is None or not u["verified"]:
        return jsonify(error="Fingerprint login is only for verified users"), 401
    return finish_login(name)


@app.post("/api/reset/start")
def reset_start():
    """Forgot PIN: same SIM and DigiLocker checks as first-time setup, then a new PIN."""
    name, u = user_by_phone(str(body_of().get("phone", "")).strip())
    if u is None or not u["verified"]:
        return jsonify(error="No verified TrustPath account for this number"), 404
    return start_verification(u["phone"], name, reset=True)


# ---- Face check: the last gate for every way in --------------------------------
# After the PIN, fingerprint or first-time setup, the camera takes the face looking straight, then turned each
# way (random order). The AI in face.py compares it with the DigiLocker Aadhaar/PAN photo. A clear match logs
# in and a clear mismatch does not. Anything in between logs in with payments and security changes off until a
# person on /admin has looked (face_gate).
# Camera pictures stay in memory and are deleted as soon as the check is decided.
FACE_PENDING = {}  # attempt id (kept in the browser session) -> attempt
FACE_FAILS = {}    # username -> (mismatches, locked until)
FACE_LOCK = threading.Lock()
FACE_CAPTURE_SECONDS = 120
FACE_REVIEW_SECONDS = 60 * 60  # no decision by then: the user is logged out
FACE_LOCKED = ("/api/pay", "/api/points/redeem", "/api/change-pin", "/api/accounts", "/api/trusted",
               "/api/trusted/confirm")  # money, and settings someone else could use to take the account over
FACE_MAX_FRAMES = 150        # per attempt, so one session cannot keep the computer busy
FACE_FRAME_BYTES = 600 * 1024
ID_PHOTO_BYTES = 5 * 1024 * 1024
ID_DOCS = ("aadhaar", "pan")
app.config.setdefault("ID_PHOTO_DIR", Path(__file__).parent / "digilocker_photos")


def face_required():
    if os.environ.get("TRUSTPATH_FACE") == "off":  # the operator's fallback if the camera fails in a demo
        return False
    return not app.testing or bool(app.config.get("REQUIRE_FACE"))


def id_photos(phone):
    """The Aadhaar and PAN photos in the mock DigiLocker, as {doc: path}. A reviewer uploads them on /admin."""
    folder = Path(app.config["ID_PHOTO_DIR"])
    found = ((doc, folder / f"{phone}_{doc}.{ext}") for doc in ID_DOCS for ext in ("jpg", "png"))
    return {doc: path for doc, path in found if path.is_file()}


def finish_login(name, apply=None, undo=None):
    """Log in, or start the face check. `apply` saves setup or PIN changes once the face has passed. Giving
    `undo` too means the app is unusable without the change: apply it while waiting, undo it if declined."""
    if not face_required():
        if apply:
            apply()
        log_in(name)
        return jsonify(profile_of(name, USERS[name]))
    wait = FACE_FAILS.get(name, (0, 0))[1] - time.time()
    if wait > 0:
        return jsonify(error=f"Face did not match too many times. Try again in {int(wait // 60) + 1} minutes"), 423
    now = time.time()
    steps = ["center"] + random.sample(["left", "right"], 2)
    with FACE_LOCK:
        for key, a in list(FACE_PENDING.items()):
            if a["expires"] < now or (a["user"] == name and a["status"] == "capturing"):
                del FACE_PENDING[key]
        fid = uuid.uuid4().hex
        FACE_PENDING[fid] = {"id": next(IDS), "user": name, "apply": apply, "undo": undo, "steps": steps, "done": 0,
                             "seen": 0, "frames": {}, "features": {}, "doubts": [], "score": None,
                             "status": "capturing", "expires": now + FACE_CAPTURE_SECONDS, "created": now_str()}
    session.pop("user", None)
    session["face"] = fid
    return jsonify(status="face", steps=steps)


def face_attempt():
    a = FACE_PENDING.get(session.get("face"))
    return a if a and a["expires"] >= time.time() else None


def face_passed(a):
    if a["apply"]:
        a["apply"]()
    FACE_PENDING.pop(session.pop("face", None), None)
    FACE_FAILS.pop(a["user"], None)
    log_in(a["user"])
    return jsonify(status="approved", profile=profile_of(a["user"], USERS[a["user"]]))


def to_review(a, reason):
    """The AI is not sure: let them into the app, with FACE_LOCKED closed until a person has checked."""
    if a["apply"] and a["undo"]:
        a["apply"]()
        a["apply"] = None
    a.update(status="review", reason=reason, expires=time.time() + FACE_REVIEW_SECONDS, features={})
    fid = session["face"]
    log_in(a["user"])
    session["face"] = fid
    return jsonify(status="review")


def decide_face(a):
    """All three pictures are in: match against the ID photos."""
    if not face.ready():
        return to_review(a, "The AI model is not available, so check the head turns and the face yourself")
    scores = []
    for path in id_photos(USERS[a["user"]]["phone"]).values():
        seen = face.analyse(path.read_bytes())
        if seen and seen["count"]:
            scores.append(face.similarity(a["features"]["center"], seen["feature"]))
    if not scores:
        return to_review(a, "No usable Aadhaar or PAN photo in DigiLocker")
    a["score"] = round(max(scores), 2)
    result = face.verdict(a["score"])
    if result == "no_match":
        count = FACE_FAILS.get(a["user"], (0, 0))[0] + 1
        FACE_FAILS[a["user"]] = (0, time.time() + LOCK_SECONDS) if count >= 3 else (count, 0)
        FACE_PENDING.pop(session.pop("face", None), None)
        notify(a["user"], "A login was stopped because the face did not match your ID photo")
        raise_alert("FACE_MISMATCH", 80, detail="Face did not match the ID photo at login", who=a["user"])
        return jsonify(status="rejected")
    if a["doubts"]:
        return to_review(a, "; ".join(sorted(set(a["doubts"]))))
    if result == "unsure":
        return to_review(a, "The face is only partly similar to the ID photo")
    return face_passed(a)


@app.post("/api/face/frame")
def face_frame():
    a = face_attempt()
    if a is None or a["status"] != "capturing":
        return jsonify(error="The face check timed out. Log in again"), 410
    a["seen"] += 1
    if a["seen"] > FACE_MAX_FRAMES:
        FACE_PENDING.pop(session.pop("face", None), None)
        return jsonify(error="The face check timed out. Log in again"), 410
    head, _, b64 = str(body_of().get("image", "")).partition(",")
    try:
        data = base64.b64decode(b64, validate=True) if head == "data:image/jpeg;base64" else b""
    except ValueError:
        data = b""
    if not data or len(data) > FACE_FRAME_BYTES or not file_ok(data, "jpg"):
        return jsonify(error="That camera picture could not be read"), 400
    want = a["steps"][a["done"]]

    def again(hint):
        return jsonify(status="capturing", step=want, done=a["done"], hint=hint)

    if face.ready():
        seen = face.analyse(data)
        if seen is None:
            return jsonify(error="That camera picture could not be read"), 400
        if seen["count"] == 0:
            return again("no_face")
        if seen["count"] > 1:
            return again("many")
        if seen["width"] < 0.18:
            return again("closer")
        if face.pose(seen["yaw"]) != want:
            return again("hold")
        a["features"][want] = seen["feature"]
        if want != "center" and face.similarity(a["features"]["center"], seen["feature"]) < face.SAME_HEAD:
            a["doubts"].append("The turned face looked different from the front face")
    a["frames"][want] = data
    a["done"] += 1
    if a["done"] == len(a["steps"]):
        return decide_face(a)
    return jsonify(status="capturing", step=a["steps"][a["done"]], done=a["done"], hint="")


@app.before_request
def face_gate():
    """A session still waiting for the reviewer. Anything unknown, declined or too old ends it."""
    fid = session.get("face")
    if not fid or not session.get("user"):
        return None
    a = FACE_PENDING.get(fid)
    if a and a["status"] == "approved":
        FACE_PENDING.pop(session.pop("face"), None)
    elif a is None or a["status"] != "review" or a["expires"] < time.time():
        FACE_PENDING.pop(session.pop("face"), None)
        session.pop("user", None)
        session["face_end"] = ("TrustPath could not verify your face. You have been logged out"
                               if a and a["status"] == "declined" else "The face check timed out. Log in again")
    elif request.method == "POST" and request.path in FACE_LOCKED:
        return jsonify(error="Payments and security changes are off until TrustPath checks your face",
                       code="face_pending"), 403
    return None


def data_url(data, mime="image/jpeg"):
    return f"data:{mime};base64," + base64.b64encode(data).decode()


@app.get("/api/admin/faces")
def admin_faces():
    if not session.get("admin"):
        return jsonify(error="Reviewers only"), 403

    def docs(phone):
        return {doc: data_url(p.read_bytes(), FILE_TYPES[p.suffix[1:]][1]) for doc, p in id_photos(phone).items()}

    waiting = [{"id": a["id"], "phone": USERS[a["user"]]["phone"], "who": f"{USERS[a['user']]['name']} ({USERS[a['user']]['phone']})",
                "reason": a["reason"], "score": a["score"], "created": a["created"], "turns": a["steps"],
                "frames": {k: data_url(v) for k, v in a["frames"].items()},
                "docs": docs(USERS[a["user"]]["phone"])}
               for a in list(FACE_PENDING.values()) if a["status"] == "review" and a["expires"] >= time.time()]
    people = [{"phone": u["phone"], "name": u["name"], "docs": docs(u["phone"])} for u in USERS.values()]
    return jsonify(waiting=waiting, people=people, ai=face.ready())


@app.post("/api/admin/face")
def admin_face():
    if not session.get("admin"):
        return jsonify(error="Reviewers only"), 403
    body = body_of()
    with FACE_LOCK:
        a = next((a for a in FACE_PENDING.values() if a["id"] == body.get("id") and a["status"] == "review"
                  and a["expires"] >= time.time()), None)
        if a is None or body.get("decision") not in ("approved", "declined"):
            return jsonify(error="Nothing to update"), 400
        if body["decision"] == "approved" and not id_photos(USERS[a["user"]]["phone"]):
            return jsonify(error="There is no ID photo to compare with. Add one first"), 400
        a["status"] = body["decision"]
        a["frames"] = {}
        if a["status"] == "approved":
            if a["apply"]:
                a["apply"]()
            notify(a["user"], "TrustPath verified your face. Payments are on")
        else:
            if a["undo"] and not a["apply"]:
                a["undo"]()
            notify(a["user"], "TrustPath could not verify a face check, so that login was ended")
    return jsonify(ok=True)


@app.post("/api/admin/idphoto")
def admin_idphoto():
    """Stand-in for the photo DigiLocker holds. Only a reviewer may set it: a user who could upload their
    own "ID photo" would pass any face check."""
    if not session.get("admin"):
        return jsonify(error="Reviewers only"), 403
    phone, doc = request.form.get("phone", ""), request.form.get("doc", "")
    f = request.files.get("photo")
    if user_by_phone(phone)[1] is None or doc not in ID_DOCS or f is None:
        return jsonify(error="Choose a person, a document and a photo"), 400
    data = f.read(ID_PHOTO_BYTES + 1)
    ext = next((e for e in ("jpg", "png") if file_ok(data, e)), None)
    if ext is None or len(data) > ID_PHOTO_BYTES:
        return jsonify(error="Use a JPG or PNG photo up to 5 MB"), 400
    if face.ready() and not (face.analyse(data) or {}).get("count"):
        return jsonify(error="No face found in that photo. Use a clearer, closer picture"), 400
    folder = Path(app.config["ID_PHOTO_DIR"])
    folder.mkdir(parents=True, exist_ok=True)
    for old in ("jpg", "png"):
        (folder / f"{phone}_{doc}.{old}").unlink(missing_ok=True)
    (folder / f"{phone}_{doc}.{ext}").write_bytes(data)
    return jsonify(ok=True)


# ---- First-time verification: SIM, DigiLocker, then PIN ----------------------

@app.post("/api/otp")
def otp():
    p = session.get("pending")
    if not p:
        return jsonify(error="Enter your mobile number again"), 400
    if str(body_of().get("otp", "")).strip() != p["otp"]:
        return jsonify(error="Wrong code. Check the SMS and try again"), 400
    p["sim_ok"] = True
    session["pending"] = p
    return jsonify(ok=True)


@app.post("/api/digilocker")
def digilocker():
    p = session.get("pending")
    if not p or not p["sim_ok"]:
        return jsonify(error="Confirm the SMS code first"), 400
    body = body_of()
    rec = DIGILOCKER.get(str(body.get("dl_id", "")).strip())
    if rec is None or rec["password"] != body.get("dl_password"):
        return jsonify(error="DigiLocker sign-in failed"), 401
    if rec["mobile"] != p["phone"]:
        return jsonify(error="The mobile number in DigiLocker does not match this SIM"), 403
    p["dl_ok"] = True
    p["dob"] = datetime.strptime(rec["dob"], "%d-%m-%Y").date().isoformat()
    session["pending"] = p
    return jsonify({k: rec[k] for k in ("name", "dob", "mobile", "address")})


@app.post("/api/set-pin")
def set_pin():
    """Forgot PIN only. First-time users set their PIN while linking a bank (/api/link-bank)."""
    p = session.get("pending")
    if not p or not (p["sim_ok"] and p["dl_ok"]) or not p.get("reset"):
        return jsonify(error="Finish the SMS and DigiLocker steps first"), 400
    pin = str(body_of().get("pin", "")).strip()
    if not re.fullmatch(r"\d{4,6}", pin):
        return jsonify(error="PIN must be 4 to 6 digits"), 400
    name, u = user_by_phone(p["phone"])
    session.pop("pending", None)

    def apply():
        u.update(pin=pin, device_verified=True)
        notify(name, "Your UPI PIN was reset on this device")

    return finish_login(name, apply)


@app.post("/api/link-bank")
def link_bank():
    """First-time setup, last step: pick a bank and give the UPI PIN.
    Someone already using UPI keeps the PIN they have; a first-time UPI user creates one here."""
    p = session.get("pending")
    if not p or not (p["sim_ok"] and p["dl_ok"]) or p.get("reset"):
        return jsonify(error="Finish the SMS and DigiLocker steps first"), 400
    body = body_of()
    bank = str(body.get("bank", ""))
    if bank not in BANKS:
        return jsonify(error="Choose a bank"), 400
    pin = str(body.get("pin", "")).strip()
    if not re.fullmatch(r"\d{4,6}", pin):
        return jsonify(error="PIN must be 4 to 6 digits"), 400
    existing = body.get("existing_upi") is True
    name, u = user_by_phone(p["phone"])
    session.pop("pending", None)
    dob, last4 = p["dob"], p["phone"][-4:]

    def apply():
        u.update(pin=pin, verified=True, device_verified=True, created_at=time.time(), account_age_days=0, dob=dob,
                 accounts=[{"bank": bank, "last4": last4, "balance": 25000}], imported=None)
        notify(name, "Bank linked and UPI PIN set on this device")

    def undo():
        u.update(verified=False, pin=None, device_verified=False)

    return finish_login(name, apply, undo)


@app.post("/api/accounts")
def add_account():
    """Link another bank account later. The UPI PIN is asked every time and shares the login PIN lockout."""
    name, u = session.get("user"), current_user()
    if u is None:
        return jsonify(error="Please log in first"), 401
    body = body_of()
    bank = str(body.get("bank", ""))
    if bank not in BANKS:
        return jsonify(error="Choose a bank"), 400
    if any(a["bank"] == bank for a in u["accounts"]):
        return jsonify(error="That bank account is already linked"), 400
    bad = check_pin(u, body.get("pin", ""))
    if bad:
        return bad
    u["accounts"].append({"bank": bank, "last4": f"{random.randint(0, 9999):04d}", "balance": 10000})
    notify(name, f"{bank} account linked")
    return jsonify(accounts=u["accounts"])


# ---- Trusted person (required for users above SENIOR_AGE) -----------------------

@app.post("/api/trusted")
def trusted_add():
    """Save a trusted person. They must confirm with a code sent to their phone before it counts."""
    name, u = session.get("user"), current_user()
    if u is None:
        return jsonify(error="Please log in first"), 401
    body = body_of()
    person = str(body.get("name", "")).strip()
    phone = str(body.get("phone", "")).strip()
    relation = str(body.get("relation", ""))
    try:
        age = int(body.get("age"))
    except (TypeError, ValueError):
        age = 0
    if not 2 <= len(person) <= 40:
        return jsonify(error="Enter their name"), 400
    if not re.fullmatch(r"[6-9]\d{9}", phone):
        return jsonify(error="Enter a 10-digit mobile number"), 400
    if phone == u["phone"]:
        return jsonify(error="The trusted person must be someone else"), 400
    if relation not in ("Family", "Friend"):
        return jsonify(error="Choose Family or Friend"), 400
    if not 18 <= age <= 110:
        return jsonify(error="Enter their age (18 or more)"), 400
    bad = check_pin(u, body.get("pin", ""))  # asked every time so nobody else can swap the person
    if bad:
        return bad
    code = f"{random.randint(0, 999999):06d}"
    u["trusted"] = {"name": person, "phone": phone, "relation": relation, "age": age,
                    "status": "pending", "code": code}
    out = {"trusted": trusted_view(u), "demo_sms": f"Demo SMS to {phone}: {name_of(u)} wants you as their trusted person on TrustPath UPI. Code {code}"}
    if age >= PREFERRED_MAX_AGE:
        out["warning"] = f"Someone under {PREFERRED_MAX_AGE} is preferred. You can continue with {person}."
    return jsonify(out)


@app.post("/api/trusted/confirm")
def trusted_confirm():
    name, u = session.get("user"), current_user()
    if u is None:
        return jsonify(error="Please log in first"), 401
    t = u["trusted"]
    if not t or t["status"] != "pending":
        return jsonify(error="No trusted person is waiting to confirm"), 400
    if not hmac.compare_digest(str(body_of().get("code", "")).strip(), t["code"]):
        return jsonify(error="That code is not right"), 400
    t["status"] = "active"
    t.pop("code", None)
    notify(name, f"{t['name']} is now your trusted person")
    award_once(name, "adding a trusted person")
    return jsonify(profile_of(name, u))


def name_of(u):
    return u["name"]


# ---- Mock Account Aggregator: consent to share UPI history ---------------------

def read_statement(phone):
    path = app.config.get("AA_FILE", AA_FILE)
    try:
        return json.loads(Path(path).read_text()).get(phone, [])
    except (OSError, ValueError):
        return []


@app.get("/api/aa/consent")
def aa_consent():
    name = session.get("user")
    if current_user() is None:
        return jsonify(error="Please log in first"), 401
    return jsonify(consent=CONSENTS.get(name), months=AA_MONTHS, expiry_days=AA_EXPIRY_DAYS)


@app.post("/api/aa/approve")
def aa_approve():
    """The user approves reading their UPI transactions. Only counts and the first date are kept."""
    name, u = session.get("user"), current_user()
    if u is None:
        return jsonify(error="Please log in first"), 401
    if CONSENTS.get(name, {}).get("status") == "active":
        return jsonify(error="You already shared your UPI history"), 400
    since = date.today().toordinal() - AA_MONTHS * 31
    rows = [r for r in read_statement(u["phone"]) if r.get("mode") == "UPI"
            and date.fromisoformat(r["date"]).toordinal() >= since]
    if not rows:
        return jsonify(error="No UPI transactions were found for this mobile number"), 404
    oldest = min(date.fromisoformat(r["date"]) for r in rows)
    age = (date.today() - oldest).days
    c = {"status": "active", "approved": now_str(), "txn_count": len(rows), "age_days": age,
         "expires": (date.today().toordinal() + AA_EXPIRY_DAYS)}
    c["expires"] = date.fromordinal(c["expires"]).strftime("%d %b %Y")
    CONSENTS[name] = c
    u["imported"] = {"txn_count": len(rows), "age_days": age}
    notify(name, f"UPI history shared: {len(rows)} transactions added to your rating")
    award_once(name, "sharing your UPI history")
    return jsonify(consent=c, rating=payee_rating(u["vpa"]))


@app.post("/api/aa/revoke")
def aa_revoke():
    name, u = session.get("user"), current_user()
    if u is None:
        return jsonify(error="Please log in first"), 401
    if CONSENTS.get(name, {}).get("status") != "active":
        return jsonify(error="Nothing to revoke"), 400
    CONSENTS[name] = {"status": "revoked", "approved": CONSENTS[name]["approved"]}
    u["imported"] = None
    notify(name, "You stopped sharing your UPI history. It no longer counts toward your rating")
    return jsonify(consent=CONSENTS[name], rating=payee_rating(u["vpa"]))


@app.post("/api/change-pin")
def change_pin():
    name = session.get("user")
    u = current_user()
    if u is None:
        return jsonify(error="Please log in first"), 401
    body = body_of()
    if str(body.get("old", "")).strip() != u["pin"]:
        return jsonify(error="Your current PIN is wrong"), 401
    pin = str(body.get("new", "")).strip()
    if not re.fullmatch(r"\d{4,6}", pin):
        return jsonify(error="PIN must be 4 to 6 digits"), 400
    u["pin"] = pin
    notify(name, "Your UPI PIN was changed")
    return jsonify(ok=True)


@app.post("/api/logout")
def logout():
    FACE_PENDING.pop(session.pop("face", None), None)
    session.pop("user", None)
    return jsonify(ok=True)


# ---- Home data, contacts, lookup, QR -------------------------------------------

@app.get("/api/me")
def me():
    name = session.get("user")
    u = USERS.get(name) if name else None
    if u is None:
        return jsonify(error=session.pop("face_end", "Not logged in")), 401
    payees = {v: p["name"] for v, p in PAYEES.items()}
    payees.update({other["vpa"]: other["name"] for n, other in USERS.items() if n != name})
    payees.update(CONTACTS.get(name, {}))
    ratings = {v: payee_rating(v)["rating"] for v in payees}
    return jsonify(profile=profile_of(name, u), payees=payees, ratings=ratings,
                   billers={v: b["name"] for v, b in BILLERS.items()},
                   history=TXNS.get(name, [])[:20],
                   requests=[r for r in REQUESTS if r["payer"] == name and r["status"] == "pending"],
                   alerts=NOTES.get(name, [])[:5])


@app.post("/api/lookup")
def lookup():
    me_u = current_user()
    if me_u is None:
        return jsonify(error="Please log in first"), 401
    _, u = user_by_phone(str(body_of().get("phone", "")).strip())
    if u is None or u["vpa"] == me_u["vpa"]:
        return jsonify(error="No TrustPath account for this number"), 404
    return jsonify(vpa=u["vpa"], name=u["name"])


@app.post("/api/payee")
def payee_card():
    if current_user() is None:
        return jsonify(error="Please log in first"), 401
    vpa = str(body_of().get("vpa", "")).strip().lower()
    if not VPA_RE.match(vpa):
        return jsonify(error="That UPI ID is not valid"), 400
    r = payee_rating(vpa)
    return jsonify(vpa=vpa, name=payee_info(vpa)["name"], rated=r["rating"] is not None, **r)


@app.post("/api/contacts")
def contacts():
    name = session.get("user")
    u = current_user()
    if u is None:
        return jsonify(error="Please log in first"), 401
    body = body_of()
    vpa = str(body.get("vpa", "")).strip().lower()
    label = str(body.get("name", "")).strip()[:40]
    if not VPA_RE.match(vpa) or vpa == u["vpa"] or not label:
        return jsonify(error="Enter a valid UPI ID and a name"), 400
    CONTACTS.setdefault(name, {})[vpa] = label
    return jsonify(ok=True)


@app.post("/api/qr")
def qr():
    """Read a UPI payment code: upi://pay?pa=name@bank&pn=Name&am=100"""
    data = str(body_of().get("data", "")).strip()
    parts = urlparse(data)
    if parts.scheme != "upi" or parts.netloc != "pay":
        return jsonify(error="That is not a UPI payment code"), 400
    q = parse_qs(parts.query)
    vpa = q.get("pa", [""])[0].strip().lower()
    if not VPA_RE.match(vpa):
        return jsonify(error="That payment code has no valid UPI ID"), 400
    return jsonify(vpa=vpa, name=q.get("pn", [""])[0], amount=q.get("am", [""])[0])


# ---- Payments and requests -----------------------------------------------------

def family_check(name, sender, vpa, amount):
    """Users above SENIOR_AGE: a huge payment to a critically low rated (1 star) payee also goes to their
    trusted person for a call. Returns None (not needed), 'ok' (approved) or a response to send back."""
    t = sender["trusted"]
    if age_of(sender) <= SENIOR_AGE or not t or amount < LARGE or payee_rating(vpa)["rating"] != 1:
        return None
    same = [c for c in FAMILY_CALLS if c["user"] == name and c["vpa"] == vpa and c["amount"] == amount]
    done = next((c for c in same if c["status"] == "approved"), None)
    if done:
        done["status"] = "used"
        return "ok"
    if not any(c["status"] == "pending" for c in same):
        FAMILY_CALLS.append({"id": next(IDS), "user": name, "vpa": vpa, "amount": amount,
                             "status": "pending", "created": now_str()})
        notify(name, f"We are calling {t['name']} to check a payment of {rupees(amount)}")
    return {"decision": "Family", "paid": False, "amount": amount, "score": None,
            "reasons": [f"{payee_info(vpa)['name']} has a very low rating and this amount is large"],
            "message": f"We are calling {t['name']}, your trusted person, to check this payment. "
                       "Once they approve, send it again."}


def limit_message(name, sender, vpa, amount):
    """Apply the new-account limits to the sender, then to a TrustPath recipient. None means no limit hit."""
    rule = limit_rule(name, amount, "sent")
    if rule == "block":
        return {"decision": "Limit", "paid": False, "amount": amount, "score": None,
                "reasons": [f"Your account is under {FIRST_HOURS} hours old"],
                "message": f"New accounts can pay less than {rupees(FIRST_CAP)} in total in the first {FIRST_HOURS} hours. "
                           f"You can still pay up to {rupees(room(name, 'sent'))}."}
    if rule == "call":
        done = next((v for v in VERIFICATIONS if v["user"] == name and v["vpa"] == vpa and v["amount"] == amount
                     and v["status"] == "approved"), None)
        if done:
            done["status"] = "used"
        else:
            v = next((v for v in VERIFICATIONS if v["user"] == name and v["vpa"] == vpa and v["amount"] == amount
                      and v["status"] == "pending"), None)
            if v is None:
                v = {"id": next(IDS), "user": name, "vpa": vpa, "amount": amount, "status": "pending",
                     "created": now_str()}
                VERIFICATIONS.append(v)
                notify(name, f"TrustPath will call you to verify a payment of {rupees(amount)}")
            return {"decision": "Call", "paid": False, "amount": amount, "score": None,
                    "reasons": [f"Your account is under {SECOND_HOURS} hours old and your total would pass {rupees(SECOND_CAP)}"],
                    "message": f"The TrustPath team will call {sender['phone']} to check your details. "
                               "Once they approve, send this payment again."}
    recipient = username_for_vpa(vpa)
    if recipient:
        if limit_rule(recipient, amount, "received"):
            return {"decision": "Limit", "paid": False, "amount": amount, "score": None,
                    "reasons": ["The person you are paying has a new account"],
                    "message": f"This account is new and cannot receive {rupees(amount)} yet. "
                               f"It can still receive up to {rupees(room(recipient, 'received'))}."}
    return None


def soften(name, vpa, amount, signals, stats, reasons):
    """For a score of 75+, or a payee recently blocked during a call. Blocks for good only with evidence
    against the payee. Returns (decision, message)."""
    if stats.get("merchant") and not stats.get("reports"):
        reasons.append("Verified merchant: you can continue after checking")
        return "Pause", None
    if stats.get("reports") and payee_rating(vpa)["rating"] == 1:
        return "Protect", "Someone may be guiding this payment. Stop and call 1930."
    now = time.time()
    if any(signals.get(k) for k in LIVE_SIGNALS):
        FLAGGED[(name, vpa)] = now
        return "Protect", "End any call, stop screen sharing and remove apps that read your SMS, then try again. If someone is guiding you, stop and call 1930."
    if now - FLAGGED.get((name, vpa), -FLAG_SECONDS) < FLAG_SECONDS:
        key = (name, vpa, amount)
        if key not in HOLDS:
            HOLDS[key] = now
            notify(name, f"Held a payment of {rupees(amount)} to {payee_info(vpa)['name']} for your safety")
        left = HOLD_SECONDS - (now - HOLDS[key])
        if left > 0:
            reasons.append("This payment was just stopped while a call, screen share or SMS reader was active")
            return "Hold", f"This payment is on hold for your safety. Send it again in {int(-(-left // 60))} minutes to confirm it, or cancel it."
        reasons.append("The safety hold is over. Check once more before you confirm")
    return "Pause", None


@app.post("/api/pay/cancel-hold")
def cancel_hold():
    name = session.get("user")
    if current_user() is None:
        return jsonify(error="Please log in first"), 401
    body = body_of()
    vpa = str(body.get("vpa", "")).strip().lower()
    for key in [k for k in HOLDS if k[:2] == (name, vpa)]:
        del HOLDS[key]
    return jsonify(ok=True)


@app.post("/api/pay")
def pay():
    name = session.get("user")
    sender = current_user()
    if sender is None:
        return jsonify(error="Please log in first"), 401
    body = body_of()
    if not app.testing or app.config.get("REQUIRE_PAY_TOKEN"):
        refused = check_pay_token(name, body)
        if refused:
            return refused
    vpa = str(body.get("vpa", "")).strip().lower()
    if not VPA_RE.match(vpa):
        return jsonify(error="That UPI ID is not valid. Example: name@bank"), 400
    if vpa == sender["vpa"]:
        return jsonify(error="You cannot pay yourself"), 400
    try:
        amount = parse_amount(body.get("amount"), 10**9 if sender.get("no_limits") else MAX_TXN)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    idx = body.get("account", 0)
    if not isinstance(idx, int) or not 0 <= idx < len(sender["accounts"]):
        return jsonify(error="Choose a bank account"), 400
    account = sender["accounts"][idx]
    if amount > account["balance"]:
        return jsonify(error="Not enough balance in this account"), 400

    ref = str(body.get("ref", "")).strip() if vpa in BILLERS else ""
    if vpa in BILLERS and not REF_RE.match(ref):
        return jsonify(error="Enter your consumer or mobile number (4 to 30 letters or digits)"), 400

    signals = body.get("signals") or {}
    if signals.get("vpn_on"):
        return jsonify(error="VPN is on. Turn it off to pay."), 403
    loc = body.get("location")
    try:
        ok = -90 <= float(loc["lat"]) <= 90 and -180 <= float(loc["lng"]) <= 180
    except (TypeError, KeyError, ValueError):
        ok = False
    if not ok:
        return jsonify(error="Turn on location to pay. TrustPath needs it for every payment."), 403

    req = None
    if body.get("request_id") is not None:
        req = next((r for r in REQUESTS if r["id"] == body["request_id"] and r["payer"] == name
                    and r["status"] == "pending"), None)
        if req is None or req["payee_vpa"] != vpa or req["amount"] != amount:
            return jsonify(error="This request no longer matches"), 400

    if needs_trusted(sender):
        return jsonify(error="Add a trusted person before you pay. This is needed for everyone above "
                             f"{SENIOR_AGE}.", code="trusted_required"), 403
    limited = limit_message(name, sender, vpa, amount)
    if limited:
        return jsonify(limited)
    held = family_check(name, sender, vpa, amount)
    if held == "ok":
        signals = {**signals, "family_ok": True}
    elif held:
        return jsonify(held)

    score, reasons, payee = assess(name, sender, vpa, amount, signals)
    decision = decide(score, sender, amount)
    stats = payee_stats(vpa) or {}
    message = None
    if decision == "Pause" and score < 55:
        reasons.append("Payments over ₹10,000 from a new account need a phone-call confirmation")
    # once blocked during a call, the payee stays on hold even if ending the call lowers the score
    if decision == "Protect" or time.time() - FLAGGED.get((name, vpa), -FLAG_SECONDS) < FLAG_SECONDS:
        decision, message = soften(name, vpa, amount, signals, stats, reasons)

    result = {"decision": decision, "score": score, "reasons": reasons,
              "payee": payee["name"], "amount": amount, "paid": False}
    if decision == "Protect":
        notify(name, f"Blocked a payment of {rupees(amount)} to {payee['name']} (risk {score})")
        result["message"] = message
        return jsonify(result)
    if decision == "Hold":  # confirming does not skip the wait
        result["message"] = message
        return jsonify(result)
    if decision != "Allow" and not body.get("confirmed"):
        result["message"] = "Check the reasons above, then confirm to continue."
        return jsonify(result)

    now = now_str()
    account["balance"] -= amount
    PAID_TO.setdefault(name, {}).setdefault(vpa, time.time())
    FLAGGED.pop((name, vpa), None)
    HOLDS.pop((name, vpa, amount), None)
    record(name, {"id": next(IDS), "type": "sent", "with": payee["name"], "vpa": vpa, "amount": amount,
                  "date": now, "t": time.time(), "decision": decision, "status": "Success", "ref": ref,
                  "account": f"{account['bank']} ••{account['last4']}"})
    notify(name, f"Paid {rupees(amount)} to {payee['name']}")
    if decision != "Allow":
        notify(name, f"You confirmed a {decision.lower()} warning for this payment")
    INBOUND.setdefault(vpa, []).append({"t": time.time(), "sender": name, "state": sender["state"],
                                        "amount": amount})
    recipient = username_for_vpa(vpa)
    if recipient:  # a demo user receives it too
        r_account = primary(USERS[recipient])
        r_account["balance"] += amount
        record(recipient, {"id": next(IDS), "type": "received", "with": sender["name"], "vpa": sender["vpa"],
                           "amount": amount, "date": now, "t": time.time(), "decision": "Allow", "status": "Success", "ref": "",
                           "account": f"{r_account['bank']} ••{r_account['last4']}"})
        notify(recipient, f"Received {rupees(amount)} from {sender['name']}")
    if req:
        req["status"] = "paid"
    if stats.get("merchant"):
        points = amount * MERCHANT_PER_100 // 100
        award(name, points, "paying a merchant")
        result["points"] = points
    result.update(paid=True, balance=account["balance"])
    return jsonify(result)


# ---- Bank fraud dashboard --------------------------------------------------------

SOC_URL = os.environ.get("TRUSTPATH_SOC_URL", "http://127.0.0.1:8000")


def send_to_dashboard(event, path="/v1/events"):
    try:
        req = urllib.request.Request(SOC_URL + path, json.dumps(event).encode(),
                                     {"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=2).close()
    except OSError:
        pass  # a dashboard that is down must never affect a payment


def user_hash(name):
    return "u_" + hmac.new(app.secret_key.encode(), name.encode(), "sha256").hexdigest()[:8]


# ---- Traps and tamper alerts (RASP) ----------------------------------------------

PAY_TOKEN_TTL = 30  # seconds
PAY_TOKENS = {}  # username -> (single-use nonce, issued at)
SESSION_VERSION = {}  # username -> bumped to log out every existing session
CASES = deque(maxlen=100)  # forensic cases, newest last. shortcut: in memory, cleared on restart
ALERTS_PER_MINUTE = 10  # per IP, so a script hitting a trap cannot flood the dashboard
DECOY = "Temporary network error"
TAMPER_FLAGS = ("repackaged_apk", "debugger_attached", "frida_detected")


def raise_alert(kind, score, flags=(), detail="", lock=False, who=None):
    """Open a forensic case and send it to the dashboard. `lock` logs the user out everywhere."""
    name = who or session.get("user")
    if lock and name:
        SESSION_VERSION[name] = SESSION_VERSION.get(name, 0) + 1
        PAY_TOKENS.pop(name, None)
        session.pop("user", None)
    ip = request.remote_addr or "unknown"
    if sum(1 for c in CASES if c["ip"] == ip and time.time() - c["t"] < 60) >= ALERTS_PER_MINUTE:
        return
    case = {"case_id": "RASP_" + uuid.uuid4().hex[:10].upper(), "kind": kind, "score": score,
            "user": user_hash(name) if name else "not logged in", "ip": ip,
            "device": request.headers.get("User-Agent", "")[:200], "flags": list(flags),
            "detail": detail, "session_locked": bool(lock and name), "time": now_str(), "t": time.time()}
    CASES.append(case)
    if not app.testing:
        event = {k: v for k, v in case.items() if k != "t"}
        threading.Thread(target=send_to_dashboard, args=(event, "/v1/alerts"), daemon=True).start()


@app.before_request
def drop_revoked_session():
    name = session.get("user")
    if name and session.get("sv", 0) != SESSION_VERSION.get(name, 0):
        session.pop("user", None)


@app.get("/api/pay/token")
def pay_token():
    name = session.get("user")
    if current_user() is None:
        return jsonify(error="Please log in first"), 401
    nonce = uuid.uuid4().hex
    PAY_TOKENS[name] = (nonce, time.time())
    return jsonify(token=nonce, ttl=PAY_TOKEN_TTL)


def check_pay_token(name, body):
    """Every payment needs a fresh token: used once, within PAY_TOKEN_TTL seconds. Returns an error or None."""
    nonce, issued = PAY_TOKENS.get(name, (None, 0))
    if nonce is None or body.get("token") != nonce:
        raise_alert("RASP_TOKEN_REPLAY", 80, detail="Payment sent with a missing, used or unknown token")
    else:
        del PAY_TOKENS[name]
        age = time.time() - issued
        if (body.get("signals") or {}).get("delay_token"):
            age += 142  # demo switch: pretend the request was held back. It can only make a token older.
        if age <= PAY_TOKEN_TTL:
            return None
        raise_alert("RASP_TOKEN_DELAY_REPLAY", 80, detail=f"Token used after {int(age)} seconds")
    return jsonify(error="This payment request expired. Nothing was sent. Please try again."), 403


# Bait: the app never calls this. Only someone who dug it out of the code will.
@app.route("/v1/internal/debug_token_bypass", methods=["GET", "POST"])
def bait():
    # Only POST logs the user out: browsers keep the session cookie off cross-site POSTs, not off links.
    raise_alert("HONEYPOT_TRAP", 100, detail=f"Bait route called with {request.method}", lock=request.method == "POST")
    return jsonify(error=DECOY), 503


@app.post("/v1/honeypot/tamper")
def tamper():
    """For the Android SDK to report a repackaged app or a runtime hook."""
    raw = body_of().get("flags")
    flags = [f for f in TAMPER_FLAGS if isinstance(raw, list) and f in raw]
    if not flags:
        return jsonify(error=DECOY), 400
    raise_alert("RASP_TAMPER", 100, flags=flags, detail="The app reported that it was tampered with", lock=True)
    return jsonify(error=DECOY), 503


@app.after_request
def mirror_payment(response):
    """Copy every payment decision to the dashboard, in the background."""
    if request.path != "/api/pay" or app.testing:
        return response
    result = response.get_json(silent=True) or {}
    if "decision" not in result:
        return response
    body = body_of()
    vpa = str(body.get("vpa", "")).strip().lower()
    signals = body.get("signals") or {}
    stats = payee_stats(vpa) or {}
    sender = user_hash(session["user"])
    event = {"ref": "APP" + uuid.uuid4().hex[:10].upper(), "user": sender, "payee": vpa,
             "amount": result["amount"], "score": result["score"], "decision": result["decision"],
             "paid": result["paid"], "reasons": result["reasons"],
             "active_call": bool(signals.get("active_call")), "screen_share": bool(signals.get("screen_share")),
             "sms_reader": bool(signals.get("sms_reader")),
             "payee_age_days": stats.get("account_age_days"), "payee_senders_24h": stats.get("senders_24h"),
             "payee_reports": stats.get("reports")}
    threading.Thread(target=send_to_dashboard, args=(event,), daemon=True).start()
    return response


@app.post("/api/request")
def request_money():
    name = session.get("user")
    sender = current_user()
    if sender is None:
        return jsonify(error="Please log in first"), 401
    body = body_of()
    vpa = str(body.get("vpa", "")).strip().lower()
    try:
        amount = parse_amount(body.get("amount"))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    payer = username_for_vpa(vpa)
    if payer is None:
        return jsonify(error="Only TrustPath users can be asked for money in this demo"), 400
    if payer == name:
        return jsonify(error="You cannot request money from yourself"), 400
    req = {"id": next(IDS), "payer": payer, "payee_vpa": sender["vpa"], "payee_name": sender["name"],
           "amount": amount, "note": str(body.get("note", ""))[:60], "status": "pending"}
    REQUESTS.append(req)
    notify(payer, f"{sender['name']} requested {rupees(amount)}")
    return jsonify(req)


@app.post("/api/report")
def report():
    name, u = session.get("user"), current_user()
    if u is None:
        return jsonify(error="Please log in first"), 401
    vpa = str(body_of().get("vpa", "")).strip().lower()
    if not VPA_RE.match(vpa):
        return jsonify(error="That UPI ID is not valid"), 400
    if vpa == u["vpa"]:
        return jsonify(error="You cannot report yourself"), 400
    # shortcut: one report per login, but one person with many accounts can still stack them; needs KYC
    if name not in REPORTERS.setdefault(vpa, set()):
        REPORTERS[vpa].add(name)
        REPORTS[vpa] = REPORTS.get(vpa, 0) + 1
    return jsonify(reports=REPORTS.get(vpa, 0))


# ---- Scam awareness hub ------------------------------------------------------

@app.get("/api/scam-hub")
def scam_tips():
    return jsonify(tips=SCAM_TIPS, ai=bot.ai_ready())


@app.post("/api/scam-hub")
def scam_answer():
    body = body_of()
    q = str(body.get("q", "")).strip()[:bot.MAX_QUESTION]
    user = session.get("user")
    # AI costs money, so only logged-in users get it, up to AI_LIMIT questions. Others get the built-in answers.
    use_ai = bool(user) and not app.testing and bot.ai_ready() and AI_USED.get(user, 0) < AI_LIMIT
    if use_ai:
        AI_USED[user] = AI_USED.get(user, 0) + 1
    history = CHATS.setdefault(user, []) if user else None
    return jsonify(bot.reply(q, str(body.get("lang", "en")), str(body.get("topic", "")), history, use_ai))


# ---- News and community scam reports -------------------------------------------

BASE_DIR = Path(__file__).parent
app.config["UPLOAD_DIR"] = BASE_DIR / "uploads"
app.config["MAX_CONTENT_LENGTH"] = 30 * 1024 * 1024
# shortcut: demo reviewer password. Set TRUSTPATH_ADMIN_PASSWORD before showing anyone the /admin page.
ADMIN_PASSWORD = os.environ.get("TRUSTPATH_ADMIN_PASSWORD", "trustpath-admin")

KINDS = {"victim": "I was scammed", "known": "Someone I know was scammed",
         "avoided": "I spotted a scam attempt"}
# extension -> (starting bytes, mime). Files are checked by content, not just by name.
FILE_TYPES = {"png": (b"\x89PNG\r\n\x1a\n", "image/png"), "jpg": (b"\xff\xd8\xff", "image/jpeg"),
              "jpeg": (b"\xff\xd8\xff", "image/jpeg"), "webp": (b"RIFF", "image/webp"),
              "pdf": (b"%PDF", "application/pdf")}
MAX_FILES = 5
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_PENDING = 3  # reports waiting for review, per user
MIN_POINTS = 10
MAX_POINTS = 500
# (amount lost from, points) for a verified report, biggest first.
REPORT_POINTS = ((100000, 100), (10000, 50), (1000, 20), (0, MIN_POINTS))
NEW_DAYS = 30
# Reports waiting for or finished with TrustPath review.
SUBMISSIONS = []


def load_news():
    return json.loads((BASE_DIR / "news.json").read_text(encoding="utf-8"))


def is_new(iso_date):
    return (date.today() - date.fromisoformat(iso_date)).days <= NEW_DAYS


def file_ok(data, ext):
    return data.startswith(FILE_TYPES[ext][0]) and (ext != "webp" or data[8:12] == b"WEBP")


def report_points(amount):
    """Suggested points for a verified report. The amount is the reporter's claim, so the reviewer can change it."""
    return next(points for floor, points in REPORT_POINTS if (amount or 0) >= floor)


def public_sub(s):
    return {"suggested": report_points(s["amount"]), "id": s["id"], "title": s["title"], "kind": KINDS[s["kind"]], "status": s["status"],
            "points": s["points"], "reason": s["reason"], "created": s["created"], "files": len(s["files"])}


@app.errorhandler(413)
def too_big(_):
    return jsonify(error="Files are too large. Keep the total under 30 MB"), 413


@app.get("/api/news")
def news():
    if current_user() is None:
        return jsonify(error="Please log in first"), 401
    data = load_news()
    items = [{**it, "new": is_new(it["date"])} for it in data["items"]]
    for s in SUBMISSIONS:
        if s["status"] == "approved":  # the reporter's name is never published
            items.append({"id": f"c{s['id']}", "category": "community", "title": s["title"],
                          "summary": s["story"], "tip": "", "url": "", "amount": s["amount"],
                          "source": "Community report, verified by TrustPath",
                          "date": s["reviewed_on"], "new": is_new(s["reviewed_on"])})
    items.sort(key=lambda i: i["date"], reverse=True)
    return jsonify(items=items, updated=data["updated"])


@app.post("/api/news/submit")
def news_submit():
    name = session.get("user")
    if current_user() is None:
        return jsonify(error="Please log in first"), 401
    f = request.form
    title, story, kind = f.get("title", "").strip(), f.get("story", "").strip(), f.get("kind", "")
    if not 5 <= len(title) <= 100:
        return jsonify(error="The headline must be 5 to 100 characters"), 400
    if not 30 <= len(story) <= 2000:
        return jsonify(error="The story must be 30 to 2000 characters"), 400
    if kind not in KINDS:
        return jsonify(error="Choose what happened"), 400
    amount = None
    if f.get("amount", "").strip():
        try:
            amount = int(f["amount"])
        except ValueError:
            amount = -1
        if not 0 <= amount <= 10_000_000:
            return jsonify(error="The amount must be between ₹0 and ₹1,00,00,000"), 400
    if f.get("consent") != "yes":
        return jsonify(error="Please confirm the story is true and may be published without your name"), 400
    if sum(1 for s in SUBMISSIONS if s["user"] == name and s["status"] == "pending") >= MAX_PENDING:
        return jsonify(error=f"You already have {MAX_PENDING} reports waiting for review"), 429

    uploads = [u for u in request.files.getlist("files") if u.filename]
    if len(uploads) > MAX_FILES:
        return jsonify(error=f"Attach at most {MAX_FILES} files"), 400
    checked = []  # check every file before saving any, so a bad one leaves nothing behind
    for up in uploads:
        ext = up.filename.rsplit(".", 1)[-1].lower() if "." in up.filename else ""
        data = up.read(MAX_FILE_BYTES + 1)
        if ext not in FILE_TYPES or len(data) > MAX_FILE_BYTES or not file_ok(data, ext):
            label = secure_filename(up.filename) or "A file"
            return jsonify(error=f"{label} is not allowed. Use PNG, JPG, WEBP or PDF files up to 5 MB"), 400
        checked.append((secure_filename(up.filename) or f"file.{ext}", ext, data))
    folder = Path(app.config["UPLOAD_DIR"])
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for original, ext, data in checked:
        stored = f"{uuid.uuid4().hex}.{ext}"
        (folder / stored).write_bytes(data)
        files.append({"name": original, "stored": stored, "mime": FILE_TYPES[ext][1]})

    sub = {"id": next(IDS), "user": name, "title": title, "story": story, "kind": kind, "amount": amount,
           "files": files, "status": "pending", "points": 0, "reason": "", "created": now_str(),
           "reviewed_on": ""}
    SUBMISSIONS.append(sub)
    notify(name, f'Your report "{title}" was sent to TrustPath for verification')
    return jsonify(public_sub(sub))


@app.get("/api/news/mine")
def news_mine():
    name = session.get("user")
    if current_user() is None:
        return jsonify(error="Please log in first"), 401
    return jsonify(reports=[public_sub(s) for s in reversed(SUBMISSIONS) if s["user"] == name])


@app.get("/api/files/<name>")
def get_file(name):
    """Proof files are private: only the person who sent them and TrustPath reviewers can open them."""
    found = next(((s, fl) for s in SUBMISSIONS for fl in s["files"] if fl["stored"] == name), None)
    if found is None:
        return jsonify(error="Not found"), 404
    sub, fl = found
    if not (session.get("admin") or session.get("user") == sub["user"]):
        return jsonify(error="Not allowed"), 403
    resp = send_from_directory(app.config["UPLOAD_DIR"], name, mimetype=fl["mime"])
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


# ---- TrustPath review desk (the company side) ------------------------------------

@app.get("/admin")
def admin_page():
    resp = app.make_response(render_template("admin.html"))
    # only the fraud dashboard on this computer may show the review desk inside its own page
    resp.headers["Content-Security-Policy"] = f"frame-ancestors 'self' {SOC_URL} http://localhost:8000"
    return resp


@app.post("/api/admin/login")
def admin_login():
    password = str(body_of().get("password", "")).encode()
    if not hmac.compare_digest(password, ADMIN_PASSWORD.encode()):
        return jsonify(error="Wrong password"), 401
    session["admin"] = True
    return jsonify(ok=True)


@app.post("/api/admin/logout")
def admin_logout():
    session.pop("admin", None)
    return jsonify(ok=True)


@app.get("/api/admin/queue")
def admin_queue():
    if not session.get("admin"):
        return jsonify(error="Reviewers only"), 403

    def full(s):
        u = USERS[s["user"]]
        return {**public_sub(s), "story": s["story"], "amount": s["amount"],
                "reporter": f"{u['name']} ({u['phone']})",
                "files": [{"name": fl["name"], "url": f"/api/files/{fl['stored']}",
                           "image": fl["mime"].startswith("image/")} for fl in s["files"]]}
    pending = [full(s) for s in SUBMISSIONS if s["status"] == "pending"]
    done = [full(s) for s in reversed(SUBMISSIONS) if s["status"] != "pending"]
    calls = [{**v, "who": f"{USERS[v['user']]['name']} ({USERS[v['user']]['phone']})",
              "payee": payee_info(v["vpa"])["name"]} for v in VERIFICATIONS]
    family = [{**c, "who": f"{USERS[c['user']]['name']} ({USERS[c['user']]['phone']})",
               "trusted": f"{USERS[c['user']]['trusted']['name']} ({USERS[c['user']]['trusted']['phone']})",
               "payee": payee_info(c["vpa"])["name"]} for c in FAMILY_CALLS]
    payees = [{"vpa": v, "name": payee_info(v)["name"], "reports": n, "rating": payee_rating(v)["rating"],
               "from_users": len(REPORTERS.get(v, ()))}
              for v, n in sorted(REPORTS.items(), key=lambda item: -item[1])]
    now = time.time()
    users = [{"name": u["name"], "phone": u["phone"], "vpa": u["vpa"], "setup": u["verified"], "points": u["points"],
              "trusted": u["trusted"]["status"] if u["trusted"] else None,
              "face_pending": any(a["user"] == n and a["status"] == "review" and a["expires"] >= now
                                  for a in list(FACE_PENDING.values())),
              "locked": PIN_FAILS.get(u["phone"], (0, 0))[1] > now or FACE_FAILS.get(n, (0, 0))[1] > now}
             for n, u in USERS.items()]
    return jsonify(pending=pending, done=done, calls=calls, family=family, payees=payees, users=users)


@app.post("/api/admin/family")
def admin_family():
    """Demo stand-in for the trusted person pressing 1 (approve) or 2 (decline) on the phone call."""
    if not session.get("admin"):
        return jsonify(error="Reviewers only"), 403
    body = body_of()
    c = next((c for c in FAMILY_CALLS if c["id"] == body.get("id") and c["status"] == "pending"), None)
    if c is None or body.get("decision") not in ("approved", "declined"):
        return jsonify(error="Nothing to update"), 400
    c["status"] = body["decision"]
    notify(c["user"], "Your trusted person approved the payment. You can send it again." if c["status"] == "approved"
           else "Your trusted person did not approve the payment, so it will not go through.")
    return jsonify(ok=True)


@app.post("/api/admin/call")
def admin_call():
    """Record the result of a TrustPath verification call."""
    if not session.get("admin"):
        return jsonify(error="Reviewers only"), 403
    body = body_of()
    v = next((v for v in VERIFICATIONS if v["id"] == body.get("id") and v["status"] == "pending"), None)
    if v is None or body.get("decision") not in ("approved", "declined"):
        return jsonify(error="Nothing to update"), 400
    v["status"] = body["decision"]
    notify(v["user"], "TrustPath verified your details. You can send your payment again." if v["status"] == "approved"
           else "TrustPath could not verify your details, so the payment will not go through.")
    return jsonify(ok=True)


@app.post("/api/admin/review")
def admin_review():
    if not session.get("admin"):
        return jsonify(error="Reviewers only"), 403
    body = body_of()
    sub = next((s for s in SUBMISSIONS if s["id"] == body.get("id")), None)
    if sub is None:
        return jsonify(error="Report not found"), 404
    if sub["status"] != "pending":
        return jsonify(error="This report was already reviewed"), 409
    decision = body.get("decision")
    if decision == "approve":
        try:
            points = int(body.get("points", report_points(sub["amount"])))
        except (TypeError, ValueError):
            points = -1
        if not MIN_POINTS <= points <= MAX_POINTS:
            return jsonify(error=f"Points must be between {MIN_POINTS} and {MAX_POINTS}"), 400
        sub.update(status="approved", points=points, reviewed_on=date.today().isoformat())
        USERS[sub["user"]]["points"] += points
        notify(sub["user"], f'Your report "{sub["title"]}" was verified and published. +{points} points')
    elif decision == "reject":
        reason = str(body.get("reason", "")).strip()
        if not 3 <= len(reason) <= 200:
            return jsonify(error="Give a short reason (3 to 200 characters)"), 400
        sub.update(status="rejected", reason=reason, reviewed_on=date.today().isoformat())
        notify(sub["user"], f'Your report "{sub["title"]}" was not accepted: {reason}')
    else:
        return jsonify(error="Choose approve or reject"), 400
    return jsonify(public_sub(sub))


@app.post("/api/points/redeem")
def redeem_points():
    """Turn every full block of points into cash in the first bank account (mock money)."""
    name, u = session.get("user"), current_user()
    if u is None:
        return jsonify(error="Please log in first"), 401
    with REDEEM_LOCK:  # two taps at once must not pay twice
        blocks = u["points"] // REDEEM_BLOCK
        if blocks < 1:
            return jsonify(error=f"You need at least {REDEEM_BLOCK} points to redeem"), 400
        cash, used = blocks * REDEEM_RUPEES, blocks * REDEEM_BLOCK
        account = primary(u)
        u["points"] -= used
        account["balance"] += cash
    record(name, {"id": next(IDS), "type": "received", "with": "TrustPath Rewards", "vpa": "rewards@trustpath",
                  "amount": cash, "date": now_str(), "t": time.time(), "decision": "Allow", "status": "Success",
                  "ref": "", "account": f"{account['bank']} ••{account['last4']}"})
    notify(name, f"Redeemed {used} points for {rupees(cash)}")
    return jsonify(redeemed=used, cash=cash, points=u["points"])


# ---- Device integrity (bootloader) --------------------------------------------
# On Android, Verified Boot reports GREEN (locked, factory software), YELLOW (locked, custom key),
# ORANGE (bootloader unlocked) or RED (failed verification). Only GREEN may use the app.
# shortcut: this reads a verdict sent by the page, which anyone can fake. A real app is native and sends a
# signed Play Integrity or Key Attestation token that the server verifies with a fresh nonce.
BOOT_OK = "green"
DEVICE_OPEN = ("/api/device/check", "/api/admin/", "/api/files/")  # reachable before a device check


@app.post("/api/device/check")
def device_check():
    v = body_of().get("verdict")
    ok = isinstance(v, dict) and v.get("verified_boot_state") == BOOT_OK and v.get("bootloader_locked") is True
    session["device"] = "ok" if ok else "blocked"
    if ok:
        return jsonify(ok=True)
    raise_alert("DEVICE_BLOCKED", 70, detail="A phone failed the bootloader check")
    return jsonify(ok=False, code="device_blocked",
                   message="This phone's bootloader is unlocked or has been changed, so it cannot be trusted. "
                           "For your safety you cannot use TrustPath UPI on it."), 403


@app.before_request
def device_gate():
    """Once a device failed the check, every API call is refused. With REQUIRE_DEVICE_CHECK on (the default
    when running the app), an unchecked session is refused too."""
    p = request.path
    if not p.startswith("/api/") or p.startswith(DEVICE_OPEN):
        return None
    state = session.get("device")
    if state == "blocked" or (state is None and app.config.get("REQUIRE_DEVICE_CHECK")):
        return jsonify(error="This device cannot be used with TrustPath UPI", code="device_blocked"), 403
    return None


if __name__ == "__main__":
    app.config["REQUIRE_DEVICE_CHECK"] = True
    app.run(debug=True)
