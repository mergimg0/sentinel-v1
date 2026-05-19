# SPEC 04: daemon.py Split (1255 → 4 files)

**Source:** `im-auto-hot_path-10` (insight_miner), `as-auto-large-3` (arch_sentinel)
**Target:** `daemon.py` (1255 lines) → `daemon.py` + `daemon_state.py` + `daemon_hooks.py` + `daemon_api.py`
**Status:** SPEC READY

---

## Problem

`daemon.py` is 1255 lines — everything lives inside `create_app()` as nested closures sharing mutable state via closure variables. This causes:
- Hot-path code (hook handlers) mixed with cold-path code (admin endpoints)
- Every edit to any endpoint requires re-reading the entire file
- Nested function style prevents testing handlers in isolation
- 8x file reads in this session alone (insight_miner detected)

## Current Structure (inside `create_app()`)

| Lines | Section | Category |
|-------|---------|----------|
| 96-147 | Project resolution, state dicts, scorer | **State** |
| 148-252 | Lifespan (PID, auth token, autoresearch loop) | **Lifecycle** |
| 254-282 | Auth middleware | **Lifecycle** |
| 283-548 | `/hook/user_prompt` (scoring, GRPO, injection selection) | **Hooks** |
| 550-703 | `/hook/pre_tool`, `/hook/post_tool` (auto-analyzers) | **Hooks** |
| 705-781 | `/hook/stop` (breadth recording) | **Hooks** |
| 783-818 | `/inject` | **API** |
| 820-999 | `/context/*`, `/context_library/*` (incl. hydrate) | **API** |
| 1001-1031 | `/scorer/*` | **API** |
| 1033-1104 | `/autoresearch/*`, `/meta_grpo/*` | **API** |
| 1106-1191 | `/scoring/history`, `/queue/*`, `/consume/*`, `/grpo/*` | **API** |
| 1193-1237 | `/projects`, `/dashboard`, `/health` | **API** |
| 1240-1255 | `main()` CLI entry point | **Lifecycle** |

## Target: 4 Files

### File 1: `daemon_state.py` (~120 lines)

Extracts the shared mutable state into a class. Currently these are closure variables inside `create_app()` — making them a class enables passing to handler modules and testing in isolation.

```python
"""Daemon shared state — project resolution, state managers, GRPO engines."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Optional

import config
from grpo import SentinelGRPO
from models import Interaction
from neural_scorer import NeuralScorer
from state import StateManager

logger = logging.getLogger("sentinel")


class DaemonState:
    """Shared mutable state for all daemon handlers.

    Replaces the closure variables in create_app(). Each handler module
    receives a reference to one DaemonState instance.
    """

    def __init__(self, state_dir: Optional[Path] = None):
        self.registry: dict = config.load_registry()

        # Per-project infrastructure (lazily created)
        self.project_states: dict[str, StateManager] = {}
        self.project_grpos: dict[str, SentinelGRPO] = {}
        self.project_interactions: dict[str, dict[str, list[Interaction]]] = {}
        self.project_turn_counts: dict[str, int] = {}

        # Global fallback
        self.global_state = StateManager(state_dir=state_dir or config.STATE_DIR)
        self.scorer = NeuralScorer()
        self.global_grpo = SentinelGRPO(
            state_manager=self.global_state, neural_scorer=self.scorer
        )
        self.global_interactions: dict[str, list[Interaction]] = {}
        self.global_turn_count: int = 0

        # Auth (set during lifespan)
        self.auth_token: str = ""

    def get_or_create_project(
        self, project_path: str
    ) -> tuple[StateManager, SentinelGRPO, dict, str]:
        """Get or lazily create per-project state infrastructure."""
        if project_path not in self.project_states:
            pdir = config.project_state_dir(project_path)
            sm = StateManager(state_dir=pdir)
            self.project_states[project_path] = sm
            self.project_grpos[project_path] = SentinelGRPO(
                state_manager=sm, neural_scorer=self.scorer
            )
            self.project_interactions[project_path] = {}
            self.project_turn_counts[project_path] = 0
        pid = config.project_id(project_path)
        return (
            self.project_states[project_path],
            self.project_grpos[project_path],
            self.project_interactions[project_path],
            pid,
        )

    def resolve_project(
        self, cwd: str
    ) -> tuple[StateManager, SentinelGRPO, dict, str, bool]:
        """Resolve cwd to a project.

        Returns (state, grpo, interactions, project_id, is_project).
        """
        project_path = config.match_project(cwd, self.registry)
        if project_path:
            state, grpo, interactions, pid = self.get_or_create_project(project_path)
            return state, grpo, interactions, pid, True
        return (
            self.global_state,
            self.global_grpo,
            self.global_interactions,
            "global",
            False,
        )

    def resolve_state_for_query(self, project: str = "") -> StateManager:
        """Resolve a state manager from a project query param."""
        if project:
            matched = config.match_project(project, self.registry)
            if matched:
                return self.get_or_create_project(matched)[0]
            for path in self.registry:
                if config.project_id(path) == project:
                    return self.get_or_create_project(path)[0]
        if self.registry:
            return self.get_or_create_project(next(iter(self.registry)))[0]
        return self.global_state

    def is_path_in_project(self, file_path: str) -> bool:
        """R3: Validate file_path is within a registered project directory."""
        if not file_path:
            return False
        try:
            resolved = str(Path(file_path).resolve())
        except (OSError, ValueError):
            return False
        for project_path in self.registry:
            if resolved.startswith(project_path):
                return True
        return False
```

