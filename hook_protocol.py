"""Typed Hook Protocol -- mirrors CC's HookResult contract exactly.

Eliminates protocol guessing by providing typed response builders
for each hook event. Each builder enforces the CC contract:
  - additionalContext: str (injected into model context)
  - updatedInput: dict (replaces tool input before execution)
  - permissionDecision: "allow" | "deny" | "ask"
  - permissionDecisionReason: str (shown to user)

CC parses these fields from the JSON response of each hook handler.
Fields not present in the response are treated as absent (no effect).

Usage in daemon_hooks.py:
    from hook_protocol import HookResult, PermissionDecision

    # Inject context (current behavior)
    return HookResult.with_context("Already read this file").to_response()

    # Block a dangerous operation (new capability)
    return HookResult.deny("SQL injection detected").to_response()

    # Mutate tool input (new capability)
    return HookResult.with_updated_input({"file_path": safe_path}).to_response()
"""

from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel


class PermissionDecision(str, Enum):
    """CC's 3-value permission decision. Maps to hooks.rs PermissionDecision."""
    ALLOW = "allow"     # Explicitly allow (skip user permission prompt)
    DENY = "deny"       # Block tool execution with reason
    ASK = "ask"         # Force user confirmation with reason displayed


class HookEventType(str, Enum):
    """All hook events CC can fire."""
    USER_PROMPT_SUBMIT = "UserPromptSubmit"
    PRE_TOOL_USE = "PreToolUse"
    POST_TOOL_USE = "PostToolUse"
    POST_TOOL_USE_FAILURE = "PostToolUseFailure"
    STOP = "Stop"
    # Future: SessionTracer events
    TURN_STARTED = "TurnStarted"
    TURN_COMPLETED = "TurnCompleted"
    TOOL_EXECUTION_STARTED = "ToolExecutionStarted"
    TOOL_EXECUTION_FINISHED = "ToolExecutionFinished"


class HookResult(BaseModel):
    """Typed response for CC hook handlers.

    Mirrors CC's HookResult struct. All fields are optional --
    absent fields have no effect on CC's behavior.
    """
    additionalContext: str = ""
    updatedInput: Optional[dict] = None
    permissionDecision: Optional[str] = None  # "allow" | "deny" | "ask"
    permissionDecisionReason: str = ""

    # --- Builders ---

    @classmethod
    def empty(cls) -> "HookResult":
        """No intervention -- equivalent to returning {}."""
        return cls()

    @classmethod
    def with_context(cls, context: str) -> "HookResult":
        """Inject text into model context (current additionalContext behavior)."""
        return cls(additionalContext=context)

    @classmethod
    def with_updated_input(cls, new_input: dict, context: str = "") -> "HookResult":
        """Replace tool input before execution.

        Use for input sanitization (e.g., stripping XSS from Write calls).
        Optionally include additionalContext to explain the mutation.
        """
        return cls(updatedInput=new_input, additionalContext=context)

    @classmethod
    def allow(cls, context: str = "") -> "HookResult":
        """Explicitly allow tool execution (skip user permission prompt)."""
        return cls(
            permissionDecision=PermissionDecision.ALLOW.value,
            additionalContext=context,
        )

    @classmethod
    def deny(cls, reason: str, context: str = "") -> "HookResult":
        """Block tool execution with reason shown to user.

        Use for critical security findings (P0):
        - Hardcoded secrets in Write
        - SQL injection in tool input
        - Path traversal outside workspace
        """
        return cls(
            permissionDecision=PermissionDecision.DENY.value,
            permissionDecisionReason=reason,
            additionalContext=context,
        )

    @classmethod
    def ask(cls, reason: str, context: str = "") -> "HookResult":
        """Force user confirmation before tool execution.

        Use for high-confidence security findings (>=0.95):
        - Detected XSS pattern
        - Potentially dangerous shell command
        - File modification outside expected scope
        """
        return cls(
            permissionDecision=PermissionDecision.ASK.value,
            permissionDecisionReason=reason,
            additionalContext=context,
        )

    def to_response(self) -> dict:
        """Convert to HTTP response dict, omitting empty/None fields.

        CC ignores absent fields, so we only include non-default values.
        This ensures backward compatibility -- existing {} responses
        are equivalent to HookResult.empty().to_response().
        """
        d: dict = {}
        if self.additionalContext:
            d["additionalContext"] = self.additionalContext
        if self.updatedInput is not None:
            d["updatedInput"] = self.updatedInput
        if self.permissionDecision is not None:
            d["permissionDecision"] = self.permissionDecision
            if self.permissionDecisionReason:
                d["permissionDecisionReason"] = self.permissionDecisionReason
        return d


# --- Typed Tool Input Models ---

class ReadToolInput(BaseModel):
    file_path: str = ""
    offset: int = 0
    limit: int = 0

class GrepToolInput(BaseModel):
    pattern: str = ""
    path: str = "."
    output_mode: str = "files_with_matches"

class GlobToolInput(BaseModel):
    pattern: str = ""
    path: str = ""

class WriteToolInput(BaseModel):
    file_path: str = ""
    content: str = ""

class EditToolInput(BaseModel):
    file_path: str = ""
    old_string: str = ""
    new_string: str = ""

class BashToolInput(BaseModel):
    command: str = ""
    timeout: int = 120000
