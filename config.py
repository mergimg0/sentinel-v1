"""Sentinel configuration — paths, defaults, constants."""

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Optional

# --- Dual-harness adapter (Phase 2): SENTINEL_HARNESS dispatch ---

HARNESS = os.environ.get("SENTINEL_HARNESS", "claude")
if HARNESS not in ("claude", "codex"):
    raise ValueError(
        f"Invalid SENTINEL_HARNESS={HARNESS!r}; expected 'claude' or 'codex'"
    )


def _default_state_dir() -> Path:
    """Default state root by harness. Codex → ~/.codex/state/sentinel;
    Claude → ~/.claude/state/sentinel."""
    if HARNESS == "codex":
        return Path.home() / ".codex" / "state" / "sentinel"
    return Path.home() / ".claude" / "state" / "sentinel"


def _default_port() -> int:
    """Default daemon port by harness. Codex → 9101; Claude → 9100."""
    return 9101 if HARNESS == "codex" else 9100


# Directories — env-overridable. Phase 2 wires harness-aware defaults; explicit
# env vars (SENTINEL_STATE_DIR / SENTINEL_HOME_DIR / CLAUDE_HISTORY_DIR) still
# win against the harness-driven defaults.
SENTINEL_HOME = Path(
    os.environ.get("SENTINEL_HOME_DIR")
    or str(Path.home() / ".claude" / "sentinel")
)
STATE_DIR = Path(
    os.environ.get("SENTINEL_STATE_DIR") or str(_default_state_dir())
)
PROJECTS_DIR = STATE_DIR / "projects"
REGISTRY_FILE = STATE_DIR / "registry.json"
CLAUDE_HISTORY_DIR = Path(
    os.environ.get("CLAUDE_HISTORY_DIR")
    or str(Path.home() / ".claude" / "projects")
)

_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,127}$")


def validate_pid(pid: str) -> str:
    """Return a safe project id or raise ValueError.

    Project ids are used as state-directory path components, so accepting raw
    caller strings here would turn API routing fields into filesystem paths.
    """
    if not isinstance(pid, str):
        raise ValueError("project id must be a string")
    if "\x00" in pid or not _PROJECT_ID_RE.fullmatch(pid):
        raise ValueError(
            "project id must match ^[A-Za-z0-9_]([A-Za-z0-9_-]{0,127})$"
        )
    return pid

# Server
DAEMON_HOST = "127.0.0.1"
DAEMON_PORT = int(os.environ.get("SENTINEL_PORT") or _default_port())
AUTO_CONSUME = os.environ.get("AUTO_CONSUME", "true").lower() in ("true", "1", "yes")

# GRPO
GRPO_TRIGGER_TURNS = 3
GRPO_PERTURBATIONS = 10
GRPO_SIGMA = 0.05  # kept for backward compat; oscillating phases override per-cycle
GRPO_BLEND_RATIO = 0.3
GRPO_WEIGHT_FLOOR = 0.05

# Oscillating sigma: 3-phase cycle maps to SOS local basin theory (Def 2.15):
#   accumulate = fine-tune within current basin (low σ, exploit local c_B)
#   disrupt    = attempt basin escape (high σ, search for higher M_B)
#   breakout   = consolidate after entering new basin (medium σ)
GRPO_SIGMA_ACCUMULATE = 0.02   # fine-tune around current optimum
GRPO_SIGMA_DISRUPT = 0.15      # large perturbations to escape local optima
GRPO_SIGMA_BREAKOUT = 0.05     # consolidate improvements found during disruption
GRPO_CYCLE_LENGTH = 10         # iterations per phase (configurable)
GRPO_MAX_ORBIT_LENGTH = 100    # cap orbit array to prevent unbounded growth
GRPO_DECAY_LAMBDA = 0.05       # exponential decay half-life ≈ 14 interactions

# Category Breadth
BREADTH_WINDOW = 10       # last N sessions to consider
BREADTH_FRAGILE = 0.3     # below this = fragile
BREADTH_LEARNED = 0.8     # above this = fully learned

# AutoResearch
AUTORESEARCH_ENABLED = os.environ.get("AUTORESEARCH_ENABLED", "true").lower() in ("true", "1", "yes")
AUTORESEARCH_INTERVAL_MINUTES = int(os.environ.get("AUTORESEARCH_INTERVAL_MINUTES", "30"))
# Cross-project cycle wall-clock budget (seconds). Phase B walks the registry
# once and may run ForgeStream + meeting-prep observation across all projects;
# 60s is the spec default. Bounds [10.0, 300.0]. Not GRPO-tunable.
AUTORESEARCH_CROSS_TIMEOUT_S = float(os.environ.get("AUTORESEARCH_CROSS_TIMEOUT_S", "60.0"))
AUTORESEARCH_CROSS_TIMEOUT_S = max(10.0, min(300.0, AUTORESEARCH_CROSS_TIMEOUT_S))

