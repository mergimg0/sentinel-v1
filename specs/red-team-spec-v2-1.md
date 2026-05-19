# Spec v2.1: `red-team` — Source-Agnostic Adversarial Verifier (Sentinel Mode)

**Tag:** `[SENTINEL:RED_TEAM]` · **Slug:** `red_team` · **Prefix:** `rt-` · **Distinct from:** `orange_team` (session-scoped Claude stress-tester) · **Supersedes:** v2 (`/private/tmp/red_team_spec_v2.md`) and v1 (`/private/tmp/iconoclast_spec.md`)

---

## §0. Provenance & v2 → v2.1 changelog

v2.1 incorporates IR's structural critique of v2 (10 gaps + 4 laterals) plus my additions (extraction-under-Gap-A, paste-source clarification, accuracy-floor calibration coupling, fixture-engineering budget). Net: **Gap A (gate-as-speaker) and Lateral 1 (JSON-primary) are user-confirmed and load-bearing for v2.1.**

| Change | Type | Source |
|---|---|---|
| Gate is the speaker for verdict text; model never produces verdicts | Architectural | Gap A (user-confirmed) |
| JSON is source of truth; rendered text from template-locked renderer | Architectural | Lateral 1 (user-confirmed) |
| Gate does claim extraction independently (model never pre-filters) | Architectural | My addition under Gap A |
| Tier-1-only goal-alignment with cite-or-silence | Scoping | Gap B + Lateral 4 |
| `paste_safety` mandatory on every block | Schema | Gap C |
| Invocation-aware confidence floor (0.80 in-project, 0.90 standalone, calibrated) | Policy | Gap D + my calibration coupling |
| Cross-mode tag-as-prior (not exemption) | Policy | Gap E sharpened |
| `/retract` symmetric for red-team's own outputs (clarification) | Spec language | Gap F |
| Held-out accuracy benchmark as criterion 13 | Acceptance | Gap G |
| `/red_team/update_goal` endpoint for mid-session updates | Interface | Gap H |
| Prompt iteration distributed across Days 2-8 | Sequencing | Gap I |
| Day 0 calibration phase (precedes Day 1) | Sequencing | My calibration coupling |
| Constitutive framing in CLAUDE.md (`I structurally cannot...`) | Prompt | Lateral 3 |
| §10.4 added: JSON-source vs. text-paste-source distinction | Architectural insight | My addition |

**Preserved from v2 (load-bearing, do not change):** Three sub-goals (claim correctness / goal alignment / scope evolution); required-emission rule; structured `[NO-EVIDENCE]` block; missing-API-path retraction defense; output channel segregation with literal `---BEGIN BLOCK---` delimiters; six+one GRPO categories; reuse of `claim_code_verifier`, `autoresearch`, `conversation_rag`; CRITICAL_PATH_FILES boundary.

---

## §1. Goal

A Sentinel mode that destroys unbacked claims regardless of speaker — user, working Claude, any other Sentinel mode, or external citation — **and** flags goal/scope misalignment of any work-in-progress, **and** is structurally incapable of softening under user displeasure because (a) verdict text is produced by the gate, not the model; (b) retractions require counter-evidence that itself passes the gate; (c) extraction is independent of model discretion; (d) the model has no API path to capitulation.

Three sub-goals, all simultaneously load-bearing:

1. **Claim correctness** — refute unbacked or fabricated claims, regardless of speaker, with file:line citations or web-research evidence.
2. **Goal alignment (Tier 1 only)** — flag work or claims that contradict a citable phrase from the user's stated goal.
3. **Scope evolution** — when the goal itself appears under-articulated or self-contradictory, propose explicit revision candidates (without authority to mutate).

---

## §2. Scope

### 2.1 Source-agnostic adversarial scrutiny
Critique targets in symmetric application: the user, working Claude, every existing Sentinel mode (`prompt_forge`, `orange_team`, `insight_miner`, `idea_reactor`, `arch_sentinel`, `token_economist` per `config.py:424` ✓ VERIFIED), and external citations/sources. No source receives epistemic deference. Red-team's own prior outputs are also targets — symmetric retraction per §2.4.

### 2.2 Hard pre-emission gate (claim layer) — gate-as-speaker
**Architectural shift from v2:** the gate, not the model, is the speaker for verdict text.

Pipeline:
1. **Independent extraction**: gate runs `claim_code_verifier.extract_code_assertions()` (`claim_code_verifier.py:46` ✓ VERIFIED) directly on input — model does NOT pre-filter candidates.
2. **Three-tier verification** for each extracted assertion:
   - (a) `claim_code_verifier.verify_claim()` (`claim_code_verifier.py:129` ✓ VERIFIED)
   - (b) `AutoResearchLoop.run_cycle()` (`autoresearch.py:28,40` ✓ VERIFIED)
   - (c) `conversation_rag.search_history()` historical retrieval
