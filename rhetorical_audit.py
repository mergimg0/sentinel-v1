"""Rhetorical audit — offline batch tool.

Computes a prose-rigor / code-rigor ratio per repo. Suspicious when the
README and architecture docs are substantially more polished than the
code and tests they describe.

This is an OFFLINE BATCH tool, not a daemon hook. The original "real-time
confidence-mismatch detector" idea was downgraded after red-team review:
mutation kill rate is the strongest code-rigor signal but takes minutes
to hours to compute. Hook-time integration is incompatible. v1 ships as
a CLI that produces a JSON report; daemon integration can pull the
report at session start if useful, but never blocks.

Prose rigor signals (no network):
    - Total documentation length (README + ARCHITECTURE + DESIGN + SPEC files)
    - Formal vocabulary density (axiom, lemma, invariant, etc. per 1k words)
    - RFC-2119 cadence (MUST / SHALL / SHOULD per 1k words)
    - Citation density (arXiv, RFC, CVE refs per 1k words)

Code rigor signals (offline-only):
    - Test-to-code line ratio
    - Presence of recognized test runner config (pyproject, package.json, etc.)
    - Lint result if a linter is on PATH (ruff for Python, eslint for JS)
    - Type-checker result if available (pyright for Python, tsc for TS)

Mutation kill rate is intentionally OMITTED. It would be the strongest
signal for code rigor, but it requires running a mutation testing tool
end-to-end (mutmut, stryker) on the test suite — minutes per run. v2
candidate, not v1.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


# --- Configuration --------------------------------------------------------

DOC_FILENAMES = (
    "README.md", "README.rst", "README",
    "ARCHITECTURE.md", "ARCHITECTURE",
    "DESIGN.md", "DESIGN_DECISIONS.md", "DESIGN",
    "SPEC.md", "SPECIFICATION.md",
    "INVARIANTS.md", "RFC.md",
)

CODE_EXTENSIONS = {
    "python": (".py",),
    "typescript": (".ts", ".tsx"),
    "javascript": (".js", ".jsx"),
    "go": (".go",),
    "rust": (".rs",),
}

TEST_PATH_HINTS = ("tests/", "test/", "__tests__/", "spec/")
TEST_FILENAME_HINTS = ("test_", "_test.", ".test.", ".spec.", "_spec.")

# Vocabulary that signals formal/mathematical register without necessarily
# warranting it. Inflated counts here are a red flag when paired with
# weak code rigor.
FORMAL_VOCAB = (
    "axiom", "lemma", "theorem", "corollary", "proposition",
    "invariant", "proof", "proven", "formally", "formal",
    "verified", "audited", "rigorous", "canonical", "well-typed",
    "soundness", "completeness", "monad", "morphism", "endofunctor",
)

RFC_CADENCE_TOKENS = ("MUST", "MUST NOT", "SHALL", "SHALL NOT", "SHOULD")

CITATION_PATTERNS = (
    re.compile(r"\barXiv\s*:\s*\d{4}\.\d{4,5}", re.IGNORECASE),
    re.compile(r"\bRFC[\s-]?\d{1,5}\b", re.IGNORECASE),
    re.compile(r"\bCVE-\d{4}-\d{4,7}\b", re.IGNORECASE),
)

# Mismatch threshold: R = prose / max(code, 0.01).  R > MISMATCH_THRESHOLD
# flags the repo. Calibrated to fire only on genuinely lopsided projects;
# do not auto-tune without empirical data.
MISMATCH_THRESHOLD = 3.0


# --- Models ---------------------------------------------------------------

@dataclass
class ProseScore:
    doc_files: list[str] = field(default_factory=list)
    total_words: int = 0
    formal_vocab_hits: int = 0
    rfc_cadence_hits: int = 0
    citation_hits: int = 0

    @property
    def formal_vocab_per_kw(self) -> float:
        return 1000 * self.formal_vocab_hits / max(self.total_words, 1)

    @property
    def rfc_cadence_per_kw(self) -> float:
        return 1000 * self.rfc_cadence_hits / max(self.total_words, 1)

    @property
    def citation_per_kw(self) -> float:
        return 1000 * self.citation_hits / max(self.total_words, 1)

    @property
    def score(self) -> float:
        """Normalized prose-rigor score in [0, 1]."""
        # Length contribution capped at 5000 words → 1.0 (anything past is plateau).
        length_term = min(self.total_words / 5000.0, 1.0)
        # Each density term capped at 10 hits per kw → 1.0.
        formal_term = min(self.formal_vocab_per_kw / 10.0, 1.0)
        rfc_term = min(self.rfc_cadence_per_kw / 10.0, 1.0)
        cite_term = min(self.citation_per_kw / 5.0, 1.0)
        return (
            0.25 * length_term
            + 0.30 * formal_term
            + 0.20 * rfc_term
            + 0.25 * cite_term
        )


@dataclass
class CodeScore:
    language: str = "unknown"
    code_files: int = 0
    code_loc: int = 0
    test_files: int = 0
    test_loc: int = 0
    has_test_runner_config: bool = False
    lint_warnings: Optional[int] = None
    lint_available: bool = False
    type_check_errors: Optional[int] = None
    type_check_available: bool = False

    @property
    def test_ratio(self) -> float:
        return self.test_loc / max(self.code_loc, 1)

    @property
    def score(self) -> float:
        """Normalized code-rigor score in [0, 1].

        Components:
          - test_ratio: capped at 0.5 → 1.0 (tests at half of code volume is excellent)
          - has_test_runner_config: 0 or 1
          - lint cleanliness (1 - warnings/100, clamped) — only if linter available
          - type-check cleanliness (1 - errors/100, clamped) — only if type-checker available
        """
        test_term = min(self.test_ratio / 0.5, 1.0)
        runner_term = 1.0 if self.has_test_runner_config else 0.0

        components = [
            (0.40, test_term),
            (0.20, runner_term),
        ]
        # Lint and type-check are conditional — only contribute if the tool ran.
        # Rebalance weights when contributions are missing so the score stays in [0,1].
        if self.lint_available:
            lint_term = 1.0 - min((self.lint_warnings or 0) / 100.0, 1.0)
            components.append((0.20, lint_term))
        if self.type_check_available:
            type_term = 1.0 - min((self.type_check_errors or 0) / 100.0, 1.0)
            components.append((0.20, type_term))

        weight_sum = sum(w for w, _ in components)
        if weight_sum <= 0:
            return 0.0
        return sum(w * t for w, t in components) / weight_sum


@dataclass
class AuditReport:
    repo_path: str
    prose: ProseScore
    code: CodeScore
    mismatch_ratio: float
    flagged: bool

    def to_dict(self) -> dict:
        return {
            "repo_path": self.repo_path,
            "prose": {
                "doc_files": self.prose.doc_files,
                "total_words": self.prose.total_words,
                "formal_vocab_hits": self.prose.formal_vocab_hits,
                "rfc_cadence_hits": self.prose.rfc_cadence_hits,
                "citation_hits": self.prose.citation_hits,
                "score": self.prose.score,
            },
            "code": {
                "language": self.code.language,
                "code_files": self.code.code_files,
                "code_loc": self.code.code_loc,
                "test_files": self.code.test_files,
                "test_loc": self.code.test_loc,
                "test_ratio": self.code.test_ratio,
                "has_test_runner_config": self.code.has_test_runner_config,
                "lint_warnings": self.code.lint_warnings,
                "lint_available": self.code.lint_available,
                "type_check_errors": self.code.type_check_errors,
                "type_check_available": self.code.type_check_available,
                "score": self.code.score,
            },
            "mismatch_ratio": self.mismatch_ratio,
            "flagged": self.flagged,
            "threshold": MISMATCH_THRESHOLD,
        }


# --- Prose scoring --------------------------------------------------------

_FORMAL_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(t) for t in FORMAL_VOCAB) + r")\b",
    re.IGNORECASE,
)
# RFC-2119 keywords are case-sensitive in the spec; we follow that.
_RFC_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(t) for t in RFC_CADENCE_TOKENS) + r")\b"
)
_WORD_RE = re.compile(r"\b\w+\b")


def score_prose(repo_root: Path) -> ProseScore:
    """Walk the repo for documentation files and compute prose-rigor signals."""
    score = ProseScore()
    if not repo_root.is_dir():
        return score
    for fname in DOC_FILENAMES:
        path = repo_root / fname
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        score.doc_files.append(fname)
        score.total_words += len(_WORD_RE.findall(text))
        score.formal_vocab_hits += len(_FORMAL_RE.findall(text))
        score.rfc_cadence_hits += len(_RFC_RE.findall(text))
        for pat in CITATION_PATTERNS:
            score.citation_hits += len(pat.findall(text))
    return score


# --- Code scoring ---------------------------------------------------------

def _detect_language(repo_root: Path) -> str:
    counts: dict[str, int] = {}
    for lang, exts in CODE_EXTENSIONS.items():
        n = 0
        for ext in exts:
            n += sum(1 for _ in repo_root.rglob(f"*{ext}"))
        counts[lang] = n
    if not counts:
        return "unknown"
    lang, n = max(counts.items(), key=lambda kv: kv[1])
    return lang if n > 0 else "unknown"


def _is_test_path(rel: str) -> bool:
    rel_lower = rel.lower()
    if any(hint in rel_lower for hint in TEST_PATH_HINTS):
        return True
    base = os.path.basename(rel_lower)
    return any(hint in base for hint in TEST_FILENAME_HINTS)


def _count_loc(path: Path) -> int:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return sum(1 for line in fh if line.strip())
    except OSError:
        return 0


def _has_test_runner_config(repo_root: Path, language: str) -> bool:
    if language == "python":
        return any((repo_root / f).exists()
                   for f in ("pyproject.toml", "setup.cfg", "pytest.ini", "tox.ini"))
    if language in ("javascript", "typescript"):
        return (repo_root / "package.json").exists()
    if language == "go":
        return (repo_root / "go.mod").exists()
    if language == "rust":
        return (repo_root / "Cargo.toml").exists()
    return False


def _run_optional(cmd: list[str], cwd: Path, timeout: float = 30.0) -> Optional[subprocess.CompletedProcess]:
    """Run a subprocess if the tool exists on PATH; never raise."""
    try:
        return subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True,
            timeout=timeout,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None


def _maybe_run_ruff(repo_root: Path) -> tuple[Optional[int], bool]:
    """Try ruff. Returns (warning_count, available)."""
    proc = _run_optional(
        ["ruff", "check", "--output-format=json", str(repo_root)],
        cwd=repo_root,
    )
    if proc is None:
        return None, False
    try:
        data = json.loads(proc.stdout or "[]")
        return len(data), True
    except json.JSONDecodeError:
        return None, True


def _maybe_run_pyright(repo_root: Path) -> tuple[Optional[int], bool]:
    proc = _run_optional(
        ["pyright", "--outputjson", str(repo_root)],
        cwd=repo_root,
        timeout=60.0,
    )
    if proc is None:
        return None, False
    try:
        data = json.loads(proc.stdout or "{}")
        summary = data.get("summary", {})
        return int(summary.get("errorCount", 0)), True
    except json.JSONDecodeError:
        return None, True


def score_code(
    repo_root: Path,
    *,
    run_lint: bool = False,
    run_type_check: bool = False,
) -> CodeScore:
    """Walk the repo and compute code-rigor signals.

    External tools (`run_lint`, `run_type_check`) are off by default to
    keep the pure-static path fast. CLI flags surface them.
    """
    score = CodeScore()
    if not repo_root.is_dir():
        return score

    score.language = _detect_language(repo_root)
    if score.language == "unknown":
        return score

    exts = CODE_EXTENSIONS[score.language]
    for ext in exts:
        for path in repo_root.rglob(f"*{ext}"):
            try:
                rel = str(path.relative_to(repo_root))
            except ValueError:
                continue
            # Skip vendored / generated dirs.
            if any(skip in rel for skip in ("node_modules/", ".venv/", "venv/", "__pycache__/")):
                continue
            loc = _count_loc(path)
            if _is_test_path(rel):
                score.test_files += 1
                score.test_loc += loc
            else:
                score.code_files += 1
                score.code_loc += loc

    score.has_test_runner_config = _has_test_runner_config(repo_root, score.language)

    if run_lint and score.language == "python":
        warnings, available = _maybe_run_ruff(repo_root)
        score.lint_warnings = warnings
        score.lint_available = available
    if run_type_check and score.language == "python":
        errors, available = _maybe_run_pyright(repo_root)
        score.type_check_errors = errors
        score.type_check_available = available

    return score


# --- Top-level audit ------------------------------------------------------

def audit_repo(
    repo_path: str,
    *,
    run_lint: bool = False,
    run_type_check: bool = False,
    threshold: float = MISMATCH_THRESHOLD,
) -> AuditReport:
    """Run the full prose/code rigor audit on a repo directory."""
    root = Path(repo_path).resolve()
    prose = score_prose(root)
    code = score_code(root, run_lint=run_lint, run_type_check=run_type_check)
    code_score = max(code.score, 0.01)  # avoid divide-by-zero
    ratio = prose.score / code_score
    return AuditReport(
        repo_path=str(root),
        prose=prose,
        code=code,
        mismatch_ratio=ratio,
        flagged=ratio > threshold,
    )


# --- CLI ------------------------------------------------------------------

def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="rhetorical_audit")
    p.add_argument("repo", help="Path to repo to audit")
    p.add_argument("--run-lint", action="store_true",
                   help="Run ruff if available (Python only)")
    p.add_argument("--run-type-check", action="store_true",
                   help="Run pyright if available (Python only)")
    p.add_argument("--threshold", type=float, default=MISMATCH_THRESHOLD,
                   help=f"Flag threshold (default {MISMATCH_THRESHOLD})")
    p.add_argument("--json", action="store_true", help="Emit JSON only")
    args = p.parse_args(argv)

    report = audit_repo(
        args.repo,
        run_lint=args.run_lint,
        run_type_check=args.run_type_check,
        threshold=args.threshold,
    )
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
        return 0

    print(f"Repo: {report.repo_path}")
    print(f"Prose score: {report.prose.score:.3f}  (docs: {report.prose.doc_files})")
    print(f"Code score:  {report.code.score:.3f}  (lang: {report.code.language})")
    print(f"Mismatch:    {report.mismatch_ratio:.2f}  "
          f"(threshold: {args.threshold:.1f})  "
          f"FLAGGED" if report.flagged else f"clean")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
