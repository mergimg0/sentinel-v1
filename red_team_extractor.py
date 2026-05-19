"""Independent claim extraction for red_team. Per arch-spec §F.2.

Wraps `claim_code_verifier.extract_code_assertions()` as the SOLE source of
assertions the gate verifies. The model's `candidate_claim_hint` is processed
only as input to this extractor — the extractor's regex output is authoritative.

This is the architectural defense against pre-filtering sycophancy: the model
cannot suppress an assertion by failing to extract it, because extraction is
deterministic regex-based and runs on raw input.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from claim_code_verifier import extract_code_assertions  # claim_code_verifier.py:46

logger = logging.getLogger("sentinel.red_team.extractor")


@dataclass(frozen=True)
class Assertion:
    """Extractor output. Mirrors claim_code_verifier output dict in typed form."""

    assertion_text: str
    assertion_type: str
    entity: str
    feature: str
    search_targets: tuple[str, ...]
    source_offset: int


def extract_assertions_independent(
    text: str,
    *,
    extra_hint: Optional[str] = None,
    cap: int = 32,
) -> list[Assertion]:
    """Run regex extraction on `text` and (if supplied) on `extra_hint`.

    Both texts are extracted; results are de-duplicated by `assertion_text`.
    The hint never gets epistemic weight — it only widens the input set.

    Preconditions:
      - `text` is the raw candidate, NOT model-pre-filtered.
    Postconditions:
      - Returned assertions are sorted by `source_offset` (stable for tests).
      - `len(returned) ≤ cap`.
      - All returned `Assertion.assertion_text` values are unique.
    """
    seen: dict[str, Assertion] = {}

    for source_text in (text, extra_hint or ""):
        if not source_text:
            continue
        raw = extract_code_assertions(source_text)
        for offset, raw_assertion in enumerate(raw):
            assertion_text = raw_assertion.get("assertion_text", "")
            if not assertion_text or assertion_text in seen:
                continue
            seen[assertion_text] = Assertion(
                assertion_text=assertion_text,
                assertion_type=raw_assertion.get("assertion_type", ""),
                entity=raw_assertion.get("entity", ""),
                feature=raw_assertion.get("feature", ""),
                search_targets=tuple(raw_assertion.get("search_targets", [])),
                source_offset=offset,
            )

    sorted_assertions = sorted(seen.values(), key=lambda a: a.source_offset)
    truncated = sorted_assertions[:cap]
    if len(sorted_assertions) > cap:
        logger.info(
            "extractor cap reached: %d > %d (truncated)", len(sorted_assertions), cap
        )
    return truncated
