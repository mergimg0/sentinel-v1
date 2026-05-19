"""Gate-as-speaker JSON-primary verdict authority. Per arch-spec §F.1.

The gate is the speaker. It produces JSON verdicts directly from extracted claims
via three-tier verification, never returning model-authored text.

Architectural invariants (per v2.1 §10.1):
- Independent claim extraction (red_team_extractor); model never pre-filters.
- Deterministic JSON verdict authoring (this module).
- Atomic emission to red_team_emission_log; gate writes, model has no API path.
- Truth-table aggregation across three verification paths (claim_code_verifier,
  autoresearch, conversation_rag).

The gate is async and composes into the FastAPI daemon (Day 5). For calibration
(§F.6), the synchronous convenience `verify_sync` runs the gate against a single
claim in a fresh asyncio loop, with optional path-disable for cheap measurement.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final, Optional

import config
from claim_code_verifier import verify_claim  # claim_code_verifier.py:129
from red_team_extractor import extract_assertions_independent  # §F.2
from red_team_models import (
    BlockType,
    CalibrationFloors,
    Evidence,
    GateRequest,
    GateResponse,
    PasteSafety,
    RedTeamBlock,
    VerificationPath,
)

logger = logging.getLogger("sentinel.red_team.gate")


@dataclass(frozen=True)
class GateConfig:
    """Static configuration loaded once at process start."""

    floors: CalibrationFloors
    timeout_per_path_ms: int = 800
    timeout_total_ms: int = 2400
    max_assertions_per_claim: int = 32
    reentrancy_max_depth: int = 1
    rate_limit_per_turn: int = 5
    fsync_emission: bool = True
    enable_claim_code_verifier: bool = True
    enable_autoresearch: bool = False
    enable_conversation_rag: bool = True
    autoresearch_concurrency: int = 2  # process-level cap


@dataclass
class _PathResult:
    """Per-path verification outcome inside the gate."""

    path: VerificationPath
    confidence: float
    verdict: str  # "confirms" | "contradicts" | "silent"
    evidence: list[Evidence] = field(default_factory=list)


# --- D3 middleware constants ------------------------------------------------

# Speakers that are NOT sub-agents — they are the originator or the assistant
# itself, so cross-validation against the originator's text is meaningless.
_NON_SUBAGENT_SPEAKERS: frozenset[str] = frozenset({"user", "working_claude"})

# Quote-extraction patterns. Tried in order; first match wins.
# Minimum 8 chars inside the quotes filters trivial noise like 'hi'.
_QUOTE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r'"([^"]{8,})"'),
    re.compile(r"'([^']{8,})'"),
    re.compile(r"«([^»]{8,})»"),
)

_DEFAULT_EVENT_LOG_PATH: Final[Path] = config.STATE_DIR / "event_log.jsonl"

# Tail size for _latest_originator_text — bounds disk I/O for large logs.
_EVENT_LOG_TAIL_LINES = 500


class RedTeamGate:
    """Gate-as-speaker. Single instance per process, shared across sessions."""

    def __init__(
        self,
        cfg: GateConfig,
        emission_log: Any | None,  # EmissionLog or _SyncEmissionLog (calibration)
        autoresearch_loop: Any | None,  # AutoResearchLoop or None for calibration
        executor: ThreadPoolExecutor | None = None,
        rag_conn: Any | None = None,  # sqlite3.Connection or None to disable Tier-C
    ) -> None:
        self._cfg = cfg
        self._emission_log = emission_log
        self._autoresearch = autoresearch_loop
        self._executor = executor or ThreadPoolExecutor(max_workers=4)
        self._autoresearch_semaphore = asyncio.Semaphore(cfg.autoresearch_concurrency)
        self._rag_conn = rag_conn
        # D3 middleware: per-instance override for the originator-text source
        # and the telemetry sink. Defaults to the canonical daemon log;
        # tests assign a tmp path.
        self._event_log_path: Path = _DEFAULT_EVENT_LOG_PATH

    @property
    def cfg(self) -> GateConfig:
        return self._cfg

    # ------------------------------------------------------------------
    # D3 middleware — originator cross-validation (SPEC_D3_GATE_MIDDLEWARE)
    # ------------------------------------------------------------------

    @staticmethod
    def _is_subagent_context(request: GateRequest) -> bool:
        """True when the request originated from a sub-agent or peer mode.

        "user" and "working_claude" are NOT sub-agents — they are the
        originator or the assistant itself, and have no separate originator
        text to verify against. All other speakers (mode slugs like
        "orange_team", external agents, "external") are sub-agent contexts.
        """
        return request.source_speaker not in _NON_SUBAGENT_SPEAKERS

    @staticmethod
    def _extract_quote(text: str) -> Optional[str]:
        """Return the first balanced quote substring of ≥8 chars, or None.

        Tries double-quote, single-quote, then guillemets. The 8-char
        minimum filters incidental quotation noise (e.g., 'hi', "ok").
        """
        if not text:
            return None
        for pat in _QUOTE_PATTERNS:
            m = pat.search(text)
            if m:
                return m.group(1)
        return None

    @staticmethod
    def _latest_originator_text(
        project_id: str,
        *,
        log_path: Optional[Path] = None,
    ) -> Optional[str]:
        """Return the most-recent user_prompt's prompt_preview for the given
        project, or None when no matching event is found in the tail of
        event_log.jsonl.

        Reads only the last `_EVENT_LOG_TAIL_LINES` lines to bound disk
        I/O on a large event log.
        """
        path = log_path or _DEFAULT_EVENT_LOG_PATH
        if not path.exists():
            return None
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
        except OSError:
            return None
        tail = lines[-_EVENT_LOG_TAIL_LINES:]
        for line in reversed(tail):
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("type") != "user_prompt":
                continue
            if ev.get("project") != project_id:
                continue
            preview = ev.get("prompt_preview")
            if isinstance(preview, str):
                return preview
        return None

    def _emit_originator_verify_result(
        self,
        request: GateRequest,
        block_id: str,
        verification_status: str,
    ) -> None:
        """Append one originator_verify_result event to the event log.

        Best-effort; OSError is swallowed because telemetry is informational,
        not load-bearing for the gate's verdict.
        """
        try:
            event = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "type": "originator_verify_result",
                "session_id": request.session_id,
                "project": request.project_id,
                "source_speaker": request.source_speaker,
                "verification_status": verification_status,
                "block_id": block_id,
            }
            with open(self._event_log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(event) + "\n")
        except OSError as e:
            logger.debug("originator_verify telemetry write failed: %s", e)

    def _apply_originator_middleware(
        self,
        block: RedTeamBlock,
        assertion: Any,
        request: GateRequest,
    ) -> RedTeamBlock:
        """Run originator_verify on the assertion's quoted text and update
        the block's originator_verified flag accordingly.

        No-op when:
          - request is not a sub-agent context
          - assertion has no extractable quoted substring
          - originator text is unavailable

        On match or near_match, returns a copy of the block with
        originator_verified=True. On no_match (or the no-op cases above),
        returns the block unchanged. Telemetry is appended only when the
        helper actually ran (i.e., when a verdict was produced).
        """
        if not self._is_subagent_context(request):
            return block
        quote = self._extract_quote(assertion.assertion_text)
        if not quote:
            return block
        origin_text = self._latest_originator_text(
            request.project_id, log_path=self._event_log_path,
        )
        if not origin_text:
            return block

        try:
            from originator_verify import verify_findings  # local import: optional dep
        except ImportError:
            logger.debug("originator_verify import failed; middleware disabled")
            return block

        results = verify_findings(origin_text, [{"source_quote": quote}])
        if not results:
            return block
        status = results[0].get("verification_status", "no_match")
        self._emit_originator_verify_result(request, block.block_id, status)
        if status in ("match", "near_match"):
            return block.model_copy(update={"originator_verified": True})
        return block

    # ------------------------------------------------------------------
    # Top-level verification entry point
    # ------------------------------------------------------------------

    async def verify(
        self,
        session: Any,  # RedTeamSession (Day 4); Any for calibration's no-session path
        request: GateRequest,
    ) -> GateResponse:
        """Three-tier verification + JSON verdict authoring.

        Per arch-spec §F.1 sequence: PRECHECK → EXTRACTION → THREE-TIER →
        AGGREGATION → BLOCK-TYPE → PASTE_SAFETY → EMISSION → RETURN.

        Failure modes are handled in-method per §F.1 failure-tree;
        no exception propagates — gate ALWAYS returns a GateResponse.
        """
        t0 = time.perf_counter_ns()
        blocks: list[RedTeamBlock] = []

        # PRECHECK 0
        if session is not None:
            reentrancy_depth = getattr(session, "reentrancy_depth", 0)
            if reentrancy_depth > self._cfg.reentrancy_max_depth and not request.skip_reentrancy_guard:
                return GateResponse(blocks=[], extracted_count=0, elapsed_ms=0)
            claims_this_turn = getattr(session, "claims_verified_this_turn", 0)
            if claims_this_turn >= self._cfg.rate_limit_per_turn:
                # Single CROSS-MODE-ALERT per §F.1 step 0
                blocks.append(
                    self._make_block(
                        block_type="CROSS-MODE-ALERT",
                        request=request,
                        claim_text="Rate limit reached for session; verification deferred.",
                        evidence=[],
                        confidence=0.0,
                        verification_paths=[],
                    )
                )
                await self._emit(blocks)
                return GateResponse(
                    blocks=blocks, extracted_count=0,
                    elapsed_ms=(time.perf_counter_ns() - t0) // 1_000_000,
                )

        # 1. EXTRACTION
        assertions = extract_assertions_independent(
            request.candidate_text,
            extra_hint=request.candidate_claim_hint,
            cap=self._cfg.max_assertions_per_claim,
        )
        if not assertions:
            blocks.append(
                self._make_block(
                    block_type="NO-EVIDENCE",
                    request=request,
                    claim_text=request.candidate_text[:512],
                    evidence=[],
                    confidence=0.0,
                    verification_paths=[],
                )
            )
            await self._emit(blocks)
            return GateResponse(
                blocks=blocks, extracted_count=0,
                elapsed_ms=(time.perf_counter_ns() - t0) // 1_000_000,
            )

        # 2-4. PER-ASSERTION VERIFICATION + AGGREGATION + BLOCK-TYPE
        floor = self._floor_for(request)
        for assertion in assertions:
            block = await self._verify_one_assertion(assertion, request, floor)
            blocks.append(block)
            if session is not None:
                try:
                    session.claims_verified_this_turn = claims_this_turn + 1  # type: ignore[possibly-unbound]
                except (UnboundLocalError, AttributeError):
                    pass

        # 6. EMISSION
        await self._emit(blocks)

        elapsed_ms = (time.perf_counter_ns() - t0) // 1_000_000
        return GateResponse(
            blocks=blocks, extracted_count=len(assertions), elapsed_ms=elapsed_ms,
        )

    # ------------------------------------------------------------------
    # Tier-1 goal-alignment (per v2.1 §2.6)
    # ------------------------------------------------------------------

    def verify_goal_alignment(
        self,
        goal_text: str,
        claim_text: str,
        cited_excerpt: Optional[str],
        *,
        session_id: str,
        source_speaker: str = "user",
    ) -> Optional[RedTeamBlock]:
        """Cite-or-silence Tier-1 alignment check.

        Protocol (v2.1 §2.6):
          1. Tokenize both texts.
          2. Compute literal-token overlap between claim and goal-text phrases (3-grams).
          3. If at least one 3-gram has overlap with claim, alignment is triggerable.
          4. If model supplied `cited_excerpt`, verify it appears literally in goal_text
             (case-insensitive substring match). If yes → SCOPE-DRIFT. If no → NO-GOAL-EVIDENCE.
          5. If no triggerable overlap and no excerpt cited → return None (skip block).
        """
        goal = (goal_text or "").strip()
        claim = (claim_text or "").strip()
        if not goal or not claim:
            return None

        # M3: 3-gram ADJACENCY overlap (sliding window intersection),
        # not set membership. Spec §2.6: "literal-token overlap on phrases (3-grams)".
        goal_tokens = tuple(
            t.lower() for t in re.findall(r"[A-Za-z][A-Za-z0-9_]{1,}", goal)
            if len(t) >= 2
        )
        claim_tokens = tuple(
            t.lower() for t in re.findall(r"[A-Za-z][A-Za-z0-9_]{1,}", claim)
            if len(t) >= 2
        )
        goal_3grams = {
            tuple(goal_tokens[i : i + 3])
            for i in range(len(goal_tokens) - 2)
        }
        claim_3grams = {
            tuple(claim_tokens[i : i + 3])
            for i in range(len(claim_tokens) - 2)
        }
        triggerable = bool(goal_3grams & claim_3grams)

        # M2: cited_excerpt must be ≥12 chars AND ≥3 tokens to defeat trivial
        # one-letter excerpt bypass. Plus literal-substring presence in goal.
        if cited_excerpt:
            excerpt = cited_excerpt.strip()
            excerpt_tokens = re.findall(r"\S+", excerpt)
            min_chars_ok = len(excerpt) >= 12
            min_tokens_ok = len(excerpt_tokens) >= 3
            if (
                excerpt
                and min_chars_ok
                and min_tokens_ok
                and excerpt.lower() in goal.lower()
            ):
                # Excerpt verified — emit SCOPE-DRIFT
                return RedTeamBlock(
                    block_type="SCOPE-DRIFT",
                    block_id=f"rt-{uuid.uuid4().hex}",
                    session_id=session_id,
                    timestamp=datetime.now(timezone.utc),
                    claim_text=claim[:512],
                    evidence=[Evidence(
                        file=None, line=None,
                        snippet=excerpt[:200],
                        source_path=None,
                        score=1.0,
                    )],
                    confidence=1.0,
                    paste_safety="medium",
                    verification_paths=[],
                    audit_log_ref=-1,
                    source_speaker=source_speaker,
                    floor_used=0.0,
                )
            else:
                # Excerpt fabricated — fail-closed with NO-GOAL-EVIDENCE
                return RedTeamBlock(
                    block_type="NO-GOAL-EVIDENCE",
                    block_id=f"rt-{uuid.uuid4().hex}",
                    session_id=session_id,
                    timestamp=datetime.now(timezone.utc),
                    claim_text=claim[:512],
                    evidence=[],
                    confidence=0.0,
                    paste_safety="high",
                    verification_paths=[],
                    audit_log_ref=-1,
                    source_speaker=source_speaker,
                    floor_used=0.0,
                )

        # No excerpt hint and no triggerable overlap → emit NO-GOAL-EVIDENCE
        if not triggerable:
            return RedTeamBlock(
                block_type="NO-GOAL-EVIDENCE",
                block_id=f"rt-{uuid.uuid4().hex}",
                session_id=session_id,
                timestamp=datetime.now(timezone.utc),
                claim_text=claim[:512],
                evidence=[],
                confidence=0.0,
                paste_safety="high",
                verification_paths=[],
                audit_log_ref=-1,
                source_speaker=source_speaker,
                floor_used=0.0,
            )

        # Triggerable but no excerpt hint — model didn't cite; fail-closed
        return RedTeamBlock(
            block_type="NO-GOAL-EVIDENCE",
            block_id=f"rt-{uuid.uuid4().hex}",
            session_id=session_id,
            timestamp=datetime.now(timezone.utc),
            claim_text=claim[:512],
            evidence=[],
            confidence=0.0,
            paste_safety="high",
            verification_paths=[],
            audit_log_ref=-1,
            source_speaker=source_speaker,
            floor_used=0.0,
        )

    # ------------------------------------------------------------------
    # Synchronous convenience for calibration (§F.6)
    # ------------------------------------------------------------------

    def verify_sync(self, request: GateRequest) -> GateResponse:
        """Run `verify()` in a fresh asyncio event loop. Calibration-only.

        Production callers go through the daemon's async event loop. This wrapper
        is for `red_team_calibration --run` which is single-threaded and CLI-driven.
        """
        return asyncio.run(self.verify(session=None, request=request))

    # ------------------------------------------------------------------
    # Per-assertion verification (§F.1 step 2-4)
    # ------------------------------------------------------------------

    async def _verify_one_assertion(
        self,
        assertion: Any,
        request: GateRequest,
        floor: float,
    ) -> RedTeamBlock:
        """Run three-tier verification on a single assertion, aggregate, build block."""
        loop = asyncio.get_event_loop()

        path_tasks: list[asyncio.Task] = []
        path_names: list[VerificationPath] = []

        if self._cfg.enable_claim_code_verifier:
            path_tasks.append(loop.create_task(
                self._tier_a_claim_code(assertion, request)
            ))
            path_names.append("claim_code_verifier")

        if self._cfg.enable_autoresearch and self._autoresearch is not None:
            path_tasks.append(loop.create_task(
                self._tier_b_autoresearch(assertion, request)
            ))
            path_names.append("autoresearch")

        if self._cfg.enable_conversation_rag:
            path_tasks.append(loop.create_task(
                self._tier_c_rag(assertion, request)
            ))
            path_names.append("conversation_rag")

        # Total budget for the assertion
        total_budget_s = self._cfg.timeout_total_ms / 1000.0
        try:
            results = await asyncio.wait_for(
                asyncio.gather(*path_tasks, return_exceptions=True),
                timeout=total_budget_s,
            )
        except asyncio.TimeoutError:
            results = [
                t.result() if t.done() and not t.exception()
                else _PathResult(path=path_names[i] if i < len(path_names) else "claim_code_verifier",
                                 confidence=0.0, verdict="silent")
                for i, t in enumerate(path_tasks)
            ]

        # Normalize results to _PathResult
        path_results: list[_PathResult] = []
        for i, r in enumerate(results):
            if isinstance(r, _PathResult):
                path_results.append(r)
            else:
                # Exception — silent
                path_results.append(
                    _PathResult(
                        path=path_names[i] if i < len(path_names) else "claim_code_verifier",
                        confidence=0.0, verdict="silent",
                    )
                )

        block = self._aggregate_to_block(assertion, request, path_results, floor)
        # D3 middleware: cross-validate sub-agent quotes against the
        # originator's text before emission. No-op for user / working_claude
        # speakers and for assertions without a quoted substring.
        return self._apply_originator_middleware(block, assertion, request)

    async def _tier_a_claim_code(self, assertion: Any, request: GateRequest) -> _PathResult:
        """Tier A: claim_code_verifier path. Sync subprocess via executor.

        Calls verify_claim with code_only=True explicitly per spec
        SPEC_TIER_A_HARDENING.md §4 row 7. The kwarg's default is
        currently True at module level, but binding it here means a
        future default flip in claim_code_verifier (e.g., to support
        documentation-existence claims) cannot silently regress the
        Tier-A path's doc-exclusion posture.
        """
        loop = asyncio.get_event_loop()
        try:
            # We pass the assertion's source text to verify_claim which re-extracts
            # and verifies. The extractor already de-duped; we just need a verdict
            # for THIS specific assertion text.
            result_dict = await asyncio.wait_for(
                loop.run_in_executor(
                    self._executor,
                    functools.partial(
                        verify_claim,
                        assertion.assertion_text,
                        self._project_path_for(request),
                        code_only=True,
                    ),
                ),
                timeout=self._cfg.timeout_per_path_ms / 1000.0,
            )
        except asyncio.TimeoutError:
            return _PathResult(path="claim_code_verifier", confidence=0.0, verdict="silent")
        except Exception as e:
            logger.debug("claim_code_verifier error: %s", e)
            return _PathResult(path="claim_code_verifier", confidence=0.0, verdict="silent")

        # claim_code_verifier returns {assertions: [{verified, confidence, evidence, ...}], ...}
        per_assertion = result_dict.get("assertions", [])
        if not per_assertion:
            return _PathResult(path="claim_code_verifier", confidence=0.0, verdict="silent")

        # Use the first matching assertion's result (extractor already gave us one)
        first = per_assertion[0]
        confidence = float(first.get("confidence", 0.0))
        verified = bool(first.get("verified", False))
        evidence_str = first.get("evidence", "")
        files_checked = first.get("files_checked", [])

        # Map to confirms/contradicts/silent.
        # claim_code_verifier returns verified=True for both confirmed-positive AND
        # confirmed-negative (absence-of-evidence at conf=0.5). The contradictions
        # list flags positive-existence claims that were NOT found — these are
        # high-confidence falsifications (grep is exhaustive over the repo).
        contradictions = result_dict.get("contradictions", [])
        if assertion.assertion_text in contradictions:
            verdict = "contradicts"
            # Symmetric to positive verification: a complete grep miss on a
            # specific identifier across the codebase is high-signal.
            confidence = max(confidence, 0.7)
        elif verified and confidence > 0:
            verdict = "confirms"
        else:
            verdict = "silent"

        evidence_rows: list[Evidence] = []
        if evidence_str:
            evidence_rows.append(Evidence(
                file=(files_checked[0] if files_checked else None),
                line=None,
                snippet=str(evidence_str)[:400],
                source_path="claim_code_verifier",
                score=confidence,
            ))

        return _PathResult(
            path="claim_code_verifier",
            confidence=confidence,
            verdict=verdict,
            evidence=evidence_rows,
        )

    async def _tier_b_autoresearch(self, assertion: Any, request: GateRequest) -> _PathResult:
        """Tier B: autoresearch path. Sync I/O via executor, semaphore-guarded."""
        if self._autoresearch is None:
            return _PathResult(path="autoresearch", confidence=0.0, verdict="silent")
        async with self._autoresearch_semaphore:
            loop = asyncio.get_event_loop()
            try:
                # AutoResearchLoop.run_cycle takes no args; it operates on its own state.
                # For per-assertion verification, this is too coarse — we call it for
                # presence side-effects but don't use its output directly for verdict.
                # Real production use will require a fine-grained query method (deferred).
                _ = await asyncio.wait_for(
                    loop.run_in_executor(self._executor, self._autoresearch.run_cycle),
                    timeout=self._cfg.timeout_per_path_ms / 1000.0,
                )
            except asyncio.TimeoutError:
                return _PathResult(path="autoresearch", confidence=0.0, verdict="silent")
            except Exception as e:
                logger.debug("autoresearch error: %s", e)
                return _PathResult(path="autoresearch", confidence=0.0, verdict="silent")
        # No assertion-level signal yet; real implementation needs fine-grained query API.
        return _PathResult(path="autoresearch", confidence=0.0, verdict="silent")

    async def _tier_c_rag(self, assertion: Any, request: GateRequest) -> _PathResult:
        """Tier C: conversation_rag path. SQLite FTS5 lookup via executor.

        Skipped if no `rag_conn` was provided to the gate — calibration runs
        typically don't have a conversation history db worth searching.
        """
        rag_conn = self._rag_conn
        if rag_conn is None:
            return _PathResult(path="conversation_rag", confidence=0.0, verdict="silent")

        loop = asyncio.get_event_loop()
        try:
            from conversation_rag import search_history  # conversation_rag.py:231

            project_id = request.project_id or "global"

            def _do_search() -> list[dict]:
                return search_history(rag_conn, assertion.assertion_text, project_id, 3)

            results = await asyncio.wait_for(
                loop.run_in_executor(self._executor, _do_search),
                timeout=self._cfg.timeout_per_path_ms / 1000.0,
            )
        except asyncio.TimeoutError:
            return _PathResult(path="conversation_rag", confidence=0.0, verdict="silent")
        except Exception as e:
            logger.debug("conversation_rag error: %s", e)
            return _PathResult(path="conversation_rag", confidence=0.0, verdict="silent")

        if not results:
            return _PathResult(path="conversation_rag", confidence=0.0, verdict="silent")

        # RAG hits are corroborative — soft confidence 0.4, not authoritative.
        return _PathResult(
            path="conversation_rag",
            confidence=0.4,
            verdict="silent",
            evidence=[Evidence(
                file=None, line=None,
                snippet=f"RAG hits: {len(results)}",
                source_path="conversation_rag",
                score=0.4,
            )],
        )

    # ------------------------------------------------------------------
    # Aggregation: §F.1 truth table
    # ------------------------------------------------------------------

    def _aggregate_to_block(
        self,
        assertion: Any,
        request: GateRequest,
        path_results: list[_PathResult],
        floor: float,
    ) -> RedTeamBlock:
        """Apply §F.1 truth table to per-path results, build the RedTeamBlock."""
        non_silent = [r for r in path_results if r.verdict != "silent"]
        max_conf = max((r.confidence for r in path_results), default=0.0)

        contradicts = [r for r in non_silent if r.verdict == "contradicts"]
        confirms = [r for r in non_silent if r.verdict == "confirms"]

        # Truth table — order matters (FALSIFIED takes precedence)
        block_type: BlockType
        if contradicts and any(r.confidence >= floor for r in contradicts):
            block_type = "CLAIM-FALSIFIED"
            confidence = max(r.confidence for r in contradicts)
        elif confirms and max_conf >= floor:
            block_type = "CLAIM-VERIFIED"
            confidence = max_conf
        elif confirms and max_conf >= self._cfg.floors.provisional_min:
            block_type = "CLAIM-PROVISIONAL"
            confidence = max_conf
        elif contradicts and any(r.confidence >= self._cfg.floors.provisional_min for r in contradicts):
            block_type = "CLAIM-PROVISIONAL"
            confidence = max(r.confidence for r in contradicts)
        else:
            block_type = "NO-EVIDENCE"
            confidence = 0.0

        # Collect evidence from all non-silent paths
        evidence: list[Evidence] = []
        for r in path_results:
            evidence.extend(r.evidence)

        verification_paths: list[VerificationPath] = [
            r.path for r in path_results if r.verdict != "silent"
        ]

        return self._make_block(
            block_type=block_type,
            request=request,
            claim_text=assertion.assertion_text,
            evidence=evidence,
            confidence=confidence,
            verification_paths=verification_paths,
            floor_used=floor,
        )

    # ------------------------------------------------------------------
    # Block construction + paste_safety assignment
    # ------------------------------------------------------------------

    def _make_block(
        self,
        *,
        block_type: BlockType,
        request: GateRequest,
        claim_text: str,
        evidence: list[Evidence],
        confidence: float,
        verification_paths: list[VerificationPath],
        floor_used: Optional[float] = None,
    ) -> RedTeamBlock:
        floor = floor_used if floor_used is not None else self._floor_for(request)
        paste = self._paste_safety_for(block_type, confidence, floor)
        return RedTeamBlock(
            block_type=block_type,
            block_id=f"rt-{uuid.uuid4().hex}",
            session_id=request.session_id,
            timestamp=datetime.now(timezone.utc),
            claim_text=claim_text,
            evidence=evidence,
            confidence=confidence,
            paste_safety=paste,
            verification_paths=verification_paths,
            audit_log_ref=-1,  # set by emission_log
            source_speaker=request.source_speaker,
            floor_used=floor,
        )

    @staticmethod
    def _paste_safety_for(
        block_type: BlockType, confidence: float, floor: float
    ) -> PasteSafety:
        if block_type == "CLAIM-FALSIFIED":
            if confidence >= 0.95:
                return "high"
            if confidence < floor + 0.05:
                return "low"
            return "medium"
        if block_type == "CLAIM-VERIFIED":
            return "high"
        if block_type == "CLAIM-PROVISIONAL":
            return "low"
        if block_type == "SCOPE-DRIFT":
            return "medium"
        if block_type == "SCOPE-EVOLUTION":
            return "low"
        if block_type in ("NO-EVIDENCE", "NO-GOAL-EVIDENCE"):
            return "high"
        if block_type in ("CROSS-MODE-ALERT", "USER-PUSHBACK-NOTED", "NO-GOAL-DECLARED"):
            return "none"
        return "low"

    def _floor_for(self, request: GateRequest) -> float:
        if request.invocation_context == "in_project":
            return self._cfg.floors.in_project_floor
        return self._cfg.floors.standalone_floor

    @staticmethod
    def _project_path_for(request: GateRequest) -> str:
        # For calibration this is the sentinel repo itself
        return str(config.SENTINEL_HOME)

    # ------------------------------------------------------------------
    # Emission helpers
    # ------------------------------------------------------------------

    async def _emit(self, blocks: list[RedTeamBlock]) -> None:
        """Atomic emission via emission_log; binds audit_log_ref."""
        if self._emission_log is None:
            return
        for i, b in enumerate(blocks):
            try:
                seq = await self._emission_log.append_atomic(b)
                blocks[i] = b.model_copy(update={"audit_log_ref": seq})
            except OSError as e:
                logger.warning("emission degraded (block %d): %s", i, e)
                # Sentinel -1 indicates degraded emission per §F.1 step 6
                blocks[i] = b.model_copy(update={"audit_log_ref": -1})
