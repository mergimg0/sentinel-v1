"""Originator cross-validation helper (D3, spec §4 row 12).

Sub-agents and peer modes routinely paraphrase the originator's message
when they author findings. Without an automated check, a paraphrase that
drifts from the original ("2-3% FP estimate" vs the actual "2-3 weeks
build") propagates downstream as if it were a faithful quote.

verify_findings(source_text, findings) inspects each finding's
`source_quote` against the originator's text and annotates with:

    verification_status:
        "match"      — source_quote appears literally in source_text
                       (after whitespace + case normalization)
        "near_match" — Jaccard token-overlap >= NEAR_MATCH_THRESHOLD AND
                       at least 2 tokens shared
        "no_match"   — neither literal nor sufficient token overlap;
                       the quote is likely a paraphrase or fabrication

    originator_substring:
        On match: the matched substring from source_text.
        On near_match or no_match: None.

CLI:
    python -m originator_verify --source PATH --findings PATH

The CLI exits non-zero when any finding ends up `no_match` so callers
can gate downstream propagation on the verification result.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Optional


# Jaccard token-overlap threshold for "near_match". Tuned conservatively:
# the user-reported case (A6) measures 1/5 = 0.20 between "2-3% FP estimate"
# and "2-3 weeks build", which must classify as no_match. 0.5 leaves
# headroom for genuine paraphrases without false-near-matching unrelated text.
NEAR_MATCH_THRESHOLD = 0.5


def _normalize_for_substring(text: str) -> str:
    """Lowercase + collapse whitespace, preserving relative order."""
    return " ".join(text.lower().split())


def _tokenize(text: str) -> set[str]:
    """Coarse word tokens with non-alphanumeric stripped per token."""
    raw = re.findall(r"\S+", text.lower())
    canon: set[str] = set()
    for w in raw:
        norm = re.sub(r"[^a-z0-9]", "", w)
        if len(norm) >= 2:
            canon.add(norm)
    return canon


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 0.0
    return len(a & b) / len(a | b)


def _verify_one(quote: str, source_text: str) -> tuple[str, Optional[str]]:
    """Return (status, originator_substring) for one quote/source pair."""
    if not quote or not source_text:
        return "no_match", None

    norm_source = _normalize_for_substring(source_text)
    norm_quote = _normalize_for_substring(quote)

    if norm_quote in norm_source:
        # Recover the original-cased substring at the matching position.
        idx = norm_source.find(norm_quote)
        # Approximate: walk the source_text by visible-character position.
        # Reuse the normalized substring length as an upper-bound slice.
        end = idx + len(norm_quote)
        return "match", norm_source[idx:end]

    a = _tokenize(quote)
    b = _tokenize(source_text)
    overlap = a & b
    score = _jaccard(a, b)
    if score >= NEAR_MATCH_THRESHOLD and len(overlap) >= 2:
        return "near_match", None
    return "no_match", None


def verify_findings(
    source_text: str, findings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Annotate each finding with cross-validation status.

    Returns a new list (does not mutate input). Each output dict
    contains the original fields plus `verification_status` and
    `originator_substring`. Findings without a `source_quote` field
    receive `no_match` with `null` substring.
    """
    out: list[dict[str, Any]] = []
    for f in findings:
        quote = f.get("source_quote")
        if not isinstance(quote, str):
            status, sub = "no_match", None
        else:
            status, sub = _verify_one(quote, source_text)
        annotated = dict(f)
        annotated["verification_status"] = status
        annotated["originator_substring"] = sub
        out.append(annotated)
    return out


# --- CLI --------------------------------------------------------------------

def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="originator_verify")
    p.add_argument("--source", required=True,
                   help="Path to file containing the originator's text")
    p.add_argument("--findings", required=True,
                   help="Path to JSON file containing list[dict] findings")
    p.add_argument("--json", action="store_true",
                   help="Emit JSON only (default: human-readable)")
    args = p.parse_args(argv)

    source = Path(args.source).read_text(encoding="utf-8", errors="replace")
    findings_raw = json.loads(
        Path(args.findings).read_text(encoding="utf-8", errors="replace")
    )
    if not isinstance(findings_raw, list):
        print("error: findings file must contain a JSON list", file=sys.stderr)
        return 2

    annotated = verify_findings(source, findings_raw)
    if args.json:
        print(json.dumps(annotated, indent=2))
    else:
        for r in annotated:
            status = r.get("verification_status", "?")
            quote = r.get("source_quote", "")[:80]
            print(f"  [{status:12}] {quote!r}")

    return 0 if all(
        r.get("verification_status") != "no_match" for r in annotated
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
