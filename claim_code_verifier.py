"""Adversarial claim-code verification (Novelty 4).

Cross-references meeting claims against actual codebase state using
regex-based assertion extraction with honest coverage metrics (OT ID2).
"""

from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path

import config

logger = logging.getLogger("sentinel")

# Stop-word targets that match incidentally across the codebase as
# case-insensitive substrings (e.g., "test" in "latest", "attest"; "tag"
# in "stage"; "the" everywhere). Filtering these out at target derivation
# avoids the verified=True false-positive when the assertion's only
# extractable targets are uninformative tokens. STOP_WORD_TARGETS is also
# used by D1.c (_score_match) to floor confidence when an unfiltered
# stop-word target is the only hit source.
STOP_WORD_TARGETS = frozenset({
    "test", "tag", "data", "code", "file", "type", "name",
    "value", "config", "the", "and", "for", "with",
})


def _score_match(files: list[str], target: str, match_count: int) -> float:
    """Return a confidence in [0.0, 0.7] reflecting match quality.

    Components:
      - type_weight: dominant file extension among hits
          .py/.ts/.tsx/.js/.go/.rs        → 1.0  (real code)
          .sh/.toml/.yaml/.yml/.json      → 0.6  (config / scripts)
          .md/.txt/.rst                   → 0.2  (docs)
          dotfile / unknown               → 0.1 / 0.3
      - spec_weight: target specificity
          target in STOP_WORD_TARGETS     → 0.1  (incidental token)
          len(target) >= 4                → 1.0  (informative token)
          shorter                         → 0.5
      - count_weight: match volume, saturating at 5 files
          0.5 + 0.5 * min(1.0, count/5.0)

    Final: min(0.7, 0.7 * type * spec * count). Hard upper bound 0.7
    preserves the existing in-project-floor (0.50) calibration — quality
    scoring may demote a hit below the floor (good — incidental matches
    stop being CLAIM-VERIFIED) but cannot promote it above 0.7.
    """
    def _weight(path: str) -> float:
        p = path.lower()
        if any(p.endswith(ext) for ext in (".py", ".ts", ".tsx", ".js", ".go", ".rs")):
            return 1.0
        if any(p.endswith(ext) for ext in (".sh", ".toml", ".yaml", ".yml", ".json")):
            return 0.6
        if any(p.endswith(ext) for ext in (".md", ".txt", ".rst")):
            return 0.2
        if p.startswith("."):
            return 0.1
        return 0.3

    type_weight = max((_weight(f) for f in files), default=0.1)

    if target.lower() in STOP_WORD_TARGETS:
        spec_weight = 0.1
    elif len(target) >= 4:
        spec_weight = 1.0
    else:
        spec_weight = 0.5

    count_weight = min(1.0, match_count / 5.0)

    return min(0.7, 0.7 * type_weight * spec_weight * (0.5 + 0.5 * count_weight))


# Concrete assertion patterns (OT ID2: specified extraction rules)
# D1.e: verb sets extended. Pattern 1 covers presence/behavioral verbs
# (validates, checks, enforces, etc.); Pattern 2 extends negative
# determiners symmetrically (fails to, never, cannot). The leading
# (?:the|our|this) anchor is preserved — this prevents free imperatives
# like "we should validate input" from matching the entity-after-determiner
# shape (R3 mitigation).
ASSERTION_PATTERNS = [
    # "the/our/this [entity] has/contains/uses/validates/... [feature]"
    (re.compile(
        r'(?:the|our|this)\s+(\w+(?:\s+\w+)?)\s+'
        r'(?:has|contains|uses|supports|validates|checks|enforces|ensures'
        r'|guards|rejects|filters|blocks|prevents|allows|denies|returns)\s+'
        r'(.+?)(?:\.|$)',
        re.IGNORECASE,
    ), "existence_positive"),

    # "the/our/this [entity] doesn't/does not/lacks/fails to/... [feature]"
    (re.compile(
        r"(?:the|our|this)\s+(\w+(?:\s+\w+)?)\s+"
        r"(?:doesn't|does not|lacks|has no|fails to|never|cannot)\s+"
        r"(.+?)(?:\.|$)",
        re.IGNORECASE,
    ), "existence_negative"),

    # "[file/function] does/handles/returns [behavior]"
    (re.compile(
        r'(\w+\.(?:py|ts|js|go|rs)(?::\d+)?)\s+(?:does|handles|returns)\s+(.+?)(?:\.|$)',
        re.IGNORECASE,
    ), "behavior_claim"),

    # "we use/run/deploy [technology]"
    (re.compile(
        r'we\s+(?:use|run|deploy|have)\s+(.+?)(?:\s+for|\.|$)',
        re.IGNORECASE,
    ), "technology_claim"),
]