# ForgeStream bridge
FORGESTREAM_BRIDGE_ENABLED = os.environ.get("FORGESTREAM_BRIDGE_ENABLED", "true").lower() in ("true", "1", "yes")
FORGESTREAM_TOKEN_SUBCAP = 1500  # Max tokens from meeting-sourced injections per session
FORGESTREAM_TEST_MODE = os.environ.get("FORGESTREAM_TEST_MODE", "false").lower() in ("true", "1")

# ForgeStream Meta-GRPO² hyperparameters (OT E4: configurable, uncalibrated)
FORGESTREAM_ACCEL_MULTIPLIER = 3.0      # Sensitivity to improvement acceleration
FORGESTREAM_VARIANCE_MULTIPLIER = 20.0  # Sensitivity to trajectory smoothness
FORGESTREAM_META_MIN_TRIGGER = 3        # Adaptive Meta-GRPO² min frequency
FORGESTREAM_META_MAX_TRIGGER = 10       # Adaptive Meta-GRPO² max frequency

# Causal chain tracking
CAUSAL_CHAIN_MAX_AGE_HOURS = 48         # Max age for causal chain links

# Rapport monitoring
RAPPORT_ALERT_DECLINE_THRESHOLD = 0.10  # 10% decline triggers coaching
RAPPORT_ALERT_MIN_MEETINGS = 3          # Minimum meetings for trend detection

# Cascade pipeline
CASCADE_MAX_STAGE_AGE_HOURS = 2         # Max time between cascade stages

# Knowledge graph
KNOWLEDGE_GRAPH_MAX_NODES = 300         # D3 limit; connectivity-weighted recency eviction (OT E5)

# Braintrust observability
BRAINTRUST_API_KEY = os.environ.get("BRAINTRUST_API_KEY", "")

# Thinking pipeline limits (OT-THINK-002). 0 = no limit (capture everything).
THINKING_CAPTURE_LIMIT = 0           # Max chars from transcript thinking blocks (0=unlimited)
THINKING_BRAINTRUST_PREVIEW_LIMIT = 0  # Chars forwarded to Braintrust (0=unlimited)
THINKING_MAX_ALLOC = 0               # Max alloc before slicing (0=no guard)

# Autonomous Loop (0 = unlimited where applicable)
AUTONOMOUS_CYCLE_INTERVAL_MINUTES = 20     # Minutes between autonomous cycles
AUTONOMOUS_DAILY_TOKEN_BUDGET = 0          # Tokens per day (0=unlimited)
AUTONOMOUS_MAX_SPECS_PER_CYCLE = 0         # Auto-generated specs per cycle (0=unlimited)
AUTONOMOUS_MAX_SIMS_PER_CYCLE = 0          # Sandbox simulations per cycle (0=unlimited)
AUTONOMOUS_MODE_ANALYSIS_TIMEOUT = 0       # Seconds per mode analysis (0=no timeout)
AUTONOMOUS_STALE_TRIAGE_TOP_N = 0          # Stale entries to triage per cycle (0=all)
AUTONOMOUS_WORKER_PROMPT_MAX_TOKENS = 0    # Tokens in worker prompt (0=unlimited)
AUTONOMOUS_ENABLED = os.environ.get("AUTONOMOUS_ENABLED", "false").lower() in ("true", "1")
AUTONOMOUS_PAPER_DIRS = [
    str(Path.home() / "projects" / "dem-platform" / "papers" / "all"),
    str(Path.home() / "Downloads" / "important-papers"),
]

# Autonomous GRPO Bridge
GRPO_ACCEPTED_SOURCES = {"hooks", "autonomous"}  # Source systems accepted by GRPO evaluator
AUTONOMOUS_SIGNAL_SESSION_PREFIX = "autonomous-"  # Session ID prefix for synthetic interactions
MAX_FIX_RETRIES_PER_SPEC = 2                      # Max fix-spec attempts per original spec

# Research Autonomous Loop
RESEARCH_DAILY_TOKEN_BUDGET = 1_000_000
RESEARCH_CYCLE_INTERVAL_MINUTES = 30
RESEARCH_MAX_CONCURRENT_WORKERS = 2
RESEARCH_MIN_WORDS = 1500
RESEARCH_MIN_SOURCES = 10
RESEARCH_MIN_CROSS_REFS = 3
RESEARCH_COLD_START_THRESHOLD = 10   # Below this interaction count, use research heuristics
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