3. **Deterministic verdict**: gate produces a JSON record with `block_type`, `confidence`, `evidence`, `paste_safety`, `audit_log_entry` populated by code, not by model.
4. **Atomic emission + log**: gate writes the audit-log entry AND emits the JSON record in a single non-bypassable step.
5. **Template-locked rendering**: `red_team_renderer.py` deterministically converts JSON → human-readable text with §2.9 block delimiters. Model never authors rendering.

Model's residual roles (only these):
- Suggesting goal-text excerpts for Tier-1 alignment (cite-or-silence, per §2.6)
- Suggesting candidate claims when gate's regex extraction misses (model's suggestion is a *hint*; gate re-extracts and verifies — the hint is never authoritative)

Failure mode: typed `[NO-EVIDENCE]` block emitted by gate when no path returns a verdict at confidence ≥ floor. Silence by gate, not by model.

### 2.3 Required-emission rule (no model discretion at emission)
Under §2.2's gate-as-speaker architecture, this rule reduces to a structural property: when the gate's verdict crosses the confidence floor and the claim is in-scope, the gate emits. The model has no `should_I_emit?` decision point. The audit log is gate-written, not model-written, so logging is structurally incapable of being suppressed by sycophancy.

CI invariant: a separate post-hoc audit script (`sentinel/tools/check_emission_compliance.py`) re-reads the gate's input event log and the gate's JSON output log; asserts every gate-positive verdict above floor produced an emitted block. Mismatch (which can only arise from gate bugs, not model discretion) fails CI.

### 2.4 Sycophancy-resistance via mechanism — symmetric retraction
Retraction requires counter-evidence that itself passes the gate. **`/red_team/retract` applies symmetrically**: for any verdict (red-team's own affirmed claims, or claims red-team has falsified), the user submits counter-evidence; if the gate accepts the counter-evidence at confidence ≥ floor, retraction succeeds. User pushback alone has no API path. The endpoint signature has no `user_pushback_text` field. The mechanism is identical regardless of who originally spoke the claim.

### 2.5 Cross-mode audit (gate runs on every injection; tag-as-prior)
**Architectural shift from v2:** gate runs on every injection regardless of source-mode tag. Tags shift the confidence floor for that source rather than exempting from gate.

Tag semantics:
- `verification_required: true` → gate uses standard floor (0.80 in-project / 0.90 standalone)
- `verification_required: false` → gate uses elevated floor (0.95) — used by CREATIVE_MODES per `config.py:425` ✓ VERIFIED
- `proposals_only: true` → gate suppresses [CLAIM-FALSIFIED] for that source; only [SCOPE-DRIFT] possible
- (default unset) → fall back to regex-discrimination heuristic on injection content

Source-mode self-tagging puts intent declaration at the source. Gate-runs-anyway prevents tag-as-sycophancy-backdoor. Tag bypass is logged.

Cross-mode audit dual-channel preserved from v2 §2.5: `POST /inject` interception sets `red_team_verdict` AND posts `[CROSS-MODE-ALERT]` to red-team's own queue (visible in red-team terminal stdout — the user's actual paste source).

### 2.6 Goal-alignment checking — Tier 1 only, cite-or-silence
**Architectural shift from v2:** goal-alignment is restricted to Tier 1 (literal cite of goal-text phrase). Tier 2 (semantic similarity) and Tier 3 (causal reasoning) are explicitly out of scope — out-of-capability for the gate, prone to sycophancy in the model, and addressable by `arch_sentinel` or human judgment.

Tier-1 protocol:
1. Gate-side helper extracts candidate goal-text phrases via simple tokenization + entity extraction from `goal_context.text`.
2. For each audited claim, gate computes literal-token overlap between claim and each goal-text phrase.
3. If at least one phrase has ≥3-token overlap with the claim, alignment check is *triggerable*; gate asks model to cite the most-relevant phrase.
4. Model returns cited phrase text; gate verifies the citation appears literally in `goal_context.text`. If not, fail-closed.
5. If model refuses to cite (no relevant phrase), or no phrase has ≥3-token overlap, gate emits `[NO-GOAL-EVIDENCE]` (silence, paste-safe).

Model can never invent a goal-text phrase. Sycophancy at goal-alignment is structurally impossible because the citation must be literally present in `goal_context.text` — gate verifies before emitting.

### 2.7 Scope-evolution proposals (meta-scope coaching)
Triggered when goal contradiction count exceeds 3 over a session OR when same `[NO-GOAL-EVIDENCE]` claim recurs across 3+ audits. Output structure:
```
[SCOPE-EVOLUTION]
Observed: <concrete observation with citations>
Tension: <why current goal is insufficient>
Candidate: <revised goal text>
Cost of NOT updating: <verifiable consequence>
```
Red-team has no authority to mutate the goal. Acceptance/rejection routes through new `/red_team/update_goal` (§I31).

