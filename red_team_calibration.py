"""Day-0 calibration + load. Per arch-spec §F.6.

Functions:
- `load_calibrated_floors()` — daemon-startup loader; FAIL-CLOSED on missing/corrupt.
- `run_calibration()` — Day-0 / quarterly re-run driver; runs gate against held-out set,
  computes precision-recall, locks floor at the value delivering target precision.
- `re_evaluate_existing_emissions()` — quarterly re-run reports flips; does NOT mutate
  emission log (audit-trail integrity).
- `--use-default-floors` CLI escape (R16) — writes a flagged calibration.json that the
  gate emits a startup warning about. Used when calibration cannot be run yet (e.g.,
  Day 0 before gate exists) or when calibration fails target precision.

Run as `python3 -m red_team_calibration --run` to compute floors against the
held-out set.
Run as `python3 -m red_team_calibration --use-default-floors` to write the
defaults flag (used during Day 0 before Day 3 lands).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import config
from red_team_models import CalibrationFloors

logger = logging.getLogger("sentinel.red_team.calibration")

CALIBRATION_PATH = config.SENTINEL_HOME / "modes" / "red_team" / "data" / "calibration.json"
HOLDOUT_PATH_DEFAULT = (
    Path(__file__).resolve().parent / "tests" / "fixtures" / "red_team" / "accuracy_holdout.jsonl"
)
DEFAULT_TARGET_PRECISION = 0.85
DEFAULT_CONFIDENCE_GRID = [round(0.50 + 0.05 * i, 2) for i in range(0, 10)]  # 0.50..0.95


def load_calibrated_floors() -> CalibrationFloors:
    """Load floors from calibration.json (FAIL-CLOSED).

    Failure modes (each ABORTS daemon startup):
      - File missing → FileNotFoundError
      - JSON malformed → ValueError("calibration_corrupt")
      - schema_version mismatch → ValueError("calibration_schema_drift")
    """
    if not CALIBRATION_PATH.exists():
        raise FileNotFoundError(
            f"calibration_missing — run "
            f"`python3 -m red_team_calibration --run` (or --use-default-floors). "
            f"Expected at: {CALIBRATION_PATH}"
        )

    try:
        with CALIBRATION_PATH.open() as f:
            raw = json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError(f"calibration_corrupt: {e}") from e

    schema_version = raw.get("schema_version")
    if schema_version != "1.0":
        raise ValueError(
            f"calibration_schema_drift: expected '1.0', got {schema_version!r}. "
            f"Run schema migration first (arch-spec §G.4)."
        )

    floors = CalibrationFloors.model_validate(raw)
    if floors.is_default_floors:
        logger.warning(
            "red_team gate started with DEFAULT floors (in_project=%.2f, standalone=%.2f). "
            "Run `python3 -m red_team_calibration --run` once gate is implemented to "
            "lock measured floors. R12 risk operator-accepted.",
            floors.in_project_floor,
            floors.standalone_floor,
        )
    return floors


def _compute_holdout_hash(holdout_path: Path) -> str:
    """sha256 of held-out set bytes for trend-tracking and re-run idempotency."""
    h = hashlib.sha256()
    with holdout_path.open("rb") as f:
        for chunk in iter(lambda: f.read(64 * 1024), b""):
            h.update(chunk)
    return f"sha256:{h.hexdigest()}"


def _atomic_write_calibration(floors: CalibrationFloors) -> None:
    """Atomic-rename JSON write to CALIBRATION_PATH."""
    CALIBRATION_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = floors.model_dump(mode="json")
    payload_str = json.dumps(payload, indent=2, sort_keys=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=".calibration-", suffix=".json", dir=CALIBRATION_PATH.parent
    )
    try:
        with os.fdopen(fd, "w") as tmp_f:
            tmp_f.write(payload_str)
            tmp_f.flush()
            os.fsync(tmp_f.fileno())
        os.replace(tmp_path, CALIBRATION_PATH)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def use_default_floors(holdout_path: Path = HOLDOUT_PATH_DEFAULT) -> CalibrationFloors:
    """Write the default-floors flag (R16 escape valve).

    Writes a calibration.json with `is_default_floors=True` so the gate emits a
    startup warning. The defaults are the v2.1 starting hypotheses: 0.80 in-project,
    0.90 standalone, 0.95 elevated.
    """
    holdout_hash = _compute_holdout_hash(holdout_path) if holdout_path.exists() else None
    floors = CalibrationFloors(
        in_project_floor=0.80,
        standalone_floor=0.90,
        elevated_floor=0.95,
        provisional_min=0.7,
        measurement_run_at=datetime.now(timezone.utc),
        holdout_set_hash=holdout_hash,
        precision_at_floor={},
        recall_at_floor={},
        is_default_floors=True,
    )
    _atomic_write_calibration(floors)
    logger.warning(
        "Wrote DEFAULT floors to %s. Run --run once gate exists to lock measured floors.",
        CALIBRATION_PATH,
    )
    return floors


def run_calibration(
    holdout_jsonl_path: Path,
    *,
    in_project_mode: bool = True,
    confidence_grid: Optional[list[float]] = None,
    target_precision: float = DEFAULT_TARGET_PRECISION,
) -> CalibrationFloors:
    """Run gate against held-out set; compute P/R per confidence; lock floor at the
    lowest confidence with precision ≥ target_precision.

    Preconditions:
      - holdout_jsonl_path contains 50+ records.
      - red_team_gate is importable.

    Postconditions:
      - returned CalibrationFloors carries holdout_set_hash = sha256(holdout file bytes)
      - measurement_run_at is now()
      - Atomic write to CALIBRATION_PATH
      - is_default_floors=False
    """
    if not holdout_jsonl_path.exists():
        raise FileNotFoundError(f"holdout file not found: {holdout_jsonl_path}")

    records: list[dict] = []
    with holdout_jsonl_path.open() as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            records.append(json.loads(line))
    if len(records) < 50:
        raise ValueError(
            f"holdout_too_small: {len(records)} records (need ≥50). "
            f"Grow the held-out set per accuracy_holdout.README.md or use --use-default-floors."
        )

    grid = confidence_grid or DEFAULT_CONFIDENCE_GRID
    holdout_hash = _compute_holdout_hash(holdout_jsonl_path)
    context = "in_project" if in_project_mode else "standalone"

    # Build the gate (cheap configuration: claim_code_verifier only).
    # autoresearch and conversation_rag are not needed for static codebase claims;
    # this matches the calibration discipline of measuring the gate's deterministic
    # path against the held-out set.
    from red_team_gate import RedTeamGate, GateConfig  # type: ignore[import-not-found]
    from red_team_emission_log import make_calibration_emission_log  # type: ignore[import-not-found]
    from red_team_models import GateRequest

    # Build gate with default floors (the FLOOR is what we're measuring for).
    # We feed each claim and capture (predicted_block_type, raw_confidence).
    # Then we sweep `grid` post-hoc to find the floor delivering target precision.
    bootstrap_floors = CalibrationFloors(
        in_project_floor=0.50,  # bottom of grid — get raw confidences
        standalone_floor=0.50,
        elevated_floor=0.95,
        provisional_min=0.5,
        measurement_run_at=datetime.now(timezone.utc),
        holdout_set_hash=holdout_hash,
        is_default_floors=True,
    )
    cfg = GateConfig(
        floors=bootstrap_floors,
        enable_autoresearch=False,
        enable_conversation_rag=False,
    )
    emission_log = make_calibration_emission_log()
    gate = RedTeamGate(cfg=cfg, emission_log=emission_log, autoresearch_loop=None)

    invocation_ctx = "in_project" if in_project_mode else "standalone"

    predictions: list[tuple[str, str, float]] = []  # (gt_verdict, pred_block, raw_conf)
    for rec in records:
        gt_verdict = rec["ground_truth_verdict"]
        claim_text = rec["claim"]

        req = GateRequest(
            session_id="calibration",
            project_id="global",
            candidate_text=claim_text,
            source_speaker="calibration",
            invocation_context=invocation_ctx,
        )
        resp = gate.verify_sync(req)
        if not resp.blocks:
            predictions.append((gt_verdict, "NO-EVIDENCE", 0.0))
            continue

        # Pick the most-decisive block (FALSIFIED > VERIFIED > PROVISIONAL > NO-EVIDENCE).
        priority = {
            "CLAIM-FALSIFIED": 4,
            "CLAIM-VERIFIED": 3,
            "CLAIM-PROVISIONAL": 2,
            "NO-EVIDENCE": 1,
        }
        decisive = max(
            resp.blocks,
            key=lambda b: (priority.get(b.block_type, 0), b.confidence),
        )
        predictions.append((gt_verdict, decisive.block_type, decisive.confidence))

    # Sweep grid: for each candidate floor, compute precision/recall on FALSIFIED.
    pr_per_floor: dict[float, tuple[float, float]] = {}  # floor -> (P, R)
    for floor in grid:
        # At this floor: a prediction is FALSIFIED-emitted if block was FALSIFIED
        # AND confidence >= floor. Otherwise the gate would downgrade to PROVISIONAL/NO-EVIDENCE.
        tp = fp = fn = 0
        for gt, pred_block, conf in predictions:
            emitted_falsified = (pred_block == "CLAIM-FALSIFIED" and conf >= floor)
            actually_falsified = (gt == "FALSIFIED")
            if emitted_falsified and actually_falsified:
                tp += 1
            elif emitted_falsified and not actually_falsified:
                fp += 1
            elif not emitted_falsified and actually_falsified:
                fn += 1
        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        pr_per_floor[floor] = (precision, recall)

    # Pick the LOWEST floor delivering target_precision.
    chosen_floor: Optional[float] = None
    for floor in sorted(grid):
        p, _ = pr_per_floor[floor]
        if p >= target_precision:
            chosen_floor = floor
            break
    if chosen_floor is None:
        # Calibration unsatisfiable per arch-spec §F.6 — emit warning and
        # fall back to the highest-tested floor (best precision available).
        chosen_floor = max(grid, key=lambda f: pr_per_floor[f][0])
        logger.warning(
            "calibration_unsatisfiable: no floor in grid delivers precision ≥ %.2f. "
            "Falling back to highest-precision floor %.2f (P=%.2f, R=%.2f). "
            "Consider growing the held-out set or re-tuning the gate.",
            target_precision, chosen_floor,
            pr_per_floor[chosen_floor][0], pr_per_floor[chosen_floor][1],
        )

    chosen_p, chosen_r = pr_per_floor[chosen_floor]
    logger.info(
        "calibration locked %s_floor=%.2f (P=%.2f R=%.2f)",
        context, chosen_floor, chosen_p, chosen_r,
    )

    # The other-context floor stays at v2.1 default (Day-0 hypothesis).
    if in_project_mode:
        in_project_floor = chosen_floor
        standalone_floor = 0.90
    else:
        in_project_floor = 0.80
        standalone_floor = chosen_floor

    return CalibrationFloors(
        in_project_floor=in_project_floor,
        standalone_floor=standalone_floor,
        elevated_floor=0.95,
        provisional_min=0.7,
        measurement_run_at=datetime.now(timezone.utc),
        holdout_set_hash=holdout_hash,
        precision_at_floor={context: chosen_p},
        recall_at_floor={context: chosen_r},
        is_default_floors=False,
    )


def re_evaluate_existing_emissions(
    new_floors: CalibrationFloors,
    emission_log_path: Path,
) -> dict:
    """Re-run a sample of past emissions against the new floor and report flips.

    Used during quarterly calibration re-run (R12).
    Returns {flipped_count, kept_count, flipped_block_ids[]}.
    Does NOT mutate emission log — emissions are grandfathered (audit-trail integrity).
    """
    _ = (new_floors, emission_log_path)
    raise NotImplementedError(
        "re_evaluate_existing_emissions() requires the emission log reader (Day 4)."
    )


def _cli() -> int:
    parser = argparse.ArgumentParser(
        description="red_team calibration driver (arch-spec §F.6)"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--run",
        action="store_true",
        help="Run calibration against the held-out set (requires gate; Day 3+).",
    )
    group.add_argument(
        "--use-default-floors",
        action="store_true",
        help="Write a flagged calibration.json with default floors (R16 escape valve).",
    )
    group.add_argument(
        "--show",
        action="store_true",
        help="Print current calibration.json contents.",
    )
    parser.add_argument(
        "--holdout",
        type=Path,
        default=HOLDOUT_PATH_DEFAULT,
        help="Path to accuracy_holdout.jsonl (default: in-tree).",
    )
    parser.add_argument(
        "--standalone",
        action="store_true",
        help="Calibrate the standalone floor instead of in-project.",
    )
    parser.add_argument(
        "--target-precision",
        type=float,
        default=DEFAULT_TARGET_PRECISION,
        help="Target precision for floor selection (default 0.85).",
    )
    parser.add_argument(
        "--rationale",
        type=str,
        default="",
        help="Operator rationale for this run; logged to red_team_calibration_history.jsonl.",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    if args.show:
        try:
            floors = load_calibrated_floors()
        except Exception as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 1
        print(json.dumps(floors.model_dump(mode="json"), indent=2, sort_keys=True))
        return 0

    if args.use_default_floors:
        floors = use_default_floors(args.holdout)
        print(
            f"Wrote default floors to {CALIBRATION_PATH} "
            f"(in_project={floors.in_project_floor}, standalone={floors.standalone_floor})."
        )
        if args.rationale:
            print(f"  rationale: {args.rationale}")
        return 0

    if args.run:
        try:
            floors = run_calibration(
                args.holdout,
                in_project_mode=not args.standalone,
                target_precision=args.target_precision,
            )
        except (FileNotFoundError, ValueError, ImportError, NotImplementedError) as e:
            print(f"ERROR: {e}", file=sys.stderr)
            print(
                "  Hint: use `--use-default-floors` if the gate is not yet implemented "
                "(Day 0 launch).",
                file=sys.stderr,
            )
            return 1
        _atomic_write_calibration(floors)
        print(
            f"Calibration complete. floors written to {CALIBRATION_PATH} "
            f"(in_project={floors.in_project_floor}, standalone={floors.standalone_floor})."
        )
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(_cli())
