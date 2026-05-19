# BLOCK C: Complete Phase 1 — Three Remaining Items

**Prerequisite:** Block A delivery VERIFIED (A1 passes ✓)
**Scope:** 2 new Python files + extend 2 existing files + add 3 test files + wire into daemon
**Parallel:** Can run simultaneously with Block B (no file overlap except daemon.py — Block B doesn't touch daemon.py)
**Risk:** LOW — new code, no modifications to delivery pipeline

---

## OBJECTIVE

Implement the 3 remaining Phase 1 (Auto-Routing) items:
1. **C1:** Complexity-aware injection confidence (Task 1.5) — `heuristics.py`
2. **C2:** Insight Miner extraction heuristics — `extraction.py` (NEW)
3. **C3:** Arch Sentinel daemon-side heuristics — `arch_sentinel_heuristics.py` (NEW)

## CURRENT STATE (verified 2026-03-31)

- All daemon code at `~/.claude/sentinel/*.py` — flat directory, NOT `daemon/`
- `heuristics.py` EXISTS with `analyze_prompt()`, `AutoInjectResult`, ~100 lines
- `scoring.py` EXISTS with `correction_severity()`, re-send detection
- `extraction.py` DOES NOT EXIST
- `arch_sentinel_heuristics.py` DOES NOT EXIST
- `daemon.py` line 393: post_tool handler, line 414: OT analysis reads file content
- `state.py` line 23: `_recent_tools` list, line 100: capped at 30
- Tests at `~/.claude/sentinel/tests/`
- Import pattern: `import config`, `from models import Interaction`
- GRPO project convergence_gap: 0.4308 (improving from 0.99 but not yet stable)

---

## STEP C1 — Complexity-aware injection confidence

**File:** `~/.claude/sentinel/heuristics.py` (EXTEND — do NOT create new file)

### What to add

Append these two functions AFTER the existing `analyze_prompt()` function:

```python
def classify_complexity(prompt: str, recent_files: list[str]) -> str:
    """Classify prompt complexity: mvp, mid, or complex."""
    token_count = len(prompt.split())
    file_count = len(set(recent_files))
    uncertainty = bool(re.search(
        r"\b(?:maybe|should I|which approach|not sure|thoughts on)\b",
        prompt, re.IGNORECASE,
    ))
    if uncertainty or file_count >= 3 or token_count > 200:
        return "complex"
    if file_count >= 2 or token_count > 50:
        return "mid"
    return "mvp"


_COMPLEXITY_MULTIPLIER = {"mvp": 1.1, "mid": 1.0, "complex": 0.8}


def modulate_confidence(base: float, complexity: str) -> float:
    """Apply complexity-based confidence scaling."""
    return min(0.99, base * _COMPLEXITY_MULTIPLIER.get(complexity, 1.0))
```

### GATING — do NOT wire into daemon yet

The GRPO orbit was bimodal (0.009 vs 0.676) at the global level. Project-level convergence_gap is now 0.4308 — improving but not stable. Confidence modulation interacts with GRPO scoring. Wire it in when convergence_gap < 0.3.

In `daemon.py`, at the `/inject` endpoint (find `target_state.queue_injection(insight)` around line 548), add a COMMENTED-OUT block:

```python
        # --- C1 GATED: Activate when GRPO convergence_gap < 0.3 ---
        # from heuristics import classify_complexity, modulate_confidence
        # complexity = classify_complexity(req.injectable_text, [])
        # insight.confidence = modulate_confidence(insight.confidence, complexity)
```

### Tests

Add to `~/.claude/sentinel/tests/test_heuristics.py`:

```python
class TestComplexityClassifier:
    def test_classify_mvp(self):
        assert classify_complexity("fix bug", []) == "mvp"
        assert classify_complexity("fix bug", ["file.py"]) == "mvp"

    def test_classify_mid(self):
        assert classify_complexity("add the endpoint and update tests", ["api.py", "test_api.py"]) == "mid"

    def test_classify_complex_by_uncertainty(self):
        assert classify_complexity("should I refactor the auth module?", []) == "complex"
        assert classify_complexity("which approach is better for the DB layer?", []) == "complex"

    def test_classify_complex_by_file_count(self):
        assert classify_complexity("update all configs", ["a.py", "b.py", "c.py"]) == "complex"

    def test_classify_complex_by_token_count(self):
        long_prompt = " ".join(["word"] * 201)
        assert classify_complexity(long_prompt, []) == "complex"

    def test_modulate_mvp_boosts(self):
        assert modulate_confidence(0.80, "mvp") == pytest.approx(0.88)

    def test_modulate_complex_suppresses(self):
        assert modulate_confidence(0.90, "complex") == pytest.approx(0.72)

    def test_modulate_caps_at_099(self):
        assert modulate_confidence(0.95, "mvp") == 0.99  # 0.95 * 1.1 = 1.045 -> capped

    def test_modulate_mid_unchanged(self):
        assert modulate_confidence(0.85, "mid") == pytest.approx(0.85)
```

Import at top of test file: `from heuristics import classify_complexity, modulate_confidence`

---

## STEP C2 — Build extraction.py (Insight Miner heuristics)

**File:** `~/.claude/sentinel/extraction.py` (NEW file)

### Full implementation

```python
"""Insight Miner daemon-side heuristics.

Detect patterns in event streams that indicate session quality issues.
Each detector runs on the full event list and returns an ExtractionResult
or None. All detectors must execute in <50ms.
"""

from __future__ import annotations

from collections import Counter
from typing import Optional, NamedTuple


class ExtractionResult(NamedTuple):
    pattern: str
    confidence: float
    injectable_text: str


def detect_hot_path(events: list[dict]) -> Optional[ExtractionResult]:
    """Same file in Read/Edit 3+ times in last 20 events."""
    recent = events[-20:]
    files = [
        e["payload"]["file"]
        for e in recent
        if e.get("event_type") == "post_tool"
        and e.get("payload", {}).get("file")
    ]
    counts = Counter(files)
    for path, n in counts.most_common(1):
        if n >= 3:
            return ExtractionResult(
                "hot_path",
                0.85,
                f"[SENTINEL:INSIGHT_MINER] {path} read/edited {n} times "
                f"in last 20 events — consider extracting needed section",
            )
    return None


def detect_session_continuity(events: list[dict]) -> Optional[ExtractionResult]:
    """User correction followed by near-identical next prompt."""
    from scoring import correction_severity

    prompts = [e for e in events if e.get("event_type") == "user_prompt"]
    if len(prompts) < 2:
        return None
    last = prompts[-1].get("payload", {}).get("prompt", "")
    prev = prompts[-2].get("payload", {}).get("prompt", "")
    if correction_severity(prev) < 0.5:
        return None
    last_tokens = set(last.lower().split())
    prev_tokens = set(prev.lower().split())
    if not last_tokens:
        return None
    overlap = len(last_tokens & prev_tokens) / len(last_tokens)
    if overlap > 0.6:
        return ExtractionResult(
            "session_continuity",
            0.80,
            "[SENTINEL:INSIGHT_MINER] Repeated correction pattern — "
            "working Claude may be missing context from earlier turns",
        )
    return None


def detect_commit_checkpoint(events: list[dict]) -> Optional[ExtractionResult]:
    """5+ Edit/Write events to same file without intervening git commit.

    Uses pre_tool events for commit detection because post_tool events store
    tool_output_summary (stdout like "1 file changed"), NOT the command text.
    pre_tool events store tool_input which contains the actual bash command.
    """
    edits: Counter[str] = Counter()
    for e in events:
        event_type = e.get("event_type", "")
        payload = e.get("payload", {})

        if event_type == "post_tool":
            tool = payload.get("tool_name", "")
            if tool in ("Edit", "Write") and payload.get("file"):
                edits[payload["file"]] += 1

        elif event_type == "pre_tool":
            tool = payload.get("tool_name", "")
            tool_input = payload.get("tool_input", {})
            command = tool_input.get("command", "") if isinstance(tool_input, dict) else ""
            if tool == "Bash" and "git commit" in command:
                edits.clear()

    for path, n in edits.most_common(1):
        if n >= 5:
            return ExtractionResult(
                "commit_checkpoint",
                0.82,
                f"[SENTINEL:INSIGHT_MINER] {path} has {n} uncommitted edits "
                f"— suggest checkpoint commit",
            )
    return None


def run_all(events: list[dict]) -> list[ExtractionResult]:
    """Run all extractors, return non-None results."""
    detectors = [detect_hot_path, detect_session_continuity, detect_commit_checkpoint]
    return [r for d in detectors if (r := d(events)) is not None]
```

### Tests

Create `~/.claude/sentinel/tests/test_extraction.py`:

```python
"""Tests for extraction.py — Insight Miner daemon-side heuristics."""

import pytest
from extraction import (
    detect_hot_path,
    detect_session_continuity,
    detect_commit_checkpoint,
    run_all,
)


def _post_tool(file: str, tool: str = "Read") -> dict:
    return {"event_type": "post_tool", "payload": {"tool_name": tool, "file": file}}


def _pre_tool_bash(command: str) -> dict:
    return {"event_type": "pre_tool", "payload": {"tool_name": "Bash", "tool_input": {"command": command}}}


def _user_prompt(text: str) -> dict:
    return {"event_type": "user_prompt", "payload": {"prompt": text}}


class TestHotPath:
    def test_triggers_at_3(self):
        events = [_post_tool("a.py")] * 3
        result = detect_hot_path(events)
        assert result is not None
        assert result.pattern == "hot_path"
        assert "a.py" in result.injectable_text
        assert "3 times" in result.injectable_text

    def test_no_trigger_at_2(self):
        events = [_post_tool("a.py")] * 2
        assert detect_hot_path(events) is None

    def test_only_last_20(self):
        old = [_post_tool("old.py")] * 5
        recent = [_post_tool("new.py")] * 18
        events = old + recent
        result = detect_hot_path(events)
        assert result is not None
        assert "new.py" in result.injectable_text


class TestSessionContinuity:
    def test_detects_correction_repeat(self):
        events = [
            _user_prompt("no, that's not what I meant"),
            _user_prompt("that's not what I meant, fix the auth bug"),
        ]
        result = detect_session_continuity(events)
        assert result is not None
        assert result.pattern == "session_continuity"

    def test_no_trigger_without_correction(self):
        events = [
            _user_prompt("fix the auth bug"),
            _user_prompt("now add tests for auth"),
        ]
        assert detect_session_continuity(events) is None

    def test_no_trigger_with_different_follow_up(self):
        events = [
            _user_prompt("wrong, revert that change"),
            _user_prompt("completely different topic about databases"),
        ]
        result = detect_session_continuity(events)
        # Low overlap -> no trigger
        assert result is None


class TestCommitCheckpoint:
    def test_triggers_at_5_edits(self):
        events = [_post_tool("handler.py", "Edit")] * 5
        result = detect_commit_checkpoint(events)
        assert result is not None
        assert "5 uncommitted" in result.injectable_text

    def test_no_trigger_at_4(self):
        events = [_post_tool("handler.py", "Edit")] * 4
        assert detect_commit_checkpoint(events) is None

    def test_clears_on_commit(self):
        events = [
            _post_tool("handler.py", "Edit"),
            _post_tool("handler.py", "Edit"),
            _post_tool("handler.py", "Edit"),
            _pre_tool_bash("git commit -m 'checkpoint'"),
            _post_tool("handler.py", "Edit"),
            _post_tool("handler.py", "Edit"),
        ]
        assert detect_commit_checkpoint(events) is None  # only 2 after commit

    def test_uses_pre_tool_not_post_tool_for_commit(self):
        """Ensures we check pre_tool (command text) not post_tool (stdout)."""
        events = [_post_tool("handler.py", "Edit")] * 6
        # Add a post_tool Bash that happens to mention commit in output — should NOT clear
        events.append({"event_type": "post_tool", "payload": {
            "tool_name": "Bash", "file": "", "tool_output_summary": "1 file changed (git commit)"
        }})
        result = detect_commit_checkpoint(events)
        assert result is not None  # post_tool doesn't clear, so 6 edits remain


class TestRunAll:
    def test_returns_multiple(self):
        events = (
            [_post_tool("a.py", "Read")] * 4
            + [_post_tool("b.py", "Edit")] * 6
        )
        results = run_all(events)
        patterns = {r.pattern for r in results}
        assert "hot_path" in patterns
        assert "commit_checkpoint" in patterns
```

### Wire into daemon.py

This is **deferred until after C3** — both C2 and C3 will be wired together in a single daemon.py edit to avoid merge conflicts. See the wiring section after C3.

---

## STEP C3 — Build arch_sentinel_heuristics.py

**File:** `~/.claude/sentinel/arch_sentinel_heuristics.py` (NEW file)

### Full implementation

```python
"""Arch Sentinel daemon-side heuristics.

Detect architectural issues in edited files: large modules, circular imports.
Uses an LRU file content cache populated from Edit/Write events — no direct
filesystem access. Advisory-level confidence (0.65-0.70).
"""

from __future__ import annotations

import re
from typing import Optional, NamedTuple


class ArchResult(NamedTuple):
    pattern: str
    confidence: float
    injectable_text: str


_GENERATED_PATTERNS = re.compile(
    r"node_modules/|dist/|\.min\.|__pycache__/|\.pyc$|vendor/|build/"
)

_IMPORT_RE = re.compile(
    r"^\s*(?:import\s+[\w.]+|from\s+\.{0,3}([\w.]+)\s+import)", re.MULTILINE
)


def detect_large_module(file_path: str, line_count: int) -> Optional[ArchResult]:
    """Flag files >500 lines, skip generated/vendored paths."""
    if _GENERATED_PATTERNS.search(file_path):
        return None
    if line_count > 500:
        return ArchResult(
            "large_module",
            0.65,
            f"[SENTINEL:ARCH_SENTINEL] {file_path} is {line_count} lines "
            f"— consider splitting into submodules",
        )
    return None


def detect_circular_import(
    edited_file: str,
    edited_content: str,
    recent_file_cache: dict[str, str],
) -> Optional[ArchResult]:
    """Bidirectional import check using event-cache, no filesystem access.

    recent_file_cache: {file_path: content} from recent Edit/Write events.
    Only checks files already in the cache — returns None if the imported
    module hasn't been touched this session (by design).
    """
    from pathlib import Path

    imports_in_edited = set()
    for m in _IMPORT_RE.finditer(edited_content):
        mod = m.group(1) or m.group(0).split()[-1]
        imports_in_edited.add(mod.split(".")[0])

    edited_module = Path(edited_file).stem

    for imported_mod in imports_in_edited:
        for cached_path, cached_content in recent_file_cache.items():
            cached_stem = Path(cached_path).stem
            if cached_stem != imported_mod:
                continue
            if re.search(
                rf"\bimport\b.*\b{re.escape(edited_module)}\b",
                cached_content,
            ):
                return ArchResult(
                    "circular_import",
                    0.70,
                    f"[SENTINEL:ARCH_SENTINEL] Potential circular import: "
                    f"{edited_file} <-> {cached_path}",
                )
    return None
```

### Add LRU file cache to state.py

**File:** `~/.claude/sentinel/state.py`

Add these to the `SentinelState.__init__()` method (after the existing `_recent_tools` init around line 23):

```python
        self._file_content_cache: dict[str, str] = {}
        self._file_cache_order: list[str] = []  # LRU tracking
```

Add these methods to `SentinelState` (after the existing `read_context()` method):

```python
    @property
    def file_content_cache(self) -> dict[str, str]:
        """Defensive copy of file content cache."""
        return dict(self._file_content_cache)

    def update_file_cache(self, path: str, content: str) -> None:
        """Update cache with LRU eviction. Promotes on re-update."""
        if path in self._file_content_cache:
            self._file_cache_order.remove(path)
        self._file_content_cache[path] = content
        self._file_cache_order.append(path)
        while len(self._file_cache_order) > 20:
            evict = self._file_cache_order.pop(0)
            self._file_content_cache.pop(evict, None)
```

### Tests for arch_sentinel

Create `~/.claude/sentinel/tests/test_arch_sentinel.py`:

```python
"""Tests for arch_sentinel_heuristics.py."""

import pytest
from arch_sentinel_heuristics import detect_large_module, detect_circular_import


class TestLargeModule:
    def test_triggers_at_501(self):
        result = detect_large_module("src/big.py", 501)
        assert result is not None
        assert result.pattern == "large_module"
        assert "501 lines" in result.injectable_text

    def test_no_trigger_at_500(self):
        assert detect_large_module("src/ok.py", 500) is None

    def test_skips_node_modules(self):
        assert detect_large_module("node_modules/pkg/index.js", 1000) is None

    def test_skips_pycache(self):
        assert detect_large_module("__pycache__/mod.cpython-311.pyc", 600) is None

    def test_skips_dist(self):
        assert detect_large_module("dist/bundle.min.js", 2000) is None

    def test_skips_vendor(self):
        assert detect_large_module("vendor/lib/utils.go", 800) is None


class TestCircularImport:
    def test_detected_from_cache(self):
        cache = {"src/utils.py": "import main\nfrom main import App\n"}
        result = detect_circular_import(
            "src/main.py",
            "from utils import helper\n",
            cache,
        )
        assert result is not None
        assert result.pattern == "circular_import"
        assert "main.py" in result.injectable_text
        assert "utils.py" in result.injectable_text

    def test_no_match_when_not_in_cache(self):
        result = detect_circular_import(
            "src/main.py",
            "from utils import helper\n",
            {},  # empty cache
        )
        assert result is None

    def test_detects_relative_import(self):
        cache = {"src/utils.py": "from .main import App\n"}
        result = detect_circular_import(
            "src/main.py",
            "from .utils import helper\n",
            cache,
        )
        assert result is not None

    def test_no_false_positive_on_unrelated(self):
        cache = {"src/db.py": "import sqlalchemy\n"}
        result = detect_circular_import(
            "src/main.py",
            "from db import connect\n",
            cache,
        )
        assert result is None  # db.py doesn't import main
```

### Tests for state.py file cache

Add to `~/.claude/sentinel/tests/test_state.py`:

```python
class TestFileContentCache:
    def test_update_and_read(self, state):
        state.update_file_cache("a.py", "content_a")
        assert state.file_content_cache == {"a.py": "content_a"}

    def test_promotes_on_reupdate(self, state):
        state.update_file_cache("a.py", "v1")
        state.update_file_cache("b.py", "v1")
        state.update_file_cache("a.py", "v2")  # promote a.py to end
        assert state._file_cache_order == ["b.py", "a.py"]

    def test_evicts_at_21(self, state):
        for i in range(21):
            state.update_file_cache(f"file{i}.py", f"content{i}")
        assert len(state._file_content_cache) == 20
        assert "file0.py" not in state._file_content_cache  # first was evicted
        assert "file20.py" in state._file_content_cache

    def test_defensive_copy(self, state):
        state.update_file_cache("a.py", "original")
        copy = state.file_content_cache
        copy["a.py"] = "modified"
        assert state._file_content_cache["a.py"] == "original"  # not affected
```

If `test_state.py` uses a fixture for `state`, use the same fixture. If not, create one:
```python
@pytest.fixture
def state(tmp_path):
    from state import SentinelState
    return SentinelState(tmp_path)
```

---

## STEP C4 — Wire C2 and C3 into daemon.py post_tool handler

**File:** `~/.claude/sentinel/daemon.py`

### Locate the wiring point

Find the `if not from_mode:` block inside `hook_post_tool()` (around lines 412-464). It currently has:
1. Orange Team block: `if req.tool_name in ("Edit", "Write") and file_path:` (lines 415-441)
2. Token Economist block: `if req.tool_name == "Read":` (lines 443-462)

### Refactor: hoist the file read to share between OT and Arch Sentinel

The OT block reads `content = Path(file_path).read_text()` at line 417. The Arch Sentinel also needs this content. Instead of reading twice, hoist it:

Change the Edit/Write block from:
```python
            if req.tool_name in ("Edit", "Write") and file_path:
                try:
                    content = Path(file_path).read_text()
                except Exception:
                    content = ""
                if content:
                    ot_weights = state.load_sos("orange_team").weights
                    ot_result = analyze_code_change(file_path, content, ot_weights)
                    # ... OT injection code ...
```

To:
```python
            if req.tool_name in ("Edit", "Write") and file_path:
                try:
                    content = Path(file_path).read_text()
                except Exception:
                    content = ""

                # Orange Team: vulnerability analysis
                if content:
                    ot_weights = state.load_sos("orange_team").weights
                    ot_result = analyze_code_change(file_path, content, ot_weights)
                    # ... existing OT injection code unchanged ...

                # Arch Sentinel: structural analysis + file cache
                if content:
                    state.update_file_cache(file_path, content)
                    from arch_sentinel_heuristics import detect_large_module, detect_circular_import
                    line_count = content.count("\n") + 1
                    large = detect_large_module(file_path, line_count)
                    if large:
                        arch_insight = Insight(
                            insight_id=f"as-auto-large-{state._turn_count}",
                            mode="arch_sentinel",
                            injectable_text=large.injectable_text,
                            confidence=large.confidence,
                            status="approved",
                        )
                        state.queue_injection(arch_insight)
                    circ = detect_circular_import(file_path, content, state.file_content_cache)
                    if circ:
                        circ_insight = Insight(
                            insight_id=f"as-auto-circ-{state._turn_count}",
                            mode="arch_sentinel",
                            injectable_text=circ.injectable_text,
                            confidence=circ.confidence,
                            status="approved",
                        )
                        state.queue_injection(circ_insight)
```

### Add C2 (extraction) wiring — AFTER the Token Economist block

After the Token Economist `if req.tool_name == "Read":` block (around line 462), add as a new sibling block inside `if not from_mode:`:

```python
            # Insight Miner: extraction heuristics (runs on all event types)
            from extraction import run_all as run_extraction
            # Read recent events from mode queue for pattern detection
            try:
                events_file = state.state_dir / "modes" / "insight_miner" / "events.jsonl"
                if events_file.exists():
                    recent_lines = events_file.read_text().strip().split("\n")[-30:]
                    recent_events = [json.loads(line) for line in recent_lines if line.strip()]
                    extraction_results = run_extraction(recent_events)
                    for r in extraction_results:
                        ext_insight = Insight(
                            insight_id=f"im-auto-{r.pattern}-{state._turn_count}",
                            mode="insight_miner",
                            injectable_text=r.injectable_text,
                            confidence=r.confidence,
                            status="approved",
                        )
                        state.queue_injection(ext_insight)
            except Exception:
                pass  # extraction is best-effort, never crash the handler
```

---

## STEP C5 — Run all tests

```bash
cd ~/.claude/sentinel && python -m pytest tests/ -v
```

ALL tests must pass — existing and new. If any existing test breaks, fix it before proceeding.

---

## STEP C6 — Restart daemon and verify

```bash
kill $(cat ~/.claude/state/sentinel/daemon-9100.pid)
cd ~/.claude/sentinel && SENTINEL_PORT=9100 python3 daemon.py > ~/.claude/state/sentinel/daemon-9100.log 2>&1 &
sleep 2 && curl -s http://127.0.0.1:9100/health | python3 -m json.tool
```

### Integration smoke test

Simulate a post_tool Edit event for a large file:
```bash
curl -s -X POST http://127.0.0.1:9100/hook/post_tool \
  -H "Content-Type: application/json" \
  -d '{"tool_name":"Edit","tool_input":{"file_path":"/tmp/test_large_file.py"},"tool_output_summary":"Edited","session_id":"c3-test","cwd":"/Users/mghome/projects/proofforge"}'
```

Then check if an arch_sentinel injection was queued (only if /tmp/test_large_file.py exists and is >500 lines — create a test file if needed):
```bash
python3 -c "open('/tmp/test_large_file.py','w').write('\n'.join([f'line_{i} = {i}' for i in range(600)]))"
```

---

## SUCCESS CRITERIA

- [ ] `classify_complexity` returns mvp/mid/complex correctly
- [ ] `modulate_confidence` caps at 0.99 and suppresses complex
- [ ] C1 is NOT wired into /inject (gated comment block present, not active)
- [ ] `extraction.py` created at `~/.claude/sentinel/extraction.py`
- [ ] `detect_hot_path` triggers at 3+ reads of same file
- [ ] `detect_session_continuity` uses `scoring.correction_severity()` (not substring)
- [ ] `detect_commit_checkpoint` checks `pre_tool` events for bash command text
- [ ] `arch_sentinel_heuristics.py` created at `~/.claude/sentinel/arch_sentinel_heuristics.py`
- [ ] `detect_large_module` triggers at >500 lines, skips generated paths
- [ ] `detect_circular_import` uses LRU cache, no filesystem reads
- [ ] `state.py` has `update_file_cache()` with LRU promotion
- [ ] `file_content_cache` evicts oldest by access order at >20 entries
- [ ] OT content read hoisted to share with arch_sentinel (no double read)
- [ ] Extraction wired into daemon post_tool as sibling block
- [ ] All new code has tests (>= 2 per detector + cache tests)
- [ ] ALL tests pass: `cd ~/.claude/sentinel && python -m pytest tests/ -v`
- [ ] Daemon restarts cleanly after changes
- [ ] All files at `~/.claude/sentinel/*.py` (correct flat path)

## ANTI-PATTERNS

- Do NOT create files in `~/.claude/sentinel/daemon/` — that directory doesn't exist
- Do NOT wire C1 into /inject yet — GRPO convergence_gap must reach < 0.3 first
- Do NOT add filesystem reads to arch_sentinel — reuse the OT content read
- Do NOT use AST parsing for imports — regex is sufficient for v1
- Do NOT flag generated/vendored files as large (node_modules, dist, __pycache__)
- Do NOT duplicate scoring.py logic — import `correction_severity()` directly
- Do NOT modify existing `analyze_prompt()` in heuristics.py — add new functions only
- Do NOT nest arch_sentinel inside the OT conditional — make it a sibling block
- Do NOT make thresholds configurable yet — hardcode, tune with GRPO later

## CONSTRAINTS

- All new files at `~/.claude/sentinel/` (flat, alongside daemon.py)
- Must not increase daemon startup by >100ms
- Stdlib + existing imports only (no new dependencies)
- Each heuristic must execute in <50ms per event
- Circular import detection limited to files in session cache (by design)
- Extraction heuristics are best-effort — wrapped in try/except, never crash the handler
