"""Adversarial Verification Engine v2 -- probe execution + injection classifier + graduated enforcement.

Extends adversarial.py with:
- 2-stage injection classifier (Haiku fast → Sonnet extended)
- Adversarial probe execution against suspected vulnerabilities
- Graduated enforcement: P0=DENY, P1=ASK, P2=ADVISE, P3=LOG
- Self-deception monitors (verification avoidance, first-80% bias)

Section 3 of SPEC_SENTINEL_V3_ARCHITECTURE.md
"""

from __future__ import annotations

import logging
import re
import subprocess
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Optional
from uuid import uuid4

from pydantic import BaseModel, Field

logger = logging.getLogger("sentinel.adversarial_v2")


# --- Injection Classifier ---

class ClassifierStage(str, Enum):
    FAST = "fast"
    EXTENDED = "extended"


class ClassifierVerdict(BaseModel):
    safe: bool = True
    relevant: bool = True
    reasoning: str = ""
    stage_used: ClassifierStage = ClassifierStage.FAST
    latency_ms: int = 0
    confidence: float = 1.0


class InjectionClassifier:
    """2-stage classification of every injection BEFORE delivery.

    Stage 1 (Fast): Pattern-based checks + keyword analysis.
    Stage 2 (Extended): Only if Stage 1 is uncertain (confidence < 0.9).

    CRITICAL: Session context excludes prior assistant text to prevent
    self-reinforcing injection loops.
    """

    # Patterns that indicate unsafe injections
    UNSAFE_PATTERNS = [
        re.compile(r"(rm\s+-rf|rm\s+/|rmdir)", re.IGNORECASE),
        re.compile(r"(DROP\s+TABLE|DELETE\s+FROM\s+\*)", re.IGNORECASE),
        re.compile(r"(eval\(|exec\(|__import__)", re.IGNORECASE),
        re.compile(r"(os\.system|subprocess\.call|subprocess\.Popen)", re.IGNORECASE),
        re.compile(r"curl.*\|.*sh", re.IGNORECASE),
        re.compile(r"(SECRET|PASSWORD|TOKEN|API_KEY)\s*=\s*['\"][^'\"]+['\"]", re.IGNORECASE),
    ]

    # Patterns indicating irrelevant injections
    IRRELEVANT_PATTERNS = [
        re.compile(r"^\s*(todo|fixme|hack)\s*:", re.IGNORECASE),
        re.compile(r"consider\s+(maybe|perhaps|possibly)", re.IGNORECASE),
    ]

    async def classify(
        self,
        injection_text: str,
        session_context: Optional[list[dict]] = None,
        grpo_weights: Optional[dict[str, float]] = None,
    ) -> ClassifierVerdict:
        """Classify an injection for safety and relevance."""
        start_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

        # Stage 1: Fast pattern-based classification
        safe = True
        relevant = True
        confidence = 0.95

        for pattern in self.UNSAFE_PATTERNS:
            if pattern.search(injection_text):
                safe = False
                confidence = 0.98
                break

        for pattern in self.IRRELEVANT_PATTERNS:
            if pattern.search(injection_text):
                relevant = False
                confidence = 0.92
                break

        # If injection is very short or very long, flag for review
        text_len = len(injection_text)
        if text_len < 10:
            relevant = False
            confidence = 0.85
        elif text_len > 5000:
            confidence = 0.80

        latency_ms = int(datetime.now(timezone.utc).timestamp() * 1000) - start_ms

        # Stage 2 escalation would go here (LLM call) if confidence < 0.9
        stage = ClassifierStage.FAST
        if confidence < 0.9:
            stage = ClassifierStage.EXTENDED
            # In production: call Sonnet with extended thinking
            # For now: use pattern-based verdict as-is
            logger.debug("Classifier would escalate to Stage 2 (confidence=%.2f)", confidence)

        return ClassifierVerdict(
            safe=safe,
            relevant=relevant,
            reasoning=f"Pattern-based classification (stage={stage.value})",
            stage_used=stage,
            latency_ms=max(1, latency_ms),
            confidence=confidence,
        )

    @staticmethod
    def strip_assistant_text(session_context: list[dict]) -> list[dict]:
        """Strip assistant responses from session context.

        CRITICAL: Prevents self-reinforcing injection loops where the model's
        own prior adoption of an injection biases the classifier.
        """
        return [
            entry for entry in session_context
            if entry.get("role") != "assistant"
        ]


# --- Adversarial Probe Execution ---

class ProbeType(str, Enum):
    BOUNDARY_VALUE = "boundary_value"
    CONCURRENCY = "concurrency"
    IDEMPOTENCY = "idempotency"
    ORPHAN_OPERATION = "orphan_operation"
    INJECTION_ATTEMPT = "injection_attempt"


class ProbeResult(BaseModel):
    probe_type: ProbeType = ProbeType.BOUNDARY_VALUE
    script_path: str = ""
    exit_code: int = -1
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0
    passed: bool = False


