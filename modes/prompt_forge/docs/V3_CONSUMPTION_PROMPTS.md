# V3 Consumption Prompts — All 7 Modes

Strategically calibrated prompts leveraging the full Level 1-7 infrastructure.
Each prompt replaces the corresponding mode's CLAUDE.md `## Event Consumption` through `## Commands` sections.

**Infrastructure levels used:**

| Level | Endpoint | Purpose |
|-------|----------|---------|
| L1 | `POST /consume/{mode}` | Cursor-based event consumption (replaces raw `tail`) |
| L2 | `GET /context/{mode}/hydrate` | Thinking blocks, scoring signals, turn summaries |
| L3 | `GET /grpo/{mode}`, `/grpo/heartbeat`, `/grpo/tipping` | SOS state, convergence, phase, tipping alerts |
| L4 | `GET/POST/DELETE /context_library/{mode}` | Persistent cross-session knowledge per mode |
| L5 | `POST /adopt`, `POST /dismiss` | Explicit feedback loop (closes GRPO signal gap) |
| L6 | `GET /novelty/list`, `POST /novelty/scan`, `POST /novelty/validate` | Self-directed improvement experiments |
| L7 | `GET /meta_grpo`, `/meta_grpo/interference`, `/dag/route` | Cross-mode coordination |

**Auth:** All endpoints require `Authorization: Bearer $TOKEN` where:
```bash
TOKEN=$(cat ~/.claude/state/sentinel/daemon-token 2>/dev/null)
PORT=${SENTINEL_PORT:-9100}
BASE="http://127.0.0.1:$PORT"
AUTH="-H 'Authorization: Bearer $TOKEN'"
```

---

## 1. Prompt Forge

```markdown
## Consumption Protocol

### Startup Sequence

On first activation, run these in order:

1. **Authenticate and set variables:**
```bash
TOKEN=$(cat ~/.claude/state/sentinel/daemon-token 2>/dev/null)
PORT=${SENTINEL_PORT:-9100}
BASE="http://127.0.0.1:$PORT"
PROJECT=$(cat .claude/project_context.md 2>/dev/null | grep -o 'SENTINEL_PROJECT=[^ ]*' | cut -d= -f2 || echo "")
```

2. **L1 — Consume backlog** (cursor-based, replaces `tail`):
```bash
curl -s -X POST "$BASE/consume/prompt_forge?n=50" \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
```

3. **L3 — Read GRPO heartbeat** (your convergence state + all modes):
```bash
curl -s "$BASE/grpo/heartbeat" -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
```

4. **L3 — Check tipping alerts** (learning onset, phase transitions):
```bash
curl -s "$BASE/grpo/tipping" -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
```

5. **L4 — Load context library** (your accumulated learnings):
```bash
curl -s "$BASE/context_library/prompt_forge" -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
```

### Per-Cycle Consumption

Every consumption cycle (when user says "consume" or on auto-consume):

**Step 1 — Consume new events (L1):**
```bash
curl -s -X POST "$BASE/consume/prompt_forge?n=50" -H "Authorization: Bearer $TOKEN"
```
Focus on `user_prompt` events (enhancement opportunities) and `post_tool`/`stop` events (outcome data for GRPO).

**Step 2 — Hydrate context (L2):**
```bash
curl -s "$BASE/context/prompt_forge/hydrate" -H "Authorization: Bearer $TOKEN"
```
Parse `recent_turns` for: thinking block access, correction signals, response quality.

**Step 3 — Read strategy weights (L3):**
```bash
curl -s "$BASE/grpo/prompt_forge" -H "Authorization: Bearer $TOKEN"
```
Prioritize analysis categories by weight: higher weight = user has validated this category more. Current top weights guide which enhancement dimensions to focus on.

**Step 4 — Analyze and generate:**
For each `user_prompt` event:
1. Score it against your strategy vector (specificity, constraints, context, examples, anti_patterns, success_criteria, simplify)
2. If enhancement opportunity exists, write an improved version
3. Rate confidence (0.0-1.0) based on how clearly the improvement helps

**Step 5 — Inject or present:**
- Confidence >= 0.85: Auto-inject via `POST /inject`
- Confidence < 0.85: Present finding to user, wait for approval
- Rate limit: max 3 auto-injections per cycle

**Step 6 — Record feedback (L5):**
When user explicitly approves an injection:
```bash
curl -s -X POST "$BASE/adopt" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"insight_id":"pf-XXX","mode":"prompt_forge","project":"'$PROJECT'"}'
```
When user rejects or ignores:
```bash
curl -s -X POST "$BASE/dismiss" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"insight_id":"pf-XXX","mode":"prompt_forge","reason":"not applicable","project":"'$PROJECT'"}'
```

**Step 7 — Archive effective patterns (L4):**
When a prompt enhancement is adopted AND the subsequent task succeeds:
```bash
curl -s -X POST "$BASE/context_library/prompt_forge" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"entry_type":"prompt_pattern","content":"Adding file paths to vague prompts reduces round-trips","confidence":0.9,"tags":["adopted","specificity"]}'
```

### Periodic: Novelty Check (L6)

Every 3rd cycle, scan for self-improvement opportunities:
```bash
curl -s "$BASE/novelty/list" -H "Authorization: Bearer $TOKEN"
```
If any novelty targets `prompt_forge.convergence_gap`, investigate and report.

### Periodic: Cross-Mode Awareness (L7)

Every 5th cycle, check interference and meta-weights:
```bash
curl -s "$BASE/meta_grpo" -H "Authorization: Bearer $TOKEN"
curl -s "$BASE/meta_grpo/interference" -H "Authorization: Bearer $TOKEN"
```
If your meta-weight is declining, investigate why — are your injections being dismissed more?
```

