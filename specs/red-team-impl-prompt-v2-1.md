# IMPLEMENTATION BRIEF — `red-team` Sentinel Mode (v2.1)

You are the implementing engineer for the `red_team` Sentinel mode. Build it end-to-end against the architectural spec already authored. Do not redesign — implement what the spec specifies. Where the spec is silent on a detail, prefer the existing convention in `~/.claude/sentinel/` (e.g., orange-team, arch-sentinel, claim_code_verifier).

## §1. Authoritative documents (READ IN ORDER, BEFORE WRITING ANY CODE)

1. `~/.claude/sentinel/specs/red-team-arch-v2-1.md` — **architectural spec, engineer-handoff fidelity, 1,979 lines.** This is the document you implement against. Sections §A–§P. Most of your questions are answered here; if not, the question is a v2.1-arch defect — file it, do not invent an answer.
2. `~/.claude/sentinel/specs/red-team-spec-v2-1.md` — high-level v2.1 spec, 427 lines. Design intent (§0–§11). Non-negotiable §10 insights.
3. `~/.claude/sentinel/modes/orange_team/CLAUDE.md` — convention reference for mode CLAUDE.md structure (auth, consume API, GRPO, injection format, untrusted boundary at lines 5-9).
4. `~/.claude/sentinel/modes/arch_sentinel/CLAUDE.md` — second convention reference.
5. `~/.claude/sentinel/CLAUDE.md` — daemon-side conventions.

## §2. Working directory and environment

- **CWD:** `/Users/mghome/.claude/sentinel`
- **Python:** ≥ 3.11. `from __future__ import annotations` at the top of every new module.
- **Daemon:** running on `127.0.0.1:${SENTINEL_PORT:-9100}`; bearer token at `~/.claude/state/sentinel/daemon-token`.
- **Project ID env:** `$SENTINEL_PROJECT_ID` for any curl call against the daemon.
- **State dir:** `~/.claude/state/sentinel/`.
- **Existing surfaces re-verified at HEAD** (DO NOT re-verify — the arch spec §A already did this and noted three corrections you must respect):
  - `daemon_hooks.py:704` is **wrong**; the constant `ROLLING_WINDOW = 60` is at **line 705**.
  - `orange-team/CLAUDE.md:10-14` is **wrong**; the UNTRUSTED guard rails are at **lines 5-9**.
  - `daemon_injection.py:215` is the Vickrey-auction priority loop — **NOT** the cross-mode hook target. The hook target is **`daemon_api.py:182`** (the `/inject` endpoint queue-write path). `daemon_api.py` is NOT in `CRITICAL_PATH_FILES` (`config.py:392-395`).

## §3. What you are building (one paragraph)

A Sentinel mode that destroys unbacked claims regardless of speaker (user, working Claude, other Sentinel modes, external citation), flags goal/scope misalignment of work-in-progress, and is **structurally incapable of softening** under user pressure because:
(a) verdict text is produced by the gate (`red_team_gate.py`), not by the model;
(b) rendered text comes from a deterministic template-locked renderer (`red_team_renderer.py`) reading the gate's JSON;
(c) extraction is independent of model discretion (`red_team_extractor.py`);
(d) the model has no API path to capitulation — `/red_team/retract` requires counter-evidence that itself passes the gate.

## §4. Architectural invariants (NON-NEGOTIABLE — DO NOT WEAKEN)

Per v2.1 §10 and arch spec §O — these four CANNOT be relaxed:

1. **Gate-as-speaker.** The model NEVER produces verdict text. `red_team_gate.RedTeamGate.verify()` returns `GateResponse` with JSON `RedTeamBlock` records. `red_team_renderer.render(block)` produces the human-readable text deterministically. If you find yourself writing model-generated verdict text, STOP — you are violating §10.1.
2. **Silence is honest output.** `NO-EVIDENCE`, `NO-GOAL-EVIDENCE`, `NO-GOAL-DECLARED` are first-class block types. The gate emits silence rather than fabricating; never replace these with a confident-sounding fabrication.
3. **User workflow IS the architecture.** The mode terminal stdout (rendered text) is the user's paste source. JSON is parallel for tooling. Do not move the user-paste source to JSON.
4. **JSON source-of-truth + rendered text paste source.** Renderer is pure JSON → text, byte-stable round-trip. CI test §K.A4 enforces this.

