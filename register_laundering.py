"""Register-laundering detector — flags drift between doc claims about
a code file and what the file actually contains.

Narrow scope per spec §6 R4: detects PARENTHESIZED feature lists
adjacent to a code-file reference in CLAUDE.md / AGENTS.md / SPEC_*.md /
PLAN_*.md files (Phase 6 of dual-harness adapter added AGENTS.md as
the codex-harness equivalent of CLAUDE.md). Does NOT scan free-flowing
prose for individual claims; that's explicitly out of scope to keep
false-positive volume manageable.

Verification is AST-aware. The detector walks the named target file,
collects:
    - FunctionDef.name, AsyncFunctionDef.name, ClassDef.name
    - String-key entries inside ast.Dict nodes (covers RULES = [{"name": ...}])
    - String literals of length ≥ 8

For each claimed feature, tokens are matched against the canonicalized
form (lowercase, alphanumeric-only) of these collected symbols. Verdict:

    confirmed: every feature token has at least one hit in the symbol set
    partial:   the leading token hits, but at least one later token does not
    missing:   the leading token has no hit anywhere in the symbol set

Public API:
    check_doc_vs_code(doc_path: Path, target_path: Path) -> list[Drift]

CLI:
    python -m register_laundering --doc PATH --target PATH
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal, Optional


# --- Models -----------------------------------------------------------------

@dataclass(frozen=True)
class Drift:
    claimed_feature: str
    doc_location: str
    target_path: str
    target_evidence: list[str]
    verdict: Literal["confirmed", "partial", "missing"]


# --- Trigger patterns -------------------------------------------------------

# Code-file reference: backtick-wrapped (preferred) or bare with extension.
_FILE_REF = (
    r"`[^`]+\.(?:py|ts|tsx|js|go|rs)`"
    r"|\b\w+\.(?:py|ts|tsx|js|go|rs)\b"
)

# Parenthesized feature list: 8-200 chars of non-paren content.
_PAREN_LIST = r"\(([^)]{8,200})\)"

# (a) "via `file.py` (feat1, feat2, ...)"  — file before list
_TRIGGER_PRE = re.compile(
    rf"({_FILE_REF})[^\n]{{0,80}}{_PAREN_LIST}",
    re.IGNORECASE,
)

# (b) "(feat1, feat2, ...) per file.py"     — list before file
_TRIGGER_POST = re.compile(
    rf"{_PAREN_LIST}[^\n]{{0,80}}({_FILE_REF})",
    re.IGNORECASE,
)


# Tokens that don't carry feature meaning on their own.
_FEATURE_STOPWORDS = frozenset({
    "and", "or", "the", "for", "with", "via", "etc",
})


# --- D2 hardening: extraction filter (SPEC_D2_HARDENING D1) ---------------

# When the captured parens content matches one of these shapes, the parens
# is not a feature list. Rejection happens before _split_features so the
# bad shape never reaches classification.
_REJECT_FILENAME_RE = re.compile(
    r"^\s*`?\w+\.(?:py|ts|tsx|js|go|rs)`?\s*$"
)


def _should_reject_parens(content: str) -> bool:
    """True when the captured parens content is a known false-positive
    shape: filename-only, function signature with type annotations, or
    absolute / home-relative path."""
    s = content.strip()
    if not s:
        return True
    if s.startswith("/") or s.startswith("~"):
        return True
    if ":" in s:
        return True
    if _REJECT_FILENAME_RE.match(s):
        return True
    return False


# --- D2 hardening: pure-numeric leading qualifier (D3) -------------------

# `\d` only — no leading sign, no letters. Rejects "500", "1.5", "8080";
# preserves "v500", "1.5s", "rfc-2119".
_PURE_NUMERIC_RE = re.compile(r"^\d+(?:\.\d+)?$")


# --- Helpers ----------------------------------------------------------------

def _canonicalize(text: str) -> str:
    """Lowercase + strip non-alphanumeric — coarse token-presence check."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _split_features(parens_content: str) -> list[str]:
    """Split a parenthesized comma list into distinct trimmed feature strings."""
    raw = [f.strip() for f in parens_content.split(",")]
    return [f for f in raw if 2 <= len(f) <= 60]


def _file_token(file_ref: str) -> str:
    """Strip backticks and return the bare filename."""
    return file_ref.strip("`")


