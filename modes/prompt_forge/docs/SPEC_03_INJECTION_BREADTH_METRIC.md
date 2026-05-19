# SPEC 03: Injection Temperature Breadth Metric

**Source:** `manuscript-pf-03-breadth-metric` (insight_miner, confidence 0.93)
**Target:** `meta_grpo.py`, `models.py`, `autoresearch.py`, `daemon.py`
**Status:** SPEC READY

---

## Problem

Sentinel has no way to measure whether a mode's injection categories are reliably adopted or only work in specific contexts. A category might be adopted 90% of the time in one session type but 0% in others — the aggregate adoption rate hides this fragility.

**Analogy:** ProofForge temperature breadth measures internalization depth across difficulty levels. Sentinel breadth measures adoption across session contexts.

## Concept

**Breadth** = count(sessions where category was adopted) / count(sessions where category was injected)

| Breadth | Label | Meaning |
|---------|-------|---------|
| < 0.3 | Fragile | Category only works in narrow contexts |
| 0.3 - 0.8 | Developing | Partially generalized |
| > 0.8 | Fully learned | Reliably adopted across contexts |

## Data Model

### SOSState Addition (`models.py:51`)

```python
class SOSState(BaseModel):
    # ... existing fields ...
    category_breadth: dict[str, float] = Field(default_factory=dict)
    category_breadth_raw: dict[str, dict] = Field(default_factory=dict)
    # Raw stores: {"specificity": {"injected_sessions": 8, "adopted_sessions": 3}}
```

`category_breadth` is the computed 0.0-1.0 score per weight category.
`category_breadth_raw` stores the counters for incremental updates.

### Config Addition (`config.py`)

```python
BREADTH_WINDOW = 10       # Last N sessions to consider
BREADTH_FRAGILE = 0.3     # Below this = fragile
BREADTH_LEARNED = 0.8     # Above this = fully learned
```

## Computation

### Core Function (`meta_grpo.py`)

```python
def compute_category_breadth(
    sos: SOSState,
    session_history: list[dict],
    window: int = config.BREADTH_WINDOW,
) -> dict[str, float]:
    """Compute per-category breadth over the last N sessions.

    session_history: list of dicts, each with:
        - "session_id": str
        - "injections": list of {"mode": str, "category": str, "adopted": bool}

    Returns: {"specificity": 0.7, "constraints": 0.3, ...}
    """
    categories = list(sos.weights.keys())
    recent = session_history[-window:]

    breadth = {}
    raw = {}
    for cat in categories:
        injected_sessions = 0
        adopted_sessions = 0
        for session in recent:
            cat_injections = [
                inj for inj in session.get("injections", [])
                if inj.get("category") == cat
            ]
            if cat_injections:
                injected_sessions += 1
                if any(inj.get("adopted") for inj in cat_injections):
                    adopted_sessions += 1
        breadth[cat] = adopted_sessions / injected_sessions if injected_sessions > 0 else 0.5
        raw[cat] = {"injected_sessions": injected_sessions, "adopted_sessions": adopted_sessions}

    return breadth, raw
```

### Category Extraction

Categories are the GRPO weight names. To determine which category an injection belongs to, parse the injection tag:

```python
def extract_injection_category(injectable_text: str, mode_weights: dict[str, float]) -> str | None:
    """Extract the category from injection text by keyword matching against weight names.

    Examples:
        "[SENTINEL:PROMPT_FORGE] Missing specificity: ..." → "specificity"
        "[SENTINEL:ORANGE_TEAM] Security risk in ..." → "security"
    """
    text_lower = injectable_text.lower()
    for category in mode_weights:
        if category.replace("_", " ") in text_lower or category in text_lower:
            return category
    return None
```

### Session History Persistence

Store per-session adoption data in a JSONL file alongside the GRPO orbit:

```
~/.claude/state/sentinel/modes/{mode}/session_breadth.jsonl
```

Each line:
```json
{"session_id": "abc123", "ts": "2026-03-31T23:00:00Z", "injections": [
  {"category": "specificity", "adopted": true},
  {"category": "constraints", "adopted": false}
]}
```

Written at session end (on `stop` event) by the daemon.

## Integration Points

### 1. Daemon — Record Session Adoption (`daemon.py`)

