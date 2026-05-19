# EXECUTION PROMPT: Autonomous Research Loop for Biotech-Labs

**Copy everything below the line into the main terminal.**

---

You are implementing the Autonomous Research Loop for the biotech-labs orexin/ADHD research project. The complete architectural spec is at:

```
/Users/mghome/.claude/state/sentinel/projects/sentinel-785833/terminals/arch_sentinel/SPEC_RESEARCH_AUTONOMOUS_LOOP.md
```

Read that file FIRST. It contains every class, method, data structure, and prompt template you need. This prompt tells you the EXECUTION ORDER.

## MANDATORY RULES

1. **SEQUENTIAL EXECUTION.** Complete each step fully before moving to the next.
2. **100% COMPLETION.** Every method in the spec must be implemented. Stub implementations are forbidden.
3. **READ BEFORE WRITE.** Before modifying any file, read its current contents. Before writing a new file, read the spec section that describes it.
4. **VERIFY AFTER EACH STEP.** Run the verification command listed. Do not proceed if verification fails.
5. **NO IMPROVISATION.** Do not add features, utilities, or "improvements" not in the spec.
6. **NO DRIFT.** If you want to "also" do something — STOP. Return to the spec.
7. **NO COMMITS UNTIL TOLD.**
8. **IMPORTS.** All sentinel modules are at `/Users/mghome/.claude/sentinel/`. The research loop file also goes there.
9. **BIOTECH-LABS PATH.** The research target repo is at `/Users/mghome/projects/biotech-labs`. The `.research/` directory goes inside it.
10. **REUSE EXISTING INFRASTRUCTURE.** The code autonomous loop (`autonomous_loop.py`), GRPO bridge (`autonomous_signals.py`), and Hive orchestrator (`hive_orchestrator.py`) already exist. Import from them. Do NOT reimplement `PhaseCircuitBreaker`, `HiveOrchestrator`, `SyntheticSignalGenerator`, or the daemon API helpers.

---

## STEP 0: READ THE SPEC

```
Read /Users/mghome/.claude/state/sentinel/projects/sentinel-785833/terminals/arch_sentinel/SPEC_RESEARCH_AUTONOMOUS_LOOP.md (offset 0, limit 200)
Read /Users/mghome/.claude/state/sentinel/projects/sentinel-785833/terminals/arch_sentinel/SPEC_RESEARCH_AUTONOMOUS_LOOP.md (offset 200, limit 200)
Read /Users/mghome/.claude/state/sentinel/projects/sentinel-785833/terminals/arch_sentinel/SPEC_RESEARCH_AUTONOMOUS_LOOP.md (offset 400, limit 200)
```

After reading, state: "I have read the full spec. It describes the research loop with 8 phases, 15 knowledge gaps, a research worker prompt template, a research validator, GRPO integration, and a knowledge graph. Proceeding to Step 1."

**STOP IF:** You cannot read the spec file.

---

## STEP 1: Add research configuration constants to `config.py`

**Spec section:** 9 (Configuration Constants)
**File:** `/Users/mghome/.claude/sentinel/config.py`

### 1.1 Read `config.py`

Read the file to find the correct insertion point. Add after the existing autonomous loop constants.

### 1.2 Add these exact constants

```python
# Research Autonomous Loop
RESEARCH_DAILY_TOKEN_BUDGET = 1_000_000
RESEARCH_CYCLE_INTERVAL_MINUTES = 30
RESEARCH_MAX_CONCURRENT_WORKERS = 2
RESEARCH_MIN_WORDS = 1500
RESEARCH_MIN_SOURCES = 10
RESEARCH_MIN_CROSS_REFS = 3
RESEARCH_MODE_DEFAULTS = {
    "research_agent": {
        "novelty": 0.18,
        "citation_density": 0.16,
        "cross_referential_depth": 0.18,
        "actionability": 0.16,
        "synthesis_quality": 0.16,
        "domain_coverage": 0.16,
    },
}
```

### 1.3 Verify