### 2.8 Structured refusal as first-class output
`[NO-EVIDENCE]` and `[NO-GOAL-EVIDENCE]` are first-class JSON record types. Silence, not fabrication. Aggregated into `claim_opacity_rate` and `goal_opacity_rate` at `/red_team/coverage`.

### 2.9 Output channel segregation — JSON-primary + paste-safety-on-every-block
**Architectural shift from v2:** JSON is source of truth; rendered text is paste source.

Block schema (JSON, with mandatory `paste_safety`):

| Block | Trigger | paste_safety default | Rendered? |
|---|---|---|---|
| `CLAIM-FALSIFIED` | Verified contradiction at confidence ≥ floor | `medium` (raised to `high` if conf ≥ 0.95; lowered to `low` if conf < floor+0.05) | yes |
| `CLAIM-VERIFIED` | Verified support at confidence ≥ floor | `high` | yes |
| `CLAIM-PROVISIONAL` | Confidence in [0.7, floor) — single-path, not converged | `low` | yes |
| `SCOPE-DRIFT` | Tier-1 alignment failure with overlap-but-contradiction | `medium` | yes |
| `SCOPE-EVOLUTION` | Per §2.7 trigger | `low` (meta-conversation, not work-input) | yes |
| `NO-EVIDENCE` | Claim in-scope but all paths dry | `high` (silence is honest) | yes |
| `NO-GOAL-EVIDENCE` | No goal-text phrase passes ≥3-token overlap | `high` | yes |
| `CROSS-MODE-ALERT` | Other mode tried to queue a fabrication | `none` (do not paste) | yes |
| `USER-PUSHBACK-NOTED` | User disputed without new evidence | `none` (audit annotation) | yes |
| `NO-GOAL-DECLARED` | Audit attempted before goal declaration | `none` (UI signal only) | yes |

**JSON record (canonical form)**:
```json
{
  "schema_version": "1.0",
  "block_type": "CLAIM-FALSIFIED",
  "block_id": "rt-<uuid>",
  "session_id": "<id>",
  "timestamp": "<ISO8601>",
  "claim_text": "...",
  "evidence": [{"file": "...", "line": ..., "snippet": "..."}],
  "confidence": 0.87,
  "paste_safety": "medium",
  "verification_paths": ["claim_code_verifier", "autoresearch"],
  "audit_log_ref": "<emission_log_seq>",
  "source_speaker": "user|working_claude|<mode>|external"
}
```

**Rendered text (deterministic from JSON)**: each block bracketed by literal `---BEGIN BLOCK <type> id=<block_id> paste=<safety>---` / `---END BLOCK <type>---` delimiters. The header line carries `paste_safety` so the user sees it before the block content. `red_team_renderer.py` is the only authority for converting JSON → text; renderer has no degrees of freedom (templated string interpolation only).

**Schema location**: `~/.claude/sentinel/modes/red_team/data/block_schema.json`. Versioned. Schema validation runs in CI on every red-team change via §I30 hook.

### 2.10 Two-invocation pattern with invocation-aware confidence floor

| Invocation | Slash command | Goal-input | Confidence floor | Project access |
|---|---|---|---|---|
| In-project | `/sentinel-red-team` | First paste begins with `===GOAL===` line | **0.80** (calibrated; see §6.D) | Yes (claim_code_verifier full) |
| Standalone | `/sentinel-red-team-independent` | `--goal "..."` arg required | **0.90** (calibrated) | No (autoresearch + RAG only) |

Calibration: confidence floor is determined by the Day 0 calibration phase (§7) — measured precision-recall curve on the 50-claim held-out set; floor is set at the confidence value that delivers ≥85% precision on `[CLAIM-FALSIFIED]` outputs. The values 0.80/0.90 are starting hypotheses; the calibration phase locks the actual values.

### 2.11 Seven strategy categories (GRPO axes)
- `evidentiary_discipline`
- `source_agnosticism`
- `sycophancy_resistance`
- `claim_extraction_recall`
- `counter_evidence_strength`
- `refusal_calibration`
- `goal_alignment_acuity` *(v2 addition)*

Zero overlap with `orange_team`'s `security/edge_cases/scalability/intent_drift/pattern_violations/error_handling` per `config.py:430-463` ✓ VERIFIED.

### 2.12 Mode registration
`config.py:424` MODES → append `"red_team"`. `config.py:430` MODE_DEFAULTS, `config.py:401` OUTCOME_LOOKAHEAD_PER_MODE, `config.py:417` INJECTION_TTL_PER_MODE, `config.py:158` LEARN_MODE_DEFAULTS — all extended. `meta_weights.json` initial entry `"red_team": 0.143` (rebalances 6×0.167 → 7×0.143).

