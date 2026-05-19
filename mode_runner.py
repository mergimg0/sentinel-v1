"""Run mode terminal analysis as autonomous Claude CLI workers.

Instead of requiring 6 separate Claude sessions for 6 modes, this
component spawns short-lived Claude workers with mode-specific analysis
prompts. Each worker:
  1. Reads its event queue from the daemon
  2. Reads other modes' recent context library entries (cross-mode)
  3. Analyzes events against its GRPO-tuned weights
  4. Produces insights and injects them via the daemon API
  5. Writes validated findings to its context library
"""

from __future__ import annotations

import json
import logging
import subprocess
import urllib.request
from pathlib import Path

import config

logger = logging.getLogger("sentinel.mode_runner")


class ModeRunner:
    def __init__(self, project_path: str):
        self.project_path = project_path
        self.pid = config.project_id(project_path)

    async def run_mode_analysis(self, mode: str, perception: dict,
                                timeout: int = 600) -> dict:
        """Run a single mode's analysis as a Claude CLI worker."""
        prompt = self._build_mode_prompt(mode, perception)
        effective_timeout = timeout if timeout > 0 else None
        result = subprocess.run(
            [config.CLAUDE_CLI, *config.CLAUDE_PRINT_FLAGS, prompt],
            cwd=self.project_path,
            capture_output=True, text=True,
            timeout=effective_timeout,
        )
        return {
            "mode": mode,
            "exit_code": result.returncode,
            "output_length": len(result.stdout),
        }

    def _build_mode_prompt(self, mode: str, perception: dict) -> str:
        """Build the analysis prompt for a specific mode."""
        events = self._api_consume(mode, n=50)
        weights = self._api_get_grpo(mode)
        cross_mode_context = self._get_cross_mode_context(mode)

        return f"""You are the {mode} analysis engine for project {self.pid}.

## YOUR ROLE

{self._mode_role_description(mode)}

## CURRENT GRPO WEIGHTS

{json.dumps(weights.get('weights', {}), indent=2)}

These weights tell you what the system has learned to prioritize.
Higher weight = more important to analyze for.

## EVENTS TO ANALYZE ({len(events)} events)

{self._format_events(events)}

## CROSS-MODE CONTEXT (what other modes recently found)

{cross_mode_context}

## YOUR TASK

1. Analyze the events above using your GRPO weights as priority guidance
2. Identify patterns, issues, or opportunities within your domain
3. For each finding, output a JSON block:

```json
{{
  "insight_id": "{mode}-auto-{{short_description}}",
  "confidence": 0.0-1.0,
  "injectable_text": "[SENTINEL:{mode.upper()}] Your finding here with file:line citations",
  "category": "{{weight_category_from_grpo_weights}}",
  "files": ["list of files referenced"]
}}
```

## CITATION RULES (MANDATORY)

- Every file reference MUST include line numbers: `file.py:42`
- Every code claim MUST be verified by reading the file first
- DO NOT claim something exists without reading the file
- DO NOT claim something doesn't exist without searching for it
- If you cannot verify a claim, set confidence below 0.5

## CROSS-MODE PROTOCOL

- If another mode already flagged the same issue, DO NOT duplicate it
- If another mode's finding is relevant to your analysis, reference it
- If you disagree with another mode's finding, produce a counter-insight with evidence

## OUTPUT FORMAT

Output ONLY the JSON insights, one per line. No explanatory text.
If you have no findings, output: {{"insight_id": "none", "confidence": 0}}
"""

    def _get_cross_mode_context(self, current_mode: str) -> str:
        """Read other modes' context libraries for cross-mode learning."""
        context_parts: list[str] = []
        for other_mode in config.MODES:
            if other_mode == current_mode:
                continue
            try:
                lib = self._api_get(f"/context_library/{other_mode}?project={self.pid}")
                entries = lib.get("entries", [])
                if entries:
                    recent = entries[-3:]  # Last 3 entries from each mode
                    for e in recent:
                        context_parts.append(
                            f"[{other_mode}] (conf={e.get('confidence', 0):.2f}): "
                            f"{e.get('content', '')[:200]}"
                        )
            except Exception:
                pass

        if not context_parts:
            return "(no cross-mode context available)"
        return "\n".join(context_parts)

    def _mode_role_description(self, mode: str) -> str:
        ROLES = {
            "prompt_forge": (
                "Analyze prompt quality, specificity, and constraint coverage. "
                "Flag vague instructions, missing context, and anti-patterns in "
                "how the working session communicates with Claude."
            ),
            "orange_team": (
                "Adversarial security and correctness analysis. Find edge cases, "
                "security vulnerabilities, intent drift, pattern violations, and "
                "error handling gaps. You are the red team."
            ),
            "insight_miner": (
                "Extract decisions, solutions, failures, and patterns from session "
                "events. Focus on thinking blocks for highest-value signal. "
                "Surface rejected alternatives and uncertainty patterns."
            ),
            "idea_reactor": (
                "Generate novel improvement ideas. When you detect stuck patterns, "
                "loops, or repeated corrections, propose creative alternatives. "
                "Your ideas should be actionable and specific."
            ),
            "arch_sentinel": (
                "Architecture critic. Detect pattern violations, circular dependencies, "
                "large modules (>500 lines), import hygiene issues, API inconsistency, "
                "and spec drift. Reference CLAUDE.md and design specs."
            ),
            "token_economist": (
                "Token efficiency analyst. Detect wasteful patterns: redundant file reads, "
                "large file re-reads, verbose tool output, unnecessary MCPs, and "
                "search patterns that could use cheaper tools."
            ),
        }
        return ROLES.get(mode, "Analyze events and produce insights.")

    def _format_events(self, events: list[dict]) -> str:
        """Format events into a readable string for the prompt."""
        if not events:
            return "(no events to analyze)"
        lines: list[str] = []
        for e in events[-30:]:  # Last 30 events to stay within prompt limits
            etype = e.get("type", e.get("event_type", "unknown"))
            ts = e.get("ts", "")[:19]
            payload = e.get("payload", e)
            summary = ""
            if etype == "user_prompt":
                summary = payload.get("prompt_preview", payload.get("prompt", ""))[:100]
            elif etype == "post_tool":
                summary = f"{payload.get('tool_name', '')} {payload.get('file', '')}".strip()
            elif etype == "scoring":
                summary = f"quality={payload.get('response_quality', '?')} correction={payload.get('user_correction', False)}"
            elif etype == "stop":
                summary = f"thinking={'yes' if payload.get('thinking_preview') else 'no'}"
            else:
                summary = json.dumps(payload)[:100]
            lines.append(f"[{ts}] {etype}: {summary}")
        return "\n".join(lines)

    def _api_consume(self, mode: str, n: int = 50) -> list[dict]:
        """POST to /consume/{mode} to get events for analysis."""
        try:
            data = json.dumps({"n": n}).encode()
            req = urllib.request.Request(
                f"http://127.0.0.1:{config.DAEMON_PORT}/consume/{mode}?project={self.pid}&n={n}",
                data=data,
                headers={
                    "Authorization": f"Bearer {self._read_token()}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            resp = urllib.request.urlopen(req, timeout=10)
            return json.loads(resp.read()).get("events", [])
        except Exception:
            return []

    def _api_get_grpo(self, mode: str) -> dict:
        """GET GRPO weights for a mode."""
        return self._api_get(f"/grpo/{mode}?project={self.pid}")

    def _api_get(self, path: str) -> dict:
        """GET request to daemon API with Bearer token."""
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{config.DAEMON_PORT}{path}",
                headers={"Authorization": f"Bearer {self._read_token()}"},
            )
            resp = urllib.request.urlopen(req, timeout=10)
            return json.loads(resp.read())
        except Exception:
            return {}

    def _read_token(self) -> str:
        """Read daemon auth token."""
        token_path = config.STATE_DIR / "daemon-token"
        if token_path.exists():
            return token_path.read_text().strip()
        return ""
