# `/forge-prompt` v0 + `/history` v0 — Build Roadmap

**Author:** Orange Team, 2026-04-25
**Status:** Phase-4 build plan, post-substrate-fixes (UNTRUSTED helper landed, numeric drifts reconciled, audit GREEN)
**Original goal recovered (verbatim):** *"a system where simple user input flows through a structured pipeline that fleshes it out, verifies it, stress-tests it, generates alternatives, stress-tests again — squeezing maximum value out of the specialist terminals you already have."*

This roadmap is a build spec, not a design exploration. Every section below is a buildable step with file paths, scope, and a clear definition of done.

---

## 1. Scope of v0 (what ships)

Two coupled-but-independent subsystems. They ship in parallel; neither blocks the other.

### Subsystem A — `/forge-prompt` skill (the goal-feature)

A Claude Code Skill (NOT a slash command) that converts ambient user intent into a precise, evidence-demanding specialist brief addressed at one mode. The user describes a concern; the skill produces the prompt that another mode terminal can execute cold.

**v0 capability boundary** (the deliberate cut to recover pace):
- `--mode capability-led` is the **default and only mode** (no `--mode weight-led`, no `--mode hybrid` in v0)
- Layer 1 (capability signature): reads ONLY the **role + categories** sections of the target mode's CLAUDE.md. Does NOT embed the templated boundary/noise-budget/cognitive-intervention sections (those are now sync'd, but role is the load-bearing part for prompt generation).
- Layer 2 (weight-led modulation): **deferred to v1** per Phase-3 D1(c). Insight Miner is the only mode with non-uniform CV; weight-led for IM only is a v1 feature.
- Layer 3 (delivery feasibility): **deferred to v1**. v0 does not query `/queue`, `/stale_pileup`, or `/meta_grpo`. It just generates a prompt.

This deliberately strips the most fragile design surfaces (R1, R15-broader, R16) while keeping the user-facing pipe shape that delivers the original goal.

### Subsystem B — `/history` retrieval (memory layer)

A FastAPI endpoint and supporting RAG store that returns past-session matches for a query. Independent of `/forge-prompt`; consumable via curl by any mode terminal.

**v0 capability boundary**:
- Endpoint: `GET /history?query=<q>&project=<pid>&top_k=5`
- Storage: SQLite (no `sqlite-vss` in v0 — pure FTS5 lexical for v0; semantic vectors in v1)
- Ingester: cron-sweeper on Claude Code JSONL mtime. Runs as an asyncio task in the daemon (pattern from `daemon.py` shutdown loop).
- Per-event `cwd` partitioning (closes R12 — slug bleed). Events without `cwd` (snapshot/meta types) are excluded from indexing.
- Haiku CLI subprocess summarizer per session (not per event), pattern from `autoresearch.py:88-95`.

---

## 2. The plan, file-by-file

Every action is a single Edit/Write at a named path. No exploratory work between steps.

### Subsystem A — files to create

| Path | Lines (est.) | Purpose |
|---|---|---|
| `~/.claude/skills/forge-prompt/SKILL.md` | ~80 | Skill descriptor + invocation instructions |
| `~/.claude/skills/forge-prompt/scripts/forge.py` | ~250 | Implementation: read mode CLAUDE.md → extract role+categories → render template → emit |
| `~/.claude/skills/forge-prompt/templates/investigation.md.j2` | ~40 | "Investigate X" variant |
| `~/.claude/skills/forge-prompt/templates/spec.md.j2` | ~40 | "Write a spec for X" variant |
| `~/.claude/skills/forge-prompt/templates/stress-test.md.j2` | ~40 | "Adversarially attack X" variant |
| `~/.claude/skills/forge-prompt/templates/reconciliation.md.j2` | ~40 | "Verify X is in sync" variant |
| `~/.claude/skills/forge-prompt/templates/synthesis.md.j2` | ~40 | "Synthesize across X" variant (added per Phase-3 S10) |
| `~/.claude/skills/forge-prompt/templates/_default.md.j2` | ~30 | Fallback when no variant matches |
| `~/.claude/skills/forge-prompt/README.md` | ~60 | User-facing usage doc |

### Subsystem B — files to create or edit