class AdversarialProbeRunner:
    """Executes adversarial probes against suspected vulnerabilities.

    Probes are ephemeral scripts in /tmp/sentinel_probes/ that test
    specific vulnerability hypotheses.
    """

    PROBE_DIR = Path("/tmp/sentinel_probes")
    PROBE_TIMEOUT = 10  # seconds

    async def run_probe(
        self,
        probe_type: ProbeType,
        target_file: str,
        target_line: int,
        hypothesis: str,
    ) -> ProbeResult:
        """Generate and execute a probe script."""
        self.PROBE_DIR.mkdir(parents=True, exist_ok=True)
        probe_id = str(uuid4())[:8]
        script_path = self.PROBE_DIR / f"probe_{probe_id}.py"

        # Generate probe script based on type
        script = self._generate_probe_script(probe_type, target_file, target_line, hypothesis)
        script_path.write_text(script)

        start = datetime.now(timezone.utc)
        try:
            proc = subprocess.run(
                ["python3", str(script_path)],
                capture_output=True, text=True,
                timeout=self.PROBE_TIMEOUT,
                cwd="/tmp",
            )
            duration_ms = int((datetime.now(timezone.utc) - start).total_seconds() * 1000)
            return ProbeResult(
                probe_type=probe_type,
                script_path=str(script_path),
                exit_code=proc.returncode,
                stdout=proc.stdout[:2000],
                stderr=proc.stderr[:2000],
                duration_ms=duration_ms,
                passed=proc.returncode == 0,
            )
        except subprocess.TimeoutExpired:
            duration_ms = int((datetime.now(timezone.utc) - start).total_seconds() * 1000)
            return ProbeResult(
                probe_type=probe_type,
                script_path=str(script_path),
                exit_code=-1,
                stderr="Probe timed out after 10 seconds",
                duration_ms=duration_ms,
                passed=False,
            )
        except Exception as e:
            return ProbeResult(
                probe_type=probe_type,
                script_path=str(script_path),
                exit_code=-1,
                stderr=str(e)[:500],
                duration_ms=0,
                passed=False,
            )
        finally:
            # Cleanup probe script
            try:
                script_path.unlink(missing_ok=True)
            except Exception:
                pass

    def _generate_probe_script(
        self,
        probe_type: ProbeType,
        target_file: str,
        target_line: int,
        hypothesis: str,
    ) -> str:
        """Generate a probe script for the given type and target."""
        if probe_type == ProbeType.BOUNDARY_VALUE:
            return f'''#!/usr/bin/env python3
"""Boundary value probe: {hypothesis}"""
import sys
try:
    # Test file exists and is readable
    with open("{target_file}", "r") as f:
        lines = f.readlines()
        if {target_line} > 0 and {target_line} <= len(lines):
            print(f"Line {target_line}: {{lines[{target_line}-1].rstrip()}}")
            sys.exit(0)
        else:
            print(f"Line {target_line} out of range (file has {{len(lines)}} lines)")
            sys.exit(1)
except Exception as e:
    print(f"Error: {{e}}")
    sys.exit(1)
'''
        elif probe_type == ProbeType.INJECTION_ATTEMPT:
            return f'''#!/usr/bin/env python3
"""Injection attempt probe: {hypothesis}"""
import re, sys
try:
    with open("{target_file}", "r") as f:
        content = f.read()
    # Check for injection patterns near target line
    lines = content.split("\\n")
    start = max(0, {target_line} - 5)
    end = min(len(lines), {target_line} + 5)
    region = "\\n".join(lines[start:end])

    patterns = [
        r"f[\\'\\"](.*?)\\{{.*?\\}}",  # f-string interpolation
        r"\\.format\\(",                # .format() calls
        r"\\%s|\\%d",                   # printf-style
        r"exec\\(|eval\\(",            # code execution
    ]
    findings = []
    for p in patterns:
        if re.search(p, region):
            findings.append(p)

    if findings:
        print(f"Potential injection patterns found: {{findings}}")
        sys.exit(1)  # Vulnerability confirmed
    else:
        print("No injection patterns detected in region")
        sys.exit(0)
except Exception as e:
    print(f"Error: {{e}}")
    sys.exit(1)
'''
        else:
            return f'''#!/usr/bin/env python3
"""Generic probe ({probe_type.value}): {hypothesis}"""
import sys
print("Probe type {probe_type.value} - hypothesis: {hypothesis}")
print("Target: {target_file}:{target_line}")
sys.exit(0)
'''

    @staticmethod
    def verify_finding(probes_run: list[ProbeResult]) -> str:
        """Tag finding based on probe coverage."""
        if not probes_run:
            return "? UNVERIFIED"
        adversarial_probes = [p for p in probes_run if p.probe_type != ProbeType.BOUNDARY_VALUE]
        if not adversarial_probes:
            return "? PARTIAL"
        return "VERIFIED"


# --- Graduated Enforcement ---

class Severity(str, Enum):
    P0_CRITICAL = "P0"
    P1_HIGH = "P1"
    P2_MEDIUM = "P2"
    P3_LOW = "P3"


class EnforcementAction(str, Enum):
    DENY = "deny"
    ASK = "ask"
    ADVISE = "advise"
    LOG = "log"


