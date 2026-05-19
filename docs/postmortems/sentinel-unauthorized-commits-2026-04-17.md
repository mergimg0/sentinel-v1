# Sprint 11 incident log — 6 unauthorized commits on sprint-11 branch

**Detected:** 2026-04-17, during Phase E setup + execution.
**Resolved:** 2026-04-17, `git reset --mixed 195ccc2` + surgical re-stage.
**Sprint 11 architectural impact:** none. Phases A–D remained green (243
tests) throughout. The 6 foreign commits sat ON TOP of Phase D, not inside it.

---

## What happened

Between 22:49 and 23:02 local time (during Phase E v1 + v2 runs), six
commits appeared on the `sprint-11` branch that the main-terminal
implementer did not author. Commit subjects alternated `hello` /
`xxxxxxxxx...` (literal rows of `x`'s) across two clusters of three
commits each.

Author metadata across all six: `mergimg0
<256672396+mergimg0@users.noreply.github.com>` — the user's identity,
inherited by any process running as the user.

Files staged in the commits:
- `checker/SPRINT_11_ARTIFACTS/affected_tests_empty.jsonl` (3 duplicate
  rows from the Phase C I6 test, `cycle: 7`)
- `checker/_backtester_state/*` (Sprint 5 archival state, untouched since 13 April)
- `checker/_backtester_state_sprint{4,5,5.5}_archive/*` (older archival)
- `checker/_checker_state/error_checker/finding_index.json` (runtime)
- `checker/SPRINT_11_ARTIFACTS/sprint_12_followups.md` (legitimate artifact I had
  just authored but not yet committed — accidentally caught up)

## Diagnostics performed (per AS phase-2c reviewer listen-in)

1. **Repo-local git hooks:** empty. No `post-commit`, `post-checkout`,
   `post-merge`.
2. **`core.hooksPath`:** not redirected (repo or global).
3. **File-watcher processes:** none (no watchman, fswatch, entr, nodemon).
4. **Claude hook settings (repo + global):** all `PostToolUse` /
   `PreToolUse` / `Stop` hooks are HTTP POSTs to the Sentinel daemon on
   `:9100`, or `node` / `uv run` scripts under `~/.claude/hooks/dist/`.
   None of them invoke `git commit`. Verified by:
   - `grep -n "git commit\|git add" /Users/mghome/.claude/hooks/dist/*.mjs`
   - `grep "git commit" ~/.claude/hooks/*.py`
5. **Sentinel daemon event logs** for every project between 22:38 and
   23:15: **zero events**. The PostToolUse hooks that route Bash calls to
   the daemon did NOT fire. Had any Claude Code session made those
   commits, the daemon would have logged `post_tool` events.
6. **User's `~/.zsh_history`:** no `git commit -m "hello"` /
   `"xxxxx..."` entry anywhere in recent history.
7. **This session's `.git/claude/branches/sprint-11/attempts.jsonl`**
   (global post-tool-use tracker that records every Bash tool call this
   Claude session makes): 18 total entries, **zero in the 22:49 / 23:02
   windows**. This session DID NOT make those commits.
8. **Ralph-loop hook:** `stop-hook.sh` feeds prompts back to continue
   iteration, does not call git. Ruled out.
9. **Other Claude sessions attached to sentinel:** six active Claude
   Code sessions have the sentinel repo in scope (PIDs 11810, 16360,
   20864, 18839, 10018, 60754 in addition to this one). Two of them
   (11810, 60754) are Sentinel mode terminals (orange-team,
   arch-sentinel). Their daemon-side event logs for the 22:38–23:15
   window are empty.

## Origin — unidentified

None of the diagnostic paths produced a conclusive attribution. The
commit fingerprint (literal `xxxxx...` and `hello` messages, clustered
at two timestamps 13 min apart, not at every file write) does not match
any known automation pattern. It most resembles keyboard test input into
a `/commit`-like prompt. The user confirmed they did not type those
commits in any terminal.

Possible remaining origins:
- A forgotten / orphaned Claude Code session in a tab or tmux pane not
  visible to current diagnostics.
- A scheduled `cron` or `launchd` job — but none found via `launchctl
  list | grep commit`.
- Another human with access (the user's workstation is single-user as
  far as I can tell; ruled out by operator).

## Resolution

1. `git reset --mixed 195ccc2` — unwinds 6 foreign commits, preserves
   working-tree content.
2. Working-tree inspection:
   - `checker/SPRINT_11_ARTIFACTS/sprint_12_followups.md` — legitimate,
     re-staged via this commit.
   - `checker/SPRINT_11_ARTIFACTS/affected_tests_empty.jsonl` —
     per-run accumulator from the Phase C I6 test; added to
     `.gitignore`, file deleted from working tree.
   - `checker/_backtester_state/` and friends — runtime state,
     gitignored.
   - `logs/` — runtime, gitignored.
3. `.gitignore` updated with the above exclusions.

## Prevention

**Short-term (this commit):**
- Gitignore all checker runtime state dirs.
- Gitignore the accumulating `affected_tests_empty.jsonl` so its
  contents can never enter git again.

**Medium-term (Sprint 12 follow-up `sentinel-infra-followup-1`, filed
outside the checker scope):**
The Sentinel system tolerates N parallel Claude sessions with
`--dangerously-skip-permissions` attached to the same repo, all sharing
the user's git identity. Any one of them can commit and the others
cannot tell who did. For a production-safe Sentinel:
- Have `sentinel-watch` emit a warning when a monitored repo has >1
  Claude session attached.
- Consider tagging commits with the Claude session ID (e.g., via commit
  trailer) so forensic attribution is trivial.

## Branch state after resolution

```
$ git log --oneline sprint-11 | head -12
195ccc2 Sprint 11 Phase D: multi-project scheduler
0ee97ae Sprint 11 Phase C: get_affected_tests coordinator wiring
e3b4af4 Sprint 11 Phase B.5: threshold calibration audit
3290b96 Sprint 11 Phase B.4: falsification 2-hop test + get_affected_tests
d62d50f Sprint 11 Phase B.3: coordinator get_caller_count call-site fix
237eac7 Sprint 11 Phase B.2: repo_index.py graph rewrite
b2b740d Sprint 11 Phase B.1: FunctionNode model + test_sprint_4 migration
4992931 Sprint 11 Phase A: __init__.py substantiveness heuristic
00f16ef Sprint 11 baseline — Sprint 10 green at 208 checker + 865 sentinel tests
5171f04 docs(checker): Sprint 11 spec + arch/review artifacts
ac58b96 feat(checker): Sprint 10 — continuous loop + two-channel /inject
f2af33d feat(checker): Sprint 9 — strengthen proven path, qualified names...
```

Tests remain 243 green.