**What moves here:**
- `get_or_create_project()` (daemon.py:122-137)
- `resolve_project()` (daemon.py:139-146)
- `_resolve_state_for_query()` (daemon.py:988-999)
- `_is_path_in_project()` (daemon.py:561-572)
- All closure variable declarations (daemon.py:103-120)

---

### File 2: `daemon_hooks.py` (~500 lines)

The hot path: four hook endpoints + helper functions.

```python
"""Daemon hook handlers — user_prompt, pre_tool, post_tool, stop.

These are the hot path: called on every Claude Code tool invocation.
Each handler receives DaemonState and registers routes on the app.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI

import config
from daemon_state import DaemonState
from grpo import SentinelGRPO
from heuristics import analyze_prompt, analyze_stuck_pattern, analyze_token_waste
from adversarial import analyze_code_change
from meta_grpo import MetaGRPO, extract_injection_category
from models import Insight, Interaction, SentinelEvent
from scoring import is_mode_terminal, score_previous_interaction

logger = logging.getLogger("sentinel")


def log_event(log_path: Path, event_type: str, data: dict) -> None:
    """Append a structured event to the event log."""
    # (moved from daemon.py:38-50)
    ...


def _confidence_stage(state, mode: str = "prompt_forge") -> tuple[str, float]:
    """Determine confidence stage based on interaction count and convergence."""
    # (moved from daemon.py:389-402)
    turns = state._turn_count
    try:
        gap = state.load_sos(mode).convergence_gap
    except Exception:
        gap = state.load_sos("prompt_forge").convergence_gap
    if turns < 10:
        return "cold", 0.7
    elif turns > 50 and gap < 0.3:
        return "converged", 1.1
    else:
        return "warming", 1.0


def register_hook_routes(app: FastAPI, ds: DaemonState) -> None:
    """Register all /hook/* routes on the app."""

    @app.post("/hook/user_prompt")
    async def hook_user_prompt(req: UserPromptRequest) -> HookResponse:
        # (daemon.py:286-548 — unchanged logic, uses ds.resolve_project() etc.)
        ...

    @app.post("/hook/pre_tool")
    async def hook_pre_tool(req: PreToolRequest) -> dict:
        # (daemon.py:551-559)
        ...

    @app.post("/hook/post_tool")
    async def hook_post_tool(req: PostToolRequest) -> dict:
        # (daemon.py:575-703)
        ...

    @app.post("/hook/stop")
    async def hook_stop(req: StopRequest) -> dict:
        # (daemon.py:706-781)
        ...
```