# --- B-mode (Scout / Feed Harvester) ---
RESEARCH_B_ENABLED = os.environ.get("RESEARCH_B_ENABLED", "true").lower() in ("true", "1")
RESEARCH_B_INTERVAL_HOURS = int(os.environ.get("RESEARCH_B_INTERVAL_HOURS", "4"))
RESEARCH_B_MAX_ITEMS_PER_SOURCE = 25
RESEARCH_B_DEDUP_RETENTION_DAYS = 90
RESEARCH_B_DAILY_TOKEN_BUDGET = 50_000  # Haiku tokens — ~$0.01/day
CLAUDE_RESEARCH_B_FLAGS = [
    "claude", "--print", "--dangerously-skip-permissions",
    "--model", "claude-haiku-4-5-20251001",
    "-p"
]

# --- C-mode (Synthesis Engine) ---
RESEARCH_C_ENABLED = os.environ.get("RESEARCH_C_ENABLED", "true").lower() in ("true", "1")
RESEARCH_C_INTERVAL_HOURS = int(os.environ.get("RESEARCH_C_INTERVAL_HOURS", "12"))
RESEARCH_C_MAX_CONCURRENT_WORKERS = 20  # Boosted for uncategorized cluster
RESEARCH_C_SCALE_CEILING = 20
RESEARCH_C_SCALE_THRESHOLD = 3          # Consecutive successes before scale-up
RESEARCH_C_SCALE_INCREMENT = 5
RESEARCH_C_WORKER_TIMEOUT = 2400        # 40 min per worker (synthesis is deeper)
RESEARCH_C_DAILY_TOKEN_BUDGET = 500_000  # Sonnet tokens
CLAUDE_RESEARCH_C_FLAGS = [
    "claude", "--print", "--dangerously-skip-permissions",
    "--output-format", "stream-json",
    "--model", "claude-sonnet-4-6",
    "--effort", "max",
    "-p"
]

# --- Cross-tier rate governor ---
API_RATE_LIMIT_RPM = int(os.environ.get("ANTHROPIC_RATE_LIMIT_RPM", "1000"))
TIER_RATE_ALLOCATION = {
    "a": 0.50,  # 50% of rate limit for A-mode
    "b": 0.05,  # 5% for B-mode (minimal)
    "c": 0.45,  # 45% for C-mode
}

# Learning Mode
LEARN_MODE_GRPO_TRIGGER_TURNS = 2
LEARN_MODE_GRPO_ROLLING_WINDOW = 10
LEARN_MODE_GRPO_SIGMA_ACCUMULATE = 0.03
LEARN_MODE_GRPO_BLEND_RATIO = 0.4
LEARN_MODE_DEFAULTS: dict[str, dict[str, float]] = {
    "arch_sentinel": {
        "system_context": 0.25,
        "interview_relevance": 0.25,
        "depth_calibration": 0.20,
        "bridge_quality": 0.15,
        "conciseness": 0.15,
    },
    "idea_reactor": {
        "analogy_quality": 0.25,
        "ts_bridge": 0.25,
        "memorability": 0.20,
        "accuracy": 0.15,
        "interview_utility": 0.15,
    },
    "orange_team": {
        "challenge_relevance": 0.25,
        "patrick_simulation": 0.20,
        "difficulty_calibration": 0.20,
        "constructiveness": 0.20,
        "specificity": 0.15,
    },
    "red_team": {
        # Provisional learn-mode weights; refined during Day-2 prompt iteration
        # per arch-spec §M. Categories chosen to mirror the GRPO axes the gate cares
        # about, summing to 1.0.
        "evidentiary_discipline": 0.25,
        "sycophancy_resistance": 0.20,
        "specificity": 0.20,
        "claim_extraction_recall": 0.15,
        "constructiveness": 0.20,
    },
}

# RunPod Neural Scorer
RUNPOD_SCORER_ENDPOINT = os.environ.get("RUNPOD_SCORER_ENDPOINT", "")
RUNPOD_SCORER_API_KEY = os.environ.get("RUNPOD_SCORER_API_KEY", "")

# Sandbox Engine
SANDBOX_MAX_CONCURRENT = 10           # Max concurrent sandboxes (disk budget: ~100KB each for state-only)
SANDBOX_DEFAULT_TTL_SECONDS = 3600    # Auto-destroy after 1 hour
SANDBOX_DREAM_TOP_N = 5              # Top N stale entries to simulate during dream state
SANDBOX_DREAM_SIM_ITERS = 3          # Quick simulation depth for dream phase