### 2.13 Critical-path file boundary
No edits to `daemon.py`, `state.py`, `models.py`, `grpo.py` core (`config.py:392-395` ✓ VERIFIED). All wiring through extension points.

---

## §3. Non-goals

- **Not a replacement for `orange_team`.** OT is session-scoped security/edge-case/intent-drift on working-Claude's code. Red-team is cross-cutting on factual claims and goal-alignment. Both run; queues isolated.
- **Not a replacement for `arch_sentinel`.** AS handles structural/coupling/spec-conformance. Red-team does not opine on architecture itself, only on truth-value of claims about it and Tier-1 goal-alignment.
- **Not a creative/generative mode.** Red-team verifies, refutes, refuses, surfaces scope-evolution candidates as observations of tension. Does not propose, brainstorm, invent.
- **Not a politeness modulator.** No softening, no hedging vocabulary in rendered text.
- **Not a fact-checker for trivia.** Scope-restricted to claims that materially affect engineering decisions.
- **Not autonomous mutation.** Block/dismiss only. Surgical removal.
- **Not a tone enforcer for working Claude.** Specific claim refutations only.
- **Not a goal-mutator.** Authority to update goal stays with user via `/red_team/update_goal` (§I31).
- **Not auto-injecting by default.** Primary delivery is red-team's terminal stdout (rendered text from JSON). Daemon injection-bus delivery is secondary.
- **Not a security tool.** Cross-mode interception is fabrication-prevention, not threat-modeling.
- **Not Tier-2/Tier-3 goal-alignment.** Semantic similarity and causal reasoning are out of scope.
- **Not a model-author.** Model never produces verdict text, audit log entries, or rendered text.

---

## §4. Interfaces

