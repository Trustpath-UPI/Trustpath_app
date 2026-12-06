# TrustPath UPI (hackathon prototype)

A working mock UPI app. You enter a UPI ID and an amount. Before money moves, a
risk score (0–100) is built from signals, and the app shows the reasons and
picks one response: Allow, Warn, Pause, or Protect.

## Run

Test account for the scam demo controls: mobile `9000000003`, PIN `3333` (no payment cap or new-account limits;
the risk score still warns and blocks). Its face check needs an ID photo, saved on `/admin`.

```
pip install flask pytest      # if not installed
python app.py                 # open http://127.0.0.1:5000
python -m pytest -q           # run the tests
```

## What is real and what is mocked

| Part | Status |
|---|---|
| UPI ID format check | Real (regex) |
| Risk score, reasons, decisions | Real rules (see `assess` and `decide` in `app.py`) |
| Payee reports, new-account limit, VPN block | Real rules, mock data |
| Balances and payments | Mock (in memory, reset on restart) |
| Active call, screen share, new phone, typing speed, VPN | Simulated with checkboxes |
| Login (DigiLocker and OTP), device check, IVR call | Not built; the account flags are fixed in code |

## Scoring (from the TrustPath proposal)

| Signal | Points |
|---|---|
| Active call open | 35 |
| Screen-share app running | 55 |
| Unknown app reading SMS (simulated) | 25 |
| First payment to this payee | 20 |
| Another new person already paid in the last 24 hours | 25 |
| Amount ≥ ₹10,000 | 20 |
| Typing unusually fast | 10 |
| Sender account under 30 days | 15 |
| Device new or unverified | 35 |
| Payee reported by 2+ users | 30 |
| Payee account under 30 days | 15 |
| Payee gets money from 100+ senders a day | 15 |

Thresholds: 75+ high risk · 55–74 Pause · 30–54 Warn · under 30 Allow.

What 75+ does:

| Case | Result |
|---|---|
| Verified merchant with no reports | Pause |
| Payee has reports and a 1-star rating | Protect (blocked) |
| A call, screen share or SMS reader is active | Protect until it is ended, then try again |
| Same payee within 24 hours of that block, at any score and amount | Hold for 1 hour (can be cancelled), then Pause |
| Otherwise | Pause |

For a demo, shorten the hold before starting the app: `$env:TRUSTPATH_HOLD_SECONDS = 60`.
A new account paying over ₹10,000 always needs a phone-call confirmation (Pause).
Protect and Hold payments are not sent.

Payee stars: 20 + up to 70 for UPI ID age (full at 2 years) + up to 10 for transactions − 25 per report (weights fitted on RBIH data, see `rate` in `app.py`).

Example: active call + first-time payee + ₹12,000 = 75 → blocked until the call ends.

## Help assistant

The robot button at the bottom right of every screen answers questions about the app, scams and what to do
after fraud. Offline it uses the hand-written entries in `bot.py`. To have Claude
answer in free text instead, set a key before starting the app:

```powershell
pip install anthropic
$env:ANTHROPIC_API_KEY = "your key"
python app.py
```

With AI on, the typed question (runs of 4+ digits hidden) and the last three
exchanges go to Anthropic. No account data is sent. Each user gets 30 AI questions
per server run, and any failure falls back to the offline answer.

## Traps and tamper alerts

| Feature | What happens |
|---|---|
| Payment token | Each payment needs a one-time token that expires in 30 seconds |
| Bait route `/v1/internal/debug_token_bypass` | A POST logs the user out everywhere and opens a score 100 case |
| `/v1/honeypot/tamper` | For the Android SDK. Flags: `repackaged_apk`, `debugger_attached`, `frida_detected` |
| Forensic case | `RASP_...` ID with IP address, browser string, hashed user and flags, shown on the dashboard |

Demo switches are under You > Demo controls. Not built: the Android checks themselves,
a hardware Keystore signature, Play Integrity and ASN/ISP lookup.

## TrustPath points

100 points = ₹10, redeemed in hundreds from You. The money is mock.

| Way to earn | Points |
|---|---|
| Verified scam report | Amount lost under ₹1,000: 10 · under ₹10,000: 20 · under ₹1,00,000: 50 · above: 100. The reviewer can change it (10 to 500) |
| Paying a merchant or bill | 10 points per ₹100 (worth ₹1, so 1% back) |
| Adding a trusted person | 20, once |
| Sharing UPI history | 20, once |

## Face check at login

Every way in (PIN, fingerprint, first-time setup, PIN reset) now ends with a camera check.

1. The app asks the user to look straight, then turn left and right in a random order.
2. `face.py` (OpenCV YuNet and SFace, offline) compares the face with the Aadhaar/PAN photo in the mock DigiLocker.
3. Similarity 0.40 or more logs in. Below 0.25 is refused (three refusals lock the check for 15 minutes).
   Anything between, a missing ID photo or a missing model goes to a reviewer on `/admin`. Meanwhile the user
   is in the app, but payments, redeeming points, PIN, bank account and trusted-person changes are off.
   Approve turns them on; decline (or no decision in an hour) logs the user out.

Before using it: open `/admin`, go to "DigiLocker ID photos" and save a photo for the person who will log in.
Photos are kept in `digilocker_photos/`; camera pictures are kept in memory only until the check is decided.

Setup on another computer: `pip install opencv-python-headless`, and put
`face_detection_yunet_2023mar.onnx` and `face_recognition_sface_2021dec.onnx`
(from github.com/opencv/opencv_zoo) in `models/`.

If the camera fails during a demo, start the app with `TRUSTPATH_FACE=off` to skip the check.

Limits: no depth or deepfake detection; the thresholds are not measured on real ID cards.

## Verified merchants

A payment to a verified shop or biller with no reports is never blocked outright by the risk score:
a score of 75 or more becomes Pause, and the user can confirm after checking.

## Review desk

`/admin` has tabs for face checks, ID photos, payment approvals, news reports, reported payees and users, and
refreshes itself. The fraud dashboard shows the same page under its "Review desk" tab (app on port 5000,
reviewer password needed). Blocked phones and face mismatches also appear in the dashboard's attack alerts.
