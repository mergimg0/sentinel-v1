"""Meeting-driven test prioritization (Novelty 7H).

Connects claims about code areas to targeted test execution.
Uses file-path extraction from claims to find affected tests.
"""

from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path

import config
from injection_helpers import sanitize_external_text
from models import Insight

logger = logging.getLogger("sentinel")

_FILE_PATTERN = re.compile(
    r'(?:[\w./]+/)?([\w-]+\.(?:py|ts|js|go|rs|sql))'
)
_FUNC_PATTERN = re.compile(r'\b(\w+)\(\)')


class MeetingTestPrioritizer:
    """Run targeted tests based on meeting claims about code areas."""

    def __init__(self, project_path: str):
        self.project_path = project_path

    def extract_code_areas(self, claims: list[dict]) -> list[str]:
        """Extract file paths and function names from claims."""
        areas = set()
        for claim in claims:
            text = claim.get("text", "")
            areas.update(_FILE_PATTERN.findall(text))
            areas.update(_FUNC_PATTERN.findall(text))
        return list(areas)[:20]

    def find_affected_tests(self, code_areas: list[str]) -> list[str]:
        """Find test files that reference the given code areas.

        Uses git grep to find test files mentioning the code areas.
        """
        if not code_areas or not config.validate_project_path(self.project_path):
            return []

        test_files = set()
        for area in code_areas[:5]:
            try:
                result = subprocess.run(
                    ["git", "--no-pager", "grep", "-l", area, "--", "tests/", "test_*"],
                    cwd=self.project_path, capture_output=True, text=True, timeout=10,
                    env={**__import__("os").environ, "GIT_TERMINAL_PROMPT": "0"},
                )
                if result.returncode == 0:
                    for f in result.stdout.strip().split("\n"):
                        if f.strip():
                            test_files.add(f.strip())
            except (subprocess.TimeoutExpired, Exception):
                continue

        return sorted(test_files)[:10]

    def generate_test_injection(self, claims: list[dict]) -> Insight | None:
        """Generate test prioritization injection from meeting claims."""
        code_areas = self.extract_code_areas(claims)
        if not code_areas:
            return None

        tests = self.find_affected_tests(code_areas)
        if not tests:
            return None

        test_list = "\n".join(f"  - {t}" for t in tests[:5])
        return Insight(
            insight_id="meeting-tests-auto",
            mode="orange_team",
            injectable_text=(
                f"[SENTINEL:MEETING_TESTS] Claims referenced code areas: "
                f"{', '.join(code_areas[:5])}\n"
                f"Run these tests to verify:\n{test_list}"
            ),
            confidence=0.65,
            status="pending",
        )