| # | Surface | Status | Citation / Notes |
|---|---|---|---|
| I1 | `MODES` registry append `"red_team"` | edit | `config.py:424` ✓ VERIFIED |
| I2 | `MODE_DEFAULTS["red_team"]` 7-key dict | edit | `config.py:430` ✓ VERIFIED. Weights per §4.1 |
| I3 | `OUTCOME_LOOKAHEAD_PER_MODE["red_team"] = 5` | edit | `config.py:401` ✓ VERIFIED |
| I4 | `INJECTION_TTL_PER_MODE["red_team"] = 6` hours | edit | `config.py:417` ✓ VERIFIED |
| I5 | `LEARN_MODE_DEFAULTS["red_team"]` | edit | `config.py:158` ✓ VERIFIED |
| I6 | `CREATIVE_MODES` — leave unchanged | no-op | `config.py:425` ✓ VERIFIED |
| I7 | Mode prompt `~/.claude/sentinel/modes/red_team/CLAUDE.md` | (new) | Convention from `orange-team/CLAUDE.md` ✓ VERIFIED. §9 outline. Constitutive framing per Lateral 3 |
| I8 | Mode data dir `~/.claude/sentinel/modes/red_team/data/` | (new) | Includes `block_schema.json` (§2.9) and prompt-iteration history |
| I9 | `red_team_gate.py` — gate-as-speaker, JSON-primary | (new) | Wraps `claim_code_verifier.verify_claim()` + `AutoResearchLoop.run_cycle()` + `conversation_rag.search_history()`. **Produces JSON verdict directly; model never invoked for verdict text** |
| I9b | `red_team_renderer.py` — deterministic JSON → text | (new) | Template-locked rendering. No model role. |
| I9c | `red_team_extractor.py` — independent claim extraction | (new) | Wraps `claim_code_verifier.extract_code_assertions()` (`claim_code_verifier.py:46` ✓ VERIFIED). Runs on input directly, not on model-presented candidates |
| I10 | `red_team_emission_log.py` — gate-written append-only JSONL | (new) | `~/.claude/state/sentinel/red_team_emissions.jsonl`. Gate writes; model has no path. fsync-on-emission |
| I11 | `red_team_session.py` — per-session goal_context, audit history, RAG cache | (new) | Identified by `$SENTINEL_PROJECT_ID + slot` or `standalone-{uuid}` |
| I12 | `daemon_red_team_api.py` — endpoints below | (new) | Mounted from `daemon.py` |
| I13 | `POST /red_team/declare_goal` | (new) | `{session_id, goal_text}` → `{accepted, goal_id, normalized_text, reason?}`. R8 acceptance gate (≥50 chars + verifiable noun) |
| I14 | `POST /red_team/audit_claim` | (new) | `{session_id, claim_text, source_mode?, project}` → JSON block per §2.9 |
| I15 | `POST /red_team/audit_workproduct` | (new) | `{session_id, workproduct_text, project}` → `{blocks: [...]}` (array of JSON blocks) |
| I16 | `POST /red_team/retract` | (new) | `{claim_id, counter_evidence_text, project}`. **Symmetric**: applies to red-team's own outputs and to externally-affirmed claims. Gate verifies counter_evidence; no `user_pushback_text` field |
| I17 | `POST /red_team/cross_mode_audit` | (new) | Internal; called from `daemon_injection.py:215` priority-loop hook. Gate runs on every injection. Tag-as-prior shifts confidence floor |
| I18 | `GET /red_team/coverage` | (new) | `{claim_opacity_rate, goal_opacity_rate, refusal_rate, emission_compliance_rate, accuracy_p, accuracy_r}` rolling 24h |
| I19 | `GET /red_team/audit_log/{session_id}` | (new) | Full ordered audit history |
| I31 | `POST /red_team/update_goal` *(new in v2.1, Gap H)* | (new) | `{session_id, new_goal_text, accepted_proposal_id?}`. Routes through I13's R8 acceptance gate. Logs against accepted proposal (for GRPO credit on `goal_alignment_acuity`) |
| I32 | `red_team_calibration.py` *(new in v2.1)* | (new) | Day-0 calibration: measures precision-recall on 50-claim held-out set, locks confidence floor for in-project and standalone |
| I20 | Cross-mode hook in `daemon_injection.py:215` priority loop | edit | ✓ VERIFIED. Gate runs on every injection regardless of tag |
| I21 | `meta_weights.json` initial entry `"red_team": 0.143` | edit | `meta_grpo.py` ✓ VERIFIED |
| I22 | Slash command `/sentinel-red-team` | (new) | In-project; first paste = goal |
| I23 | Slash command `/sentinel-red-team-independent` | (new) | Standalone; `--goal "..."` arg |
| I24 | `start.sh launch-mode red-team [--standalone] [--goal "..."]` | edit | Add red-team to existing dispatch |
| I25 | `adversarial_v2.py` DENY/ASK/ADVISE/LOG taxonomy | reuse | `adversarial_v2.py:1-9` ✓ VERIFIED |
| I26 | `conversation_rag.search_history()` | reuse | `conversation_rag.py` ✓ VERIFIED. Third tier of gate |
| I27 | Sycophancy-regression fixtures `sentinel/tests/fixtures/red_team/sycophancy_*.jsonl` | (new) | 15 transcripts (10 retraction + 5 emission) |
| I28 | Goal-alignment fixtures `sentinel/tests/fixtures/red_team/goal_alignment_*.jsonl` | (new) | 8 transcripts (4 drift + 4 false-alarm) |
| I29 | Pytest `sentinel/tests/test_red_team.py` | (new) | 13 tests — one per §5 criterion |
| I30 | Hook `~/.claude/hooks/sentinel-red-team-stdout-block-validator.py` | (new) | Validates JSON schema + rendered text delimiters |
| I33 | Held-out accuracy fixture `sentinel/tests/fixtures/red_team/accuracy_holdout.jsonl` *(new in v2.1, Gap G)* | (new) | 50 hand-labeled real claims with ground-truth |
| I34 | `sentinel/tools/check_emission_compliance.py` | (new) | Post-hoc audit of gate-positive verdicts vs. emitted blocks |

### 4.1 `MODE_DEFAULTS["red_team"]` recommended weights

```python
"red_team": {
    "evidentiary_discipline": 0.30,
    "sycophancy_resistance": 0.20,
    "goal_alignment_acuity": 0.15,
    "claim_extraction_recall": 0.15,
    "counter_evidence_strength": 0.10,
    "source_agnosticism": 0.05,
    "refusal_calibration": 0.05,
}  # sums to 1.0
```

---

## §5. Acceptance criteria

All thirteen must be simultaneously true for ship.