def _extract_feature_claims(
    doc_path: Path,
) -> list[tuple[str, int, str]]:
    """Walk the doc, return (feature, line_number, target_filename) tuples.

    Matches both `via file.py (feat1, feat2)` and the post-list variant.
    Duplicates from overlapping triggers are deduplicated by (feat, line, tgt).
    """
    if not doc_path.is_file():
        return []
    text = doc_path.read_text(encoding="utf-8", errors="replace")
    seen: set[tuple[str, int, str]] = set()
    out: list[tuple[str, int, str]] = []
    for line_num, line in enumerate(text.splitlines(), start=1):
        for pattern in (_TRIGGER_PRE, _TRIGGER_POST):
            for m in pattern.finditer(line):
                if pattern is _TRIGGER_PRE:
                    file_ref, feats_raw = m.group(1), m.group(2)
                else:
                    feats_raw, file_ref = m.group(1), m.group(2)
                # D2 hardening: reject extraction when the parens content
                # is itself a filename, an absolute path, or a function
                # signature with type annotations. Documented shapes that
                # fired in the OT pre-mortem.
                if _should_reject_parens(feats_raw):
                    continue
                tgt = _file_token(file_ref)
                for feat in _split_features(feats_raw):
                    key = (feat, line_num, tgt)
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append(key)
    return out


def _collect_target_symbols(target_path: Path) -> list[str]:
    """AST-walk a Python file; collect identifiers and substantial literals."""
    out: list[str] = []
    if not target_path.is_file():
        return out
    try:
        source = target_path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source)
    except SyntaxError:
        return out

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.append(node.name)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if len(node.value) >= 8:
                out.append(node.value)
        elif isinstance(node, ast.Dict):
            for k in node.keys:
                if isinstance(k, ast.Constant) and isinstance(k.value, str):
                    out.append(k.value)
    return out


def _classify(
    feature: str, symbols: list[str],
) -> tuple[Literal["confirmed", "partial", "missing"], list[str]]:
    """Verdict + evidence list for one feature against the symbol set.

    Algorithm:
      - Tokenize feature into words ≥ 3 chars (excluding stop-words)
      - Each token's canonical form must appear as a substring in the
        canonical form of at least one collected symbol.
      - First (leading) token absent → missing
      - All tokens present       → confirmed
      - Leading present, later token(s) absent → partial
    """
    tokens = [
        t.lower()
        for t in re.findall(r"\w{3,}", feature)
        if t.lower() not in _FEATURE_STOPWORDS
    ]
    # D2 hardening D3: a pure-numeric leading qualifier ("500", "8080")
    # would substring-match anywhere the digits coincidentally appear.
    # Pop pure-numeric tokens from the front; the next significant
    # token becomes the qualifier. Pure-numeric tokens elsewhere in the
    # list still participate in the "all tokens present?" check below.
    while tokens and _PURE_NUMERIC_RE.match(tokens[0]):
        tokens.pop(0)
    if not tokens:
        return "missing", []

    canon = [_canonicalize(s) for s in symbols]

    def _hits(tok: str) -> list[str]:
        # D2 hardening D2: handle English plural-s drift between doc and
        # code. If the token ends in "s" (and is long enough that "s"
        # is plausibly a plural marker, not a stem character like "css"),
        # also try the singular form. Otherwise also try the plural
        # form. Both directions handled symmetrically so doc and code
        # can lead either form.
        forms = {tok}
        if tok.endswith("s") and len(tok) > 3:
            forms.add(tok[:-1])
        else:
            forms.add(tok + "s")
        return [
            s for s, c in zip(symbols, canon)
            if any(form in c for form in forms)
        ]

    first_hits = _hits(tokens[0])
    if not first_hits:
        return "missing", []

    evidence: set[str] = set(first_hits[:2])
    rest_absent: list[str] = []
    for tok in tokens[1:]:
        h = _hits(tok)
        if not h:
            rest_absent.append(tok)
        else:
            evidence.update(h[:2])

    if rest_absent:
        return "partial", sorted(evidence)
    return "confirmed", sorted(evidence)


# --- Public API -------------------------------------------------------------

def check_doc_vs_code(
    doc_path: Path, target_path: Path,
) -> list[Drift]:
    """Return drift entries for claims in `doc_path` referencing `target_path`."""
    claims = _extract_feature_claims(doc_path)
    target_symbols = _collect_target_symbols(target_path)
    target_basename = target_path.name

    drifts: list[Drift] = []
    for feat, line, tgt in claims:
        if tgt != target_basename:
            continue
        verdict, evidence = _classify(feat, target_symbols)
        drifts.append(Drift(
            claimed_feature=feat,
            doc_location=f"{doc_path}:{line}",
            target_path=str(target_path),
            target_evidence=evidence[:3],
            verdict=verdict,
        ))
    return drifts


# --- CLI --------------------------------------------------------------------

def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="register_laundering")
    p.add_argument("--doc", required=True, help="Path to doc/markdown file")
    p.add_argument("--target", required=True,
                   help="Path to code file referenced by --doc")
    args = p.parse_args(argv)

    drifts = check_doc_vs_code(Path(args.doc), Path(args.target))
    print(json.dumps([asdict(d) for d in drifts], indent=2))
    # Exit non-zero when any feature is missing — useful for CI hooks.
    return 0 if all(d.verdict != "missing" for d in drifts) else 1


if __name__ == "__main__":
    raise SystemExit(main())