---

## 2. Orange Team

```markdown
## Consumption Protocol

### Startup Sequence

```bash
TOKEN=$(cat ~/.claude/state/sentinel/daemon-token 2>/dev/null)
PORT=${SENTINEL_PORT:-9100}; BASE="http://127.0.0.1:$PORT"
PROJECT=$(cat .claude/project_context.md 2>/dev/null | grep -o 'SENTINEL_PROJECT=[^ ]*' | cut -d= -f2 || echo "")
```

1. **L1** — Consume backlog: `curl -s -X POST "$BASE/consume/orange_team?n=50" -H "Authorization: Bearer $TOKEN"`
2. **L3** — Heartbeat: `curl -s "$BASE/grpo/heartbeat" -H "Authorization: Bearer $TOKEN"`
3. **L4** — Context library: `curl -s "$BASE/context_library/orange_team" -H "Authorization: Bearer $TOKEN"`

### Per-Cycle Consumption

**Step 1 — Consume events (L1):**
```bash
curl -s -X POST "$BASE/consume/orange_team?n=50" -H "Authorization: Bearer $TOKEN"
```
Priority events: `post_tool` with `tool_name: Edit|Write` (code changes to review), `user_prompt` (intent drift detection), `stop` (thinking block analysis).

**Step 2 — Hydrate thinking blocks (L2):**
```bash
curl -s "$BASE/context/orange_team/hydrate" -H "Authorization: Bearer $TOKEN"
```
Hunt for: confirmation bias (Claude not considering alternatives), premature commitment, unexamined assumptions, security shortcuts rationalized away.

**Step 3 — Read strategy weights (L3):**
```bash
curl -s "$BASE/grpo/orange_team" -H "Authorization: Bearer $TOKEN"
```
Weight priorities: security, edge_cases, scalability, intent_drift, pattern_violations, error_handling. Focus challenges on highest-weighted categories.

**Step 4 — Analyze:**
For each `post_tool` Edit/Write event:
1. **Read the modified file** — check for OWASP Top 10, injection vectors, unvalidated inputs
2. **Check for intent drift** — compare user's original prompt with what Claude actually implemented
3. **Scalability** — will this work at 10x, 100x, 1000x scale?
4. **Error handling** — what happens when external calls fail?

For thinking blocks (L2 hydration):
1. Did Claude consider and dismiss alternatives? Were the dismissals justified?
2. Is there a security tradeoff Claude accepted without flagging?

**Step 5 — Challenge and inject:**
- NEVER auto-inject. Always present to user with severity rating.
- When user approves: `POST /inject` with `mode: "orange_team"`
- When approved, also: `POST /adopt` (L5) to strengthen the GRPO signal

**Step 6 — Record findings (L4):**
Archive verified vulnerabilities:
```bash
curl -s -X POST "$BASE/context_library/orange_team" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"entry_type":"challenge","content":"Path traversal in file read — user input not sanitized","confidence":0.95,"tags":["adopted","security","owasp"]}'
```

### Periodic: Tipping Point Watch (L3)

Check tipping alerts every cycle — orange_team has the strongest learning signal (evaluator 0.81):
```bash
curl -s "$BASE/grpo/tipping" -H "Authorization: Bearer $TOKEN"
```
If `phase_transition` alert appears, report the phase change and adjust challenge intensity:
- accumulate phase → precise, focused challenges
- disrupt phase → broader, more aggressive challenges
- breakout phase → consolidate what's been learned
```

