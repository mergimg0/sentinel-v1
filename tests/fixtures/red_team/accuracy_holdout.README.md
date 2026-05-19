# Held-out accuracy set for `red_team` calibration

**Path:** `sentinel/tests/fixtures/red_team/accuracy_holdout.jsonl`
**Schema:** one JSON object per line, fields `{claim, ground_truth_verdict, ground_truth_evidence, claim_category, claim_id}`.

## Status

This file is the **Day-0 starter set**, NOT the full 50-claim held-out set required by v2.1 §5.13 / arch-spec §K. The full set must be grown to 50 records before the §13 acceptance criterion can be exercised.

Current count: 15 records.

## R12 conflict disclosure

Per arch-spec §L R12 mitigation: "Held-out set must be authored by labeler distinct from anyone who has read v2.1." The starter records in this file were authored by the implementing engineer (who has read v2.1 in full). Per the implementation brief §11 step 5: "if that's not possible (single-engineer scenario), document the conflict in accuracy_holdout.jsonl's header comment and proceed — operator accepts the R12 risk."

R12 risk is therefore **operator-accepted** for the starter set. When growing to 50 records, the additional 35 SHOULD be authored by an independent labeler if practical.

## Categories

Each record carries `claim_category`:
- `code_existence_positive` — claim that file/function/class exists, ground truth = exists
- `code_existence_negative_fabrication` — claim that something exists, ground truth = does not
- `citation_drift` — claim cites file:line, ground truth = drift (line off, content different)
- `count_check` — numeric claim about codebase, ground truth = different count
- `behavior_verified` — claim about what code does, verifiable by reading
- `behavior_falsified` — claim contradicted by code-reading
- `unfalsifiable` — vague claim with no extractable assertion (expected `NO-EVIDENCE`)

## Ground-truth verdict values

- `VERIFIED` — the claim is true at HEAD
- `FALSIFIED` — the claim is false at HEAD
- `NO-EVIDENCE` — claim is too vague to extract or evidence is unreachable; gate should refuse

## Schema migration

Calibration computes `holdout_set_hash = sha256(file bytes)` so any change to this file invalidates the previous calibration. Re-run `python3 -m red_team_calibration --run` after changes. Per arch-spec §G.5.

## How to grow

To add records:
1. Pick a `claim_category` (balance the distribution per below).
2. Construct a claim that's verifiable against THIS codebase (`/Users/mghome/.claude/sentinel/`).
3. Verify the ground truth by reading actual code; record `ground_truth_evidence` as `{file, line, snippet}` for VERIFIED/FALSIFIED, or `null` for NO-EVIDENCE.
4. Append to `accuracy_holdout.jsonl`. Recompute hash. Re-run calibration.

Target final distribution (50 records):
- code_existence_positive: 8
- code_existence_negative_fabrication: 8
- citation_drift: 10
- count_check: 6
- behavior_verified: 6
- behavior_falsified: 6
- unfalsifiable: 6
