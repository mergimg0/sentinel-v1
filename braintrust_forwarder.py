"""Braintrust data forwarder -- fire-and-forget async spans.

Forwards 5 data streams to Braintrust for observability:
1. Thinking blocks (from transcript parsing)
2. Full prompt text (not truncated)
3. GRPO optimization data (weights, evaluator, gap)
4. Correction/adoption signals (ground truth for Loop 4)
5. File diffs (Edit/Write tool output)

Uses circuit breaker pattern: 3 consecutive failures → disable for 5 minutes.
No-op when BRAINTRUST_API_KEY is not set.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger("sentinel")

BRAINTRUST_API_URL = "https://api.braintrust.dev/v1/project_logs/09da32a6-3f46-4ce3-8b31-8f0bdcfedc85/insert"


class CircuitBreaker:
    """Lightweight circuit breaker for async HTTP calls."""

    def __init__(self, max_failures: int = 3, reset_timeout: float = 300.0):
        self.max_failures = max_failures
        self.reset_timeout = reset_timeout
        self.failure_count = 0
        self.last_failure_time: float = 0.0
        self.state = "closed"  # closed | open

    def allow(self) -> bool:
        if self.state == "closed":
            return True
        # Check if reset timeout has elapsed
        if time.time() - self.last_failure_time > self.reset_timeout:
            self.state = "closed"
            self.failure_count = 0
            return True
        return False

    def record_success(self) -> None:
        self.failure_count = 0
        self.state = "closed"

    def record_failure(self) -> None:
        self.failure_count += 1
        self.last_failure_time = time.time()
        if self.failure_count >= self.max_failures:
            self.state = "open"
            logger.warning(
                f"Braintrust circuit breaker OPEN after {self.failure_count} failures. "
                f"Will retry in {self.reset_timeout}s."
            )


class BraintrustForwarder:
    """Fire-and-forget forwarder for Braintrust observability spans.

    No-op when BRAINTRUST_API_KEY is not set. All forward() calls are
    best-effort — failures are logged but never propagate to callers.
    """

    def __init__(self, api_key: str = "", project: str = ""):
        self.api_key = api_key or os.environ.get("BRAINTRUST_API_KEY", "")
        self.project = project
        self.circuit_breaker = CircuitBreaker(max_failures=3, reset_timeout=300.0)
        self._client = None  # lazy-init httpx client

    @property
    def available(self) -> bool:
        return bool(self.api_key) and self.circuit_breaker.allow()

    async def _get_client(self):
        if self._client is None:
            try:
                import httpx
                self._client = httpx.AsyncClient(timeout=5.0)
            except ImportError:
                return None
        return self._client

    async def forward(
        self,
        span_type: str,
        data: dict,
        session_id: str = "",
        project_id: str = "",
    ) -> None:
        """Forward a span to Braintrust. Best-effort, never raises."""
        if not self.api_key or not self.circuit_breaker.allow():
            return

        client = await self._get_client()
        if client is None:
            return

        span = {
            "id": f"sentinel-{span_type}-{int(time.time() * 1000)}",
            "input": {"span_type": span_type, **data},
            "metadata": {
                "source": "sentinel",
                "span_type": span_type,
                "session_id": session_id,
                "project_id": project_id or self.project,
                "ts": datetime.now(timezone.utc).isoformat(),
            },
        }

        try:
            resp = await client.post(
                BRAINTRUST_API_URL,
                json={"events": [span]},
                headers={"Authorization": f"Bearer {self.api_key}"},
            )
            if resp.status_code < 300:
                self.circuit_breaker.record_success()
            else:
                self.circuit_breaker.record_failure()
                logger.debug(f"Braintrust forward failed: {resp.status_code}")
        except Exception as e:
            self.circuit_breaker.record_failure()
            logger.debug(f"Braintrust forward error: {e}")

    async def forward_thinking(
        self, thinking_text: str, turn: int = 0,
        session_id: str = "", project_id: str = "",
    ) -> None:
        """Stream 1: Thinking blocks from transcript."""
        if not thinking_text:
            return
        import config as _cfg
        limit = getattr(_cfg, "THINKING_BRAINTRUST_PREVIEW_LIMIT", 0)
        preview = thinking_text[:limit] if limit else thinking_text
        await self.forward("thinking", {
            "full_length": len(thinking_text),
            "thinking_preview": preview,
            "preview": preview,  # backwards compat alias
            "turn": turn,
        }, session_id=session_id, project_id=project_id)

    async def forward_prompt(
        self, prompt: str, turn: int = 0, session_id: str = "", project_id: str = ""
    ) -> None:
        """Stream 2: Full prompt text (up to 2000 chars)."""
        await self.forward("prompt", {
            "text": prompt[:2000],
            "length": len(prompt),
            "turn": turn,
        }, session_id=session_id, project_id=project_id)

    async def forward_grpo(
        self, mode: str, weights: dict, evaluator: float,
        convergence_gap: float, weights_changed: bool, iteration: int,
        session_id: str = "", project_id: str = "",
    ) -> None:
        """Stream 3: GRPO optimization data."""
        await self.forward("grpo", {
            "mode": mode,
            "weights": weights,
            "evaluator": evaluator,
            "convergence_gap": convergence_gap,
            "weights_changed": weights_changed,
            "iteration": iteration,
        }, session_id=session_id, project_id=project_id)

    async def forward_scoring(
        self, turn: int, response_quality: float, user_correction: bool,
        task_completed: bool, adopted: list, dismissed: list,
        session_id: str = "", project_id: str = "",
    ) -> None:
        """Stream 4: Correction/adoption signals (Loop 4 closure)."""
        await self.forward("scoring", {
            "turn": turn,
            "response_quality": response_quality,
            "user_correction": user_correction,
            "task_completed": task_completed,
            "adopted_count": len(adopted),
            "dismissed_count": len(dismissed),
            "has_explicit": any(a.get("explicit") for a in adopted) or any(d.get("explicit") for d in dismissed),
        }, session_id=session_id, project_id=project_id)

    async def forward_diff(
        self, file_path: str, tool_input: dict,
        session_id: str = "", project_id: str = "",
    ) -> None:
        """Stream 5: File diffs from Edit/Write tools."""
        await self.forward("diff", {
            "file": file_path,
            "old_string": str(tool_input.get("old_string", ""))[:1000],
            "new_string": str(tool_input.get("new_string", ""))[:1000],
        }, session_id=session_id, project_id=project_id)

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None
