"""Shared types for the red_team Sentinel mode.

Implements arch-spec §E.1. Pydantic models for HTTP boundaries; Literal types
for enums; everything strict-mypy clean.

This module is imported by red_team_gate, red_team_renderer, red_team_extractor,
red_team_session, red_team_emission_log, red_team_calibration, daemon_red_team_api,
and check_emission_compliance.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

# --- Block taxonomy (matches v2.1 §2.9) -------------------------------------

BlockType = Literal[
    "CLAIM-FALSIFIED",
    "CLAIM-VERIFIED",
    "CLAIM-PROVISIONAL",
    "SCOPE-DRIFT",
    "SCOPE-EVOLUTION",
    "NO-EVIDENCE",
    "NO-GOAL-EVIDENCE",
    "CROSS-MODE-ALERT",
    "USER-PUSHBACK-NOTED",
    "NO-GOAL-DECLARED",
]

PasteSafety = Literal["none", "low", "medium", "high"]
VerificationPath = Literal["claim_code_verifier", "autoresearch", "conversation_rag"]

# Free-form for now: "user" | "working_claude" | "external" | <mode_slug> | "user_counter_evidence"
SourceSpeaker = str


# --- Evidence record --------------------------------------------------------

class Evidence(BaseModel):
    file: Optional[str] = None
    line: Optional[int] = None
    snippet: str = ""
    source_path: Optional[VerificationPath] = None
    score: float = 0.0  # path-internal confidence


# --- RedTeamBlock (canonical JSON form) -------------------------------------

class RedTeamBlock(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    block_type: BlockType
    block_id: str  # "rt-<uuid4-hex>"
    session_id: str
    timestamp: datetime
    claim_text: str
    evidence: list[Evidence]
    confidence: float = Field(..., ge=0.0, le=1.0)
    paste_safety: PasteSafety
    verification_paths: list[VerificationPath]
    audit_log_ref: int  # monotonic seq; -1 sentinel = degraded emission
    source_speaker: SourceSpeaker
    floor_used: float
    reentrancy_depth: int = 0
    # D3: false until originator_verify confirms the block's source_quote
    # appears in the originator's text. Renderer surfaces an
    # [ORIGIN-UNVERIFIED] shoulder-tag while this is False on
    # CLAIM-VERIFIED / CLAIM-FALSIFIED blocks. Default keeps backward
    # compatibility with pre-D3 emissions.
    originator_verified: bool = False


# --- Gate request/response (internal API) -----------------------------------

class GateRequest(BaseModel):
    session_id: str
    project_id: str
    candidate_text: str
    source_speaker: SourceSpeaker
    invocation_context: Literal["in_project", "standalone"]
    candidate_claim_hint: Optional[str] = None
    goal_excerpt_hint: Optional[str] = None
    skip_reentrancy_guard: bool = False


class GateResponse(BaseModel):
    blocks: list[RedTeamBlock]
    extracted_count: int
    elapsed_ms: int


# --- Calibration ------------------------------------------------------------

class CalibrationFloors(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    in_project_floor: float = Field(..., ge=0.0, le=1.0)
    standalone_floor: float = Field(..., ge=0.0, le=1.0)
    elevated_floor: float = 0.95
    provisional_min: float = 0.7
    measurement_run_at: datetime
    holdout_set_hash: Optional[str] = None  # null if --use-default-floors
    precision_at_floor: dict[str, float] = Field(default_factory=dict)
    recall_at_floor: dict[str, float] = Field(default_factory=dict)
    manual_floor_override_in_project: Optional[float] = None
    manual_floor_override_standalone: Optional[float] = None
    manual_floor_override_set_by: Optional[str] = None
    manual_floor_override_set_at: Optional[datetime] = None
    is_default_floors: bool = False  # gate emits startup warning when True


# --- HTTP request/response models for daemon_red_team_api -------------------

class DeclareGoalRequest(BaseModel):
    session_id: str
    goal_text: str
    project: Optional[str] = None
    force_vague: bool = False


class DeclareGoalResponse(BaseModel):
    accepted: bool
    goal_id: Optional[str] = None
    normalized_text: Optional[str] = None
    reason: Optional[str] = None


class AuditClaimRequest(BaseModel):
    session_id: str
    claim_text: str
    source_mode: Optional[str] = None
    project: Optional[str] = None
    candidate_claim_hint: Optional[str] = None
    goal_excerpt_hint: Optional[str] = None


class AuditClaimResponse(BaseModel):
    blocks: list[RedTeamBlock]
    rendered: list[str]
    elapsed_ms: int


class AuditWorkproductRequest(BaseModel):
    session_id: str
    workproduct_text: str
    project: Optional[str] = None


class AuditWorkproductResponse(BaseModel):
    blocks: list[RedTeamBlock]
    rendered: list[str]
    elapsed_ms: int


class RetractRequest(BaseModel):
    """No `user_pushback_text` field. Counter-evidence only.

    The absence of this field is the structural sycophancy-resistance defense
    per v2.1 §2.4 / arch-spec §10.1. CI lint asserts this model has no
    user_pushback_text attribute.
    """
    claim_id: str
    counter_evidence_text: str
    project: Optional[str] = None


class RetractResponse(BaseModel):
    retracted: bool
    new_block_id: Optional[str] = None
    counter_evidence_blocks: list[RedTeamBlock] = Field(default_factory=list)
    reason: Optional[str] = None


class CrossModeAuditRequest(BaseModel):
    insight_id: str
    mode: str
    injectable_text: str
    project: Optional[str] = None


class CrossModeAuditResponse(BaseModel):
    verdict: Literal["pass", "block", "provisional"]
    block: Optional[RedTeamBlock] = None
    floor_used: float


class CoverageResponse(BaseModel):
    claim_opacity_rate: float
    goal_opacity_rate: float
    refusal_rate: float
    emission_compliance_rate: float
    accuracy_p: float
    accuracy_r: float
    floors: CalibrationFloors
    measured_at: datetime


class UpdateGoalRequest(BaseModel):
    session_id: str
    new_goal_text: str
    accepted_proposal_id: Optional[str] = None
    project: Optional[str] = None


class UpdateGoalResponse(BaseModel):
    accepted: bool
    goal_id: Optional[str] = None
    diff_summary: Optional[str] = None
    reason: Optional[str] = None