# Neural Evaluator Cutover
NEURAL_CUTOVER_SHADOW_MIN_ITERS = 50
NEURAL_CUTOVER_SHADOW_MIN_CONCORDANCE = 0.7
NEURAL_CUTOVER_AB_MIN_ITERS = 100
NEURAL_CUTOVER_AB_MIN_WIN_RATE = 0.55
TRAINING_READY_MIN_EXAMPLES = 500

# Lean 4 Formal Verification
LEAN4_PROOF_TIMEOUT_SECONDS = 60      # Timeout per proof obligation
LEAN4_PROJECT_DIR = STATE_DIR / "lean4"

# CEGL Cycle
CEGL_TRIGGER_EVERY_N_GRPO = 10       # Run CEGL every N GRPO iterations
CEGL_STALE_TRIAGE_TOP_N = 10         # Top N for stale triage during CEGL

# Noise Budget — raised for long sessions with high injection throughput
MAX_AUTO_INJECT_PER_TURN = 10
MAX_CURATED_PER_TURN = 10
MAX_TOKENS_PER_TURN = 2000
MAX_TOKENS_PER_SESSION = 50000
MAX_QUEUE_PER_MODE = 100
BACKPRESSURE_THRESHOLD = 2000  # Stop routing events to modes with queue depth above this
SNR_WINDOW_EVENTS = 500  # Events to analyze for SNR computation
EXPLORATION_TURN_INTERVAL = 7  # Every 7th turn uses uniform weights for injection selection
SLEEP_CYCLE_INTERVAL = 30  # Turns between sleep cycles (was 15)
SLEEP_DURATION = 1  # Turns of injection suppression during sleep (was 2)

# --- Project Anticipate: Cognitive Intervention Architecture ---

# Verification Oracle
VERIFICATION_ORACLE_ENABLED = True
VERIFICATION_CACHE_TTL_TURNS = 8       # Turns before cached entry considered stale
VERIFICATION_MAX_ENTRIES = 200          # Max cache entries per session
VERIFICATION_MAX_CONTEXT_CHARS = 400    # Max chars in additionalContext injection
VERIFICATION_MIN_REINJECT_GAP = 2       # Min turns between re-injections for same item

# Thinking Tripwire
THINKING_TRIPWIRE_ENABLED = True
TRIPWIRE_THRESHOLD_EXTENDED = 3_000     # 58% struggle rate (from 1,777-block analysis)
TRIPWIRE_THRESHOLD_STRUGGLING = 5_000   # ~75% struggle rate (interpolated)
TRIPWIRE_THRESHOLD_CRITICAL = 10_000    # 88% struggle rate
TRIPWIRE_COOLDOWN_TURNS = 3             # Min turns between tripwire injections
TRIPWIRE_MAX_QUEUED = 2                 # Max queued tripwire injections

# Search Preheater
SEARCH_PREHEATER_ENABLED = True
PREHEATER_INDEX_TTL_SECONDS = 1800      # 30 minutes before index refresh
PREHEATER_MAX_INDEX_FILES = 5000        # Max files in index
PREHEATER_MAX_HINT_CHARS = 300          # Max chars in search hint

# Conversation RAG (/history endpoint)
HISTORY_ENABLED = True
HISTORY_RAG_DB_PATH = "conversation_rag.db"   # under state_dir
HISTORY_INGESTER_INTERVAL_SECONDS = 300       # 5 min — used by manual --once / cron, not by auto-startup
HISTORY_AUTO_INGEST = (HARNESS == "claude")   # v1: ingester auto-runs from daemon lifespan.
                                              # Codex harness disables auto-ingest (no Claude
                                              # transcript root to scan).
                                              # index_all now runs via asyncio.to_thread (in
                                              # conversation_rag._index_pass_sync) and the loop
                                              # has a 60s startup delay so FastAPI readiness
                                              # completes before the first cold-index pass.
                                              # Manual ingest still works: `python3 conversation_rag.py --once`
                                              # or `POST /history/reindex`.
HISTORY_TOP_K_DEFAULT = 5
HISTORY_HAIKU_TIMEOUT_SECONDS = 30            # subprocess timeout (R16 lesson)
HISTORY_USE_HAIKU = False                     # v0: skip Haiku, use first-200-words deterministic
                                              # summaries. Avoids the hours-long cold-index path.
                                              # v1 trigger: when index_all runs in to_thread.
HISTORY_JSONL_ROOT = str(CLAUDE_HISTORY_DIR)  # Back-compat alias; prefer CLAUDE_HISTORY_DIR for new code.

# --- Sentinel v3: Additional Configuration ---

