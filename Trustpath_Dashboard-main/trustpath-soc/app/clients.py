from datetime import datetime, timedelta, timezone
import json
from typing import Any, Dict, Optional, Tuple

from app.config import settings
from app.features import PayeeGraphStats, UserBaseline
from app.security import ensure_32byte_hash


class StoreClients:
    """
    Manages Redis (pipelined MGET), Neo4j (2-hop pass-through ring query),
    and PostgreSQL (async background persistence) with safe in-memory fallbacks.
    """

    def __init__(self) -> None:
        self._redis: Any = None
        self._neo4j: Any = None
        self._pg_pool: Any = None
        self._mem_users: Dict[str, UserBaseline] = {}
        self._mem_payees: Dict[str, PayeeGraphStats] = {}
        self._mem_audit: list = []

    async def startup(self) -> None:
        try:
            import redis.asyncio as aioredis

            self._redis = aioredis.from_url(settings.redis_url, decode_responses=True)
            await self._redis.ping()
        except Exception:
            self._redis = None

        try:
            from neo4j import AsyncGraphDatabase

            self._neo4j = AsyncGraphDatabase.driver(
                settings.neo4j_uri, auth=(settings.neo4j_user, settings.neo4j_password)
            )
        except Exception:
            self._neo4j = None

        try:
            import asyncpg

            self._pg_pool = await asyncpg.create_pool(settings.postgres_dsn, min_size=1, max_size=5)
        except Exception:
            self._pg_pool = None

    async def shutdown(self) -> None:
        if self._redis is not None:
            await self._redis.close()
        if self._neo4j is not None:
            await self._neo4j.close()
        if self._pg_pool is not None:
            await self._pg_pool.close()

    async def get_user_and_payee(
        self, user_hash: str, payee_hash: str
    ) -> Tuple[UserBaseline, PayeeGraphStats, bool]:
        """Pipelined Redis MGET for user baseline + cached payee stats."""
        if self._redis is not None:
            try:
                raw_user, raw_payee = await self._redis.mget(
                    f"user:{user_hash}", f"payee:{payee_hash}"
                )
                user = UserBaseline(**json.loads(raw_user)) if raw_user else self._mem_users.get(user_hash, UserBaseline())
                if raw_payee:
                    return user, PayeeGraphStats(**json.loads(raw_payee)), True
                return user, self._mem_payees.get(payee_hash, PayeeGraphStats()), False
            except Exception:
                pass
        user = self._mem_users.get(user_hash, UserBaseline())
        payee = self._mem_payees.get(payee_hash, PayeeGraphStats())
        return user, payee, payee_hash in self._mem_payees

    async def query_neo4j_ring(self, payee_hash: str, payee_type: str) -> PayeeGraphStats:
        if payee_type == "merchant":
            return PayeeGraphStats(payee_age_days=730, fan_in_24h=20)
        if self._neo4j is not None:
            cypher = """
            MATCH (m:Account {hash: $payee})
            OPTIONAL MATCH (v:Account)-[t1:TRANSFERRED]->(m)-[t2:TRANSFERRED]->(x:Account)
            WHERE t1.ts >= datetime() - duration('PT24H')
              AND t2.ts > t1.ts
              AND t2.ts <= t1.ts + duration('PT60M')
            WITH m, count(DISTINCT v) AS fast_senders, count(DISTINCT x) AS cash_outs,
                 sum(t2.amount) AS forwarded
            RETURN m.age_days AS age_days, m.community AS community,
                   fast_senders, cash_outs, forwarded
            """
            try:
                async with self._neo4j.session() as session:
                    res = await session.run(cypher, payee=payee_hash)
                    rec = await res.single()
                    if rec:
                        fast_senders = int(rec["fast_senders"] or 0)
                        forwarded = float(rec["forwarded"] or 0.0)
                        stats = PayeeGraphStats(
                            payee_age_days=int(rec["age_days"] or 365),
                            fan_in_24h=fast_senders,
                            passthrough_ratio=min(1.0, forwarded / 100000.0) if forwarded > 0 else 0.0,
                            community_id=int(rec["community"] or 0),
                        )
                        if self._redis is not None:
                            await self._redis.setex(
                                f"payee:{payee_hash}", 600, json.dumps(stats.__dict__)
                            )
                        return stats
            except Exception:
                pass
        return self._mem_payees.get(payee_hash, PayeeGraphStats())

    async def persist_assessment_async(
        self,
        txn_ref: str,
        user_hash: str,
        payee_hash: str,
        payee_type: str,
        amount_inr: float,
        purpose_chip: Optional[str],
        channel: str,
        initiated_at: datetime,
        signals: Dict[str, Any],
        result: Dict[str, Any],
        model_version: str,
        latency_ms: float,
        is_duress: bool = False,
    ) -> None:
        if self._pg_pool is None:
            self._mem_audit.append({"txn_ref": txn_ref, "score": result["score"], "duress": is_duress})
            return

        u_bytes = ensure_32byte_hash(user_hash, settings.pepper)
        p_bytes = ensure_32byte_hash(payee_hash, settings.pepper)
        try:
            async with self._pg_pool.acquire() as conn:
                await conn.execute(
                    "INSERT INTO users (user_hash) VALUES ($1) ON CONFLICT DO NOTHING",
                    u_bytes,
                )
                await conn.execute(
                    "INSERT INTO payees (payee_hash, payee_type) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                    p_bytes,
                    payee_type,
                )
                await conn.execute(
                    """
                    INSERT INTO transactions (txn_ref, user_hash, payee_hash, amount_inr, purpose_chip, channel, initiated_at)
                    VALUES ($1, $2, $3, $4, $5, $6, $7)
                    ON CONFLICT DO NOTHING
                    """,
                    txn_ref,
                    u_bytes,
                    p_bytes,
                    amount_inr,
                    purpose_chip,
                    channel,
                    initiated_at,
                )
                await conn.execute(
                    """
                    INSERT INTO session_signals (txn_ref, on_call_unsaved, call_ended_secs_ago, call_duration_secs, screen_share_active, remote_access_app, hesitation_rhythm_ms)
                    VALUES ($1, $2, $3, $4, $5, $6, $7)
                    ON CONFLICT DO NOTHING
                    """,
                    txn_ref,
                    signals.get("on_call_unsaved"),
                    signals.get("call_ended_secs_ago"),
                    signals.get("call_duration_secs"),
                    signals.get("screen_share_active"),
                    signals.get("remote_access_app"),
                    signals.get("hesitation_rhythm_ms"),
                )
                db_action = "duress_hold" if is_duress else ("shadow_hold" if result["action"] == "recommend_shadow_hold" else result["action"])
                reasons_json = json.dumps([r.dict() if hasattr(r, "dict") else r for r in result.get("reasons", [])])
                await conn.execute(
                    """
                    INSERT INTO risk_assessments (txn_ref, score, tier, families_fired, reasons, action, model_version, latency_ms)
                    VALUES ($1, $2, $3::risk_tier, $4, $5::jsonb, $6::action_type, $7, $8)
                    ON CONFLICT DO NOTHING
                    """,
                    txn_ref,
                    result["score"],
                    result["tier"],
                    result.get("families_fired", []),
                    reasons_json,
                    db_action,
                    model_version,
                    latency_ms,
                )
                if db_action in ("shadow_hold", "duress_hold"):
                    hold_until = datetime.now(timezone.utc) + timedelta(minutes=result.get("hold_window_mins", 180))
                    await conn.execute(
                        "INSERT INTO holds (txn_ref, state, hold_until) VALUES ($1, 'held', $2) ON CONFLICT DO NOTHING",
                        txn_ref,
                        hold_until,
                    )
                await conn.execute(
                    "INSERT INTO audit_log (actor, role, action, object_ref) VALUES ($1, $2, $3, $4)",
                    "shadowpay-api",
                    "scorer",
                    "duress_triggered" if is_duress else "txn_scored",
                    txn_ref,
                )
        except Exception:
            pass