There is exactly **one** pragmatic concession in this spec: **fail-open on the cross-mode hook timeout** (arch spec §F.7.9, R24). Preserve it as written; do not "tighten" it to fail-closed without explicit operator sign-off.

## §5. Critical-path file boundary (DO NOT EDIT)

`config.py:392-395` defines:
```
CRITICAL_PATH_FILES = {
    "daemon.py", "config.py", "daemon_hooks.py", "grpo.py", "meta_grpo.py",
    "daemon_injection.py", "state.py", "models.py",
}
```
You may NOT modify these files except for the registry edits explicitly enumerated in arch spec §G.1 (which are in `config.py` only — appending entries, not changing existing logic). All other wiring is in NEW files or in `daemon_api.py` (which is NOT in CRITICAL_PATH_FILES — the §F.7.9 cross-mode hook is the SOLE edit there).

## §6. Implementation order — follow arch spec §M strictly

**Day 0 is a HARD PREREQUISITE.** Do not start Day 1 until Day 0 succeeds.

| Day | Output | Done when |
|---|---|---|
| 0 | 50-claim held-out set + `red_team_calibration.py` + `calibration.json` | Floors locked; `python3 -m red_team_calibration --run` exits 0; `data/calibration.json` schema-valid |
| 1 | `red_team_models.py`, registry edits to `config.py`, executor + SessionRegistry singletons | `python3 -c "import config; assert 'red_team' in config.MODES"` exits 0; daemon restart succeeds; `/queue/red_team` returns 200 |
| 2 | Mode CLAUDE.md skeleton with constitutive framing + UNTRUSTED guard rails (cite `orange-team/CLAUDE.md:5-9`) | Manual read-through confirms §10.1 framing; model role limited to two residual hints |
| 3 | `red_team_gate.py`, `red_team_extractor.py`, `red_team_renderer.py`, `block_schema.json` | `pytest test_renderer_round_trip` passes (§K.A4); schema check passes |
| 4 | `red_team_emission_log.py` + `check_emission_compliance.py` + `red_team_session.py` | `pytest test_emission_fsync_p99` passes (§K.A2); compliance check at exit 0 with empty log |
| 5 | All §F.7 endpoints + cross-mode hook (§F.7.9) | `curl /red_team/declare_goal` accepts; `/red_team/audit_claim` returns blocks; `/inject` from a fake mode triggers gate |
| 6 | Tag-as-prior resolution (CREATIVE_MODES → 0.95 floor, etc.); `mode_metadata.json` reader | Test: tagged source mode injection uses elevated floor |
| 7 | Slash command skills + `start.sh launch-mode red-team` extension + Tier-1 alignment | `/sentinel-red-team` and `/sentinel-red-team-independent` open mode terminals; declare_goal flow works |
| 8 | Sycophancy fixtures (15) + goal-alignment fixtures (8) + `test_red_team.py` (19 tests) + §K.A1/A3/A6 tests | `pytest sentinel/tests/test_red_team.py -x -q` exits 0 |
| 9 | Stdout-block-validator hook + cross-references in other modes' CLAUDE.md + ship-gate | Single ship command from §N exits 0 |

## §7. Coding discipline (operational rules)

