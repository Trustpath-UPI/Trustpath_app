# TrustPath UPI (hackathon prototype)

A working mock UPI app. You enter a UPI ID and an amount. Before money moves, a
risk score (0–100) is built from signals, and the app shows the reasons and
picks one response: Allow, Warn, Pause, or Protect.

## Run

Install once (only if not already installed):

```
pip install flask pytest
```

Start the app, then open http://127.0.0.1:5000 in your browser:

```
python app.py
```

Run the tests:

```
python -m pytest -q
```

## What is real and what is mocked

| Part | Status |
|---|---|
| UPI ID format check | Real (regex) |
| Risk score, reasons, decisions | Real rules (see `assess` and `decide` in `app.py`) |
| Payee reports, new-account limit, VPN block | Real rules, mock data |
| Balances and payments | Mock (in memory, reset on restart) |
| Active call, screen share, new phone, typing speed, VPN | Simulated with checkboxes |
| First-time SMS code | Simulated: the code is shown on screen as a demo SMS |
| DigiLocker | Dummy page in the app. Checks the DigiLocker mobile number matches the verified SIM |
| Fingerprint | Simulated: the button always passes. Only for verified users |
| Device check, IVR call | Not built; the account flags are fixed in code |

How login works:

- **First time:** mobile number, SMS code to the registered SIM, DigiLocker sign-in (the mobile number there must match), then create a PIN. The phone is then registered.
- **Every login after that:** PIN or fingerprint.

Demo accounts:

- 9000000001 (returning user, PIN 1234, fingerprint works)
- 9000000002 (first-time user; DigiLocker ID `demo-newuser`, password `digilocker`)

- **Wrong PIN lockout:** after 5 wrong PINs for a mobile number, PIN login is locked for 15 minutes. Fingerprint is not locked by this (the demo fingerprint always passes).

Features:

- **Home:** search by name, UPI ID or 10-digit phone number; banner; tiles for scan, pay, recharge and bills; balance and transactions chips; contacts grid; payment requests; alerts.
- **Pay and request:** choose a bank account, pay or request money. Risk checks run on every payment, and blocked payments show up as alerts.
- **Scan QR:** uses the phone camera where the browser supports it (Chrome on Android, over localhost or HTTPS). Otherwise paste a `upi://pay?...` code.
- **Receipts:** tap any transaction for its details, ID, status and risk check.
- **PIN:** forgot PIN (SIM and DigiLocker again), and change PIN (needs the current PIN).
- **Scam awareness hub:** a keyword-based chatbot and a list of safety tips. Not a real news feed.
- **Helpline:** "Call 1930" shows on every screen.
- **Language:** English, Kannada and Hindi. Only the main screens are translated. Have a native speaker check the wording.
- **Saved contacts:** save any UPI ID with a name.

Simulated or missing: recharge and bill payments have no consumer number or biller bill lookup. Bank transfer is not built. Notifications only appear on the home screen. The phone lookup reveals a registered user's name to any logged-in user.

Tests: `python -m pytest -q` (51 tests).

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

Thresholds: 75+ Protect · 55–74 Pause · 30–54 Warn · under 30 Allow.
A new account paying over ₹10,000 always needs a phone-call confirmation (Pause).
Protect payments are never sent.

Example: active call + first-time payee + ₹12,000 = 75 → Protect.