def extract_code_assertions(claim_text: str) -> list[dict]:
    """Extract verifiable assertions from claim text using regex patterns.

    Returns empty list for vague claims. This is intentional: we only
    verify what we can verify with confidence (OT ID2).
    """
    assertions = []
    for pattern, assertion_type in ASSERTION_PATTERNS:
        for match in pattern.finditer(claim_text):
            entity = match.group(1)
            feature = match.group(2) if match.lastindex and match.lastindex >= 2 else ""
            assertions.append({
                "assertion_text": match.group(0),
                "assertion_type": assertion_type,
                "entity": entity,
                "feature": feature,
                "search_targets": _derive_search_targets(entity, feature, assertion_type),
            })
    return assertions


def _derive_search_targets(entity: str, feature: str, assertion_type: str) -> list[str]:
    """Derive file/code search targets from an assertion.

    Stop-word targets (`test`, `tag`, `the`, etc.) are filtered out before
    being added; case-insensitive substring grep on those words otherwise
    finds incidental matches in nearly every code file (e.g., "test"
    matches in "latest", "Testing", "is_test"). The entity is preserved
    even if it falls in the stop-word set, because it was specifically
    extracted by the assertion grammar — only the keyword harvest from
    the feature side gets filtered.
    """
    targets = []
    # Entity might be a file name
    if re.match(r'\w+\.\w+', entity):
        targets.append(entity)
    # Look for feature keywords
    words = re.findall(r'\b\w{3,}\b', feature)
    informative = [w for w in words if w.lower() not in STOP_WORD_TARGETS]
    targets.extend(informative[:5])
    return targets