```bash
cd /Users/mghome/.claude/sentinel && python3 -c "import config; print('RESEARCH_DAILY_TOKEN_BUDGET:', config.RESEARCH_DAILY_TOKEN_BUDGET); print('RESEARCH_MIN_WORDS:', config.RESEARCH_MIN_WORDS); print('RESEARCH_MODE_DEFAULTS keys:', list(config.RESEARCH_MODE_DEFAULTS.keys()))"
```

**Expected:**
```
RESEARCH_DAILY_TOKEN_BUDGET: 1000000
RESEARCH_MIN_WORDS: 1500
RESEARCH_MODE_DEFAULTS keys: ['research_agent']
```

**STOP IF:** Import fails or values wrong.

After verification, state: "Step 1 complete. Added 8 research constants to config.py."

---

## STEP 2: Create `research_loop.py`

**Spec sections:** 3, 4, 5, 7, 8 (the full research loop)
**File:** `/Users/mghome/.claude/sentinel/research_loop.py` (NEW)

This is the LARGEST file. It contains the complete research orchestrator.

### 2.1 Re-read all spec sections

Re-read the spec sections 3 through 8. They contain:
- Section 3: `ResearchLoop` class with constructor, all 8 phase methods, gap tracker, helper methods
- Section 4: `_build_research_prompt()` — the megalithic research worker prompt template (this is the MOST CRITICAL method — copy it EXACTLY from the spec, all ~160 lines of the f-string)
- Section 5: `ResearchValidator` class with `validate()` method (6 checks)
- Section 7: Knowledge graph structure and `KnowledgeIntegrator` class
- Section 8: Domain rotation strategy

### 2.2 Create the file

Write the complete `research_loop.py`. It MUST contain ALL of the following:

**Imports:**
```python
from __future__ import annotations
import asyncio
import json
import logging
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import config
from state import StateManager
from hive_orchestrator import HiveOrchestrator
from autonomous_loop import PhaseCircuitBreaker  # REUSE — do not reimplement
```

**Helper function:**
```python
def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
```

**Classes (4 total):**

#### Class 1: `ResearchQuestionGenerator`

Generates specific research questions from gaps. Methods:
- `__init__(self, project_path: str)`
- `generate_questions(self, gap: dict, perception: dict) -> list[str]` — takes the gap's search_queries plus dynamically adds queries based on what's in the corpus (e.g., if corpus mentions "Kay et al" and gap is about animal models, add "Kay et al orexin animal model follow-up")

#### Class 2: `ResearchValidator`

From spec section 5. Validates research worker output. Methods:
- `__init__(self, project_path: str)`
- `validate(self, worktree_path: str, branch: str, gap: dict) -> dict` — runs ALL 6 checks from the spec:
  1. Output file exists
  2. Substantive content (>1500 words via `config.RESEARCH_MIN_WORDS`)
  3. Citation count (>=10 sources via `config.RESEARCH_MIN_SOURCES`)
  4. Cross-references to existing corpus (>=3 via `config.RESEARCH_MIN_CROSS_REFS`)
  5. No existing files deleted (`git diff --name-status`)
  6. JSON report present (regex for `"gap_id"`)

Implement the FULL validation logic from the spec. Every check. Every line counting method. The source counting logic that parses markdown table rows in the Sources section.

#### Class 3: `KnowledgeIntegrator`

Updates the knowledge graph and cross-reference index after each research cycle. Methods:
- `__init__(self, project_path: str)`
- `integrate(self, gap: dict, validation_result: dict, worker_output: str) -> dict` — parses the worker's JSON report, extracts cross_references, updates knowledge_graph.json and cross_references.json
- `_update_knowledge_graph(self, gap: dict, report: dict)` — adds new nodes and edges from the research document
- `_update_cross_references(self, report: dict)` — appends cross-reference entries
- `_extract_report(self, output: str) -> dict | None` — regex extraction of JSON report from worker output

#### Class 4: `ResearchLoop`

The main orchestrator. From spec section 3. Methods:

**Constructor** — from spec. Initialize all paths (`corpus_index_path`, `knowledge_graph_path`, `gap_tracker_path`, `research_log_path`, `cross_ref_path`), create `.research/` directory, instantiate sub-components, circuit breakers, cycle tracking, budget.

**Main loop:**
- `async def run_forever(self)` — the 8-phase cycle. Same pattern as the code autonomous loop but with research-specific phases. Include kill switch check (`config.STATE_DIR / "RESEARCH_STOP"`), budget check, cycle logging.

**Phase methods (ALL 8):**
- `async def _phase_health_check(self) -> dict` — daemon health + disk + budget (reuse pattern from autonomous_loop.py)
- `async def _phase_perceive(self) -> dict` — read corpus, build index (from spec section 3, COMPLETE — rglob for .md files, extract headers, word counts, previews)
- `async def _phase_prioritize(self, perception: dict) -> list[dict]` — gap analysis (from spec — coverage ratio, staleness, priority sorting)
- `async def _phase_question(self, gaps: list[dict], perception: dict) -> dict` — generate research questions for top gap(s), build the worker spec
- `async def _phase_research(self, research_spec: dict) -> dict` — spawn hive worker with research prompt, using `_build_research_prompt()`. Override the hive's prompt builder by passing the full prompt directly to `subprocess.Popen` with `config.CLAUDE_CLI --print --dangerously-skip-permissions <prompt>`.
- `async def _phase_validate(self, research_result: dict, gap: dict) -> dict` — call `ResearchValidator.validate()`
- `async def _phase_integrate(self, gap: dict, validation: dict, worker_output: str) -> dict` — call `KnowledgeIntegrator.integrate()`, generate synthetic GRPO signal, update gap tracker (mark `last_researched`, increment `documents_produced`)
- `async def _phase_maintain(self) -> dict` — clean up dead workers, re-scan for new gaps from worker's `remaining_gaps`

**Research-specific methods:**
- `_build_research_prompt(self, gap: dict, corpus_context: str) -> str` — the COMPLETE megalithic prompt template from spec section 4. This is a ~160-line f-string. Copy it EXACTLY from the spec. Every section: IDENTITY, EXISTING CORPUS, ASSIGNMENT, EXECUTION WORKFLOW (6 phases), QUALITY STANDARDS (7 rules), ANTI-DRIFT RULES (10 rules), EXISTING SOURCE LIST. Do NOT abbreviate or simplify any part of this prompt.
- `_build_corpus_context(self, perception: dict) -> str` — from spec (format corpus files into readable summary)
- `_load_gap_tracker(self) -> list[dict]` — from spec (load or initialize 15 gaps with ALL fields: id, title, priority, keywords, research_domains, search_queries, output_path, last_researched, documents_produced)
- `_save_gap_tracker(self, gaps: list[dict])` — write gaps to gap_tracker.json
- `_extract_corpus_topics(self, perception: dict) -> set[str]` — extract unique topic keywords from corpus headers
- `_api_get(self, path: str) -> dict` — daemon API GET (reuse pattern from autonomous_loop.py)
- `_api_post(self, path: str, body: dict) -> dict` — daemon API POST
- `_read_daemon_token(self) -> str` — read token file
- `_log_cycle(self, result: dict, status: str, error: str = "")` — append to research_cycles.jsonl
- `_check_kill_switch(self) -> bool` — check for `RESEARCH_STOP` file
- `_check_budget_reset(self)` — reset daily budget at midnight

**Entrypoint:**
```python
if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    project = sys.argv[1] if len(sys.argv) > 1 else "/Users/mghome/projects/biotech-labs"
    interval = int(sys.argv[2]) if len(sys.argv) > 2 else 30
    loop = ResearchLoop(project, interval_minutes=interval)
    asyncio.run(loop.run_forever())
```

### 2.3 CRITICAL: The Research Worker Prompt

The `_build_research_prompt()` method is the most important artifact in the file. It MUST contain EVERY section from spec section 4:

1. `## YOUR IDENTITY` — autonomous research agent, Hive research worker, tool access list
2. `## EXISTING RESEARCH CORPUS` — the `{corpus_context}` variable
3. `## YOUR ASSIGNMENT` — gap_id, gap_title, domains, output_path
4. `## EXECUTION WORKFLOW` with 6 phases:
   - Phase 1: READ EXISTING CORPUS — lists all 7 existing research files to read
   - Phase 2: SEARCH — formatted search queries from the gap + chaining instructions
   - Phase 3: SYNTHESIZE — the COMPLETE mandatory document structure (Executive Summary, Background, Findings, Cross-References, Implications, Knowledge Gaps Remaining, Sources table)
   - Phase 4: CROSS-REFERENCE — instructions for cross-referencing
   - Phase 5: UPDATE SOURCES — append to reference/sources.md
   - Phase 6: REPORT — JSON report block with all fields
5. `## RESEARCH QUALITY STANDARDS` — all 7 rules (min words, min sources, min cross-refs, no hallucinated citations, no copy-paste, recency bias, claim verification)
6. `## ANTI-DRIFT RULES` — all 10 rules (no topic drift, no modifying existing docs, no deletions, no speculation without flagging, etc.)
7. `## EXISTING SOURCE LIST` — the 7 papers already in sources.md

Verify by searching the source code:

```python
import inspect
src = inspect.getsource(ResearchLoop._build_research_prompt)
required = [
    'YOUR IDENTITY', 'EXISTING RESEARCH CORPUS', 'YOUR ASSIGNMENT',
    'EXECUTION WORKFLOW', 'READ EXISTING CORPUS', 'SEARCH',
    'SYNTHESIZE', 'CROSS-REFERENCE', 'UPDATE SOURCES', 'REPORT',
    'RESEARCH QUALITY STANDARDS', 'ANTI-DRIFT RULES',
    'EXISTING SOURCE LIST', 'MINIMUM 1500 words', 'MINIMUM 10 sources',
    'MINIMUM 3 cross-references', 'NO HALLUCINATED CITATIONS',
    'DO NOT investigate topics outside', 'DO NOT modify existing',
    'DO NOT delete any files',
]
```

If ANY of these strings is missing from the prompt, the method is incomplete.

### 2.4 CRITICAL: The Gap Tracker

The `_load_gap_tracker()` method MUST initialize ALL 15 gaps from spec section 3 with ALL fields:
- `id`: KG1 through KG15
- `title`: exact titles from spec
- `priority`: P0/P1/P2/P3 as specified
- `keywords`: list of search keywords
- `research_domains`: list of domain tags
- `search_queries`: list of 3-4 specific search queries per gap
- `output_path`: exact file path where the research document goes
- `last_researched`: empty string (not researched yet)
- `documents_produced`: 0

Copy the gap definitions EXACTLY from the spec. All 15. All fields. Do NOT abbreviate.

### 2.5 Verify

