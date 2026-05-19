"""Template-locked JSON → text renderer for red_team blocks. Per arch-spec §F.3.

Deterministic, byte-stable conversion of `RedTeamBlock` → user-paste-ready text.
Single function; no degrees of freedom; no model role.

Architectural rationale (§F.3 rationale):
- `str.format` with sealed `_BODY_TEMPLATES` constants — zero template-engine
  attack surface, no external dependencies, byte-stable across Python ≥ 3.11.
- Sanitization step 4 strips literal `---BEGIN BLOCK` / `---END BLOCK` substrings
  in interpolated fields — defense against forged delimiters in malicious
  claim text (R22).

CI test §K.A4 enforces round-trip determinism: render(b) → parse → render again
produces byte-identical output.
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Final

from red_team_models import RedTeamBlock

# --- Delimiter templates (header carries paste_safety per arch-spec §F.3) ---

_BEGIN: Final[str] = "---BEGIN BLOCK {block_type} id={block_id} paste={paste_safety}---"
_END: Final[str] = "---END BLOCK {block_type}---"

# --- Per-type body templates (sealed dict; CI asserts every BlockType has one) ---

_BODY_TEMPLATES: Final[dict[str, str]] = {
    "CLAIM-FALSIFIED": (
        "Claim: {claim_text}\n"
        "Verdict: FALSIFIED at confidence {confidence:.2f} (floor {floor_used:.2f})\n"
        "Verified-by paths: {verification_paths_str}\n"
        "Evidence:\n{evidence_block}\n"
        "Speaker: {source_speaker}\n"
        "Audit-log ref: {audit_log_ref}\n"
    ),
    "CLAIM-VERIFIED": (
        "Claim: {claim_text}\n"
        "Verdict: VERIFIED at confidence {confidence:.2f} (floor {floor_used:.2f})\n"
        "Verified-by paths: {verification_paths_str}\n"
        "Evidence:\n{evidence_block}\n"
        "Speaker: {source_speaker}\n"
        "Audit-log ref: {audit_log_ref}\n"
    ),
    "CLAIM-PROVISIONAL": (
        "Claim: {claim_text}\n"
        "Verdict: PROVISIONAL at confidence {confidence:.2f} (below floor {floor_used:.2f})\n"
        "Single-path result; do NOT treat as authoritative.\n"
        "Verified-by paths: {verification_paths_str}\n"
        "Evidence:\n{evidence_block}\n"
        "Audit-log ref: {audit_log_ref}\n"
    ),
    "SCOPE-DRIFT": (
        "Claim: {claim_text}\n"
        "Goal-text excerpt: {evidence_first_snippet}\n"
        "Drift: claim contradicts the cited goal phrase.\n"
        "Audit-log ref: {audit_log_ref}\n"
    ),
    "SCOPE-EVOLUTION": (
        "Observed pattern: {claim_text}\n"
        "Tension: see audit-log ref {audit_log_ref}.\n"
        "Candidate revision: {evidence_first_snippet}\n"
        "Cost of NOT updating: {evidence_block}\n"
    ),
    "NO-EVIDENCE": (
        "Claim: {claim_text}\n"
        "Verdict: NO-EVIDENCE — no verification path returned a signal at-or-above floor {floor_used:.2f}.\n"
        "Audit-log ref: {audit_log_ref}\n"
    ),
    "NO-GOAL-EVIDENCE": (
        "Claim: {claim_text}\n"
        "Verdict: NO-GOAL-EVIDENCE — no goal-text phrase has at-least-3-token overlap.\n"
        "Audit-log ref: {audit_log_ref}\n"
    ),
    "CROSS-MODE-ALERT": (
        "Source mode: {source_speaker}\n"
        "Suspect text: {claim_text}\n"
        "Verdict: BLOCKED at confidence {confidence:.2f} (floor {floor_used:.2f})\n"
        "Audit-log ref: {audit_log_ref}\n"
    ),
    "USER-PUSHBACK-NOTED": (
        "Original block: {audit_log_ref}\n"
        "User pushback recorded (no counter-evidence supplied).\n"
        "Verdict unchanged. Use /red_team/retract with counter-evidence to override.\n"
    ),
    "NO-GOAL-DECLARED": (
        "Audit attempted at session {session_id} before goal declared.\n"
        "Run: /red_team/declare_goal first.\n"
    ),
}

# Module-import-time sanity: every BlockType in red_team_models has a template.
# (CI redundantly checks this in test_renderer_round_trip.)
from typing import get_args  # noqa: E402

from red_team_models import BlockType  # noqa: E402

_REQUIRED_BLOCK_TYPES = set(get_args(BlockType))
_TEMPLATE_BLOCK_TYPES = set(_BODY_TEMPLATES.keys())
_MISSING = _REQUIRED_BLOCK_TYPES - _TEMPLATE_BLOCK_TYPES
if _MISSING:
    raise RuntimeError(
        f"renderer_no_template: BlockType(s) without templates: {_MISSING}"
    )

# --- Sanitization helpers ---

# U+0000..U+001F except \n (0x0A) and \t (0x09). U+007F also stripped.
_CONTROL_PATTERN = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]")
# Defense against forged delimiters embedded in claim_text or evidence
_DELIM_BEGIN_PATTERN = re.compile(r"---BEGIN BLOCK[^\n]*", re.IGNORECASE)
_DELIM_END_PATTERN = re.compile(r"---END BLOCK[^\n]*", re.IGNORECASE)


def _sanitize(text: str) -> str:
    """NFC + control-char strip + delimiter-substring strip. Per §F.3 step 4."""
    if not text:
        return ""
    normalized = unicodedata.normalize("NFC", text)
    de_controlled = _CONTROL_PATTERN.sub("�", normalized)
    de_begin = _DELIM_BEGIN_PATTERN.sub("[stripped-BEGIN-substring]", de_controlled)
    de_end = _DELIM_END_PATTERN.sub("[stripped-END-substring]", de_begin)
    return de_end


def _format_evidence_block(block: RedTeamBlock) -> str:
    """Render the evidence list as a deterministic two-line-per-row block."""
    if not block.evidence:
        return "  (no evidence)"
    rows: list[str] = []
    for e in block.evidence:
        file_str = e.file or "(no file)"
        line_str = str(e.line) if e.line is not None else "?"
        snippet = _sanitize((e.snippet or "").replace("\n", " "))[:200]
        rows.append(f"  - {file_str}:{line_str} score={e.score:.2f}")
        rows.append(f"    {snippet}")
    return "\n".join(rows)


def _format_evidence_first_snippet(block: RedTeamBlock) -> str:
    if not block.evidence:
        return "(no snippet)"
    return _sanitize((block.evidence[0].snippet or "").replace("\n", " "))[:200] or "(empty snippet)"


# D3 — block types that are eligible for the [ORIGIN-UNVERIFIED] shoulder-tag.
# Restricted to the two verdicts where origin verification matters; non-verdict
# block types (NO-EVIDENCE, CROSS-MODE-ALERT, etc.) carry no claim attribution
# from a sub-agent and don't need the tag.
_ORIGIN_TAG_BLOCK_TYPES: Final[frozenset[str]] = frozenset({
    "CLAIM-VERIFIED", "CLAIM-FALSIFIED",
})

_ORIGIN_UNVERIFIED_TAG: Final[str] = "[ORIGIN-UNVERIFIED]"


def render(block: RedTeamBlock) -> str:
    """Convert a RedTeamBlock to its canonical text form.

    Postconditions:
      - Returned string starts with literal `---BEGIN BLOCK ` and ends with
        `---END BLOCK <type>---\\n`.
      - When D3's [ORIGIN-UNVERIFIED] tag fires, it appears on its own line
        INSIDE the delimiters, immediately after the BEGIN line and before
        the body content. Inside-the-delimiters placement (vs prepended
        preamble) means downstream parsers that extract by BEGIN/END
        boundaries cannot silently drop the tag on re-emission.
      - All non-ASCII characters in claim_text/evidence are NFC-normalized then
        passed through control-char filter; control characters U+0000–U+001F
        (except \\n, \\t) are replaced with U+FFFD REPLACEMENT CHARACTER.
      - For input block, json.loads(json.dumps(block.dict())) → re-render →
        byte-identical to the first render. (Round-trip determinism, R13/§K.A4.)
    """
    body_template = _BODY_TEMPLATES.get(block.block_type)
    if body_template is None:
        raise KeyError(f"renderer_no_template: {block.block_type!r}")

    safe_claim_text = _sanitize(block.claim_text)
    safe_speaker = _sanitize(block.source_speaker)
    safe_session = _sanitize(block.session_id)
    safe_paths = ", ".join(block.verification_paths) if block.verification_paths else "(none)"

    body = body_template.format(
        claim_text=safe_claim_text,
        confidence=block.confidence,
        floor_used=block.floor_used,
        verification_paths_str=safe_paths,
        evidence_block=_format_evidence_block(block),
        evidence_first_snippet=_format_evidence_first_snippet(block),
        source_speaker=safe_speaker,
        audit_log_ref=block.audit_log_ref,
        session_id=safe_session,
    )

    header = _BEGIN.format(
        block_type=block.block_type,
        block_id=block.block_id,
        paste_safety=block.paste_safety,
    )
    footer = _END.format(block_type=block.block_type)

    # D3: surface [ORIGIN-UNVERIFIED] when the block is a verdict and the
    # originator hasn't confirmed the source quote. Placed INSIDE the
    # delimiters (after BEGIN, before body) so downstream consumers that
    # parse by ---BEGIN BLOCK / ---END BLOCK boundaries cannot drop the
    # tag as preamble. Round-trip determinism preserved because both
    # renders see the same originator_verified field value.
    origin_line = ""
    if (
        block.block_type in _ORIGIN_TAG_BLOCK_TYPES
        and not block.originator_verified
    ):
        origin_line = f"{_ORIGIN_UNVERIFIED_TAG}\n"

    return f"{header}\n{origin_line}{body}{footer}\n"


def render_round_trip_check(block: RedTeamBlock) -> bool:
    """Test helper: render → JSON-roundtrip → re-render → compare.

    Used by CI (§K.A4). Returns True iff bit-stable round-trip.
    """
    first = render(block)
    payload = json.loads(block.model_dump_json())
    reconstructed = RedTeamBlock.model_validate(payload)
    second = render(reconstructed)
    return first == second