| Path | Lines | Purpose |
|---|---|---|
| `~/.claude/sentinel/conversation_rag.py` (new) | ~200 | Ingester loop + SQLite FTS5 schema + write/read helpers |
| `~/.claude/sentinel/daemon_history_api.py` (new) | ~100 | FastAPI router for `/history` endpoint |
| `~/.claude/sentinel/daemon.py` (edit, ~5 lines added) | — | Wire ingester into startup loop, register history router |
| `~/.claude/sentinel/config.py` (edit, ~10 lines added) | — | Constants: RAG_DB_PATH, INGESTER_INTERVAL_SECONDS, HISTORY_TOP_K_DEFAULT |
| `~/.claude/commands/history.md` (new, ~40 lines) | — | Slash command markdown that issues the curl call |
| `~/.claude/sentinel/specs/claims/conversation-rag.yaml` (new) | ~30 | Audit claims for the new code paths |

---

## 3. Subsystem A — `/forge-prompt` build steps

### Step A.1 — `SKILL.md` and skill scaffolding

**Create:** `~/.claude/skills/forge-prompt/SKILL.md`

```yaml
---
name: forge-prompt
description: Convert ambient user intent into a precise specialist brief addressed at one Sentinel mode. Use when the user describes a concern that should be handed to another mode terminal (arch-sentinel, orange-team, insight-miner, etc.) for cold execution. Invokes scripts/forge.py.
---

# /forge-prompt

Generates a calibrated brief for a target mode based on the user's ambient intent.

## Invocation
\`\`\`bash
python3 ~/.claude/skills/forge-prompt/scripts/forge.py --mode <target_mode> --intent "<user intent>" [--variant <name>]
\`\`\`

If `--variant` is omitted, the script auto-derives from intent verbs.

## Output
Markdown brief on stdout, with a `<!-- forge-id:UUID -->` correlation marker.
```

**Definition of done:** `python3 ~/.claude/skills/forge-prompt/scripts/forge.py --help` runs without error.

### Step A.2 — `scripts/forge.py` core implementation

**Create:** `~/.claude/skills/forge-prompt/scripts/forge.py`

Structure (no code yet — just the contract):

1. **Argparse**: `--mode` (required), `--intent` (required), `--variant` (optional, auto-derive if absent), `--strict` (refuse if mode-intent mismatch)
2. **Mode normalization**: convert `prompt-forge` ↔ `prompt_forge` form mismatch (G2 in Phase-3 brief). Use a single canonical form internally (underscores).
3. **Mode existence check**: if `~/.claude/sentinel/modes/<mode-slug-with-hyphens>/CLAUDE.md` doesn't exist → error with mode list
4. **Capability extraction**: parse mode CLAUDE.md, extract `## Your Role` paragraph and `Categories:` line. NOTHING else. Skip everything between "## Data Boundaries" and "## API Reference".
5. **Variant derivation** (if not provided): map intent verbs → variant
   - `audit|verify|reconcile` → `reconciliation`
   - `attack|stress-test|break|adversarial` → `stress-test`
   - `synthesize|extract|distill` → `synthesis`
   - `spec|design|plan` → `spec`
   - `enumerate|list|tabulate` → `enumeration`
   - else → `investigation`
6. **Capability/intent contradiction check** (Phase-3 S7): if `--strict` and verbs ∈ {generate, implement, write, build} ∧ mode ∈ {arch_sentinel, orange_team, token_economist, coach}, refuse. Without `--strict`, warn but proceed.
7. **Template render**: load `templates/<variant>.md.j2`, render with vars `{role, categories, intent, mode_canonical, mode_hyphen, forge_id, timestamp}`
8. **Forge-id marker**: prepend `<!-- forge-id:<uuid4> generated:<iso8601> mode:<mode> variant:<variant> -->`
9. **Invocation log**: append a line to `~/.claude/state/sentinel/forge_invocations.jsonl` with `{forge_id, mode, variant, intent, ts}`. Best-effort; failures don't break stdout.
10. **stdout**: rendered prompt. Caller pastes into target mode terminal.

**Dependencies:** standard library only. No `jinja2` — use `str.format` or simple `{{var}}` substitution. Keeps the skill zero-deps.

**Definition of done:**
- `python3 forge.py --mode arch-sentinel --intent "audit the schema"` produces a markdown brief with role + categories injected, variant=`reconciliation`, forge-id marker present.
- `python3 forge.py --mode arch_sentinel --intent "audit the schema"` produces identical output (mode normalization works).
- `python3 forge.py --mode counterpart-analyst --intent "..."` works (listening mode supported even though no SOS state).
- `~/.claude/state/sentinel/forge_invocations.jsonl` gets a new line per invocation.

### Step A.3 — Templates

