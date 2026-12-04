import hashlib
import hmac
from typing import Union


def normalise_identifier(raw: str) -> bytes:
    """Normalise VPA, phone number, or device ID before HMAC-SHA256."""
    return raw.strip().lower().encode("utf-8")


def hmac_sha256_bytes(raw: str, pepper: str) -> bytes:
    """Return 32-byte HMAC-SHA256 digest; matches schema.sql hmac_id()."""
    return hmac.new(
        pepper.encode("utf-8"),
        normalise_identifier(raw),
        hashlib.sha256,
    ).digest()


def hmac_sha256_hex(raw: str, pepper: str, prefix: str = "") -> str:
    digest = hmac_sha256_bytes(raw, pepper).hex()
    return f"{prefix}{digest}" if prefix else digest


def ensure_32byte_hash(value: Union[str, bytes], pepper: str) -> bytes:
    """Convert raw identifier or hex string to a 32-byte digest for PostgreSQL."""
    if isinstance(value, bytes):
        if len(value) == 32:
            return value
        return hmac_sha256_bytes(value.decode("utf-8", errors="ignore"), pepper)
    cleaned = value.strip()
    for prefix in ("u_", "v_", "p_", "d_"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix):]
            break
    if len(cleaned) == 64:
        try:
            return bytes.fromhex(cleaned)
        except ValueError:
            pass
    return hmac_sha256_bytes(value, pepper)