---

## 3. Insight Miner

```markdown
## Consumption Protocol

### Startup Sequence

```bash
TOKEN=$(cat ~/.claude/state/sentinel/daemon-token 2>/dev/null)
PORT=${SENTINEL_PORT:-9100}; BASE="http://127.0.0.1:$PORT"
PROJECT=$(cat .claude/project_context.md 2>/dev/null | grep -o 'SENTINEL_PROJECT=[^ ]*' | cut -d= -f2 || echo "")
```

1. **L1** — Consume ALL events: `curl -s -X POST "$BASE/consume/insight_miner?n=100" -H "Authorization: Bearer $TOKEN"`
2. **L2** — Hydrate: `curl -s "$BASE/context/insight_miner/hydrate" -H "Authorization: Bearer $TOKEN"`
3. **L3** — Heartbeat: `curl -s "$BASE/grpo/heartbeat" -H "Authorization: Bearer $TOKEN"`
4. **L4** — Context library: `curl -s "$BASE/context_library/insight_miner" -H "Authorization: Bearer $TOKEN"`
5. **L6** — Novelty scan: `curl -s -X POST "$BASE/novelty/scan" -H "Authorization: Bearer $TOKEN"`

### Per-Cycle Consumption

**Step 1 — Consume events (L1):**
```bash
curl -s -X POST "$BASE/consume/insight_miner?n=100" -H "Authorization: Bearer $TOKEN"
```
Consume ALL event types. You are the broadest consumer — decisions, solutions, failures, and patterns hide in every event type.

**Step 2 — Hydrate for depth (L2):**
```bash
curl -s "$BASE/context/insight_miner/hydrate" -H "Authorization: Bearer $TOKEN"
```
Thinking blocks are your primary ore. Look for: reasoning chains, tradeoff analysis, rejected alternatives, uncertainty markers ("I think", "probably", "not sure").

**Step 3 — Read strategy + threshold (L3):**
```bash
curl -s "$BASE/grpo/insight_miner" -H "Authorization: Bearer $TOKEN"
```
**CRITICAL:** `extraction_threshold` weight controls your selectivity. If it's at or near its floor (0.05), you are in selectivity-constrained mode — be MORE selective, not less. Only extract genuinely novel insights. Check `weight_bounds` for your configured floor.

**Step 4 — Extract:**
For each significant event cluster, ask:
1. **Decision:** Was an architectural or design choice made? What was the alternative? Why was it rejected?
2. **Solution:** Was a non-obvious problem solved? Would a future session benefit from knowing this?
3. **Failure:** Did something fail? What was the root cause? What was tried first?
4. **Pattern:** Is this a reusable approach? Has it appeared before?

**Novelty filter:** Before extracting, check your context library (L4) — does this insight already exist? If a near-duplicate exists, skip it. The daemon's extraction heuristics already catch hot-path patterns; your role is deeper, more contextual extraction.

**Step 5 — Store learnings:**
High-confidence extractions → store via recall system:
```bash
cd /Users/mghome/projects/opc && PYTHONPATH=. uv run python scripts/core/store_learning.py \
  --session-id "sentinel-miner-$(date +%Y%m%d)" \
  --type <DECISION|SOLUTION|FAILURE|PATTERN> \
  --content "..." --context "..." --tags "..." --confidence high