In the `stop` event handler, after scoring:

```python
# daemon.py — on session stop
if sid in interactions and interactions[sid]:
    session_injections = []
    for interaction in interactions[sid]:
        for adopted_text in interaction.insights_adopted:
            cat = extract_injection_category(adopted_text, state.load_sos("prompt_forge").weights)
            if cat:
                session_injections.append({"category": cat, "adopted": True})
        for dismissed_text in interaction.insights_dismissed:
            cat = extract_injection_category(dismissed_text, state.load_sos("prompt_forge").weights)
            if cat:
                session_injections.append({"category": cat, "adopted": False})

    if session_injections:
        state.append_session_breadth(mode, {
            "session_id": sid,
            "ts": datetime.now(timezone.utc).isoformat(),
            "injections": session_injections,
        })
```

### 2. StateManager — Persistence (`state.py`)

```python
def append_session_breadth(self, mode: str, entry: dict) -> None:
    path = self.state_dir / "modes" / mode / "session_breadth.jsonl"
    with path.open("a") as f:
        f.write(json.dumps(entry) + "\n")

def read_session_breadth(self, mode: str, window: int = 10) -> list[dict]:
    path = self.state_dir / "modes" / mode / "session_breadth.jsonl"
    if not path.exists():
        return []
    lines = path.read_text().strip().split("\n")
    entries = []
    for line in reversed(lines):
        if line.strip():
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        if len(entries) >= window:
            break
    return list(reversed(entries))
```

### 3. Meta-GRPO — Confidence Weighting (`meta_grpo.py`)

In `get_injection_priority()`:

```python
def get_injection_priority(self, mode: str, category: str | None = None) -> float:
    """Get injection priority, weighted by category breadth."""
    weights = self.load_meta_weights()
    base_priority = weights.get(mode, 1.0 / len(config.MODES))

    if category is None:
        return base_priority

    sos = self.state.load_sos(mode)
    breadth = sos.category_breadth.get(category, 0.5)

    # Fragile categories get confidence reduction
    if breadth < config.BREADTH_FRAGILE:
        return base_priority * 0.5
    # Fully learned categories get confidence boost
    elif breadth > config.BREADTH_LEARNED:
        return base_priority * 1.1
    else:
        return base_priority
```

### 4. Daemon — Injection Confidence Weighting (`daemon.py:465-468`)

In the priority ranking loop, apply breadth multiplier:

```python
for c in candidates:
    mode_weight = meta_weights.get(c["mode"], 1.0 / max(len(config.MODES), 1))
    bonus = curated_bonus if c["curated"] else 1.0
    # Breadth multiplier
    cat = extract_injection_category(c["text"], state.load_sos(c["mode"]).weights)
    breadth = state.load_sos(c["mode"]).category_breadth.get(cat, 0.5) if cat else 0.5
    breadth_mult = 0.5 if breadth < 0.3 else (1.1 if breadth > 0.8 else 1.0)
    c["priority"] = mode_weight * c["confidence"] * bonus * breadth_mult
```

### 5. AutoResearch — Pattern 5 (`autoresearch.py:137`)

Add breadth detection to `_hypothesize()`:

```python
# Pattern 5: Fragile categories (breadth < 0.3)
for mode, grpo_data in observations["grpo_state"].items():
    sos = self.state_manager.load_sos(mode)
    for cat, breadth in sos.category_breadth.items():
        if breadth < config.BREADTH_FRAGILE:
            hypotheses.append({
                "type": "fragile_category",
                "content": f"Mode {mode}: category '{cat}' has breadth {breadth:.2f} "
                           f"(adopted in {int(breadth * config.BREADTH_WINDOW)}/{config.BREADTH_WINDOW} "
                           f"sessions). This category may only work in narrow contexts.",
                "confidence": 0.7,
                "tags": ["breadth", "fragile", mode, cat],
            })
```

### 6. GRPO Tune — Update Breadth (`grpo.py`)

At the end of `SentinelGRPO.tune()`, after accepting an update:

```python
# Update category breadth from session history
history = self.state_manager.read_session_breadth(mode)
if history:
    breadth, raw = compute_category_breadth(sos, history)
    sos.category_breadth = breadth
    sos.category_breadth_raw = raw
```

