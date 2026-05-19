"""Orange Team wire-speed heuristic analyzer.

Runs inside the daemon on every post_tool Edit/Write event.
Pattern-matches against known vulnerability classes and queues injections.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class Finding:
    """A single finding from the adversarial analyzer."""
    rule_name: str
    message: str
    severity: str  # critical / warning / info
    category: str
    confidence: float
    evidence: str = ""
    should_inject: bool = False
    injectable_text: str = ""


@dataclass
class AdversarialResult:
    """Result from analyzing a code change."""
    findings: list[Finding] = field(default_factory=list)

    @property
    def has_critical(self) -> bool:
        return any(f.severity == "critical" and f.should_inject for f in self.findings)

    @property
    def injectable_findings(self) -> list[Finding]:
        return [f for f in self.findings if f.should_inject]


# --- Rule Definitions ---

RULES: list[dict] = [
    # Security rules
    {
        "name": "network_binding",
        "pattern": r'host\s*=\s*["\']0\.0\.0\.0["\']',
        "anti_pattern": None,
        "message": "Binding to 0.0.0.0 exposes service to all interfaces. Use 127.0.0.1 for local-only.",
        "severity": "critical",
        "category": "security",
        "confidence": 0.95,
    },
    {
        "name": "debug_mode",
        "pattern": r'debug\s*=\s*True',
        "anti_pattern": r'(?:test|pytest|mock|fixture)',
        "message": "debug=True in production code exposes stack traces and internal state.",
        "severity": "warning",
        "category": "security",
        "confidence": 0.88,
    },
    {
        "name": "no_path_validation",
        "pattern": r'open\s*\(\s*(?:data\.get|request\.|params\[|input\[|user)',
        "anti_pattern": r'(?:os\.path\.abspath|pathlib|sanitize|validate)',
        "message": "Opening files with user-controlled paths without validation. Risk: directory traversal.",
        "severity": "critical",
        "category": "security",
        "confidence": 0.90,
    },
    # Correctness rules
    {
        "name": "train_eval_mismatch",
        "pattern": r'model\.train\(\)',
        "anti_pattern": r'model\.eval\(\)',
        "message": "model.train() found without model.eval() -- dropout/batchnorm active during inference corrupts output.",
        "severity": "critical",
        "category": "edge_cases",
        "confidence": 0.87,
    },
    {
        "name": "unbounded_append",
        "pattern": r'\.append\(',
        "anti_pattern": r'(?:max_size|max_len|maxlen|deque|[-<>=]\s*\d{2,}|\.pop|\.popleft|capacity|limit|truncat)',
        "message": "Unbounded .append() with no size cap -- risk of memory growth over time.",
        "severity": "warning",
        "category": "scalability",
        "confidence": 0.85,
    },
    {
        "name": "missing_cuda_guard",
        "pattern": r'\.(?:forward|generate)\(',
        "anti_pattern": r'(?:try\s*:|except\s+|torch\.no_grad|torch\.cuda\.empty_cache|RuntimeError)',
        "message": "Model .forward()/.generate() without OOM guard -- CUDA out-of-memory will crash the process.",
        "severity": "warning",
        "category": "error_handling",
        "confidence": 0.86,
    },
    # Resource rules
    {
        "name": "redundant_tokenization",
        "pattern": r'for\s+.+\n.*tokenize\(',
        "anti_pattern": r'(?:batch_tokenize|tokenize_batch|cached|@lru_cache)',
        "message": "Tokenization inside a for loop -- tokenize the batch once outside the loop.",
        "severity": "warning",
        "category": "scalability",
        "confidence": 0.88,
    },
    {
        "name": "scheduler_exhaustion",
        "pattern": r'num_training_steps\s*=\s*\d+',
        "anti_pattern": r'(?:len\(|total_steps|calculated|dynamic|epoch)',
        "message": "Fixed num_training_steps -- learning rate scheduler will hit zero and stay there. Derive from data size.",
        "severity": "warning",
        "category": "edge_cases",
        "confidence": 0.87,
    },
]

# Pre-compile patterns
_COMPILED_RULES: list[dict] = []
for _rule in RULES:
    _compiled = dict(_rule)
    _compiled["_pattern"] = re.compile(_rule["pattern"], re.MULTILINE)
    if _rule.get("anti_pattern"):
        _compiled["_anti_pattern"] = re.compile(
            _rule["anti_pattern"], re.MULTILINE | re.IGNORECASE
        )
    else:
        _compiled["_anti_pattern"] = None
    _COMPILED_RULES.append(_compiled)


# Scope: how many lines around a match to check for anti-patterns
_SCOPE_LINES = 15


def _extract_scope(content: str, match_start: int, scope_lines: int = _SCOPE_LINES) -> str:
    """Extract surrounding lines around a match position for anti-pattern checking."""
    lines = content[:match_start].split("\n")
    start_line = max(0, len(lines) - scope_lines)
    end_pos = content.find("\n\n", match_start)  # next blank line
    if end_pos == -1:
        end_pos = min(match_start + 2000, len(content))
    # Get scope_lines after match too
    after_lines = content[match_start:end_pos].split("\n")[:scope_lines]
    before = "\n".join(content.split("\n")[start_line : len(lines)])
    after = "\n".join(after_lines)
    return before + "\n" + after


def analyze_code_change(
    file_path: str,
    file_content: str,
    strategy_weights: dict[str, float],
    confidence_threshold: float = 0.85,
) -> AdversarialResult:
    """Analyze a code change for known vulnerability patterns.

    Args:
        file_path: Path to the file being analyzed
        file_content: Full content of the file
        strategy_weights: Orange Team strategy weights from SOS
        confidence_threshold: Minimum confidence for a finding to fire

    Returns:
        AdversarialResult with list of findings
    """
    result = AdversarialResult()

    if not file_content or not file_content.strip():
        return result

    for rule in _COMPILED_RULES:
        # Gate 1: confidence threshold
        if rule["confidence"] < confidence_threshold:
            continue

        # Gate 2: strategy weight threshold
        category = rule["category"]
        if strategy_weights.get(category, 0) < 0.15:
            continue

        # Check for pattern match
        match = rule["_pattern"].search(file_content)
        if not match:
            continue

        # Gate 3: anti-pattern suppression
        if rule["_anti_pattern"]:
            scope = _extract_scope(file_content, match.start())
            if rule["_anti_pattern"].search(scope):
                continue

        # Extract evidence (the matching line)
        line_start = file_content.rfind("\n", 0, match.start()) + 1
        line_end = file_content.find("\n", match.end())
        if line_end == -1:
            line_end = len(file_content)
        evidence_line = file_content[line_start:line_end].strip()

        # Derive short filename for injectable text
        short_name = file_path.split("/")[-1]

        finding = Finding(
            rule_name=rule["name"],
            message=rule["message"],
            severity=rule["severity"],
            category=category,
            confidence=rule["confidence"],
            evidence=evidence_line,
            should_inject=True,
            injectable_text=(
                f"[SENTINEL:ORANGE_TEAM] {rule['message']} "
                f"(in {short_name}, confidence: {rule['confidence']:.0%})"
            ),
        )
        result.findings.append(finding)

    return result