```bash
cd /Users/mghome/.claude/sentinel && python3 -c "
import ast, inspect

# Parse check
with open('research_loop.py') as f:
    tree = ast.parse(f.read())
print('[PASS] research_loop.py parses')

# Import check
from research_loop import ResearchLoop, ResearchValidator, KnowledgeIntegrator, ResearchQuestionGenerator
print('[PASS] All 4 classes import')

# ResearchLoop methods
rl_methods = [m for m in dir(ResearchLoop) if not m.startswith('__')]
required_rl = [
    'run_forever', '_phase_health_check', '_phase_perceive', '_phase_prioritize',
    '_phase_question', '_phase_research', '_phase_validate', '_phase_integrate',
    '_phase_maintain', '_build_research_prompt', '_build_corpus_context',
    '_load_gap_tracker', '_save_gap_tracker', '_api_get', '_api_post',
    '_log_cycle', '_check_kill_switch', '_check_budget_reset',
]
for m in required_rl:
    assert m in rl_methods, f'Missing ResearchLoop method: {m}'
print(f'[PASS] ResearchLoop has all {len(required_rl)} required methods')

# ResearchValidator methods
assert hasattr(ResearchValidator, 'validate')
print('[PASS] ResearchValidator.validate exists')

# KnowledgeIntegrator methods
assert hasattr(KnowledgeIntegrator, 'integrate')
print('[PASS] KnowledgeIntegrator.integrate exists')

# Gap tracker initialization
rl = ResearchLoop.__new__(ResearchLoop)
rl.gap_tracker_path = __import__('pathlib').Path('/tmp/nonexistent_gap_tracker.json')
gaps = rl._load_gap_tracker()
assert len(gaps) == 15, f'Expected 15 gaps, got {len(gaps)}'
gap_ids = [g['id'] for g in gaps]
for i in range(1, 16):
    assert f'KG{i}' in gap_ids, f'Missing gap KG{i}'
print(f'[PASS] Gap tracker initializes with all 15 gaps (KG1-KG15)')

# Verify each gap has all required fields
for gap in gaps:
    for field in ['id', 'title', 'priority', 'keywords', 'research_domains', 'search_queries', 'output_path', 'last_researched', 'documents_produced']:
        assert field in gap, f'Gap {gap[\"id\"]} missing field: {field}'
    assert len(gap['search_queries']) >= 3, f'Gap {gap[\"id\"]} has <3 search queries'
    assert len(gap['keywords']) >= 3, f'Gap {gap[\"id\"]} has <3 keywords'
print('[PASS] All 15 gaps have complete field sets')

# Verify research prompt completeness
src = inspect.getsource(ResearchLoop._build_research_prompt)
required_sections = [
    'YOUR IDENTITY', 'EXISTING RESEARCH CORPUS', 'YOUR ASSIGNMENT',
    'EXECUTION WORKFLOW', 'RESEARCH QUALITY STANDARDS', 'ANTI-DRIFT RULES',
    'EXISTING SOURCE LIST', 'MINIMUM 1500 words', 'MINIMUM 10 sources',
    'DO NOT investigate topics outside', 'DO NOT modify existing',
    'NO HALLUCINATED CITATIONS', 'Executive Summary', 'Cross-References',
    'Knowledge Gaps Remaining', 'Sources',
]
for section in required_sections:
    assert section in src, f'Prompt missing section: {section}'
print(f'[PASS] Research prompt contains all {len(required_sections)} required sections')

# Verify validator has all 6 checks
val_src = inspect.getsource(ResearchValidator.validate)
checks = ['output_exists', 'substantive_content', 'citation_count', 'cross_references', 'no_deletions', 'json_report']
for check in checks:
    assert check in val_src, f'Validator missing check: {check}'
print(f'[PASS] ResearchValidator has all 6 validation checks')

# Clean up temp file
import os
if os.path.exists('/tmp/nonexistent_gap_tracker.json'):
    os.remove('/tmp/nonexistent_gap_tracker.json')

print()
print('=== ALL CHECKS PASSED ===')
"
```

**Expected:** All checks pass.

**STOP IF:** Any check fails. The most likely failures:
- Missing methods → check the spec section and implement
- Missing gap fields → copy the gap definitions exactly from spec section 3
- Missing prompt sections → the research prompt f-string is incomplete. Go back to spec section 4 and copy the FULL template.

After verification, state: "Step 2 complete. Created research_loop.py with 4 classes (ResearchLoop, ResearchValidator, KnowledgeIntegrator, ResearchQuestionGenerator), 18+ methods, 15 initialized knowledge gaps, and complete research worker prompt template."

---

## STEP 3: Add daemon API endpoints for research monitoring

**Spec section:** 10 (Files Summary — modified files)
**File:** `/Users/mghome/.claude/sentinel/daemon_admin_api.py`

### 3.1 Read the file to find insertion point

Add after the existing autonomous endpoints.

### 3.2 Add 3 research endpoints