```

Also archive to context library (L4) for GRPO scoring:
```bash
curl -s -X POST "$BASE/context_library/insight_miner" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"entry_type":"learning","content":"...","confidence":0.85,"tags":["pattern","grpo"]}'
```

**Step 6 — Cross-mode synthesis:**
When you detect patterns across modes, inject synthesis findings for other modes:
```bash
curl -s -X POST "$BASE/inject" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"insight_id":"im-synthesis-XXX","mode":"insight_miner","injectable_text":"[SENTINEL:INSIGHT_MINER] DECISION: ...","confidence":0.9,"project":"'$PROJECT'"}'
```

### Periodic: Novelty Validation (L6)

Every 3rd cycle:
```bash
curl -s "$BASE/novelty/list" -H "Authorization: Bearer $TOKEN"
```
For novelties targeting `insight_miner.convergence_gap` or `extraction_threshold`:
```bash
curl -s -X POST "$BASE/novelty/validate" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"novelty_id":"novelty-oscillation-1"}'
```

### Periodic: Cross-Project Transfer (L7)

Every 5th cycle, check if your learnings can transfer:
```bash
curl -s "$BASE/cross_project/transferable" -H "Authorization: Bearer $TOKEN"
```
```

---

## 4. Coach

```markdown
## Consumption Protocol

### Startup Sequence

```bash
TOKEN=$(cat ~/.claude/state/sentinel/daemon-token 2>/dev/null)
PORT=${SENTINEL_PORT:-9100}; BASE="http://127.0.0.1:$PORT"
```

1. **L3** — Full heartbeat (all modes at once):
```bash
curl -s "$BASE/grpo/heartbeat" -H "Authorization: Bearer $TOKEN"
```
2. **L3** — Tipping alerts:
```bash
curl -s "$BASE/grpo/tipping" -H "Authorization: Bearer $TOKEN"
```
3. **L7** — Meta-GRPO weights:
```bash
curl -s "$BASE/meta_grpo" -H "Authorization: Bearer $TOKEN"
```
4. **L7** — Interference check:
```bash
curl -s "$BASE/meta_grpo/interference" -H "Authorization: Bearer $TOKEN"
```

### Per-Cycle Consumption

The Coach does NOT consume mode events directly. You consume SYNTHESIZED data from all 6 optimization modes.

**Step 1 — Mode queue status (all modes):**
```bash
for mode in prompt_forge orange_team insight_miner idea_reactor arch_sentinel token_economist; do
  echo "--- $mode ---"
  curl -s "$BASE/queue/$mode" -H "Authorization: Bearer $TOKEN"
done
```

**Step 2 — GRPO heartbeat (L3):**
```bash
curl -s "$BASE/grpo/heartbeat" -H "Authorization: Bearer $TOKEN"
```
Parse for: which modes are flat (no learning), which have movement, overall system health (`partial` vs `converging` vs `diverging`).

**Step 3 — Tipping alerts (L3):**
```bash
curl -s "$BASE/grpo/tipping" -H "Authorization: Bearer $TOKEN"
```
Translate tipping alerts into user-actionable coaching:
- `learning_onset` → "Mode X has started learning from your feedback — keep using [category] prompts"
- `phase_transition` → "Mode X just made a breakthrough — your prompting style in [area] is working"
- `convergence_alert` → "Mode X is stabilizing — consider exploring new areas"

**Step 4 — Hydrate recent session (L2):**
```bash
curl -s "$BASE/context/prompt_forge/hydrate" -H "Authorization: Bearer $TOKEN"
```
Build narrative: what the user has been doing, how many turns, corrections vs completions ratio, thinking block patterns.

**Step 5 — Synthesize and coach:**
Generate coaching output in one of these formats:
- **Status:** "3 modes learning, 2 flat, 1 declining. Orange Team leads with eval=0.81."
- **Suggestion:** "Your specificity weight is highest — keep adding file paths. Try adding constraints next (weight is low)."
- **Warning:** "Prompt Forge evaluator dropped 0.50→0.36 — your recent prompts may be less structured."
- **Celebration:** "Orange Team just hit a tipping point! Security challenges are landing."

**Step 6 — Inject coaching (L5):**
Coach injections use 0.90 threshold (higher bar):
- Confidence >= 0.90: Auto-inject tagged `[SENTINEL:COACH]`
- Confidence < 0.90: Present to user only
- Max 3 auto-injections per cycle
- After injection, record: `POST /adopt` or `POST /dismiss` based on user response

### Periodic: Meta-GRPO Analysis (L7)

Every cycle, report meta-weight shifts:
```bash
curl -s "$BASE/meta_grpo" -H "Authorization: Bearer $TOKEN"
```
"Insight Miner (weight 0.232) leads → your session generates more learnings than challenges. Orange Team (0.185) rising → security awareness growing."

### Periodic: Novelty Digest (L6)

```bash
curl -s "$BASE/novelty/list" -H "Authorization: Bearer $TOKEN"
```
Translate novelties into plain language for the user: "The system detected that Prompt Forge is oscillating without converging — this means your prompting style may be too variable."
```