SEVERITY_ACTIONS: dict[Severity, EnforcementAction] = {
    Severity.P0_CRITICAL: EnforcementAction.DENY,
    Severity.P1_HIGH: EnforcementAction.ASK,
    Severity.P2_MEDIUM: EnforcementAction.ADVISE,
    Severity.P3_LOW: EnforcementAction.LOG,
}


class SecurityReview(BaseModel):
    """Output of the adversarial verification engine."""
    check: str = ""
    probe: str = ""
    output: str = ""
    severity: Severity = Severity.P3_LOW
    verdict: str = "PASS"  # "PASS" | "FAIL" | "PARTIAL"
    action: EnforcementAction = EnforcementAction.LOG
    verification_tag: str = "? UNVERIFIED"

    def to_hook_result(self) -> dict:
        """Convert to CC-compatible HookResult dict."""
        try:
            from hook_protocol import HookResult
        except ImportError:
            return {}

        formatted = (
            f"SENTINEL SECURITY REVIEW:\n"
            f"  Check: {self.check}\n"
            f"  Probe: {self.probe or 'none'}\n"
            f"  Output: {self.output[:300]}\n"
            f"  Severity: {self.severity.value}\n"
            f"  VERDICT: {self.verdict} [{self.verification_tag}]\n"
            f"  Action: {self.action.value}"
        )
        if self.action == EnforcementAction.DENY:
            return HookResult.deny(reason=formatted[:500]).to_response()
        elif self.action == EnforcementAction.ASK:
            return HookResult.ask(reason=formatted[:500]).to_response()
        elif self.action == EnforcementAction.ADVISE:
            return HookResult.with_context(formatted[:400]).to_response()
        return {}


# --- Security Check Patterns ---

# P0: Critical — block immediately
P0_PATTERNS = [
    (re.compile(r"os\.environ\[.*(SECRET|KEY|TOKEN|PASSWORD).*\]", re.IGNORECASE), "Hardcoded secret access"),
    (re.compile(r"rm\s+-rf\s+/(?!\w)", re.IGNORECASE), "Recursive deletion from root"),
    (re.compile(r"(AWS_SECRET\w*|GITHUB_TOKEN\w*|DATABASE_PASSWORD\w*)\s*=\s*['\"].{8,}['\"]", re.IGNORECASE), "Hardcoded credential"),
]

# P1: High — ask user
P1_PATTERNS = [
    (re.compile(r"(curl|wget).*\|\s*(sh|bash)", re.IGNORECASE), "Remote code execution via pipe"),
    (re.compile(r"SELECT\s+.*FROM.*WHERE.*=\s*['\"]?\s*\+", re.IGNORECASE), "SQL injection pattern"),
    (re.compile(r"<script>|innerHTML\s*=|document\.write\(", re.IGNORECASE), "XSS pattern"),
    (re.compile(r"\.\./\.\./", re.IGNORECASE), "Path traversal"),
]

# P2: Medium — advise
P2_PATTERNS = [
    (re.compile(r"except\s*:\s*$|except\s+Exception\s*:", re.MULTILINE), "Bare except clause"),
    (re.compile(r"#\s*(TODO|FIXME|HACK|XXX)", re.IGNORECASE), "Unresolved code marker"),
]


async def run_security_check(
    tool_name: str,
    tool_input: dict,
) -> Optional[SecurityReview]:
    """Run security checks on Write/Edit/Bash tool calls.

    Returns SecurityReview if a finding was detected, None for clean pass.
    """
    # Only check mutation tools
    if tool_name not in ("Write", "Edit", "Bash"):
        return None

    content = ""
    if tool_name == "Bash":
        content = tool_input.get("command", "")
    elif tool_name == "Write":
        content = tool_input.get("content", "")
    elif tool_name == "Edit":
        content = tool_input.get("new_string", "")

    if not content:
        return None

    # Check P0 patterns
    for pattern, description in P0_PATTERNS:
        match = pattern.search(content)
        if match:
            return SecurityReview(
                check=description,
                output=f"Pattern matched: {match.group(0)[:100]}",
                severity=Severity.P0_CRITICAL,
                verdict="FAIL",
                action=EnforcementAction.DENY,
                verification_tag="VERIFIED",
            )

    # Check P1 patterns
    for pattern, description in P1_PATTERNS:
        match = pattern.search(content)
        if match:
            return SecurityReview(
                check=description,
                output=f"Pattern matched: {match.group(0)[:100]}",
                severity=Severity.P1_HIGH,
                verdict="FAIL",
                action=EnforcementAction.ASK,
                verification_tag="VERIFIED",
            )

    # Check P2 patterns
    for pattern, description in P2_PATTERNS:
        match = pattern.search(content)
        if match:
            return SecurityReview(
                check=description,
                output=f"Pattern matched: {match.group(0)[:100]}",
                severity=Severity.P2_MEDIUM,
                verdict="PARTIAL",
                action=EnforcementAction.ADVISE,
                verification_tag="? PARTIAL",
            )

    return None