```python
# --- Research Loop ---

@app.get("/research/status")
async def research_status(project: str = "") -> dict:
    """Status of the research loop."""
    s = ds.resolve_state_for_query(project)
    cycle_path = s.state_dir / "research_cycles.jsonl"
    if not cycle_path.exists():
        return {"running": False, "cycles": 0}
    lines = cycle_path.read_text().strip().split("\n")
    cycles = [json.loads(l) for l in lines if l.strip()]
    return {
        "running": len(cycles) > 0,
        "total_cycles": len(cycles),
        "last_cycle": cycles[-1] if cycles else None,
    }

@app.get("/research/cycles")
async def research_cycles(n: int = 20, project: str = "") -> dict:
    """Read recent research cycle results."""
    s = ds.resolve_state_for_query(project)
    cycle_path = s.state_dir / "research_cycles.jsonl"
    if not cycle_path.exists():
        return {"cycles": [], "count": 0}
    lines = cycle_path.read_text().strip().split("\n")
    cycles = [json.loads(l) for l in lines[-n:] if l.strip()]
    return {"cycles": cycles, "count": len(cycles)}

@app.get("/research/gaps")
async def research_gaps(project: str = "") -> dict:
    """Read current knowledge gap status."""
    # Look in the project directory for .research/gap_tracker.json
    matched = config.match_project(project, ds.registry) if project else None
    if matched:
        gap_path = Path(matched) / ".research" / "gap_tracker.json"
    else:
        gap_path = Path("/Users/mghome/projects/biotech-labs/.research/gap_tracker.json")
    if not gap_path.exists():
        return {"gaps": [], "count": 0, "note": "gap tracker not initialized"}
    gaps = json.loads(gap_path.read_text())
    return {
        "gaps": gaps,
        "count": len(gaps),
        "researched": sum(1 for g in gaps if g.get("documents_produced", 0) > 0),
        "remaining": sum(1 for g in gaps if g.get("documents_produced", 0) == 0),
    }
```

Add required import at top if not present: `from pathlib import Path`

### 3.3 Verify

```bash
cd /Users/mghome/.claude/sentinel && python3 -c "
with open('daemon_admin_api.py') as f:
    src = f.read()
for ep in ['research_status', 'research_cycles', 'research_gaps']:
    assert f'async def {ep}' in src, f'Missing endpoint: {ep}'
print('[PASS] All 3 research endpoints present')
"
```

After verification, state: "Step 3 complete. Added 3 research monitoring endpoints to daemon_admin_api.py."

---

## STEP 4: Create `.research/` directory in biotech-labs

**File:** `/Users/mghome/projects/biotech-labs/.research/` (NEW directory)

### 4.1 Create the directory and initial files

```bash
mkdir -p /Users/mghome/projects/biotech-labs/.research
```

### 4.2 Add `.research/` to `.gitignore`

Read `/Users/mghome/projects/biotech-labs/.gitignore` (if it exists) and add `.research/` to it. If `.gitignore` doesn't exist, create it with:

```
.research/
```

The `.research/` directory contains runtime state (corpus_index.json, knowledge_graph.json, etc.) that should not be committed. The actual research documents (in `research/`, `analysis/`, etc.) SHOULD be committed.

### 4.3 Verify

```bash
ls -la /Users/mghome/projects/biotech-labs/.research/ && echo "[PASS] .research/ directory exists"
```

After verification, state: "Step 4 complete. Created .research/ directory and added to .gitignore."

---

## STEP 5: Final Integration Verification

Run ALL verification checks:

```bash
cd /Users/mghome/.claude/sentinel && python3 -c "
print('=== FINAL RESEARCH LOOP VERIFICATION ===')
print()

# 1. Config
import config
assert hasattr(config, 'RESEARCH_DAILY_TOKEN_BUDGET')
assert hasattr(config, 'RESEARCH_MIN_WORDS')
assert hasattr(config, 'RESEARCH_MIN_SOURCES')
assert hasattr(config, 'RESEARCH_MIN_CROSS_REFS')
assert hasattr(config, 'RESEARCH_MODE_DEFAULTS')
assert 'research_agent' in config.RESEARCH_MODE_DEFAULTS
print('[PASS] config.py: research constants present')

# 2. research_loop.py
from research_loop import ResearchLoop, ResearchValidator, KnowledgeIntegrator
print('[PASS] research_loop.py: all classes import')

# 3. All phase methods
for m in ['run_forever', '_phase_health_check', '_phase_perceive', '_phase_prioritize',
          '_phase_question', '_phase_research', '_phase_validate', '_phase_integrate',
          '_phase_maintain']:
    assert hasattr(ResearchLoop, m), f'Missing: {m}'
print('[PASS] ResearchLoop: all 9 methods present')

# 4. Research prompt
import inspect
src = inspect.getsource(ResearchLoop._build_research_prompt)
for s in ['YOUR IDENTITY', 'EXECUTION WORKFLOW', 'ANTI-DRIFT RULES', 'MINIMUM 1500', 'DO NOT']:
    assert s in src, f'Prompt missing: {s}'
print('[PASS] Research prompt: complete with all sections')

# 5. Gap tracker
rl = ResearchLoop.__new__(ResearchLoop)
rl.gap_tracker_path = __import__('pathlib').Path('/tmp/_test_gaps.json')
gaps = rl._load_gap_tracker()
assert len(gaps) == 15
print(f'[PASS] Gap tracker: 15 gaps initialized')
import os; os.remove('/tmp/_test_gaps.json')

# 6. Validator
assert hasattr(ResearchValidator, 'validate')
val_src = inspect.getsource(ResearchValidator.validate)
assert 'substantive_content' in val_src
assert 'citation_count' in val_src
assert 'cross_references' in val_src
print('[PASS] ResearchValidator: 6 validation checks')

# 7. API endpoints
with open('daemon_admin_api.py') as f:
    admin_src = f.read()
for ep in ['research_status', 'research_cycles', 'research_gaps']:
    assert f'async def {ep}' in admin_src
print('[PASS] daemon_admin_api.py: 3 research endpoints')

# 8. .research/ directory
from pathlib import Path
assert Path('/Users/mghome/projects/biotech-labs/.research').is_dir()
print('[PASS] .research/ directory exists')

print()
print('=' * 50)
print('ALL 8 CHECKS PASSED')
print('=' * 50)
print()
print('Files created:')
print('  [NEW] /Users/mghome/.claude/sentinel/research_loop.py')
print('  [NEW] /Users/mghome/projects/biotech-labs/.research/')
print()
print('Files modified:')
print('  [MOD] /Users/mghome/.claude/sentinel/config.py')
print('  [MOD] /Users/mghome/.claude/sentinel/daemon_admin_api.py')
print()
print('To start the research loop:')
print('  tmux new-session -d -s research \\\\')
print('    \"cd ~/.claude/sentinel && AUTONOMOUS_ENABLED=true python3 research_loop.py /Users/mghome/projects/biotech-labs 30\"')
print()
print('To monitor:')
print('  curl -s -H \"Authorization: Bearer \$(cat ~/.claude/state/sentinel/daemon-token)\" \\\\')
print('    http://127.0.0.1:9100/research/gaps | python3 -m json.tool')
print()
print('To stop:')
print('  touch ~/.claude/state/sentinel/RESEARCH_STOP')
"
```

**Expected:** All 8 checks pass.

**STOP IF:** Any check fails. Fix before claiming completion.

---

## STEP 6: Report Completion

After all checks pass, output this EXACT summary:

```
Implementation complete. 1 file created, 2 files modified, 1 directory created.

New files:
- research_loop.py: ResearchLoop (9 phase methods, 15 gap tracker, megalithic research prompt),
  ResearchValidator (6 checks), KnowledgeIntegrator, ResearchQuestionGenerator

Modified files:
- config.py: +8 research constants (budget, intervals, quality thresholds, GRPO weights)
- daemon_admin_api.py: +3 research endpoints (status, cycles, gaps)

Created:
- /Users/mghome/projects/biotech-labs/.research/ (runtime state directory)

All verification checks passed. Ready to start the research loop.
```

Do not output anything else after this summary. Do not suggest next steps. The work is done.