**What moves here:**
- `log_event()` (daemon.py:38-50)
- `_confidence_stage()` (daemon.py:389-402)
- `hook_user_prompt()` (daemon.py:286-548)
- `hook_pre_tool()` (daemon.py:551-559)
- `hook_post_tool()` (daemon.py:575-703)
- `hook_stop()` (daemon.py:706-781)
- Request models stay in daemon.py (shared by both hooks and API)

---

### File 3: `daemon_api.py` (~450 lines)

All query/admin endpoints — cold path, rarely touched together with hooks.

```python
"""Daemon API endpoints — inject, context, GRPO, scorer, autoresearch, admin.

These are the cold path: called by mode terminals, dashboards, and CLI tools.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI

import config
from daemon_state import DaemonState
from autoresearch import AutoResearchLoop
from meta_grpo import MetaGRPO
from models import ContextEntry, Insight

logger = logging.getLogger("sentinel")


def register_api_routes(app: FastAPI, ds: DaemonState) -> None:
    """Register all non-hook routes on the app."""

    # --- Injection ---
    @app.post("/inject")
    async def inject(req: InjectRequest) -> InjectResponse:
        # (daemon.py:786-818)
        ...

    # --- Context ---
    @app.get("/project/{project_id}/context/{mode}")
    async def get_project_context(project_id: str, mode: str) -> dict:
        # (daemon.py:823-839)
        ...

    @app.get("/context/{mode}/hydrate")
    async def hydrate_context(mode: str, project: str = "") -> dict:
        # (daemon.py:842-931)
        ...

    @app.get("/context/{mode}")
    async def get_context(mode: str) -> dict:
        # (daemon.py:934-953)
        ...

    # --- Context Library ---
    @app.get("/context_library/{mode}")
    async def get_context_library(mode: str, project: str = "") -> dict:
        # (daemon.py:958-966)
        ...

    @app.post("/context_library/{mode}")
    async def add_context_entry(mode: str, entry: dict) -> dict:
        # (daemon.py:969-980)
        ...

    @app.delete("/context_library/{mode}/{entry_id}")
    async def archive_context_entry_endpoint(...) -> dict:
        # (daemon.py:983-986)
        ...

    # --- Neural Scorer ---
    @app.post("/scorer/train")
    async def export_training_data(project: str = "") -> dict:
        # (daemon.py:1004-1019)
        ...

    @app.get("/scorer/status")
    async def scorer_status() -> dict:
        # (daemon.py:1022-1031)
        ...

    # --- AutoResearch ---
    @app.post("/autoresearch/run")
    async def run_autoresearch(project: str = "") -> dict:
        # (daemon.py:1036-1045)
        ...

    @app.get("/autoresearch/status")
    async def autoresearch_status() -> dict:
        # (daemon.py:1048-1054)
        ...

    # --- Meta-GRPO ---
    @app.post("/meta_grpo/tune")
    async def tune_meta_grpo(project: str = "") -> dict:
        # (daemon.py:1059-1081)
        ...

    @app.get("/meta_grpo")
    async def get_meta_grpo(project: str = "") -> dict:
        # (daemon.py:1084-1091)
        ...

    @app.get("/meta_grpo/interference")
    async def check_interference(project: str = "") -> dict:
        # (daemon.py:1094-1104)
        ...

    # --- Scoring/Queue/GRPO ---
    @app.get("/scoring/history")
    async def scoring_history(project: str = "", n: int = 100) -> dict:
        # (daemon.py:1109-1123)
        ...

    @app.get("/queue/{mode}")
    async def get_queue(mode: str, project: str = "") -> dict:
        # (daemon.py:1128-1152)
        ...

    @app.post("/consume/{mode}")
    async def consume_events(mode: str, project: str = "", n: int = 50) -> dict:
        # (daemon.py:1155-1170)
        ...

    @app.get("/grpo/{mode}")
    async def get_grpo(mode: str) -> dict:
        # (daemon.py:1175-1191)
        ...

    # --- Admin ---
    @app.get("/projects")
    async def list_projects() -> dict:
        # (daemon.py:1196-1210)
        ...

    @app.get("/health")
    async def health() -> dict:
        # (daemon.py:1227-1235)
        ...

    # --- Dashboard ---
    from fastapi.staticfiles import StaticFiles
    dashboard_dir = config.SENTINEL_HOME / "dashboard" / "static"
    if dashboard_dir.exists():
        app.mount("/dashboard/static", StaticFiles(directory=str(dashboard_dir)), name="dashboard-static")

        @app.get("/dashboard")
        async def dashboard():
            from fastapi.responses import FileResponse
            return FileResponse(str(dashboard_dir / "index.html"))
```