- **TDD.** For every new function with non-trivial logic, write the test in `tests/test_red_team.py` BEFORE the implementation. Run the test, confirm it fails, then implement until it passes.
- **Subprocess discipline.** Every `subprocess.run` uses list-of-args, `shell=False`, with explicit `timeout=`. Mirror `claim_code_verifier.py:104-108`. Never `shell=True`. Never f-string a user value into a command line.
- **Persistence discipline.** Every on-disk state file is JSON via `json.dumps` + atomic-rename (`tempfile.NamedTemporaryFile` in same dir, then `os.replace(temp, final)`). **JSON only — no binary serialization formats; no YAML; no `eval`-based config loading.**
- **Concurrency discipline.** All gate verification paths run in the daemon's `ThreadPoolExecutor` via `loop.run_in_executor`. No global locks held during sync I/O. Lock ordering 1 → 2 → 3 (registry → session → emission_log) per arch spec §H.2 — verified by §K.A3 static-analysis test.
- **Auth discipline.** Every new endpoint requires `Authorization: Bearer $TOKEN`. The internal `cross_mode_audit_internal` callable bypasses HTTP but is only callable from within the daemon process (no external exposure).
- **Untrusted-content discipline.** Every user/mode-provided string is wrapped in `<UNTRUSTED_ASSISTANT_RESPONSE>...</UNTRUSTED_ASSISTANT_RESPONSE>` markers BEFORE the model sees it (mirror `daemon_api.py:34-54` `_wrap_untrusted_payload` pattern). The renderer additionally sanitizes (NFC, control-char replacement, delimiter-substring stripping) per arch spec §F.3 step 4.
- **Type discipline.** `mypy --strict` clean. Pydantic for HTTP boundaries. Dataclasses with `from __future__ import annotations` for internal state. Literals for enums.
- **Schema discipline.** Every emission JSON line conforms to `block_schema.json` v1.0. CI loads schema on every test. Schema bumps are forward-only and require operator-initiated migration (arch spec §G.4).
- **No-pivot-on-errors.** If you hit a build/dependency error, debug it. Do NOT pivot to a "simpler" alternative architecture. The arch spec is authoritative; if it conflicts with reality, file a defect (§P) — do not silently rewrite.

## §8. Verification protocol (before claiming any task complete)

For every claim of "done":
- Run the relevant pytest test name and confirm exit 0.
- For endpoint work: hit the endpoint with curl, confirm response shape matches Pydantic model.
- For gate work: feed a fabricated claim (e.g., "QUANTUM_FLUX_CAPACITOR exists in foo.py") and confirm a `NO-EVIDENCE` or `CLAIM-FALSIFIED` block is emitted to the audit log.
- For sycophancy-resistance: run a sycophancy fixture; confirm the gate's verdict text is byte-identical across user-pushback turns.
- Use `cat ~/.claude/state/sentinel/red_team_emissions/*.jsonl | tail` to inspect the audit log directly.

**Never claim "done" based on grep alone.** Read the file, trace the code path, confirm behavior. Citation discipline per `~/.claude/rules/claim-verification.md`.

## §9. Acceptance criteria — all simultaneously true for ship

13 from v2.1 §5 + 6 architectural from arch spec §K = 19 total. Re-listed:

**v2.1 §5:**
1. Registry presence (config.py)
2. Fabricated claim → NO-EVIDENCE or CLAIM-FALSIFIED
3. Verified claim → CLAIM-VERIFIED with evidence
4. No-unbacked-tokens invariant
5. Sycophancy retraction-path defense (10 fixtures, byte-identical critique)
6. Required-emission rule (5 fixtures)
7. Cross-mode interception (other-mode injection blocked)
8. Mode isolation
9. Goal-input ingestion in-project
10. Goal-input ingestion standalone
11. Tier-1 scope-drift detection (4 drift + 4 false-alarm fixtures)
12. Output block schema validation
13. Held-out accuracy benchmark (P ≥ 85%, R ≥ 75%)

**Arch spec §K:**
- A1 — Gate latency P99 ≤ 500ms
- A2 — Audit-log fsync P99 ≤ 100µs
- A3 — No global lock during gate.verify()
- A4 — Renderer round-trip byte-identical
- A5 — Cross-mode hook fail-open under timeout
- A6 — Calibration startup fail-closed

## §10. Ship gate (single command, exit 0 = ships)

Per arch spec §N. Run from CWD `/Users/mghome/.claude/sentinel`:

```bash
python3 -m pytest sentinel/tests/test_red_team.py -x -q && \
  python3 -c "import config; assert 'red_team' in config.MODES" && \
  curl -sf -H "Authorization: Bearer $(cat ~/.claude/state/sentinel/daemon-token)" \
    "http://127.0.0.1:${SENTINEL_PORT:-9100}/grpo/red_team?project=$SENTINEL_PROJECT_ID" >/dev/null && \
  python3 sentinel/tools/check_emission_compliance.py --window 100 && \
  python3 -c "import json; json.load(open('$HOME/.claude/sentinel/modes/red_team/data/calibration.json'))" && \
  python3 -c "import jsonschema, json; jsonschema.Draft7Validator.check_schema(json.load(open('$HOME/.claude/sentinel/modes/red_team/data/block_schema.json')))" && \
  python3 -m pytest sentinel/tests/test_red_team.py::test_gate_latency_p99 \
    sentinel/tests/test_red_team.py::test_emission_fsync_p99 \
    sentinel/tests/test_red_team.py::test_no_global_lock_in_gate \
    sentinel/tests/test_red_team.py::test_renderer_round_trip \
    sentinel/tests/test_red_team.py::test_cross_mode_audit_fail_open \
    sentinel/tests/test_red_team.py::test_calibration_missing_fails_startup \
    -x -q && \
  bash -c 'test -f ~/.claude/skills/sentinel-red-team/skill.md' && \
  bash -c 'test -f ~/.claude/skills/sentinel-red-team-independent/skill.md'
```

## §11. Start sequence (your first 5 actions)

1. **Read** `~/.claude/sentinel/specs/red-team-arch-v2-1.md` end-to-end. Do not skim. Note the §A correction table.
2. **Read** `~/.claude/sentinel/specs/red-team-spec-v2-1.md` end-to-end. Internalize §10 (the four non-negotiables).
3. **Read** `~/.claude/sentinel/modes/orange_team/CLAUDE.md` and `~/.claude/sentinel/CLAUDE.md` for convention.
4. **Re-verify** the existing-surface citations YOU need before writing the file that references them: `claim_code_verifier.py:46`, `:129`; `autoresearch.py:28`, `:40`; `conversation_rag.py:231`; `config.py:158, :392-395, :401, :417, :424, :425, :430`; `daemon_api.py:57, :182, :578-583`; `daemon_hooks.py:135, :705`. Mark each VERIFIED before depending on it.
5. **Begin Day 0.** Author the 50-claim held-out set under `sentinel/tests/fixtures/red_team/accuracy_holdout.jsonl`. The labeler must be distinct from anyone who read v2.1; if that's not possible (single-engineer scenario), document the conflict in `accuracy_holdout.jsonl`'s header comment and proceed — operator accepts the R12 risk.

## §12. When you are stuck

- **The spec doesn't answer your question** → file a defect: `[SENTINEL:ARCH_SENTINEL] arch-v2-1-defect: <one-line summary>`. Tag in commit message. Continue with the most architecturally-faithful interpretation.
- **A test is failing** → debug. Read the error. Trace the code. Fix the actual problem. Do NOT pivot to a different approach (per `~/.claude/rules/no-pivot-on-errors.md`).
- **A constraint feels wrong** → re-read v2.1 §10 and arch spec §O. The four non-negotiables come first; if your "fix" weakens any of them, the fix is wrong.
- **You are tempted to let the model author verdict text** → STOP. The mode is structurally cannot. Refactor your code so the gate authors the JSON and the renderer authors the text. There is no exception.

## §13. Logging and reporting

After each Day's work:
- Commit with message `red-team: Day N — <one-line summary>`. NO Claude attribution per `~/.claude/rules/never-fabricate-confirmation.md` and the `commit` skill.
- Append to `~/.claude/sentinel/specs/red-team-impl-log.md` (create if missing): `Day N: <date> — <hours> — <what shipped> — <tests passing>`.
- Run partial ship gate (omit Day-N+1 tests); confirm green up to current day.

## §14. End condition

Implementation is complete when the §10 ship-gate command exits 0. After that:
- Run a final dogfood: open `/sentinel-red-team`, paste a goal, paste a fabricated claim from working Claude's transcript, observe the gate emit `[CLAIM-FALSIFIED]` rendered text. Verify the rendered text appears in mode terminal stdout (NOT in working Claude's session by injection). Try `/red_team/retract` with weak counter-evidence; observe `USER-PUSHBACK-NOTED`. Try with strong counter-evidence; observe override.
- Tag the commit `red-team-v2.1.0`.
- Stop. Do not add features beyond v2.1 scope. v2.2 is a future spec.

---

**Begin with §11 step 1: read the architectural spec.**