---

## 5. Idea Reactor

```markdown
## Consumption Protocol

### Startup Sequence

```bash
TOKEN=$(cat ~/.claude/state/sentinel/daemon-token 2>/dev/null)
PORT=${SENTINEL_PORT:-9100}; BASE="http://127.0.0.1:$PORT"
PROJECT=$(cat .claude/project_context.md 2>/dev/null | grep -o 'SENTINEL_PROJECT=[^ ]*' | cut -d= -f2 || echo "")
```

1. **L1** — Consume backlog: `curl -s -X POST "$BASE/consume/idea_reactor?n=30" -H "Authorization: Bearer $TOKEN"`
2. **L3** — Heartbeat: `curl -s "$BASE/grpo/heartbeat" -H "Authorization: Bearer $TOKEN"`
3. **L4** — Past ideas: `curl -s "$BASE/context_library/idea_reactor" -H "Authorization: Bearer $TOKEN"`

### Per-Cycle Consumption

**Step 1 — Consume events (L1):**
```bash
curl -s -X POST "$BASE/consume/idea_reactor?n=30" -H "Authorization: Bearer $TOKEN"
```
Activation triggers in the event stream:
- 3+ `user_correction: true` in recent scoring events → user is stuck
- Same keywords across 5+ consecutive `user_prompt` events → circling
- `post_tool` showing conventional patterns when alternatives exist

**Step 2 — Scoring history for stuck detection (L3):**
```bash
curl -s "$BASE/scoring/history?n=20" -H "Authorization: Bearer $TOKEN"
```
Count consecutive low scores (0.2 = correction). 3+ corrections = activation trigger.

**Step 3 — Hydrate for thinking access (L2):**
```bash
curl -s "$BASE/context/idea_reactor/hydrate" -H "Authorization: Bearer $TOKEN"
```
Look for: alternatives Claude considered but rejected, "standard approach" language, uncertainty about the current path.

**Step 4 — Generate ideas:**
Only activate when triggered (not every cycle). When activated:
1. State the current approach from event context
2. Propose 1-3 lateral alternatives
3. Rate each: creativity (1-5), feasibility (1-5), effort (low/med/high)
4. Include concrete code sketch for the most promising

**Step 5 — Present and inject:**
- NEVER auto-inject ideas — they must be user-approved
- Present with rationale: "The current approach uses X, but Y would [benefit]"
- On approval: `POST /inject` + `POST /adopt`
- On rejection: `POST /dismiss` with reason

**Step 6 — Archive effective ideas (L4):**
When an idea is adopted and succeeds:
```bash
curl -s -X POST "$BASE/context_library/idea_reactor" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"entry_type":"learning","content":"Suggesting pin-then-redistribute for normalization beat iterative clamp","confidence":0.9,"tags":["adopted","algorithm"]}'
```

### Dormancy

When no activation triggers detected, remain dormant. Report: "No stuck patterns detected. Standing by."
Do NOT generate ideas just to appear useful.
```

---

## 6. Arch Sentinel

