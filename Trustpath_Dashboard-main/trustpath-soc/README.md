# SHADOWPAY — Payment Intent Firewall (MVP)

Build-ready MVP implementation of **SHADOWPAY Technical Specification v1.0** (St Aloysius – RBIH FinTech Innovation Hackathon 2026).

## Architecture

- `app/main.py` — FastAPI service exposing `POST /v1/score`, timing-padded `POST /v1/duress`, `GET /v1/outbreaks`, and `GET /health`.
- `app/features.py` — 24-feature vector across 4 evidence families (`behaviour`, `context`, `payee_graph`, `intent`), with `NaN` masking when phone signals are unconsented or on `upi_123pay`.
- `app/scoring.py` — Isolation Forest + monotone XGBoost + Isotonic Calibration + TreeSHAP two-family gating (`score <= 59` if `< 2` families fire) + cost-matrix threshold optimizer.
- `app/outbreak.py` — 60-minute sliding window + 39-dim L2-normalised pattern vector + cosine DBSCAN (`eps=0.15`, `min_samples=5`) for scam burst detection (`i4`).
- `app/generator.py` — Red-team synthetic data generator (5,000 users, ~400 mules in rings of 3–12, 5 scam templates, time-ordered 30-day split) and held-out `RT1`–`RT7` suite.
- `app/train.py` — End-to-end training script saving `models/iforest.pkl`, `models/xgb_model.pkl`, `models/calibrator.pkl`, and `models/thresholds.json`.
- `db/schema.sql` — PostgreSQL schema with `pgcrypto`, HMAC-SHA256 32-byte hashes, and append-only `audit_log`.
- `neo4j/setup_and_queries.cypher` — Neo4j Community + GDS Louvain 10-minute batch job and 2-hop pass-through ring query.

## Quick Start (Docker Compose)

```bash
cp .env.example .env
docker compose up --build -d
```

Train the ML models inside the API container (or local venv with `requirements.txt`):

```bash
python -m app.train
python -m app.generator
```

Run tests:

```bash
python -m unittest discover -s tests -v
```

## Money trail

The **Money trail** tab follows one fraud payment through the accounts it moved to, shows what is likely still there
and what left the banks (ATM, crypto), lists accounts to ask to freeze, and downloads the trail as CSV.
It reads `app/trail_sample.csv`, which is **made-up data**. Other data needs the same columns:
`ref,time,from,from_bank,to,to_bank,amount,channel` (times as `2026-12-01T10:02:00`, whole rupees).
Amounts are estimates: the stolen money is assumed to leave an account first.