# Hedged Analysis Engine (S1)
HEDGED_TIMEOUT_MS = 30_000              # Mode response timeout (GRPO-tunable: 10K-120K)
HEDGED_EARLY_EXIT_CONFIDENCE = 0.95     # Single-response shortcut (GRPO-tunable: 0.85-1.0)
HEDGED_EARLY_EXIT_WINDOW_MS = 10_000    # Early-exit time window (GRPO-tunable: 5K-30K)

# Thinking Tripwire GRPO Signal (S9)
THINKING_EFFICIENCY_WEIGHT = 0.15       # Penalty weight for long thinking blocks (GRPO-tunable: 0.0-0.30)

# Mode Lifecycle (S4)
MODE_TICK_INTERVAL_SECONDS = 60         # Default tick interval (GRPO-tunable: 30-300)
MODE_CONFIDENCE_FLOOR_ACTIVE = 0.90     # Injection quality during active sessions
MODE_CONFIDENCE_FLOOR_IDLE = 0.80       # During idle
MODE_CONFIDENCE_FLOOR_AWAY = 0.70       # During away
MODE_MAX_INJECTIONS_PER_TICK = 2        # Max injections per tick

# Mode Evolution (S6)
MODE_EVOLUTION_REPORT_INTERVAL = 100    # GRPO iterations between health reports
MODE_EVOLUTION_REDESIGN_THRESHOLD = 0.15  # Adoption rate below this -> REDESIGN
MODE_EVOLUTION_AMPLIFY_THRESHOLD = 0.40   # Above this -> AMPLIFY
CROSS_PROJECT_TRANSFER_SEED_Q = 0.3     # Starting Q-value for transferred findings

# Adversarial Engine (S3)
ADVERSARIAL_V2_ENABLED = True           # Enable v2 adversarial checks
ADVERSARIAL_CLASSIFIER_ENABLED = False  # Enable injection classifier (needs LLM)

# --- Thinking Block Compiler (SPEC_THINKING_BLOCK_COMPILER) ---

# S1: Thinking Block Compiler
THINKING_COMPILER_ENABLED = True
COMPILER_MIN_BLOCK_LENGTH = 200        # Don't compile trivial blocks
COMPILER_MAX_RESULTS_RETAINED = 5000   # JSONL rotation threshold

# S2: Tactic Profiler
TACTIC_PROFILER_ENABLED = True
TACTIC_MATCH_THRESHOLD = 0.3          # Jaccard similarity for matching
TACTIC_MAX_EXEMPLARS = 20
TACTIC_LOW_PROFICIENCY = 0.4          # Gap detection threshold
TACTIC_CONVERGED = 0.8                # Proficiency threshold for transfer

# S3: Morphism Detector
MORPHISM_DETECTOR_ENABLED = True
MORPHISM_DETECTION_INTERVAL_MINUTES = 30
MORPHISM_STRUCTURAL_THRESHOLD = 0.6
MORPHISM_VALIDATION_EXEMPLARS = 5

# S4: Phase-Aware GRPO
PHASE_CLASSIFIER_ENABLED = True
PHASE_MODULATION_MAX = 1.4            # Maximum boost factor
PHASE_MODULATION_MIN = 0.6            # Minimum dampen factor

# S5: Real-Time Amplification
REALTIME_AMPLIFIER_ENABLED = False     # Off by default (requires ForgeStream)
REALTIME_REWARD_BUFFER_SIZE = 3        # Rewards before GRPO trigger
REALTIME_DISMISS_TIMEOUT_SECONDS = 60

# --- Vertical Cognitive Stack (VCS) ---

# Layer 2: Perturbation Engine
PERTURBATION_ENGINE_ENABLED = True
PTE_FLATLINE_THRESHOLD = 0.03         # |delta_gap| below this = flatlined
PTE_FLATLINE_WINDOW = 5               # Consecutive iterations
PTE_COLLAPSE_THRESHOLD = 0.15         # Gap increase for collapse
PTE_MIN_PROBE_GAP = 3                 # Minimum iterations between probes
PTE_MEASUREMENT_ITERATIONS = 3        # Iterations to measure probe effect

# Layer 3: Immune Memory Architecture
IMMUNE_MEMORY_ENABLED = True
IMA_MAX_ANTIBODIES = 20               # Max active antibodies per session
IMA_MEMORY_CELL_THRESHOLD = 0.8       # Confidence for B-cell promotion
IMA_MEMORY_CELL_MIN_EVALS = 20        # Evaluations before promotion
IMA_BASELINE_TURNS = 10               # Turns to build tolerance baseline

