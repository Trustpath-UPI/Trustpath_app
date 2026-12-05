from datetime import datetime
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field


PurposeChip = Literal[
    "family",
    "shopping",
    "bills",
    "investment",
    "police_govt",
    "courier_customs",
]


class TransactionPayload(BaseModel):
    txn_ref: str
    user_hash: str
    payee_vpa_hash: str
    payee_type: Literal["personal", "merchant", "government"] = "personal"
    amount_inr: float = Field(..., gt=0)
    channel: str = "upi_collect_pay"
    initiated_at: datetime
    upi_123pay: bool = False
    kyc_tier: Literal["unverified_personal", "user_aadhaar_digilocker", "business_kyb_verified", "unverified_merchant"] = "unverified_personal"


class ContextPayload(BaseModel):
    consent_mask: List[str] = Field(default_factory=list)
    on_call_unsaved: Optional[bool] = None
    call_ended_secs_ago: Optional[int] = None
    call_duration_secs: Optional[int] = None
    screen_share_active: Optional[bool] = None
    remote_access_app: Optional[bool] = None
    hesitation_rhythm_ms: Optional[int] = None
    keylogger_suspected: Optional[bool] = None
    otp_forwarder_detected: Optional[bool] = None
    bootloader_unlocked: Optional[bool] = None
    root_magisk: Optional[bool] = None
    shizuku_active: Optional[bool] = None
    play_integrity_level: Optional[Literal["STRONG", "DEVICE", "BASIC", "SPOOFED_BASIC"]] = None


class IntentPayload(BaseModel):
    purpose_chip: Optional[PurposeChip] = None
    calm_answer: Optional[int] = Field(default=None, ge=-1, le=1)


class ClientPayload(BaseModel):
    sdk_version: str = "0.3.1"
    os: str = "android"
    lang: str = "en"


class ScoreRequest(BaseModel):
    request_id: str
    psp_id: str = "demo-psp"
    txn: TransactionPayload
    context: ContextPayload = Field(default_factory=ContextPayload)
    intent: IntentPayload = Field(default_factory=IntentPayload)
    client: ClientPayload = Field(default_factory=ClientPayload)


class ReasonItem(BaseModel):
    code: str
    logodds: float
    text_key: str


class ScoreResponse(BaseModel):
    request_id: str
    score: int = Field(..., ge=0, le=100)
    tier: Literal["low", "moderate", "high", "critical"]
    families_fired: List[str]
    action: Literal["allow", "warn", "calm_screen", "recommend_shadow_hold"]
    client_screen: str
    hold_window_mins: int = 0
    reasons: List[ReasonItem]
    model_version: str
    latency_ms: float


class DuressRequest(BaseModel):
    request_id: str
    txn_ref: str
    user_hash: str
    payee_vpa_hash: str
    amount_inr: float = Field(..., gt=0)
    trigger: str = "app_lock_duress_pin"
    context: Dict[str, Optional[bool]] = Field(default_factory=dict)
    triggered_at: datetime


class DuressResponse(BaseModel):
    request_id: str
    score: int = 100
    tier: Literal["critical"] = "critical"
    action: Literal["recommend_shadow_hold"] = "recommend_shadow_hold"
    client_screen: str = "standard_processing"
    guardian_alert: str = "queued_silent"
    callback_policy: str = "after_call_and_share_end"
    hold_window_mins: int = 240


class HoneypotTamperRequest(BaseModel):
    request_id: str
    user_hash: str
    bait_endpoint: str = "/v1/internal/debug_token_bypass"
    apk_repackaged: bool = False
    frida_detected: bool = False
    debugger_attached: bool = False
    token_delay_secs: int = 0
    hw_key_hash: str
    device_model: str = "unknown"
    triggered_at: datetime


class HoneypotTamperResponse(BaseModel):
    request_id: str
    action: Literal["lock_app_and_revoke_tokens"] = "lock_app_and_revoke_tokens"
    decoy_client_message: str = "Temporary network error. Please retry later."
    forensic_case_id: str


class AppEvent(BaseModel):
    """A payment decision already made by the TrustPath UPI app, shown on the dashboard."""

    ref: str = Field(..., max_length=40)
    user: str = Field(..., max_length=40)
    payee: str = Field(..., max_length=320)
    amount: float = Field(..., gt=0)
    score: Optional[int] = Field(default=None, ge=0, le=100)
    decision: Literal["Allow", "Warn", "Pause", "Protect", "Call", "Family", "Limit", "Hold"]
    paid: bool
    reasons: List[str] = Field(default_factory=list, max_length=20)
    active_call: bool = False
    screen_share: bool = False
    sms_reader: bool = False
    payee_age_days: Optional[int] = None
    payee_senders_24h: Optional[int] = None
    payee_reports: Optional[int] = None


class AppAlert(BaseModel):
    """A trap or tamper case raised by the TrustPath UPI app."""

    case_id: str = Field(..., max_length=40)
    kind: Literal["HONEYPOT_TRAP", "RASP_TAMPER", "RASP_TOKEN_DELAY_REPLAY", "RASP_TOKEN_REPLAY",
                  "FACE_MISMATCH", "DEVICE_BLOCKED"]
    score: int = Field(..., ge=0, le=100)
    user: str = Field(..., max_length=40)
    ip: str = Field(..., max_length=64)
    device: str = Field("", max_length=200)
    flags: List[str] = Field(default_factory=list, max_length=10)
    detail: str = Field("", max_length=200)
    session_locked: bool = False
    time: str = Field("", max_length=40)
