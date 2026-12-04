CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- Identifiers arrive already hashed by the API layer:
--   hash = HMAC-SHA256(key = pepper from KMS, msg = normalised VPA / phone / device id)
-- The pepper never reaches the database. hmac_id() exists only for test fixtures.
CREATE FUNCTION hmac_id(raw text, pepper text) RETURNS bytea
    LANGUAGE sql IMMUTABLE AS $$ SELECT hmac(lower(trim(raw)), pepper, 'sha256') $$;

CREATE TYPE risk_tier AS ENUM ('low', 'moderate', 'high', 'critical');
CREATE TYPE action_type AS ENUM ('allow', 'warn', 'calm_screen', 'shadow_hold', 'duress_hold');
CREATE TYPE hold_state AS ENUM ('held', 'released', 'reversed', 'expired');

CREATE TABLE users (
    user_hash         bytea PRIMARY KEY CHECK (octet_length(user_hash) = 32),
    baseline          jsonb       NOT NULL DEFAULT '{}',
    consent_mask      text[]      NOT NULL DEFAULT '{}',
    duress_enabled    boolean     NOT NULL DEFAULT false,
    guardian_hash     bytea,
    victim_mode_until timestamptz,
    created_at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE payees (
    payee_hash       bytea PRIMARY KEY CHECK (octet_length(payee_hash) = 32),
    payee_type       text        NOT NULL CHECK (payee_type IN ('personal', 'merchant', 'government')),
    account_age_days integer,
    mule_score       real,
    fri_level        smallint    CHECK (fri_level BETWEEN 0 AND 3),
    community_id     bigint,
    updated_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE transactions (
    txn_ref      text PRIMARY KEY,
    user_hash    bytea          NOT NULL REFERENCES users,
    payee_hash   bytea          NOT NULL REFERENCES payees,
    amount_inr   numeric(12,2)  NOT NULL CHECK (amount_inr > 0),
    purpose_chip text,
    channel      text           NOT NULL,
    initiated_at timestamptz    NOT NULL
);
CREATE INDEX ON transactions (user_hash, initiated_at DESC);
CREATE INDEX ON transactions (payee_hash, initiated_at DESC);

CREATE TABLE session_signals (
    txn_ref              text PRIMARY KEY REFERENCES transactions,
    on_call_unsaved      boolean,
    call_ended_secs_ago  integer,
    call_duration_secs   integer,
    screen_share_active  boolean,
    remote_access_app    boolean,
    hesitation_rhythm_ms integer,
    collected_at         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE risk_assessments (
    txn_ref        text PRIMARY KEY REFERENCES transactions,
    score          smallint    NOT NULL CHECK (score BETWEEN 0 AND 100),
    tier           risk_tier   NOT NULL,
    families_fired text[]      NOT NULL,
    reasons        jsonb       NOT NULL,
    action         action_type NOT NULL,
    model_version  text        NOT NULL,
    latency_ms     real        NOT NULL,
    scored_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE holds (
    txn_ref     text PRIMARY KEY REFERENCES transactions,
    state       hold_state  NOT NULL DEFAULT 'held',
    hold_until  timestamptz NOT NULL,
    resolved_by text        CHECK (resolved_by IN ('user', 'analyst', 'timeout')),
    resolved_at timestamptz
);

CREATE TABLE feedback_labels (
    txn_ref     text PRIMARY KEY REFERENCES transactions,
    is_fraud    boolean     NOT NULL,
    source      text        NOT NULL CHECK (source IN ('user_reversal', 'bank_confirmed', 'cybercrime_report')),
    verified_at timestamptz NOT NULL
);

CREATE TABLE audit_log (
    event_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor      text        NOT NULL,
    role       text        NOT NULL,
    action     text        NOT NULL,
    object_ref text,
    at         timestamptz NOT NULL DEFAULT now()
);
REVOKE UPDATE, DELETE ON audit_log FROM PUBLIC;