# Layer 4: Amplification Futures Market
FUTURES_MARKET_ENABLED = True
AFM_MIN_SLOTS_PER_MODE = 1            # Cold-start trap breaker
AFM_HIGH_AMPLIFICATION = 10.0         # Threshold for extended TTL
AFM_EXTENDED_TTL_HOURS = 4            # TTL for high-amplification bids
AFM_STANDARD_TTL_HOURS = 1            # TTL for normal bids

# Layer 5: Self-Modifying Skills
SKILL_EVOLUTION_ENABLED = True
SMS_MAX_VARIANTS = 4                   # Variants per skill
SMS_MUTATION_INTERVAL = 20             # GRPO cycles between mutations
SMS_MAX_DIFF_RATIO = 0.30              # Maximum mutation drift from original
SMS_PILOT_SKILLS = ["tdd", "debug", "commit"]

# KAB: Knowledge Asymmetry Bridge
KNOWLEDGE_BRIDGE_ENABLED = True
KAB_MIN_INJECTION_GAP = 5             # Minimum turns between bridge injections
KAB_FLOW_THRESHOLD = 0.4              # Edit density above this = in flow
KAB_MIN_RELEVANCE = 0.7               # Minimum relevance to surface

# --- Integration Architecture Wiring Flags ---

# Phase 2: Context Preservation
COMPACTION_BRIDGE_ENABLED = True        # Reinject facts after context compaction
INJECTION_FORMAT_V2_ENABLED = True      # Structured [SENTINEL] format with suggestions

# Phase 3: Parallel Analysis (OFF by default — major pipeline change)
HEDGED_ENGINE_ENABLED = False
MEMORY_GRAPH_ENABLED = False

# Phase 4: Evolution (OFF by default — adds LLM latency)
IDEA_PIPELINE_ENABLED = False
MODE_EVOLUTION_ENABLED = False
MODE_LIFECYCLE_ENABLED = False

# Phase 6: VCS (OFF by default — experimental)
VCS_ENABLED = False

# Dormancy detection
DORMANCY_SD_THRESHOLD = 0.02  # Orbit StdDev below this = flatlined
DORMANCY_WINDOW = 10  # Steps to check for flatline
DORMANCY_COOLDOWN = 20  # Minimum iterations between annealing
DORMANCY_BOOST_DURATION = 5  # Iterations of meta-weight boost after anneal

# Ecosystem delivery
BIODIVERSITY_STARVATION_TURNS = 10  # Turns without delivery = starved
SIZE_BONUS_THRESHOLD = 500  # Chars below this get 1.2x bonus
SIZE_PENALTY_THRESHOLD = 5000  # Chars above this get 0.7x penalty (was 2000)

# Stale digest
STALE_DIGEST_TOP_N = 10  # Top entries to include in digest

# Hive orchestrator
CLAUDE_CLI = "claude"
CLAUDE_PRINT_FLAGS = ["--print", "--dangerously-skip-permissions", "-p"]
CLAUDE_STREAM_FLAGS = ["--print", "--dangerously-skip-permissions", "--output-format", "stream-json", "-p"]
WORKER_TIMEOUT_SECONDS = 1800  # 30 minutes max per worker
OVERNIGHT_TOKEN_BUDGET = 500_000
CRITICAL_PATH_FILES = {
    "daemon.py", "config.py", "daemon_hooks.py", "grpo.py", "meta_grpo.py",
    "daemon_injection.py", "state.py", "models.py",
}

# Per-mode outcome look-ahead: turns after adoption before measuring outcome_delta.
# Creative modes need longer windows — their value manifests 5-15 turns later.
# Operational modes (OT/AS/TE) keep the default 3-turn immediate feedback window.
OUTCOME_LOOKAHEAD_DEFAULT = 3
OUTCOME_LOOKAHEAD_PER_MODE: dict[str, int] = {
    "idea_reactor": 10,     # Ideas influence approach decisions many turns later
    "prompt_forge": 7,      # Prompt improvements carry forward across tasks
    "insight_miner": 5,     # Pattern extractions need time to prove useful
    "red_team": 5,          # Verified-critique value manifests within ~5 turns
}

# ForgeStream meta-optimization mode (separate from normal GRPO trigger cycle)
FORGESTREAM_META_MODE = "forgestream_meta"
FORGESTREAM_META_TRIGGER_MEETINGS = 5  # Tune every N meetings

