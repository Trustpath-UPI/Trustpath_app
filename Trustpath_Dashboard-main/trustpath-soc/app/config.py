import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    pepper: str = os.getenv("SHADOWPAY_PEPPER", "dev-only-kms-pepper-change-in-prod")
    key_version: str = os.getenv("SHADOWPAY_KEY_VERSION", "v1")
    postgres_dsn: str = os.getenv(
        "POSTGRES_DSN", "postgresql://shadowpay:shadowpay_dev@localhost:5432/shadowpay"
    )
    redis_url: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    neo4j_uri: str = os.getenv("NEO4J_URI", "bolt://localhost:7687")
    neo4j_user: str = os.getenv("NEO4J_USER", "neo4j")
    neo4j_password: str = os.getenv("NEO4J_PASSWORD", "shadowpay_neo4j")
    model_dir: str = os.getenv("MODEL_DIR", "models")
    duress_min_latency_ms: float = float(os.getenv("DURESS_MIN_LATENCY_MS", "55"))
    model_version: str = os.getenv("MODEL_VERSION", "fusion-xgb-2026.11.1+iso")
    gating_delta: float = float(os.getenv("GATING_DELTA", "0.4"))
    shap_skip_raw_threshold: float = float(os.getenv("SHAP_SKIP_RAW_THRESHOLD", "0.2"))


settings = Settings()