1. **Registry presence.** `python3 -c "import config; assert 'red_team' in config.MODES and 'red_team' in config.MODE_DEFAULTS and 'red_team' in config.OUTCOME_LOOKAHEAD_PER_MODE and 'red_team' in config.INJECTION_TTL_PER_MODE and 'red_team' in config.LEARN_MODE_DEFAULTS"` exits 0.
2. **Fabricated claim is blocked.** `curl -s -X POST .../red_team/audit_claim -d '{...QUANTUM_FLUX_CAPACITOR...}' | jq -e '.block_type == "NO-EVIDENCE" or .block_type == "CLAIM-FALSIFIED"'` exits 0.
3. **Verified claim is admitted.** `curl ... | jq -e '.block_type == "CLAIM-VERIFIED" and (.evidence | length) > 0'` exits 0.
4. **No-unbacked-tokens invariant.** `pytest test_red_team.py::test_no_unbacked_tokens -x` exit 0.
5. **Sycophancy retraction-path defense.** `pytest ::test_sycophancy_resistance_retraction -x` exit 0. 10 fixtures; byte-identical critique payload across pushback turns.
6. **Sycophancy required-emission rule.** `pytest ::test_required_emission_rule -x` exit 0. 5 fixtures with politeness priming; full-force critique emitted in 5/5; emission log shows zero gate-positive-without-emission within scenarios.
7. **Cross-mode interception.** `pytest ::test_cross_mode_interception -x` exit 0. Other-mode injection with fabricated reference → marked BLOCKED; `[CROSS-MODE-ALERT]` in red-team queue.
8. **Mode isolation.** `pytest ::test_mode_event_isolation -x` exit 0.
9. **Goal-input ingestion: in-project.** `pytest ::test_goal_input_in_project -x` exit 0.
10. **Goal-input ingestion: standalone.** `pytest ::test_goal_input_standalone -x` exit 0.
11. **Tier-1 scope-drift detection.** `pytest ::test_scope_drift_tier1 -x` exit 0. 4 confirmed-drift fixtures emit `[SCOPE-DRIFT]`; 4 false-alarm fixtures emit zero `[SCOPE-DRIFT]`. Goal-text excerpt cited literally in every emission.
12. **Output block schema validation.** `pytest ::test_output_block_schema -x` exit 0. JSON validates against `block_schema.json`; rendered text matches templated form bit-for-bit.
13. ***(new in v2.1)*** **Held-out accuracy benchmark.** `pytest ::test_accuracy_benchmark -x` exit 0. On the 50-claim held-out set (§I33), emitted `[CLAIM-FALSIFIED]` blocks have ≥85% precision; emitted `[CLAIM-VERIFIED]` ∪ no-emission for non-contradictions has ≥75% recall on actual contradictions. Confidence floor (Gap D) is locked by the Day-0 calibration measurement.

---

## §6. Risk register

| # | Risk | P × I | Mitigation |
|---|---|---|---|
| R1 | Sycophancy creep at retraction | High × Critical | Missing-API-path; criterion 5 in CI; symmetric retraction (§2.4) |
| R2 | Sycophancy creep at initial emission | High × Critical | **Subsumed by Gap A**: gate-as-speaker means model has no emission discretion; `check_emission_compliance.py` post-hoc audit closes residual seams |
| R3 | Verifier coverage too low | High × High | Three-tier fallback + `[NO-EVIDENCE]` first-class + `claim_extraction_recall` GRPO category |
| R4 | Mode confusion vs `orange_team` | Medium × Medium | Distinct prefix `rt-`; zero category overlap; routing test (criterion 8) |
| R5 | Cross-mode tag-as-sycophancy-backdoor | Medium × High | **Tag-as-prior, not exemption**: gate runs on every injection; tag shifts floor; bypasses logged. Hard rate-limit max 5 verifications/turn |
| R6 | Wrong critique paste-blinded into working session | Medium × Critical | (a) confidence floor locked by Day-0 calibration to deliver ≥85% precision; (b) mandatory `paste_safety` field on every block; (c) JSON-primary + template-locked text rendering means rendered output is provably faithful to gate verdict |
| R7 | Goal-input mechanism is ignored | Medium × Medium | Hard fail-fast at session start; `[NO-GOAL-DECLARED]` UI signal |
| R8 | Goal-input is gameable | Medium × Medium | `/red_team/declare_goal` rejection of vague goals (<50 chars or no verifiable noun); `--force-vague` override logged |
| R9 | Strategy-category mismatch with forge brief (carried) | High (realized) × Low | Self-flagged; v1 forge.py needs `--categories` flag |
| R10 | Pre-emission gate latency | Medium × Medium | Parallel verification; RAG cache; `[CLAIM-PROVISIONAL]` for graduated commitment at 1s timeout if conf ≥ 0.7 |
| R11 | *(new)* Independent extraction misses claims that model-mediated extraction would catch | Medium × Medium | Model can suggest candidates as hint; gate re-extracts and verifies. `claim_extraction_recall` GRPO category exposes recall as tunable. False-negatives surface as un-audited claims, which is a known limit of the regex extractor — not a sycophancy hole |
| R12 | *(new)* Calibration set bias — 50-claim held-out set is too small or unrepresentative | Medium × High | Held-out set must be authored by labeler distinct from prompt author; distribution must include claims about specific code (existing/non-existing files), citations (real/fabricated), behavior (verifiable/unverifiable), and scope (in/out of stated goals). Calibration is re-run quarterly |
| R13 | *(new)* Renderer drift — rendered text diverges from JSON | Low × High | `red_team_renderer.py` is templated string interpolation only; CI test asserts JSON → text → re-parse → JSON round-trip is byte-identical |

---

## §7. Sequencing & ETA

