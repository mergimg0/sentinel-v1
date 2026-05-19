# Readiness Assessment: The Sandbox + Hive Grand Vision

## The Honest Answer

**Yes — but not as a single DAG execution. As a phased constraint-lifting sequence where each phase independently preserves convergence.**

---

## What Exists vs What's Needed

### Built and Operational (10,426 lines across 39 files)
- Daemon: 9 modules, fully wired, running on port 9100
- GRPO + scoring: 6 modules, 82 iterations of learned state
- Self-regulation: 6 modules (PID, Vickrey, sleep, health, metabolism, cognitive load)
- Intelligence: 10 modules (DAG, cross-project, pattern transfer, novelty, extraction, neural scorer...)
- Hive scaffold: 3 modules with all function signatures implemented (orchestrator, worker registry, graduation tracker)
- Shell: 7 scripts including auto-consume loop already in terminals.sh:93-137
- SOS theory: Canon across all 23 surfaces

### Not Yet Built
1. **`sandbox.py`** — The immune system. State forking, GRPO simulation, axiom verification. **Does not exist.**
2. **Verified CLI invocation** — `claude --print --dangerously-skip-permissions -p "$SPEC"` has never been tested in this codebase. AS flagged `--headless` doesn't exist. **Untested.**
3. **Sandbox ↔ worker lifecycle wiring** — Pre-spawn simulation, post-merge verification. **Not wired.**
4. **Orchestrator loop startup** — `hive_orchestrator.py run_cycle()` has the code but no entry point (no `__main__`, no daemon integration, no tmux pane). **Not activated.**
5. **Stale reconciliation** — 112 stale entries reference code that may have changed. No mechanism to check if stale specs are still relevant before simulating them. **Not built.**

---

## Why NOT a Single DAG Execution

The temptation is to send the whole vision through as one FULL_DAG spec and have the working session implement everything at once. This is wrong for three reasons:

**1. SOS says: add one constraint at a time, verify axioms at each step.**

The paper's amortised certification (Section 1, Contributions) says adding a new algorithm requires only verifying three axioms — then convergence, rates, and transfer follow for free. The implementation should follow the same principle: add one capability at a time, verify the three axioms hold for the new system, then add the next.

**2. The untested CLI is a hard blocker for everything downstream.**

If `claude --print -p "..."` doesn't produce the expected output in a worktree context, the entire worker layer is blocked. This must be validated BEFORE any spec touches the worker lifecycle. A single FULL_DAG execution would commit to the worker architecture before knowing if the foundation works.

**3. The sandbox IS the immune system — deploying without it is deploying without safety.**

The Coach's insight was correct: deploying the hive orchestrator without sandbox verification means every worker output goes through human review alone. The sandbox turns "human review" into "simulated reality + human review." Building the sandbox first means every subsequent phase has verification.

---

## The Phased Plan

### Phase 0: Activate Auto-Consume (Today, Zero Code)

```bash
export AUTO_CONSUME=true
export SENTINEL_POLL_INTERVAL=300
./start.sh full
```

**What this does:** Each mode's terminal begins auto-consuming its event queue every 5 minutes (terminals.sh:93-137). Modes produce injections autonomously. The injection cascade runs without user prompting.

**SOS mapping:** This is the BASE SOS — no new constraints, just activating the existing update operator δ at regular intervals instead of on-demand.

**Risk:** Zero. Modes only observe and inject. No code modification. No merges. No workers.

**Verification:** After 30 minutes, check queue depths and injection deliveries. If modes are consuming and producing, Phase 0 is working.

### Phase 1: Build sandbox.py — The Immune System (1-2 sessions)

**New file:** `sandbox.py` (~200 lines)

Core capabilities:
```python
class Sandbox:
    def fork_state(self, name: str) -> Path:
        """cp -r state_dir to sandbox-{name}/. Returns sandbox path."""
    
    def simulate_grpo(self, sandbox_path: Path, mode: str, n_iterations: int = 5) -> dict:
        """Run N GRPO iterations against forked state. Return gap trajectory."""
    
    def verify_axioms(self, diff_path: str) -> dict:
        """Check if a code change preserves the three SOS axioms."""
    
    def simulate_stale(self, insight_id: str, n_iterations: int = 10) -> dict:
        """Apply a stale finding in sandbox, run GRPO, measure impact."""
    
    def destroy(self, name: str) -> None:
        """Clean up sandbox directory."""
```

**SOS mapping:** `constraintLift(S_base, C_sandbox)` where C_sandbox(π) ≡ sandbox_simulation_passes(π). Convergence preserved by Theorem 2.11.

**Risk:** Low. Sandbox operates on COPIES of state.

### Phase 2: Harden Worker Spawning (1-2 sessions)

**Step 2a: Verify the CLI invocation (30 minutes)**
**Step 2b: Wire hive_orchestrator.py act() to verified CLI**
**Step 2c: Test a single manual worker**

**SOS mapping:** `constraintLift(S_sandboxed, C_worker)` — workers as async rollout (AReaL Section 5.8).

### Phase 3: Connect Sandbox to Worker Lifecycle (1 session)

Pre-spawn simulation → post-execution verification → pre-merge axiom check.

**SOS mapping:** Three constraint lifts, one per gate.

### Phase 4: Enable the Orchestrator Loop (1 session)

Graduated trust: Level 0 (human approval) → Level 1 (DIRECT auto-merge) → Level 2 (LIGHTWEIGHT auto-merge) → Level 3 (overnight mode).

---

## What to Send Through the DAG

| Phase | DAG Route | Reason |
|-------|-----------|--------|
| Phase 0 | DIRECT (env var) | No code change |
| Phase 1 | LIGHTWEIGHT → PF | New file, no existing code touched |
| Phase 2 | FULL_DAG | Touches hive_orchestrator.py, CLI verification, security surface |
| Phase 3 | FULL_DAG | Cross-cutting wiring across sandbox, orchestrator, graduation |
| Phase 4 | LIGHTWEIGHT + FULL_DAG | Startup script (LIGHTWEIGHT) + trust config (FULL_DAG) |

---

## The Deepest Thought

The SOS framework governs the implementation strategy itself. Each phase is a constraint lift that preserves convergence. Each phase can be verified independently. Each phase is useful on its own.

Activate Phase 0 immediately. Queue Phase 1 as the next spec through the DAG. Let the sandbox be built and validated. Then Phase 2-4 have an immune system to protect them.