**What moves here:**
- All endpoints from `# --- Injection Endpoint ---` through `# --- Health ---`
- Dashboard static mount

---

### File 4: `daemon.py` (~150 lines, slim orchestrator)

```python
"""Sentinel Daemon — FastAPI server on localhost:9100.

Receives hook events from the working terminal, routes to per-project
state directories, manages injections, and runs per-project GRPO.
"""

from __future__ import annotations

import os
import secrets
import signal
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import config
from daemon_state import DaemonState
from daemon_hooks import register_hook_routes
from daemon_api import register_api_routes

import logging
logger = logging.getLogger("sentinel")


# --- Request/Response Models (shared by hooks + API) ---

class UserPromptRequest(BaseModel):
    prompt: str
    session_id: str = ""
    cwd: str = ""

class PreToolRequest(BaseModel):
    tool_name: str
    tool_input: dict = {}
    session_id: str = ""
    cwd: str = ""

class PostToolRequest(BaseModel):
    tool_name: str
    tool_input: dict = {}
    tool_output_summary: str = ""
    session_id: str = ""
    cwd: str = ""

class StopRequest(BaseModel):
    session_id: str = ""
    cwd: str = ""
    transcript_path: str = ""

class InjectRequest(BaseModel):
    insight_id: str
    mode: str
    injectable_text: str
    confidence: float = 0.5
    project: str = ""

class HookResponse(BaseModel):
    additionalContext: str = ""

class InjectResponse(BaseModel):
    status: str
    project: str = ""


# --- App Factory ---

def create_app(state_dir: Optional[Path] = None) -> FastAPI:
    """Create the Sentinel daemon app."""

    ds = DaemonState(state_dir=state_dir)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        import asyncio
        base_state_dir = state_dir or config.STATE_DIR
        pid_path = base_state_dir / f"daemon-{config.DAEMON_PORT}.pid"
        pid_path.parent.mkdir(parents=True, exist_ok=True)
        pid_path.write_text(str(os.getpid()))

        token = secrets.token_urlsafe(32)
        token_path = base_state_dir / "daemon-token"
        token_path.write_text(token)
        os.chmod(str(token_path), 0o600)
        ds.auth_token = token
        app.state.auth_token = token

        # Autoresearch loop
        autoresearch_task = None
        if config.AUTORESEARCH_ENABLED:
            # (existing autoresearch_loop() code, using ds.project_states)
            ...

        yield

        if autoresearch_task:
            autoresearch_task.cancel()
        pid_path.unlink(missing_ok=True)

    app = FastAPI(title="Sentinel Daemon", lifespan=lifespan)

    # Auth middleware
    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        # (daemon.py:255-281, uses ds.auth_token)
        ...

    # Register routes
    register_hook_routes(app, ds)
    register_api_routes(app, ds)

    return app


# --- CLI Entry Point ---

def main():
    import uvicorn
    app = create_app()

    def handle_sigterm(signum, frame):
        sys.exit(0)

    signal.signal(signal.SIGTERM, handle_sigterm)
    uvicorn.run(app, host=config.DAEMON_HOST, port=config.DAEMON_PORT)


if __name__ == "__main__":
    main()
```

---

## Import Map

### daemon.py (orchestrator)
```python
from daemon_state import DaemonState
from daemon_hooks import register_hook_routes
from daemon_api import register_api_routes
# + FastAPI, pydantic, config, standard lib
```

### daemon_state.py
```python
import config
from grpo import SentinelGRPO
from models import Interaction
from neural_scorer import NeuralScorer
from state import StateManager
```