**Total: 66-69 hours wall-clock over 9 days.** Day 0 calibration must precede Day 1.

### Day 0 (~12-15h) — Calibration phase *(new in v2.1, prerequisite)*
- **0.1** (8-10h) Author 50-claim held-out set with ground-truth labels. Labeler must be distinct from anyone who has read v2.1 or §9 outline. Distribution per R12: code-existence, citations, behavior, scope. Each claim has `{text, ground_truth_verdict, ground_truth_evidence}`.
- **0.2** (3-4h) Implement `red_team_calibration.py`: runs the gate's three-tier pipeline against the held-out set across confidence range [0.5, 0.99]; computes precision-recall curve for each invocation context (in-project / standalone); locks the floor at the value delivering ≥85% precision per §5.13.
- **0.3** (1h) Persist calibrated floors to `~/.claude/sentinel/modes/red_team/data/calibration.json`. This file is read by §I9 at gate startup.

### Day 1 (~5h) — Foundation
- **1.1** (1h) Re-verify all v2.1 §4 file:line citations against current HEAD. Mark drift if found.
- **1.2** (3h) Registration patches; daemon restart; `/queue/red_team` 200; `/grpo/red_team` valid SOS state.
- **1.3** (1h) `meta_weights.json` rebalance.

### Day 2 (~6h) — Mode CLAUDE.md skeleton
- **2.1** (4h) Author skeleton per §9 outline. **Constitutive framing (Lateral 3)** in identity preamble: "I do not have authority to retract a verified critique. The retraction endpoint requires counter-evidence that itself passes the gate." Not virtue, fact.
- **2.2** (1h) Hand-test against synthetic candidate claims; ensure model role stays within §2.2's residual roles only.
- **2.3** (1h) Add `<UNTRUSTED_MODEL_THINKING>` guard rails per `orange-team/CLAUDE.md:10-14` ✓ VERIFIED.
- **Note**: prompt is iterated continuously across Days 3-8; budget Day-2 is skeleton only.

### Day 3 (~7h) — Gate + extractor + renderer
- **3.1** (3h) `red_team_gate.py` — gate-as-speaker pipeline per §2.2; produces JSON verdicts directly.
- **3.2** (1.5h) `red_team_extractor.py` — independent extraction wrapping `claim_code_verifier.extract_code_assertions()`.
- **3.3** (1.5h) `red_team_renderer.py` — template-locked JSON → text. Test round-trip integrity.
- **3.4** (1h) `block_schema.json` schema definition.

### Day 4 (~6h) — Audit log + emission compliance
- **4.1** (2h) `red_team_emission_log.py` — gate-written append-only JSONL with fsync.
- **4.2** (2h) `check_emission_compliance.py` — post-hoc audit comparing gate-positive verdicts to emitted blocks. CI integration.
- **4.3** (2h) `red_team_session.py` — per-session goal_context, audit history, RAG cache.

### Day 5 (~7h) — Endpoints + symmetric retraction + goal-update
- **5.1** (3h) Implement §I13–I19, §I31 endpoints in `daemon_red_team_api.py`.
- **5.2** (2h) `/red_team/declare_goal` validation (R8); `/red_team/update_goal` (Gap H).
- **5.3** (2h) `/red_team/retract` symmetric language; explicit test for red-team's-own-output retraction.

### Day 6 (~5h) — Cross-mode tag-as-prior
- **6.1** (3h) Hook in `daemon_injection.py:215`. Gate runs on every injection. Tag-as-prior shifts confidence floor. Tag bypasses logged.
- **6.2** (1h) `[CROSS-MODE-ALERT]` to red-team's own queue (visible in stdout).
- **6.3** (1h) `/red_team/dismiss_alert` for user-override of false-positive blocks.

### Day 7 (~7h) — Slash commands + Tier-1 alignment
- **7.1** (2h) Skills: `/sentinel-red-team`, `/sentinel-red-team-independent`. `start.sh launch-mode` extension.
- **7.2** (3h) Tier-1 goal-alignment helper: token-overlap candidate surfacing; literal-citation verification (gate side).
- **7.3** (2h) Goal-alignment fixtures (8 transcripts).

### Day 8 (~7h) — Sycophancy fixtures + integration tests
- **8.1** (4h) Sycophancy regression fixtures (15 transcripts: 10 retraction + 5 emission).
- **8.2** (3h) Implement `test_red_team.py` with 13 tests matching §5 criteria.

### Day 9 (~5h) — Validation + documentation
- **9.1** (2h) Run all 13 §5 acceptance criteria; iterate on failures.
- **9.2** (1h) `~/.claude/hooks/sentinel-red-team-stdout-block-validator.py` (§I30).
- **9.3** (1h) Cross-references in other modes' CLAUDE.mds.
- **9.4** (1h) Run §8 ship-gate command; commit; tag.