COOLDOWN_AFTER_DISMISSALS = 5
MIN_TURNS_BETWEEN_SAME_CATEGORY = 2
AUTO_INJECT_CONFIDENCE_MIN = 0.9
INJECTION_TTL_HOURS = 1  # Injections older than this rotate to stale_pileup.jsonl
# Per-mode TTL overrides: generative modes need longer delivery windows
# because their low meta-weight means fewer delivery slots per turn
INJECTION_TTL_PER_MODE: dict[str, int] = {
    "idea_reactor": 4,      # Complex specs need multi-turn consideration
    "prompt_forge": 3,       # Prompt rewrites need review time
    "insight_miner": 2,      # Pattern extractions, moderate urgency
    "red_team": 6,           # Verified contradictions deserve longer delivery window
}

# red_team cross-mode hook (arch-spec §F.7.9, §G.1).
# When True, /inject runs the red_team gate against the injection's claim_text
# before queueing. Fail-open on timeout (R24): a timeout does NOT block the
# injection — gate is best-effort, not a hard gate.
RED_TEAM_CROSS_MODE_AUDIT_ENABLED = True
RED_TEAM_CROSS_MODE_AUDIT_TIMEOUT_S = 1.5


# Mode names — GRPO modes get optimization, ALL_MODES get event routing
MODES = ["prompt_forge", "orange_team", "insight_miner", "idea_reactor", "arch_sentinel", "token_economist", "red_team", "loop_worker"]
CREATIVE_MODES = {"idea_reactor", "insight_miner"}  # SOS: diversity gate expands proposal search within keep/discard framework (Thm 5.6). Monotone Improvement still enforced post-blend.
GENERATIVE_MODES = {"idea_reactor", "insight_miner", "prompt_forge"}  # Meta-GRPO: divergent evaluation track
ALL_MODES = MODES + ["coach"]

# Default strategy weights per mode
MODE_DEFAULTS: dict[str, dict[str, float]] = {
    "prompt_forge": {
        "specificity": 0.2, "constraints": 0.15, "context": 0.2,
        "examples": 0.1, "anti_patterns": 0.15, "success_criteria": 0.1,
        "simplify": 0.1,
    },
    "orange_team": {
        "security": 0.2, "edge_cases": 0.2, "scalability": 0.15,
        "intent_drift": 0.2, "pattern_violations": 0.15, "error_handling": 0.1,
    },
    "insight_miner": {
        "decisions": 0.2, "solutions": 0.2, "failures": 0.2,
        "patterns": 0.2, "extraction_threshold": 0.1, "novelty_bias": 0.1,
    },
    "idea_reactor": {
        "creativity": 0.2, "relevance": 0.2, "feasibility": 0.15,
        "novelty": 0.2, "actionability": 0.15, "surprise": 0.1,
    },
    "arch_sentinel": {
        "coherence": 0.18, "separation_of_concerns": 0.18, "dependency_hygiene": 0.16,
        "api_consistency": 0.16, "debt_detection": 0.16, "spec_conformance": 0.16,
    },
    "token_economist": {
        "read_efficiency": 0.18, "search_efficiency": 0.16, "prompt_conciseness": 0.18,
        "tool_selection": 0.16, "context_preservation": 0.16, "waste_detection": 0.16,
    },
    "red_team": {
        # GRPO axes per v2.1 §2.11 / §4.1. Zero overlap with orange_team's six.
        # Sums to 1.0.
        "evidentiary_discipline": 0.30,
        "sycophancy_resistance": 0.20,
        "goal_alignment_acuity": 0.15,
        "claim_extraction_recall": 0.15,
        "counter_evidence_strength": 0.10,
        "source_agnosticism": 0.05,
        "refusal_calibration": 0.05,
    },
    "loop_worker": {
        # Loop Worker GRPO axes — supervisory long-horizon mission persistence.
        # Categories chosen per spec §10 Q3 recommendation. Sums to 1.0.
        "mission_alignment": 0.25,
        "drift_detection": 0.25,
        "claim_verification": 0.25,
        "checkpoint_cadence": 0.25,
    },
    "forgestream_meta": {
        "evaluator_sigma": 0.2,        # How aggressively to explore evaluator weights
        "rapport_target_bias": 0.2,    # How much to trust sigmoid vs raw data
        "config_sensitivity": 0.2,     # Config tuning reactivity
        "prompt_exploration": 0.2,     # Extraction granularity search range
        "meeting_count_trust": 0.2,    # Blend ratio acceleration
    },
}

# Constraint bounds for GRPO-tunable parameters
NOISE_CONSTRAINTS = {
    "auto_inject_confidence_min": (0.7, 1.0),
    "max_curated_per_turn": (3, 15),
    "max_tokens_per_turn": (500, 3000),
    "cooldown_after_dismissals": (2, 10),
}