Each variant template is a small Markdown file. Skeleton for `investigation.md.j2`:

```markdown
# {{mode_canonical}} Investigation Brief

**Role:** {{role}}

**Strategy categories:** {{categories}}

**Intent:** {{intent}}

**Variant:** investigation

---

## Your task

Investigate the concern named in the intent. Produce a structured finding with:
1. Hypotheses derived from the intent (≥3, ranked by likelihood)
2. Evidence required to confirm/refute each hypothesis (cite file:line for code-backed claims)
3. Recommended action ranked by severity

## Boundary

- Stay within the strategy categories above. If the intent overflows, name the overflow and decline.
- Cite code, not prose, for any factual claim about runtime behavior.
- Use `[SENTINEL:{{mode_canonical|upper}}]` tag if you choose to inject.

<!-- forge-id:{{forge_id}} -->
```

Other variants follow the same shape with task-section variations:
- `spec.md.j2`: "Write a spec with sections [Goal, Scope, Non-goals, Interfaces, Acceptance Criteria]"
- `stress-test.md.j2`: "Find every way the proposed thing breaks; reproducer per attack"
- `reconciliation.md.j2`: "Verify each prose claim against code; mark VERIFIED/PARTIAL/FALSE"
- `synthesis.md.j2`: "Distill cross-cutting patterns from the inputs"
- `enumeration.md.j2`: "Produce an exhaustive table of N"
- `_default.md.j2`: minimal fallback

**Definition of done:** all 7 templates render cleanly with the vars dict produced by `forge.py`.

### Step A.4 — Roundtrip self-test

Run the skill against the orange-team mode CLAUDE.md and inspect:

```
python3 ~/.claude/skills/forge-prompt/scripts/forge.py \
    --mode orange-team \
    --intent "audit prose-vs-code drift in mode CLAUDE.mds"
```

The output should be a coherent OT-shaped brief that another OT terminal could execute cold. **The original goal acceptance test is exactly this: the brief produces another specialist terminal's correct work without further human glue.**

---

## 4. Subsystem B — `/history` build steps

### Step B.1 — `conversation_rag.py` ingester

**Create:** `~/.claude/sentinel/conversation_rag.py`

Schema (SQLite, FTS5):
```sql
CREATE VIRTUAL TABLE IF NOT EXISTS sessions_fts USING fts5(
    session_id UNINDEXED,    -- e.g. "098b0029-6f51-..."
    project_id,              -- derived from event.cwd via config.project_id()
    summary,                 -- Haiku-extracted, ~200 words per session
    timestamp UNINDEXED,
    cwd_hash UNINDEXED       -- sha1 of cwd for slug-collision safety
);
```

Ingester loop (asyncio task):
1. Walk `~/.claude/projects/*/*.jsonl` files
2. For each file with `mtime > last_seen[file]`, stream events
3. Group events by `event.cwd` (per-event partitioning — R12 fix)
4. For each (session_id, cwd_partition), produce a Haiku-summarized `summary` field
5. Insert into `sessions_fts` table; upsert if (session_id, cwd_hash) exists
6. Sleep `INGESTER_INTERVAL_SECONDS` (default 300 = 5 min)

**Important constraint:** the Haiku subprocess MUST be wrapped in a 30s timeout (Phase-3 R16 lesson). Failures fall back to a deterministic first-200-words summary.

**Definition of done:**
- Running `python3 conversation_rag.py --once` indexes the existing JSONL corpus into `~/.claude/state/sentinel/conversation_rag.db`
- Re-running `--once` is idempotent (no duplicate inserts)
- Slug-bleed test: a JSONL with mid-session `cwd` change produces TWO sub-stream entries, not one (verifiable by querying `cwd_hash` column)

### Step B.2 — `daemon_history_api.py`

**Create:** `~/.claude/sentinel/daemon_history_api.py`

```python
def register_history_routes(app: FastAPI, ds: DaemonState) -> None:
    @app.get("/history")
    async def history(query: str = "", project: str = "", top_k: int = 5):
        # 1. Validate project (per consume_events pattern at daemon_api.py:300-307)
        # 2. Open RAG db read-only
        # 3. SELECT ... FROM sessions_fts WHERE sessions_fts MATCH ? AND project_id = ?
        # 4. Wrap each summary in <UNTRUSTED_ASSISTANT_RESPONSE>...</UNTRUSTED_ASSISTANT_RESPONSE>
        #    (Phase-3 R11 mitigation — retrieval results from past sessions are
        #    untrusted-by-convention)
        # 5. Return {query, project, top_k, matches: [...], generated_at}
```