## Test Cases

```python
class TestCategoryBreadth:
    def test_breadth_all_sessions_adopted(self):
        """Category adopted in all sessions → breadth = 1.0"""
        history = [
            {"session_id": f"s{i}", "injections": [{"category": "specificity", "adopted": True}]}
            for i in range(10)
        ]
        sos = SOSState(mode="prompt_forge", weights={"specificity": 0.2})
        breadth, _ = compute_category_breadth(sos, history)
        assert breadth["specificity"] == 1.0

    def test_breadth_no_sessions_adopted(self):
        """Category injected but never adopted → breadth = 0.0"""
        history = [
            {"session_id": f"s{i}", "injections": [{"category": "specificity", "adopted": False}]}
            for i in range(10)
        ]
        sos = SOSState(mode="prompt_forge", weights={"specificity": 0.2})
        breadth, _ = compute_category_breadth(sos, history)
        assert breadth["specificity"] == 0.0

    def test_breadth_window_limits(self):
        """Only last N sessions count."""
        old = [{"session_id": f"old{i}", "injections": [{"category": "specificity", "adopted": True}]}
               for i in range(20)]
        recent = [{"session_id": f"new{i}", "injections": [{"category": "specificity", "adopted": False}]}
                  for i in range(10)]
        history = old + recent
        sos = SOSState(mode="prompt_forge", weights={"specificity": 0.2})
        breadth, _ = compute_category_breadth(sos, history, window=10)
        assert breadth["specificity"] == 0.0  # only recent 10 count

    def test_fragile_reduces_priority(self):
        """Fragile category (breadth < 0.3) gets 0.5x confidence."""
        sos = SOSState(mode="prompt_forge", weights={"specificity": 0.2},
                       category_breadth={"specificity": 0.1})
        # Priority should be halved for this category
        meta = MetaGRPO(state_manager=mock_state)
        priority = meta.get_injection_priority("prompt_forge", category="specificity")
        assert priority < meta.get_injection_priority("prompt_forge")

    def test_cold_start_defaults_neutral(self):
        """No session history → breadth defaults to 0.5 (neutral)."""
        sos = SOSState(mode="prompt_forge", weights={"specificity": 0.2})
        breadth, _ = compute_category_breadth(sos, [], window=10)
        assert breadth["specificity"] == 0.5

    def test_category_extraction_from_text(self):
        text = "[SENTINEL:PROMPT_FORGE] Missing specificity: add file references"
        cat = extract_injection_category(text, {"specificity": 0.2, "constraints": 0.15})
        assert cat == "specificity"

    def test_session_breadth_persistence(self):
        """Data survives daemon restart via JSONL file."""
        state = StateManager(state_dir=tmp_dir)
        state.append_session_breadth("prompt_forge", {
            "session_id": "s1", "injections": [{"category": "specificity", "adopted": True}]
        })
        history = state.read_session_breadth("prompt_forge")
        assert len(history) == 1
```

## Risks (from OT pre-test)

| Risk | Severity | Mitigation |
|------|----------|-----------|
| Cold-start bias (< 10 sessions) | Medium | Default breadth = 0.5 (neutral). No confidence adjustment until `injected_sessions >= 3` for that category. |
| Breadth inflation (inject same category everywhere) | Low | Breadth only counts if the category was *adopted*, not just injected. Injecting noise in every session still produces breadth=0 if dismissed. |
| Daemon restart loses session history | Low | Session breadth is persisted to `session_breadth.jsonl`, not in-memory. Survives restarts. Only in-memory `interactions` dict is lost — but that's scored and flushed to JSONL on `stop` events. |
| session_breadth.jsonl grows unbounded | Low | `read_session_breadth` only reads last N lines (reverse scan). File grows ~100 bytes/session × ~10 sessions/day = ~1KB/day. Trim to last 100 entries monthly (cron or autoresearch). |

## Migration

- `category_breadth` and `category_breadth_raw` auto-default to `{}` on existing SOS states
- `session_breadth.jsonl` created on first session stop — no pre-population needed
- Breadth defaults to 0.5 (neutral) until enough data accumulates — no behavioral change at cold start
- `get_injection_priority` gains optional `category` param — backward compatible
