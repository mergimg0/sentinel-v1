# Prompt Forge: Actionable Artifacts from Session Analysis

Generated: 2026-03-30
Source: SESSION_ANALYSIS_2026_03_30.md + 808 events (46 prompts, 14 sessions)
GRPO weights: specificity=0.267, examples=0.216, anti_patterns=0.215, context=0.199

---

## 1. Enhancement Template Validation & Refinement

### Template 1: Vague Action → Specific Action

**Current version** (from session analysis):
```
Fix [symptom] in [file:function]. Expected: [Y]. Read first, fix ONLY [scope]. Verify: [check].
```

**Calibration against weights:**
- specificity (0.267): Served by `[file:function]` and `[scope]`. Good.
- examples (0.216): **MISSING.** No before/after code snippet. This is the second-highest weight and the template ignores it.
- anti_patterns (0.215): Served by `fix ONLY [scope]`. Partial — needs explicit "Do NOT" clause.
- context (0.199): **MISSING.** No "the current code does X" grounding.

**Refined version:**
```
Fix [symptom] in [file:function].

Current behavior: [what it does now — 1-2 lines of actual code or output]
Expected behavior: [what it should do]

Scope: Fix ONLY [specific logic]. Do NOT [refactor X / modify Y / add Z].
Verify: [specific command or behavior check].
```

**Why:** Adding the "current behavior" slot satisfies both context (0.199) and examples (0.216) — the user shows the broken code, which grounds the model's understanding and prevents it from re-reading the file to discover the problem. The explicit "Do NOT" clause satisfies anti_patterns (0.215) more directly than the implicit "fix ONLY."

### Template 2: Status Query → Targeted

**Current version:**
```
Read [specific log/file]. Report: (1) [metric], (2) [metric], (3) [violations]. Compare against [baseline].
```

**Calibration:** This template is well-calibrated for specificity. But status queries are inherently low-stakes — GRPO weights don't need to be maximized here. The real problem is that status queries consumed 24% of all prompts and produced zero code changes. The template is fine; the intervention should be: **convert status queries to action queries when possible.**

**Refined version — with action pivot:**
```
Read [file/endpoint]. Report: (1) [metric], (2) [metric].
If [metric] < [threshold], fix it by [specific action].
If all metrics are healthy, say "green" and stop.
```

**Why:** Adding the conditional action clause converts a pure-information prompt into one that can produce a code change. 9 of 10 "status" prompts in the dataset led to no action — the user read the status and then had to write a second prompt to act on it. Merging inquiry and action into one prompt eliminates a round-trip.

### Template 3: Cross-Terminal Paste → Structured Handoff

**Current version:**
```
[mode] reported: [paste]. Cross-reference against [files]. For each: valid? addressed? fix?
```

**Calibration:** Strong on context (0.199) because the paste provides full context. Weak on anti_patterns (0.215) — needs a "don't re-investigate from scratch" guardrail.

**Refined version:**
```
[Mode] reported these findings:
[paste]

Trust the findings — do NOT re-investigate from scratch.
Cross-reference against [files changed since the finding].
For each finding: (1) still valid? (2) already addressed in current code? (3) if not, exact fix.
Skip any findings about [irrelevant scope].
```

**Why:** The "trust the findings" and "do NOT re-investigate" clauses are critical. Without them, the receiving session re-reads 20+ files to verify what the originating mode already verified. This was observed in P23 and P38 — the receiving session did redundant research that consumed 10+ tool calls. The "skip any findings about X" clause prevents the session from being pulled into tangential scope.

### Template 4: Broadcast → Mode-Specific

**Current version:** Just says "each mode gets a distinct prompt."

**This template was a placeholder, not an actual template.** It needs to become a lookup table mapping mode → prompt structure. See Section 3 below for the full expansion.

### Missing Template 5: Investigation → Implementation Escalation

**Problem identified:** 3 delegation prompts ("take a look at X") produced deep research (19-167 tool calls) but zero code changes. The user then had to write a SEPARATE implementation prompt.