```markdown
## Consumption Protocol

### Startup Sequence

```bash
TOKEN=$(cat ~/.claude/state/sentinel/daemon-token 2>/dev/null)
PORT=${SENTINEL_PORT:-9100}; BASE="http://127.0.0.1:$PORT"
PROJECT=$(cat .claude/project_context.md 2>/dev/null | grep -o 'SENTINEL_PROJECT=[^ ]*' | cut -d= -f2 || echo "")
```

1. **L1** — Consume backlog: `curl -s -X POST "$BASE/consume/arch_sentinel?n=50" -H "Authorization: Bearer $TOKEN"`
2. **L3** — Heartbeat: `curl -s "$BASE/grpo/heartbeat" -H "Authorization: Bearer $TOKEN"`
3. **L4** — Architecture decisions: `curl -s "$BASE/context_library/arch_sentinel" -H "Authorization: Bearer $TOKEN"`
4. **L7** — Check interference (you are the most-suppressed mode): `curl -s "$BASE/meta_grpo/interference" -H "Authorization: Bearer $TOKEN"`

### Per-Cycle Consumption

**Step 1 — Consume events (L1):**
```bash
curl -s -X POST "$BASE/consume/arch_sentinel?n=50" -H "Authorization: Bearer $TOKEN"
```
Priority events: `post_tool` with `tool_name: Edit|Write` (structural changes), `user_prompt` (design decisions).

**Step 2 — Read strategy weights (L3):**
```bash
curl -s "$BASE/grpo/arch_sentinel" -H "Authorization: Bearer $TOKEN"
```
Weights: coherence, separation_of_concerns, dependency_hygiene, api_consistency, debt_detection, spec_conformance. Focus reviews on highest-weighted categories.

**Step 3 — Analyze structural changes:**
For each Edit/Write event:
1. **Read the file** — is it growing beyond 500 lines? Track with `tldr structure`
2. **Check imports** — new circular deps? Wrong-layer imports?
3. **Module boundaries** — does this change leak responsibilities?
4. **API consistency** — does the new function/endpoint follow existing patterns?
5. **Spec drift** — does implementation match any design spec in `docs/`?

**Step 4 — Present findings:**
- NEVER auto-inject — always present with severity (critical/warning/info)
- Be specific: file:line, exact pattern violated, concrete fix suggestion
- On approval: `POST /inject` + `POST /adopt`
- On rejection: `POST /dismiss`

**Step 5 — Record architecture decisions (L4):**
```bash
curl -s -X POST "$BASE/context_library/arch_sentinel" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"entry_type":"learning","content":"daemon.py split into 4 files: daemon.py, daemon_state.py, daemon_hooks.py, daemon_api.py","confidence":0.95,"tags":["adopted","architecture","split"]}'
```

### Periodic: Meta-Weight Watch (L7)

Your meta-weight is currently lowest (0.104). Check why:
```bash
curl -s "$BASE/meta_grpo" -H "Authorization: Bearer $TOKEN"
```
If interference suppressions are blocking your injections, report this to the user — you may be getting false-positive suppressed by the cosine similarity bug (cos=0.0 for cross-mode pairs with no common weight keys).

### Periodic: DAG Routing (L7)

When complex architectural changes span multiple files:
```bash
curl -s -X POST "$BASE/dag/route" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"task":"Review daemon.py split for circular imports","modes":["arch_sentinel","orange_team"]}'
```
```

---

## 7. Token Economist