### daemon_hooks.py
```python
from daemon_state import DaemonState
import config
from grpo import SentinelGRPO
from heuristics import analyze_prompt, analyze_stuck_pattern, analyze_token_waste
from adversarial import analyze_code_change
from arch_sentinel_heuristics import detect_large_module, detect_circular_import
from meta_grpo import MetaGRPO, extract_injection_category
from models import Insight, Interaction, SentinelEvent
from scoring import is_mode_terminal, score_previous_interaction
from extraction import run_all as run_extraction
```

### daemon_api.py
```python
from daemon_state import DaemonState
import config
from autoresearch import AutoResearchLoop
from meta_grpo import MetaGRPO
from models import ContextEntry, Insight
```

### Dependency Graph
```
daemon.py
  ├── daemon_state.py  (state class)
  ├── daemon_hooks.py  (hot path)
  │     └── daemon_state.py
  └── daemon_api.py    (cold path)
        └── daemon_state.py
```

No circular imports. `daemon_hooks.py` and `daemon_api.py` are siblings — neither imports the other.

---

## Line Count Estimates

| File | Lines | Content |
|------|-------|---------|
| `daemon.py` | ~150 | Models, create_app, lifespan, middleware, main |
| `daemon_state.py` | ~120 | DaemonState class (5 methods) |
| `daemon_hooks.py` | ~500 | 4 hook handlers + log_event + _confidence_stage |
| `daemon_api.py` | ~450 | 18 API endpoints |
| **Total** | **~1220** | (vs 1255 original — slight reduction from removed duplication) |

All files under 500 lines.

---

## Migration Steps

### Step 1: Create `daemon_state.py`
Extract DaemonState class. No behavior change.

### Step 2: Create `daemon_hooks.py`
Move hook handlers. Change closure references (`state` → `ds.resolve_project()`, `interactions` → via ds, etc.).

Key refactoring pattern — closure variable access becomes method call:
```python
# Before (closure):
state, grpo, interactions, pid, is_project = resolve_project(req.cwd)

# After (DaemonState):
state, grpo, interactions, pid, is_project = ds.resolve_project(req.cwd)
```

### Step 3: Create `daemon_api.py`
Move API endpoints. Same refactoring pattern.

### Step 4: Slim `daemon.py`
Keep only models, create_app, lifespan, middleware, main. Wire DaemonState + register functions.

### Step 5: Update tests
```python
# Before:
from daemon import create_app

# After (unchanged — create_app still in daemon.py):
from daemon import create_app
```

`create_app()` signature is unchanged. Tests import `create_app` from `daemon.py` — no test changes needed for the split itself.

### Step 6: Verify
```bash
python -m pytest tests/ -x -q
```

---

## Request Model Location Decision

Request models (`UserPromptRequest`, `PostToolRequest`, etc.) stay in `daemon.py` because:
1. They're used by both `daemon_hooks.py` and `daemon_api.py`
2. Moving them to a separate `daemon_models.py` would be over-splitting (only 40 lines)
3. They're part of the public API contract — keeping them in the main module makes them discoverable

Both `daemon_hooks.py` and `daemon_api.py` import them:
```python
from daemon import UserPromptRequest, PostToolRequest, StopRequest, ...
```

This creates a mild dependency from hooks/api → daemon.py, but since daemon.py is the entry point this is natural (leaf modules importing from root).

---

## Risks

| Risk | Severity | Mitigation |
|------|----------|-----------|
| Circular import (daemon ↔ hooks) | Medium | Request models in daemon.py, handlers in hooks.py. Hooks imports from daemon, daemon imports register function from hooks. Use `TYPE_CHECKING` if needed. |
| DaemonState mutation races | Low | FastAPI is single-threaded per request in uvicorn default mode. Async handlers don't yield during dict mutations. |
| Tests break from import changes | Low | `create_app()` stays in `daemon.py` — test fixture unchanged. |
| Merge conflicts with in-flight work | Medium | Split as a single atomic commit. No parallel branches should touch daemon.py. |