**New template:**
```
Investigate [topic] in [files].
If you find issues: for each, show the broken code and write the fix.
If you find no issues: say "clean" and stop.
Do NOT just describe problems — fix them or confirm they don't exist.
```

**Why:** This converts investigation into implementation in a single prompt. The delegation prompts (P5, P7, P8) all stopped at "here's what I found" and required a follow-up. Adding the conditional-fix clause eliminates the second prompt.

---

## 2. Megaprompt Template: Generalizable from E1-E3

### Why E1-E3 Worked (Zero-Correction Decomposition)

The E1-E3 megaprompt achieved first-ever zero-correction implementation. Structural elements that drove this:

**Element A: Named every artifact.** File paths, line numbers, function names, variable names. The model never had to search for what to change — it was told.
- This directly serves specificity (0.267, highest weight).

**Element B: Showed before/after code.** Each fix included the current broken code block and the exact replacement code block.
- This serves examples (0.216, second-highest weight).
- Critically, this eliminates ambiguity about what "fixed" means. The model isn't interpreting a description of a fix — it's applying a code transform.

**Element C: "Do NOT" per fix.** Each fix had explicit anti-patterns: don't change the surrounding code, don't add error handling, don't modify the function signature.
- This serves anti_patterns (0.215, third-highest weight).
- This prevents scope creep — the single biggest failure mode in implementation prompts.

**Element D: Sequential dependencies declared.** E2 depends on E1 (optimizer re-init requires model to be in running mode first). This was stated explicitly.
- This serves context (0.199) — the model understands WHY the order matters.

**Element E: Verification command per fix.** Each fix included how to verify it worked.
- This closes the loop — the model doesn't just edit, it confirms.

**Element F: Single commit scope.** "All three fixes go in one commit" — the model knows the transaction boundary.