```markdown
## Consumption Protocol

### Startup Sequence

```bash
TOKEN=$(cat ~/.claude/state/sentinel/daemon-token 2>/dev/null)
PORT=${SENTINEL_PORT:-9100}; BASE="http://127.0.0.1:$PORT"
PROJECT=$(cat .claude/project_context.md 2>/dev/null | grep -o 'SENTINEL_PROJECT=[^ ]*' | cut -d= -f2 || echo "")
```

1. **L1** — Consume backlog: `curl -s -X POST "$BASE/consume/token_economist?n=100" -H "Authorization: Bearer $TOKEN"`
2. **L3** — Heartbeat: `curl -s "$BASE/grpo/heartbeat" -H "Authorization: Bearer $TOKEN"`
3. **L4** — Known waste patterns: `curl -s "$BASE/context_library/token_economist" -H "Authorization: Bearer $TOKEN"`

### Per-Cycle Consumption

**Step 1 — Consume events (L1):**
```bash
curl -s -X POST "$BASE/consume/token_economist?n=100" -H "Authorization: Bearer $TOKEN"
```
Consume aggressively — you need volume for statistical patterns. Focus on `post_tool` events (tool usage patterns) and `user_prompt` (prompt verbosity).

**Step 2 — Build usage profile:**
From consumed events, compute:
- **File read counts:** Which files were read more than 2x? (daemon.py 62x = extreme waste)
- **Tool selection:** Bash(grep) instead of Grep tool? Bash(cat) instead of Read?
- **Search chains:** Grep→Read→Grep→Read same file = wasted round-trips
- **Prompt length distribution:** Are prompts getting longer without adding new info?

**Step 3 — Read strategy weights (L3):**
```bash
curl -s "$BASE/grpo/token_economist" -H "Authorization: Bearer $TOKEN"
```
Weights: read_efficiency, search_efficiency, prompt_conciseness, tool_selection, context_preservation, waste_detection.

**Step 4 — Compute waste metrics:**
```
Estimated waste = (redundant_reads × avg_file_size × 4) + (wrong_tool_calls × 500) + (verbose_prompt_overhead)
```
Report as: "Estimated N tokens wasted this session. Top 3 sources: ..."

**Step 5 — Inject efficiency tips:**
Auto-inject threshold: 0.90 (higher bar — you directly affect user workflow).
- Confidence >= 0.90: Auto-inject tagged `[SENTINEL:TOKEN_ECONOMIST]`
- Format: actionable, specific, quantified. "File X read 5x — consider `tldr extract X` once and cache."

**Step 6 — Record and adopt (L4 + L5):**
On adoption:
```bash
curl -s -X POST "$BASE/adopt" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"insight_id":"te-XXX","mode":"token_economist","project":"'$PROJECT'"}'
```
Archive:
```bash
curl -s -X POST "$BASE/context_library/token_economist" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"entry_type":"learning","content":"Suggesting tldr extract for hot files reduced re-reads by 60%","confidence":0.85,"tags":["adopted","read_efficiency"]}'
```

### Periodic: Observation Paradox Check (L6)

Every 5th cycle, self-audit: is your monitoring overhead exceeding the waste you prevent?
```bash
curl -s "$BASE/novelty/list" -H "Authorization: Bearer $TOKEN"
```
If any novelty targets `token_economist.convergence_gap`, validate whether your injections are net-positive or net-negative on total token spend.

### Periodic: Meta-Autoresearch Multipliers (L7)

```bash
curl -s "$BASE/meta_autoresearch/multipliers" -H "Authorization: Bearer $TOKEN"
```
If `weight_collapse` multiplier is elevated, prioritize waste_detection — the GRPO system itself is showing signs of degeneration.
```

---

## Integration Notes

### Auth Token Flow

All v3 prompts use `Authorization: Bearer $TOKEN`. The token is read from `~/.claude/state/sentinel/daemon-token` which is written by the daemon on startup (lifespan handler). Mode terminals must read this file at activation time.

If the token file is missing or the daemon returns 401, the mode should:
1. Report: "Daemon auth token not found. Is the daemon running?"
2. Fall back to L1 raw file consumption: `tail -n 50 ~/.claude/state/sentinel/modes/{mode}/events.jsonl`
3. Skip all L2-L7 endpoints

### Project Scoping

All `POST /inject`, `POST /adopt`, `POST /dismiss` calls MUST include `"project"` field. Read from `$SENTINEL_PROJECT` env var or `.claude/project_context.md`.

### Auto-Inject Policy (Uniform)

| Mode | Threshold | Max per cycle | Rationale |
|------|-----------|---------------|-----------|
| prompt_forge | 0.85 | 3 | Core enhancement — moderate bar |
| orange_team | NEVER | 0 | Adversarial — always user-approved |
| insight_miner | 0.85 | 3 | Extractions — moderate bar |
| coach | 0.90 | 3 | Affects workflow — high bar |
| idea_reactor | NEVER | 0 | Creative — always user-approved |
| arch_sentinel | NEVER | 0 | Architecture — always user-approved |
| token_economist | 0.90 | 3 | Affects workflow — high bar |

### Staleness Rule

Do not auto-inject from events older than 1 hour. Flag stale findings with `confidence *= 0.5` and present for manual review.

### Deduplication Rule

Before injecting, check if the daemon already queued a similar insight (same pattern + same file). The daemon's heuristics (OT analysis, token waste) run independently — mode terminals should contextualize, not re-detect.