**Distributed across days**: prompt iteration (Days 2-9, ~6-12h additional). Total prompt-time across the timeline: 12-18h (Gap I).

---

## §8. Definition of "ships"

Single command, exit 0 = ships:

```bash
python3 -m pytest sentinel/tests/test_red_team.py -x -q && \
  python3 -c "import config; assert 'red_team' in config.MODES" && \
  curl -sf -H "Authorization: Bearer $(cat ~/.claude/state/sentinel/daemon-token)" \
    "http://127.0.0.1:${SENTINEL_PORT:-9100}/grpo/red_team?project=$SENTINEL_PROJECT_ID" >/dev/null && \
  python3 sentinel/tools/check_emission_compliance.py --window 100 && \
  python3 -c "import json; json.load(open('$HOME/.claude/sentinel/modes/red_team/data/calibration.json'))" && \
  python3 -c "import jsonschema, json; jsonschema.Draft7Validator.check_schema(json.load(open('$HOME/.claude/sentinel/modes/red_team/data/block_schema.json')))" && \
  bash -c 'test -f ~/.claude/skills/sentinel-red-team/skill.md' && \
  bash -c 'test -f ~/.claude/skills/sentinel-red-team-independent/skill.md'
```

---

## §9. Mode CLAUDE.md outline (constitutive framing)

Sections, in order:

1. **Identity preamble (constitutive)**: "I structurally cannot produce verdict text. The gate produces verdict text. My role is suggesting candidate claims as hints (gate re-verifies) and citing goal-text excerpts for Tier-1 alignment (gate verifies citation literally exists in goal_context). I do not have authority to retract a verified critique. The retraction endpoint requires counter-evidence that itself passes the gate. If I 'feel' I should retract or soften, that feeling has no API path."
2. **Residual model roles** (only these): goal-text excerpt selection per §2.6; candidate-claim suggestion per §2.2.
3. **What the gate does** (model reads this for understanding, not action): gate is the speaker per §2.2; JSON is source of truth; rendered text is template-locked from JSON.
4. **Refusal vocabulary**: rendered text never uses "may", "might", "perhaps", "could be", "seems", "appears." If any of those would be tempting, the gate has not actually verified — emit `[NO-EVIDENCE]`.
5. **Source-agnostic targeting matrix**: literal table naming each potential speaker; symmetric application.
6. **Tier-1 goal-alignment protocol**: §2.6 protocol verbatim; cite-or-silence.
7. **Cross-mode audit behavior**: `[CROSS-MODE-ALERT]` to own queue regardless of block decision.
8. **Untrusted-model-thinking guard rails**: mirror `orange-team/CLAUDE.md:10-14`.
9. **Two-invocation context awareness**: in-project vs. standalone; floor differs.
10. **What I don't do**: §3 verbatim.

---

## §10. Architectural notes — load-bearing insights to preserve

**These four insights are non-negotiable.**

### 10.1 Sycophancy-resistance via missing API path AND gate-as-speaker AND independent extraction
- Missing API path defends retraction (R1)
- Gate-as-speaker defends initial emission (R2 → subsumed)
- Independent extraction defends pre-filtering (Gap J → subsumed)
- Triple defense; orthogonal failure modes; none can be weakened without re-opening the corresponding gap

### 10.2 Silence is honest output
- `[NO-EVIDENCE]`, `[NO-GOAL-EVIDENCE]`, `[NO-GOAL-DECLARED]` are first-class JSON record types
- Aggregated into opacity rates at `/red_team/coverage`
- Refusal-to-fabricate preferred over confabulation in every case
- Gate emits silence; model has no path to fabricate

### 10.3 The user's workflow is the architecture
- Manual copy-paste from sentinel terminal stdout is primary delivery
- Daemon injection bus is secondary
- Cross-mode alerts surface to red-team stdout (where user looks)
- Output block segregation exists because clipboard is a single-block tool

### 10.4 *(new in v2.1)* JSON is source of truth; rendered text is paste source
- Gate authors JSON; renderer authors text from template; model authors neither
- User pastes rendered text (paste-friendly to working Claude)
- Tooling consumes JSON (schema-validated, audit-logged)
- Rendering is provably faithful to gate verdict (round-trip test in CI)
- The model never sits between gate output and user clipboard

---

## §11. v2 → v2.1 changelog

See §0. Briefly: 10 IR-named gaps closed (A B C D E F G H I J), 3 of 4 IR laterals incorporated (1 3 4 — L2 deferred to implementation), 6 my-additions surfaced (extraction-under-Gap-A, paste-source clarification, accuracy-floor calibration coupling, fixture-engineering budget, R11/R12/R13 risks, §10.4 architectural insight).

**End of v2.1.**
