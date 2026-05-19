"""Tests for the Typed Hook Protocol."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from hook_protocol import HookResult, PermissionDecision, HookEventType


def test_empty_response():
    r = HookResult.empty()
    assert r.to_response() == {}


def test_with_context():
    r = HookResult.with_context("test hint")
    d = r.to_response()
    assert d == {"additionalContext": "test hint"}


def test_deny():
    r = HookResult.deny("SQL injection detected", context="[OT] danger")
    d = r.to_response()
    assert d["permissionDecision"] == "deny"
    assert d["permissionDecisionReason"] == "SQL injection detected"
    assert d["additionalContext"] == "[OT] danger"


def test_ask():
    r = HookResult.ask("Confirm dangerous command?")
    d = r.to_response()
    assert d["permissionDecision"] == "ask"
    assert d["permissionDecisionReason"] == "Confirm dangerous command?"


def test_allow():
    r = HookResult.allow("Auto-approved")
    d = r.to_response()
    assert d["permissionDecision"] == "allow"
    assert d["additionalContext"] == "Auto-approved"


def test_with_updated_input():
    r = HookResult.with_updated_input({"file_path": "/safe/path"}, context="sanitized")
    d = r.to_response()
    assert d["updatedInput"] == {"file_path": "/safe/path"}
    assert d["additionalContext"] == "sanitized"


def test_omits_empty_fields():
    """Empty fields should not appear in response dict."""
    r = HookResult.empty()
    d = r.to_response()
    assert "additionalContext" not in d
    assert "updatedInput" not in d
    assert "permissionDecision" not in d


def test_permission_decision_enum():
    assert PermissionDecision.ALLOW.value == "allow"
    assert PermissionDecision.DENY.value == "deny"
    assert PermissionDecision.ASK.value == "ask"


def test_hook_event_types():
    assert HookEventType.PRE_TOOL_USE.value == "PreToolUse"
    assert HookEventType.POST_TOOL_USE.value == "PostToolUse"
    assert HookEventType.STOP.value == "Stop"


def test_backward_compatibility():
    """HookResult.empty().to_response() must equal {} for backward compat."""
    assert HookResult.empty().to_response() == {}
    assert HookResult.with_context("").to_response() == {}