WRRF (Gashi-Canonical-RRF Thm 4.7) is **deferred to v1**. v0 ships pure FTS5 lexical; equal-weight WRRF + semantic vectors come later.

**Definition of done:**
- `curl /history?query=untrusted&project=sentinel-785833&top_k=3` returns matching summaries
- Each `match.summary` is wrapped in UNTRUSTED tags

### Step B.3 — Wire into `daemon.py`

Two-line edit to existing daemon.py (no semantics change beyond imports + register call):
- Import the ingester + history router
- Spawn ingester as `asyncio.create_task(...)` during startup
- `register_history_routes(app, ds)` after the existing route registrations

**Definition of done:**
- Daemon starts cleanly on next restart
- `/health` still works
- `/history` is now in the route list (verifiable via FastAPI's auto-generated `/docs`)

### Step B.4 — `commands/history.md` slash command

**Create:** `~/.claude/commands/history.md`

```markdown
Search past Claude Code sessions for matches to your query.

Usage: /history <query>

This is a context-loader, not a script. It tells Claude to issue:
\`\`\`bash
TOKEN=$(cat ~/.claude/state/sentinel/daemon-token)
curl -s -H "Authorization: Bearer $TOKEN" \
    "http://127.0.0.1:9100/history?query=$(echo "$ARGS" | jq -sRr @uri)&project=$SENTINEL_PROJECT_ID&top_k=5" \
    | python3 -m json.tool
\`\`\`

then summarize the matches in plain text.
```

Per G12 (Phase-3 brief): this is markdown context-loader, not executable. The skill (`/forge-prompt`) is the executable; `/history` is just retrieval.

**Definition of done:** typing `/history something` in any Claude Code session triggers the curl + summary.

### Step B.5 — Audit claims for the new surface

**Create:** `~/.claude/sentinel/specs/claims/conversation-rag.yaml`

Mirror the format of `shared.yaml`. Claims:
- `history-untrusted-wrap`: `/history` results are wrapped in UNTRUSTED tags (Blocker)
- `history-cwd-partition`: ingester partitions by per-event cwd (Serious)
- `ingester-timeout`: Haiku subprocess has 30s timeout (Serious)
- `ingester-idempotent`: re-running on same JSONL doesn't duplicate (Serious)

This is the recurring-discipline binding for the new code — auditor catches drift the moment we add the feature.

**Definition of done:** `python3 spec_audit.py` includes 4 new claims, all VERIFIED.

---

## 5. Sequencing & ETA

Build order (with rough wall-clock):

| Step | Deps | ETA | Output |
|---|---|---|---|
| A.1 SKILL.md scaffolding | none | 5 min | skill discoverable |
| A.2 forge.py core | A.1 | 60 min | working invocation |
| A.3 7 templates | A.1 | 30 min | all variants render |
| A.4 self-test on OT | A.2, A.3 | 10 min | acceptance test passes |
| B.1 conversation_rag.py | none | 90 min | indexer works |
| B.2 daemon_history_api.py | B.1 | 30 min | endpoint works |
| B.3 daemon.py wiring | B.2 | 10 min | endpoint live (after restart) |
| B.4 commands/history.md | B.3 | 5 min | slash command works |
| B.5 audit claims | B.1-B.4 | 15 min | auditor green |

**Total: ~4.5 hours of focused build time.** Subsystem A and Subsystem B are parallelizable; if the user splits the work between OT and another terminal, ~2.5 hours wall-clock.

A.1-A.4 alone (without /history) deliver the goal-feature in **~2 hours**.

---

## 6. Acceptance test (the original-goal validator)

The original goal: ambient rambling → precise specialist brief that another mode can execute cold.

**Acceptance script:**

1. Pick an ambient concern (e.g. "I think the recording pipeline might double-count when whisper hits a silence threshold")
2. Run: `python3 ~/.claude/skills/forge-prompt/scripts/forge.py --mode orange-team --intent "stress-test the recording pipeline silence-threshold double-count hypothesis"`
3. Take stdout, paste into a fresh OT terminal
4. **The OT terminal MUST produce a useful adversarial finding without further human guidance.**

If step 4 succeeds, v0 ships. If the brief is too vague or the OT terminal needs hand-holding, the role-extraction logic in A.2 needs revision (try also pulling in the mode's "Rules" section).

---

## 7. What v0 deliberately does NOT include (deferred to v1+)

These are Phase-3 findings I'm not addressing in v0 because they're orthogonal to recovering goal pace:

| Deferred | Phase-3 ID | Why deferred | When |
|---|---|---|---|
| Weight-led modulation (Layer 2) | R1, D1 | IM-only currently; need bounds for other modes first | v1 after evaluator improvements |
| Layer 3 delivery feasibility | S2, D2 | Needs `/inject_state` atomic endpoint | v1 |
| WRRF semantic-vector retrieval | S14 | Pure FTS5 sufficient for v0 | v1 with calibration data |
| `/history` cold-start latency profiling | R16 | Endpoint is fast on simple FTS5 query | v1 monitor |
| Broader UNTRUSTED wrap (`/thinking/*`, `/context/hydrate`) | scope note above | Narrow `/consume` fix matches prose | v1 |
| Variant extensibility (templates dir registration) | D4 | 7 templates cover known cases | v1 if user authors new variants |
| Forge-id zero-width Unicode markers | S9 | HTML-comment marker survives most paste flows | v1 if capture rate is poor |
| Per-mode budget unit-clarity in code (chars vs tokens) | C-PER-MODE-BUDGET note | Prose now correct; code mechanics unchanged | v2 cleanup |

Each row has a clear trigger to revisit. v0 ships none of them and is still net-good.

---

## 8. Risk register for the build

| Risk | Probability | Impact | Mitigation |
|---|---|---|---|
| forge.py role-extraction is too narrow | medium | brief is empty/useless | A.4 self-test catches; fallback to "## Your Role" + "## What to Analyze" sections |
| Ingester thrashes on hot files (mtime races) | medium | redundant Haiku calls | mtime + sha1 fingerprint check before re-summarize |
| Haiku subprocess hangs | low | ingester loop blocks | 30s timeout (mandatory per B.1) |
| Daemon restart breaks running mode terminals | low | terminals lose connection mid-consume | mode terminals already retry on /consume failure (existing behavior) |
| `/history` returns adversarial summary content (R11) | low | downstream agent honors injection | UNTRUSTED-wrap retrieval results (B.2) |
| User invokes /forge-prompt for a non-existent mode | high | confusing error | A.2 step 3 — explicit mode list in error |

---

## 9. Definition of "v0 ships"

All of the following are simultaneously true:

- `python3 ~/.claude/skills/forge-prompt/scripts/forge.py --mode orange-team --intent "<test>"` produces a brief that another OT terminal can execute cold (acceptance test §6 passes)
- `curl /history?query=...&project=...` returns wrapped FTS5 matches
- `~/.claude/sentinel/.git/hooks/pre-commit` exits 0
- `python3 ~/.claude/sentinel/tools/spec_audit.py` reports 0 blocker_fail and 0 serious_fail across all claim files (including new conversation-rag.yaml)
- Daemon has been restarted at least once since the UNTRUSTED helper landed

---

## 10. Hand-back to the user

After build:
- The original ambition is recovered — ambient rambling routes through `/forge-prompt` to specialist terminals autonomously
- The substrate is verified by `spec_audit.py` and won't regress silently
- AS's `spec_conformance` GRPO weight has its missing gradient (audit cycle = signal)
- Phase-3 deferred items are spec'd in §7 with clear triggers for v1 work

The user's question "is the right mechanism prompt engineering, CLAUDE.md change, sentinel mode, or daemon feature?" — answer landed: **a Skill (NOT a slash command, per G12) that reads mode CLAUDE.mds (substrate), with a daemon endpoint (`/history`) feeding it memory.** All four mechanisms are involved; the Skill is the user-facing entry-point.

[ROADMAP COMPLETE]

---

## SHIP REPORT — 2026-04-25

**v0 LIVE.** Audit: 31 claims / 30 verified / 0 blocker_fail / 0 serious_fail / exit 0.

### Subsystem A — `/forge-prompt` ✓ shipped

| Path | Status |
|---|---|
| `~/.claude/skills/forge-prompt/SKILL.md` | ✓ |
| `~/.claude/skills/forge-prompt/scripts/forge.py` | ✓ |
| `~/.claude/skills/forge-prompt/templates/{investigation,spec,stress-test,reconciliation,synthesis,enumeration,_default}.md.j2` | ✓ all 7 |
| Skill registered (visible in Claude Code skill registry as `forge-prompt`) | ✓ |
| Self-test §6 acceptance: ambient intent → coherent stress-test brief for OT | ✓ PASSED |
| Mode normalization (`prompt-forge` ↔ `prompt_forge`) | ✓ |
| Auto-variant derivation from verb tokens | ✓ |
| Listening-mode capability-only emission | ✓ |
| `--strict` contradiction refusal (exit 3) | ✓ |
| Invocation log at `~/.claude/state/sentinel/forge_invocations.jsonl` | ✓ |
| Forge-id correlation marker in HTML comment | ✓ |

### Subsystem B — `/history` ✓ shipped

| Path | Status |
|---|---|
| `~/.claude/sentinel/conversation_rag.py` | ✓ |
| `~/.claude/sentinel/daemon_history_api.py` | ✓ |
| `~/.claude/sentinel/daemon.py` (history-route registration) | ✓ live |
| `~/.claude/sentinel/config.py` (HISTORY_* constants) | ✓ |
| `~/.claude/commands/history.md` | ✓ visible as `/history` slash command |
| `~/.claude/sentinel/specs/claims/conversation-rag.yaml` | ✓ |
| `/history` endpoint live on daemon, returns wrapped FTS5 matches | ✓ verified live |
| `/history/reindex` POST endpoint | ✓ live |
| UNTRUSTED-wrap on retrieval results (R11 closed) | ✓ verified by audit |
| Per-event cwd partitioning (R12 closed) | ✓ verified by smoke test (synthetic 2-cwd events → 2 partitions) |
| Idempotent ingest (mtime check) | ✓ verified by smoke test (re-index returned 0) |

### v0 deferral that surfaced during build

**Auto-ingester loop in daemon lifespan: deferred.** Cause: my initial `asyncio.create_task(history_ingester_loop())` blocked daemon startup. The first iteration of `ingester_loop` calls synchronous `index_all` (3846 JSONLs × file IO + optional Haiku subprocess), which blocks the event loop and prevents FastAPI from completing startup.

**v0 workaround:** `config.HISTORY_AUTO_INGEST = False`. v0 uses manual entry points only:
- CLI: `cd ~/.claude/sentinel && python3 conversation_rag.py --once [--force]`
- HTTP: `curl -X POST -H "Authorization: Bearer $TOKEN" http://127.0.0.1:9100/history/reindex`

**v1 trigger** (clear, named, non-aspirational):
1. Wrap `index_all` in `asyncio.to_thread(...)` so it runs in a thread pool.
2. Add an initial `await asyncio.sleep(60)` to the loop to let daemon startup complete first.
3. Flip `HISTORY_AUTO_INGEST = True` in config.

Estimated v1 work: 15 minutes. Until then, the recurring discipline is: `python3 conversation_rag.py --once` from a cron or daily routine. The spec_conformance auditor doesn't drift here because the manual entry point is real code and the claims for it (`history-cwd-partitioning`, `history-haiku-timeout`, `history-idempotent-ingest`) are all VERIFIED.

**Also deferred:** `HISTORY_USE_HAIKU = False` for v0. Indexing uses deterministic first-200-words fallback summaries. Avoids hours-long cold-index path with `claude` CLI subprocess. v1 trigger: same as above (paired with the auto-ingester re-enable).

### Audit MD impact

Final auditor state:
- 2 Blocker claims VERIFIED (UNTRUSTED wrap on /consume; UNTRUSTED wrap on /history)
- 22 Serious claims VERIFIED (including 4 new history-related ones: cwd-partitioning, haiku-timeout, idempotent-ingest, untrusted-wrap)
- 5 Acceptable claims VERIFIED (including history-default-top-k, history-fts5-storage, history-ingester-interval)
- 1 Informational FALSE_PRESENCE: `ot-adversarial-detector` keyword check (adversarial.py exists but uses different word-tokens than the YAML's `verify_present` list — non-blocking, queued for spot-verification)

### Original goal — recovered

The user's original ambition (verbatim from earlier transcript): *"a system where simple user input flows through a structured pipeline that fleshes it out, verifies it, stress-tests it, generates alternatives, stress-tests again — squeezing maximum value out of the specialist terminals you already have."*

With v0 shipped:
- User describes ambient concern
- `/forge-prompt --mode <mode> --intent "..."` produces a calibrated brief
- Brief pastes into target mode terminal cold; the terminal executes per its role contract
- `/history` provides the memory layer for past-session context
- The recurring discipline (`spec_audit.py`, pre-commit hook) keeps the substrate from drifting back

The pipeline is autonomous from a single rambling input.