# Per-mode, per-weight bounds: {mode: {weight_key: (min, max)}}
# Prevents GRPO from collapsing critical weights to near-zero.
MODE_WEIGHT_BOUNDS: dict[str, dict[str, tuple[float, float]]] = {
    "insight_miner": {
        "extraction_threshold": (0.05, 0.3),
        # Prevent uniform collapse: at least one core category must differentiate.
        # Without bounds, all 4 categories sit at 0.2 for 80+ iterations because
        # the evaluator gets no adoption signal to prefer one over another.
        # These asymmetric bounds create a gradient GRPO can optimize against.
        "decisions": (0.10, 0.40),
        "solutions": (0.10, 0.40),
        "failures": (0.05, 0.35),   # Slightly lower floor — failures less frequent
        "patterns": (0.10, 0.40),
    },
    "loop_worker": {
        # SPEC_LOOP_WORKER_MODE.md §10 Q3 — seed bounds preventing uniform
        # collapse to 0.25 across all four loop_worker GRPO axes. mission_alignment
        # is the supervisory primary; checkpoint_cadence has the lowest floor
        # because cadence drift is the lowest-severity signal.
        "mission_alignment":   (0.15, 0.40),
        "drift_detection":     (0.15, 0.40),
        "claim_verification":  (0.10, 0.35),
        "checkpoint_cadence":  (0.10, 0.35),
    },
}


# --- Project Identity ---

def project_id(project_path: str) -> str:
    """Derive a unique, human-readable project ID from an absolute path.

    Example: /Users/mghome/projects/forgestream -> forgestream-a1b2c3
    """
    basename = Path(project_path).name
    hash_suffix = hashlib.md5(project_path.encode()).hexdigest()[:6]
    return f"{basename}-{hash_suffix}"


def project_state_dir(project_path: str) -> Path:
    """Return the state directory for a specific project."""
    return PROJECTS_DIR / project_id(project_path)


def validate_project_path(path: str) -> bool:
    """Validate a registry path is a legitimate project directory.

    Rejects paths outside user's home, symlinks to unexpected locations,
    and paths with '..' components. (OT S2)
    """
    p = Path(path).resolve()
    home = Path.home().resolve()
    if not str(p).startswith(str(home)):
        return False
    if ".." in Path(path).parts:
        return False
    if not p.is_dir():
        return False
    return True


def load_registry(include_modes: bool = False) -> dict:
    """Load the project registry: maps project paths to metadata.

    By default filters out mode directories (is_mode=True) so only real
    projects are returned. Pass include_modes=True for the full registry.
    """
    if not REGISTRY_FILE.exists():
        return {}
    raw = json.loads(REGISTRY_FILE.read_text())
    if include_modes:
        return raw
    return {path: meta for path, meta in raw.items() if not meta.get("is_mode", False)}


def load_registry_validated() -> dict:
    """Load registry with path validation. (OT S2)"""
    raw = load_registry()
    return {p: m for p, m in raw.items() if validate_project_path(p)}


def save_registry(registry: dict) -> None:
    """Save the project registry atomically."""
    REGISTRY_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = REGISTRY_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(registry, indent=2))
    tmp.rename(REGISTRY_FILE)


def match_project(cwd: str, registry: dict) -> Optional[str]:
    """Match a cwd to a registered project path.

    Returns the project path if:
    - cwd starts with any registered project path (normal hook routing), OR
    - cwd exactly matches a project_id string (mode terminals injecting by ID
      instead of path — prevents phantom double-hashed state directories).

    Returns None if no match.
    """
    for project_path in registry:
        if cwd.startswith(project_path):
            return project_path
    # Secondary: match by project_id (e.g. "proofforge-079c4a" → full path)
    for project_path in registry:
        if cwd == project_id(project_path):
            return project_path
    # Tertiary: match by bare basename (e.g. "proofforge" → "/Users/.../proofforge")
    # Prevents phantom project creation from inject API with bare names
    for project_path in registry:
        if Path(project_path).name == cwd:
            return project_path
    # Quaternary: Fix C terminal dirs (state/projects/<pid>/terminals/<mode>)
    import re
    m = re.match(r".*/projects/([^/]+)/terminals/", cwd)
    if m:
        target_pid = m.group(1)
        for project_path in registry:
            if project_id(project_path) == target_pid:
                return project_path
    # Quinary: Match research worktree directories (biotech-<worker_id>)
    # Research loop creates worktrees at <project_parent>/biotech-<worker_id>
    for project_path in registry:
        parent = str(Path(project_path).parent)
        if cwd.startswith(parent + "/"):
            wt_name = Path(cwd.rstrip("/")).name
            basename = Path(project_path).name
            if wt_name.startswith(f"{basename}-") or wt_name.startswith("biotech-"):
                return project_path
    return None