def verify_assertion(
    assertion: dict, project_path: str, *, code_only: bool = True,
) -> dict:
    """Verify a single assertion against codebase.

    Uses git grep for efficient search within the project.

    Args:
        code_only: When True (default), additionally exclude doc/markdown
            and dotfile paths. The Tier-A red_team gate path uses
            code_only=True so claims about code are not "verified" by
            incidental token hits in CLAUDE.md / AGENTS.md / .gitignore / SPEC_*.md.
            Set False for documentation-existence claims that legitimately
            want doc hits to count.
    """
    result = {
        "assertion_text": assertion["assertion_text"],
        "assertion_type": assertion["assertion_type"],
        "verified": False,
        "evidence": "",
        "files_checked": [],
        "confidence": 0.0,
    }

    if not config.validate_project_path(project_path):
        result["evidence"] = "Invalid project path"
        return result

    targets = assertion.get("search_targets", [])
    if not targets:
        result["evidence"] = "No searchable targets in assertion"
        return result

    # Base pathspec exclusions: test fixtures and design specs that pollute
    # verification of claims about real code. Doc files (root-level *.md,
    # CLAUDE.md / AGENTS.md / prompt.md, SPEC_/PLAN_/PASTE_/VISION_/GUIDE_/ROADMAP_/SENTINEL_*PLAN*
    # families, ignore-files) are appended when code_only=True so the
    # red_team Tier-A path stops returning verified=True from incidental
    # token matches in design documents.
    pathspecs = [
        ".",
        ":(exclude)tests/fixtures/**",
        ":(exclude)tests/test_*.py",
        ":(exclude)specs/**",
        ":(exclude)docs/**",
        ":(exclude).claude/cache/**",
        ":(exclude)*.bak",
        ":(exclude).research/**",
    ]
    if code_only:
        pathspecs.extend([
            ":(exclude)*.md",
            ":(exclude)*.MD",
            ":(exclude).gitignore",
            ":(exclude).tldrignore",
            ":(exclude).*ignore",
            ":(exclude)README*",
            ":(exclude)CLAUDE.md",
            ":(exclude)AGENTS.md",
            ":(exclude)prompt.md",
            ":(exclude)PASTE_*.md",
            ":(exclude)PLAN_*.md",
            ":(exclude)SPEC_*.md",
            ":(exclude)VISION_*.md",
            ":(exclude)GUIDE_*.md",
            ":(exclude)ROADMAP_*.md",
            ":(exclude)SENTINEL_*PLAN*.md",
        ])

    is_negative = assertion["assertion_type"] == "existence_negative"

    for target in targets[:3]:  # Limit searches
        try:
            grep_result = subprocess.run(
                [
                    "git", "--no-pager", "grep", "-l", "-i", target,
                    "--",
                    *pathspecs,
                ],
                cwd=project_path, capture_output=True, text=True, timeout=10,
                env={**__import__("os").environ, "GIT_TERMINAL_PROMPT": "0"},
            )
            if grep_result.returncode == 0 and grep_result.stdout.strip():
                files = grep_result.stdout.strip().split("\n")[:5]
                result["files_checked"].extend(files)
                if is_negative:
                    # D1.d — finding the target contradicts the
                    # "X does not exist" claim. Symmetric to a
                    # positive-claim falsification.
                    result["verified"] = False
                    result["confidence"] = 0.7
                    result["evidence"] = (
                        f"Found '{target}' — contradicts negative claim"
                    )
                else:
                    result["verified"] = True
                    result["evidence"] = (
                        f"Found '{target}' in: {', '.join(files[:3])}"
                    )
                    result["confidence"] = _score_match(
                        files, target, match_count=len(files),
                    )
                break
        except (subprocess.TimeoutExpired, Exception):
            continue

    if not result["verified"] and is_negative and not result["evidence"]:
        # No grep hits across any target → the negative claim is supported
        # by absence-of-evidence. Lower confidence than the positive grep
        # case (absence is harder to prove with grep alone).
        result["verified"] = True
        result["confidence"] = 0.5
        result["evidence"] = (
            f"No matches for '{targets[0]}' — consistent with negative claim"
        )

    return result


def verify_claim(
    claim_text: str, project_path: str, *, code_only: bool = True,
) -> dict:
    """Full claim verification pipeline.

    Returns verification results with honest coverage metric (OT ID2).

    The default `code_only=True` is the red_team Tier-A path's posture:
    matches in design docs / CLAUDE.md / AGENTS.md / .gitignore are excluded so the
    gate stops returning CLAIM-VERIFIED for architectural claims via
    incidental token matches in documentation. Pass code_only=False
    when verifying a claim that the documentation itself contains
    something.
    """
    assertions = extract_code_assertions(claim_text)

    results = []
    for assertion in assertions:
        results.append(verify_assertion(
            assertion, project_path, code_only=code_only,
        ))

    verified_count = sum(1 for r in results if r["verified"])
    sentences = max(1, len(re.split(r'[.!?]+', claim_text.strip())) - 1) or 1
    coverage = len(assertions) / max(1, sentences)

    # A claim is contradicted when the verifier rejects it:
    # - existence_positive that found nothing (absence of evidence)
    # - existence_negative that found the target (D1.d)
    contradictions = [
        r["assertion_text"] for r in results
        if not r["verified"]
        and r["assertion_type"] in ("existence_positive", "existence_negative")
    ]

    return {
        "claim_text": claim_text[:200],
        "assertions_found": len(assertions),
        "assertions": results,
        "overall_accuracy": verified_count / max(1, len(assertions)) if assertions else 0.0,
        "verification_coverage": min(1.0, coverage),
        "contradictions": contradictions,
    }