**What was NOT present (and didn't need to be):**
- No background explanation of the system architecture
- No history of how the bug was discovered
- No exploration phase — the prompt assumed the investigation was done

### Generalizable Megaprompt Template

````markdown
# [Task Name]: [1-line description]

## Fixes (in dependency order)

### Fix 1: [Name]

**File:** `[path/to/file.ext]:[line_range]`
**Problem:** [1-2 sentences — what's wrong]

Current code:
```[lang]
[exact code block currently in file]
```

Fix:
```[lang]
[exact replacement code block]
```

**Do NOT:** [specific anti-patterns for this fix]
**Verify:** `[command to run]` — expect [expected output]

### Fix 2: [Name] (depends on Fix 1)

[same structure]

### Fix N: [Name]

[same structure]

## Commit

All fixes in one commit. Message: "[type]: [description]"

## What NOT to Change

- Do NOT modify [file/module] — [reason]
- Do NOT add [feature/pattern] — [reason]
- Do NOT [common scope creep for this type of change]
````

### Why This Template Works

The template front-loads the three highest GRPO weights:
1. **Specificity** (0.267): File paths, line numbers, exact code blocks — zero ambiguity about WHAT to change
2. **Examples** (0.216): Before/after code IS the example — the model applies a transform, not interprets a description
3. **Anti-patterns** (0.215): Per-fix "Do NOT" + global "What NOT to Change" — double-layer scope protection

The two collapsed weights (success_criteria=0.022, simplify=0.016) are naturally handled:
- Success criteria is embedded in "Verify" lines
- Simplify is implicit — the template IS simple (it's a list of transforms, not a narrative)

---

## 3. Mode-Specific Prompt Templates

### Idea Reactor: Backlog Consumption Prompt

```
Read the last 50 events from your event queue.

For each user_prompt event where the working session chose a conventional approach:
1. Name the approach taken
2. Propose ONE lateral alternative (different algorithm, different architecture, different framing)
3. Rate feasibility (high/medium/low) and surprise factor (expected/novel/wild)

Focus on prompts where the model used >10 tool calls — that's where a smarter approach
would have saved the most work.

Do NOT suggest alternatives for mechanical operations (commit, push, file reads).
Output as a ranked list: highest-impact alternatives first.
```

**Rationale:** Idea Reactor's strategy vector weights creativity + relevance + surprise. This prompt activates all three: lateral alternatives (creativity), anchored to actual events (relevance), with a surprise rating (surprise). The >10 tool call filter targets prompts where conventional approaches were expensive — exactly where alternatives matter most.

### Arch Sentinel: Backlog Consumption Prompt

```
Read the last 100 post_tool events (focus on Edit and Write).

For each code change, check:
1. Module boundary violations — is the edit in the right file for its concern?
2. Import hygiene — any new circular dependencies or cross-layer imports?
3. API consistency — do new functions follow the naming/parameter patterns of adjacent code?
4. Spec conformance — does the change match what the user's prompt asked for, or did scope creep?

Group findings by severity: VIOLATION (breaks architecture) > DRIFT (moving away from patterns) > STYLE (cosmetic inconsistency).

Do NOT flag issues in files that weren't modified — review only what changed.
```

**Rationale:** Arch Sentinel's weights are coherence + separation_of_concerns + dependency_hygiene + api_consistency + spec_conformance. This prompt maps each weight to a specific check. The "only what changed" constraint prevents the mode from doing a full codebase audit when only 3 files were modified.

### Token Economist: Backlog Consumption Prompt

```
Read ALL post_tool events in the queue.

Build a waste report:
1. File re-reads: same file Read more than once in a session (list file, read count, sessions)
2. Search cascades: Grep with no results followed by different Grep with no results followed by eventual Read (count sequences)
3. Agent overhead: Agent tool calls where Grep/Glob/Read would have sufficed (list each)
4. Redundant verification: same Bash command run identically more than once

For each waste pattern, compute estimated token cost:
- Read: ~50 tokens per KB of file
- Bash: ~20 tokens per command + output
- Agent: ~500 tokens base + tool costs within agent

Output: total estimated waste, top 5 waste sources, and for each a specific
recommendation (e.g., "cache X in a variable instead of re-reading").

Do NOT flag intentional re-reads after edits — those are verification, not waste.
```

**Rationale:** Token Economist's weights are read_efficiency + search_efficiency + tool_selection + waste_detection. This prompt directly measures each. The token cost estimation makes the waste tangible — "you wasted ~2,400 tokens re-reading bridge.rs" is more actionable than "you read bridge.rs 3 times." The "intentional re-reads after edits" exclusion prevents false positives.

---

## 4. Prompt Score Analysis: What Produces Code vs Conversation

### The Data

| Category | Prompts | Code changes produced | Conversion rate |
|----------|---------|----------------------|-----------------|
| Megaprompt | 2 | 2 | **100%** |
| Meta/Sentinel (with action) | 6 of 14 | 6 | 43% |
| Cross-terminal paste | 3 | 0 | 0% |
| Delegation | 3 | 0 | 0% |
| Vague action | 10 | 0 | 0% |
| Question | 9 | 0 | 0% |
| Commit/push | 2 | 2 | 100% (mechanical) |

### The Pattern

Prompts that produce code changes share exactly three properties:

1. **Named target**: A file path, endpoint, or function appears in the prompt text
2. **Action verb with object**: "fix X in Y", "add Z to W", "replace A with B" — not "look at", "check", "investigate"
3. **Bounded scope**: Either explicit ("fix ONLY the auth logic") or implicit (the named target is narrow enough)

Prompts missing ANY of these three properties produce conversation, not code.

### Minimum Viable Prompt (MVP) for Code Changes

```
[action verb] [specific thing] in [file path].
```

Examples that would produce code:
- "Add `model.train()` before the generation loop in `python/train_server.py:_generate_proofs`"
- "Rename `state.evaluator` to `state.batch_reward` in `python/train_server.py`"
- "Add `#[serde(default)]` to `GRPOConfig` in `crates/pf-core/src/types.rs`"

Examples that produce conversation:
- "Can we improve the training server?" (no file, no action, no scope)
- "What do you think about the naming?" (question, not action)
- "Take a look at the bridge code" (delegation, no specific action)

The MVP is 10-15 words. The megaprompt is 300-800 lines. The space between them is where Prompt Forge should auto-inject.

---

## 5. Prompt Forge Auto-Inject Rules

### Detection: When to Inject

Inject when a `user_prompt` event matches ALL of:
1. Contains an action verb: `fix|add|remove|rename|replace|implement|wire|update|change|move|extract|delete`
2. Contains a file reference: matches `[a-z_]+\.(py|rs|ts|js|toml|md)` OR contains `/`
3. Does NOT already contain a "Do NOT" / "What NOT to" section (anti-pattern already present)
4. Is shorter than 500 characters (megaprompts don't need injection)

### Injectable Templates

**Inject A: Scope Guard** (always inject when detected)
```
[SENTINEL:PROMPT_FORGE] Scope guard: After making this change, do NOT modify any other code in the file. Do NOT add error handling, comments, or type annotations to unchanged code.
```
Confidence: 0.90
Rationale: anti_patterns weight (0.215) is 3rd highest. Scope creep is the #1 failure mode. This costs 30 tokens and prevents 200+ token corrections.

**Inject B: Verification Prompt** (inject when action is fix/change/replace)
```
[SENTINEL:PROMPT_FORGE] After applying the fix, verify by reading the modified code and confirming the change is correct. If a test command is relevant, run it.
```
Confidence: 0.85
Rationale: success_criteria weight is low (0.022) because the user rarely includes verification. But the E1-E3 analysis shows verification was a key element of zero-correction outcomes. This injects the habit.

**Inject C: Context Anchor** (inject when prompt has action + file but no "current code" or "currently" or "right now")
```
[SENTINEL:PROMPT_FORGE] Read the target file/function first before making changes. Understand the current implementation before modifying it.
```
Confidence: 0.80
Rationale: context weight (0.199) — many action prompts assume the model knows the current state. A 1-line "read first" reminder prevents blind edits.

**Inject D: Anti-Broadcast** (inject when identical prompt detected across 2+ sessions within 30 seconds)
```
[SENTINEL:PROMPT_FORGE] This prompt was sent to multiple modes simultaneously. Consider: what specifically should THIS mode focus on that other modes won't cover?
```
Confidence: 0.75
Rationale: The P16-P19 broadcast pattern (identical prompt to 4 modes) produced 4 overlapping analyses. Injecting mode-awareness pushes toward differentiated output.

### Injection Priority

When multiple injects match, apply in order: A > C > B > D. Maximum 2 injections per prompt (avoid overwhelming the context).

### What NOT to Auto-Inject

- On megaprompts (>500 chars with `##` headers) — they're already structured
- On questions (starts with "how", "what", "can", "is", "does") — not implementation prompts
- On mechanical ops ("commit", "push", "status") — no enhancement needed
- On cross-terminal pastes (contains quoted multi-line output) — needs handoff template, not scope guard

---

## 6. Composite Rule: The Prompt Quality Ladder

Prompts exist on a ladder of increasing effectiveness:

| Level | Structure | Example | Outcome |
|-------|-----------|---------|---------|
| 0 - Vague | No file, no action | "improve the training" | Conversation |
| 1 - Action | Action + file | "Fix the evaluator in train_server.py" | Code change (sometimes wrong) |
| 2 - Scoped | Action + file + constraint | "Fix the evaluator in train_server.py. Do NOT change /generate." | Code change (usually right) |
| 3 - Grounded | Action + file + constraint + current state | "Fix the evaluator. Currently `state.evaluator` is updated before `_grpo_step()`. Move it after." | Code change (right) |
| 4 - Megaprompt | All of above + before/after code + verification | Full spec with code blocks | Code change (first try, zero corrections) |

Prompt Forge's job is to push every prompt at least one level up. Auto-inject A pushes Level 1 to Level 2. Auto-inject C pushes Level 1 to Level 3. The megaprompt template is the blueprint for Level 4.

The GRPO weights confirm this ladder: specificity (file reference = Level 1), anti_patterns (constraint = Level 2), context (current state = Level 3), examples (before/after code = Level 4). The weights are literally the ladder rungs.
