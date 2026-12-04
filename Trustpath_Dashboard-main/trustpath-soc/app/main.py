import asyncio
from collections import deque
from pathlib import Path
import time
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from app.clients import StoreClients
from app.config import settings
from app.features import assemble_feature_vector, compute_b1_b6
from app.outbreak import OutbreakDetector
from app.schemas import (AppAlert, AppEvent, DuressRequest, DuressResponse, HoneypotTamperRequest,
                         HoneypotTamperResponse, ScoreRequest, ScoreResponse)
from app.scoring import ScoringEngine
from app import trail

app = FastAPI(title="TrustPath — Payment Intent & Device-Threat Firewall", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

stores = StoreClients()
engine = ScoringEngine()
outbreak_detector = OutbreakDetector()

app_events: deque = deque(maxlen=100)  # shortcut: in memory, cleared on restart
app_alerts: deque = deque(maxlen=100)

APP_HTML_PATH = Path(__file__).resolve().parent.parent / "trustpath_dashboard.html"


@app.on_event("startup")
async def on_startup() -> None:
    await stores.startup()


@app.on_event("shutdown")
async def on_shutdown() -> None:
    await stores.shutdown()


@app.get("/", include_in_schema=False)
async def serve_dashboard():
    if APP_HTML_PATH.exists():
        return FileResponse(APP_HTML_PATH, media_type="text/html")
    return JSONResponse({"message": "TrustPath API running. Open /docs for Swagger UI."})


@app.get("/health")
async def health() -> dict:
    return {
        "status": "ok",
        "model_version": settings.model_version,
        "loaded_ml": engine.loaded_ml,
        "active_outbreaks": len(outbreak_detector.active_outbreaks),
    }


@app.post("/v1/events")
async def add_app_event(event: AppEvent) -> dict:
    app_events.append(event.model_dump())
    return {"ok": True}


@app.get("/v1/events")
async def list_app_events() -> dict:
    return {"events": list(app_events)}


@app.post("/v1/alerts")
async def add_app_alert(alert: AppAlert) -> dict:
    app_alerts.append(alert.model_dump())
    return {"ok": True}


@app.get("/v1/alerts")
async def list_app_alerts() -> dict:
    return {"alerts": list(app_alerts)}


# shortcut: open like the other /v1 routes and serves made-up data; real account data needs a signed-in user first.
@app.get("/v1/trail")
def money_trail(ref: str) -> dict:
    result = trail.trace(trail.load(), ref.strip())
    if result is None:
        raise HTTPException(status_code=404, detail="No payment with that reference")
    return result


@app.get("/v1/outbreaks")
async def list_outbreaks() -> dict:
    outbreaks = outbreak_detector.run_clustering()
    return {
        "count": len(outbreaks),
        "outbreaks": [
            {
                "outbreak_id": ob.outbreak_id,
                "size": ob.size,
                "distinct_users": ob.distinct_users,
                "distinct_banks": ob.distinct_banks,
                "scenario_guess": ob.scenario_guess,
                "payee_community_id": ob.payee_community_id,
                "first_seen": ob.first_seen.isoformat(),
            }
            for ob in outbreaks
        ],
    }


@app.post("/v1/score", response_model=ScoreResponse)
async def score_transaction(req: ScoreRequest, background_tasks: BackgroundTasks) -> ScoreResponse:
    t0 = time.perf_counter()

    user, payee, payee_cached = await stores.get_user_and_payee(
        req.txn.user_hash, req.txn.payee_vpa_hash
    )

    # Fast path: known payee + low amount skips Neo4j ring check
    is_known_low = (
        req.txn.payee_vpa_hash in user.known_payees and req.txn.amount_inr < 5000.0
    )
    if not payee_cached and not is_known_low:
        payee = await stores.query_neo4j_ring(req.txn.payee_vpa_hash, req.txn.payee_type)

    b1_b6 = compute_b1_b6(req, user)
    iforest_score = engine.score_iforest(b1_b6)

    outbreak_sim = outbreak_detector.max_similarity(
        purpose_chip=req.intent.purpose_chip,
        community_id=payee.community_id,
        amount_inr=req.txn.amount_inr,
        on_call_unsaved=bool(req.context.on_call_unsaved),
        screen_share_active=bool(req.context.screen_share_active),
        remote_access_app=bool(req.context.remote_access_app),
        hour=req.txn.initiated_at.hour,
        now=req.txn.initiated_at,
    )

    feat_vec, feat_dict = assemble_feature_vector(
        req=req,
        user=user,
        payee=payee,
        iforest_score=iforest_score,
        outbreak_similarity=outbreak_sim,
    )

    result = engine.predict(
        feat_vec=feat_vec,
        feat_dict=feat_dict,
        victim_mode=user.victim_mode,
        duress=False,
        skip_shap=is_known_low,
    )

    outbreak_detector.record_scored_session(
        txn_ref=req.txn.txn_ref,
        user_hash=req.txn.user_hash,
        psp_id=req.psp_id,
        community_id=payee.community_id,
        purpose_chip=req.intent.purpose_chip,
        amount_inr=req.txn.amount_inr,
        hour=req.txn.initiated_at.hour,
        on_call_unsaved=bool(req.context.on_call_unsaved),
        screen_share_active=bool(req.context.screen_share_active),
        remote_access_app=bool(req.context.remote_access_app),
        score=result["score"],
        ts=req.txn.initiated_at,
    )

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    ctx_dict = (
        req.context.model_dump()
        if hasattr(req.context, "model_dump")
        else req.context.dict()
    )

    background_tasks.add_task(
        stores.persist_assessment_async,
        req.txn.txn_ref,
        req.txn.user_hash,
        req.txn.payee_vpa_hash,
        req.txn.payee_type,
        req.txn.amount_inr,
        req.intent.purpose_chip,
        req.txn.channel,
        req.txn.initiated_at,
        ctx_dict,
        result,
        settings.model_version,
        latency_ms,
        False,
    )

    return ScoreResponse(
        request_id=req.request_id,
        score=result["score"],
        tier=result["tier"],
        families_fired=result["families_fired"],
        action=result["action"],
        client_screen=result["client_screen"],
        hold_window_mins=result["hold_window_mins"],
        reasons=result["reasons"],
        model_version=settings.model_version,
        latency_ms=latency_ms,
    )


@app.post("/v1/duress", response_model=DuressResponse)
async def trigger_duress(req: DuressRequest, background_tasks: BackgroundTasks) -> DuressResponse:
    """
    Timing rule (Section 5): /v1/duress must respond in the same time range
    as /v1/score (pad to a fixed minimum), and the phone shows the identical
    'standard_processing' screen.
    """
    t0 = time.perf_counter()
    duress_result = {
        "score": 100,
        "tier": "critical",
        "families_fired": ["duress"],
        "action": "recommend_shadow_hold",
        "hold_window_mins": 240,
        "reasons": [],
    }

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if elapsed_ms < settings.duress_min_latency_ms:
        await asyncio.sleep((settings.duress_min_latency_ms - elapsed_ms) / 1000.0)

    total_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    background_tasks.add_task(
        stores.persist_assessment_async,
        req.txn_ref,
        req.user_hash,
        req.payee_vpa_hash,
        "personal",
        req.amount_inr,
        None,
        "upi_app_lock_duress",
        req.triggered_at,
        req.context,
        duress_result,
        settings.model_version,
        total_latency_ms,
        True,
    )

    return DuressResponse(request_id=req.request_id)


@app.post("/v1/honeypot/tamper", response_model=HoneypotTamperResponse)
async def honeypot_tamper_trap(
    req: HoneypotTamperRequest, raw_request: Request, background_tasks: BackgroundTasks
) -> HoneypotTamperResponse:
    """
    RASP / Honeytoken Trap: triggered when an attacker decompiles the APK and calls
    a decoy endpoint, attaches Frida/debugger, repackages the app, or delays/replays
    a binding/OTP token past its cryptographic TTL (30s).
    Captures lawful forensic telemetry (IP, hardware key hash, tamper flags) and locks the app.
    """
    case_id = f"RASP_{int(time.time())}"
    client_ip = raw_request.client.host if raw_request.client else "unknown"
    tamper_result = {
        "score": 100,
        "tier": "critical",
        "families_fired": ["rasp_honeypot"],
        "action": "recommend_shadow_hold",
        "hold_window_mins": 240,
        "reasons": [{"code": "RASP_HONEYTOKEN_TRAP", "logodds": 4.5, "text_key": "reason.rasp_honeypot"}],
    }
    background_tasks.add_task(
        stores.persist_assessment_async,
        case_id,
        req.user_hash,
        req.hw_key_hash,
        "personal",
        1.0,
        "rasp_tamper",
        "honeypot_trap",
        req.triggered_at,
        {
            "bait_endpoint": req.bait_endpoint,
            "apk_repackaged": req.apk_repackaged,
            "frida_detected": req.frida_detected,
            "token_delay_secs": req.token_delay_secs,
            "source_ip": client_ip,
        },
        tamper_result,
        settings.model_version,
        15.0,
        True,
    )
    return HoneypotTamperResponse(request_id=req.request_id, forensic_case_id=case_id)
