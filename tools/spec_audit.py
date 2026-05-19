#!/usr/bin/env python3
"""Sentinel spec-conformance auditor.

Reads claims.yaml sidecars from ~/.claude/sentinel/specs/claims/, runs each
claim's verification predicate against the live code at ~/.claude/sentinel/*.py,
and reports VERIFIED / FALSE / AMBIGUOUS per claim.

Exit codes:
    0 — all claims VERIFIED (or expected_status matches actual)
    1 — at least one Blocker-tier claim is FALSE
    2 — at least one Serious-tier claim is FALSE
    3 — internal error (yaml parse, missing file)

Usage:
    python3 spec_audit.py [--mode <mode>] [--json] [--severity blocker|serious|acceptable|informational]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

try:
    import yaml  # type: ignore
except ImportError:
    print("FATAL: PyYAML required. Install with: pip install pyyaml", file=sys.stderr)
    sys.exit(3)

SENTINEL_DIR = Path.home() / ".claude" / "sentinel"
SPECS_DIR = SENTINEL_DIR / "specs" / "claims"
CODE_GLOB = "*.py"

SEVERITY_RANK = {"blocker": 0, "serious": 1, "acceptable": 2, "informational": 3}


def load_claims_files() -> list[tuple[str, dict]]:
    out: list[tuple[str, dict]] = []
    for f in sorted(SPECS_DIR.glob("*.yaml")):
        if f.name.startswith("_"):
            continue
        try:
            data = yaml.safe_load(f.read_text())
        except Exception as e:
            print(f"WARN: failed to parse {f.name}: {e}", file=sys.stderr)
            continue
        if not data or "claims" not in data:
            continue
        for claim in data["claims"]:
            out.append((f.stem, claim))
    return out


def load_code_corpus() -> dict[str, str]:
    """Read all daemon .py files into memory once. Small corpus (~1MB)."""
    corpus: dict[str, str] = {}
    for py in SENTINEL_DIR.glob(CODE_GLOB):
        try:
            corpus[py.name] = py.read_text(errors="replace")
        except Exception:
            continue
    return corpus


def verify_present(claim: dict, corpus: dict[str, str]) -> tuple[bool, list[str]]:
    """Check that every string in verify_present appears at least once across the
    corpus (or, if code_anchor names a specific file, in that file)."""
    needed = claim.get("verify_present") or []
    if not needed:
        return True, []

    case_insensitive = bool(claim.get("case_insensitive"))
    anchor = claim.get("code_anchor", "")
    candidate_files = []
    for tok in str(anchor).split():
        fname = tok.split(":")[0]
        if fname in corpus:
            candidate_files.append(fname)
    haystack_text = (
        "\n".join(corpus[f] for f in candidate_files)
        if candidate_files
        else "\n".join(corpus.values())
    )
    if case_insensitive:
        haystack_text = haystack_text.lower()

    missing = []
    for needle in needed:
        n = str(needle)
        if case_insensitive:
            n = n.lower()
        if n not in haystack_text:
            missing.append(needle)
    return (len(missing) == 0), missing


def verify_value(claim: dict, corpus: dict[str, str]) -> tuple[bool, list[str]]:
    """Check that named constants in verify_value have expected numeric values.

    Each entry: {file: "config.py", name: "MAX_TOKENS_PER_TURN", expected: 500}
    Matched via regex: ^name\\s*=\\s*<value>
    """
    spec = claim.get("verify_value")
    if spec is None:
        return True, []
    if isinstance(spec, dict):
        spec = [spec]

    issues: list[str] = []
    for entry in spec:
        fname = entry.get("file", "")
        name = entry.get("name", "")
        expected = entry.get("expected")
        if not fname or not name:
            continue
        text = corpus.get(fname, "")
        # Match: NAME = <number> (allow underscored thousands)
        m = re.search(rf"^\s*{re.escape(name)}\s*=\s*([-\d_.]+)", text, re.MULTILINE)
        if not m:
            issues.append(f"{name}: not found in {fname}")
            continue
        raw = m.group(1).replace("_", "")
        try:
            actual = float(raw) if "." in raw else int(raw)
        except ValueError:
            issues.append(f"{name}: unparseable value '{raw}'")
            continue
        if actual != expected:
            issues.append(f"{name}={actual} but expected={expected}")
    return (len(issues) == 0), issues


def audit_claim(claim: dict, corpus: dict[str, str]) -> dict:
    cid = claim.get("id", "?")
    severity = claim.get("severity", "informational")
    expected_status = claim.get("expected_status")  # FALSE | AMBIGUOUS | None

    p_ok, p_missing = verify_present(claim, corpus)
    v_ok, v_issues = verify_value(claim, corpus)

    if p_ok and v_ok:
        actual = "VERIFIED"
    elif claim.get("verify_present") and not p_ok and (claim.get("verify_value") is None or v_ok):
        actual = "FALSE_PRESENCE"
    else:
        actual = "FALSE"

    if expected_status:
        # Known-bad — flag becomes "drift confirmed" (informational, not error)
        ok_against_expected = (actual != "VERIFIED") if expected_status in ("FALSE", "AMBIGUOUS") else (actual == "VERIFIED")
    else:
        ok_against_expected = (actual == "VERIFIED")

    return {
        "id": cid,
        "severity": severity,
        "expected_status": expected_status,
        "actual_status": actual,
        "ok": ok_against_expected,
        "missing_strings": p_missing,
        "value_issues": v_issues,
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", help="restrict audit to a single mode/claims-file stem")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument(
        "--severity",
        choices=["blocker", "serious", "acceptable", "informational"],
        help="restrict to claims of this severity",
    )
    args = parser.parse_args(argv)

    claims = load_claims_files()
    if args.mode:
        claims = [(s, c) for s, c in claims if s == args.mode]
    if args.severity:
        claims = [(s, c) for s, c in claims if c.get("severity") == args.severity]

    corpus = load_code_corpus()
    if not corpus:
        print("FATAL: no code files found at", SENTINEL_DIR, file=sys.stderr)
        return 3

    rows: list[dict] = []
    for stem, claim in claims:
        result = audit_claim(claim, corpus)
        result["source_file"] = f"{stem}.yaml"
        rows.append(result)

    # Determine exit code
    blocker_fail = any(r for r in rows if r["severity"] == "blocker" and not r["ok"])
    serious_fail = any(r for r in rows if r["severity"] == "serious" and not r["ok"])

    if args.json:
        print(json.dumps({"results": rows, "summary": {
            "total": len(rows),
            "blocker_fail": sum(1 for r in rows if r["severity"] == "blocker" and not r["ok"]),
            "serious_fail": sum(1 for r in rows if r["severity"] == "serious" and not r["ok"]),
            "verified": sum(1 for r in rows if r["actual_status"] == "VERIFIED"),
        }}, indent=2))
    else:
        # Sort by severity then ok-status (failures first)
        rows.sort(key=lambda r: (SEVERITY_RANK.get(r["severity"], 9), r["ok"], r["id"]))
        print(f"Sentinel spec-conformance audit — {len(rows)} claims\n")
        for r in rows:
            status_marker = "✓" if r["ok"] else "✗"
            line = (
                f"{status_marker} [{r['severity'].upper():13}] "
                f"{r['id']:32} actual={r['actual_status']:18}"
            )
            if r["expected_status"]:
                line += f" expected={r['expected_status']}"
            print(line)
            if r["missing_strings"]:
                print(f"    missing in code: {r['missing_strings']}")
            if r["value_issues"]:
                for issue in r["value_issues"]:
                    print(f"    value issue: {issue}")
        print()
        print(
            f"Summary: blocker_fail={sum(1 for r in rows if r['severity']=='blocker' and not r['ok'])} "
            f"serious_fail={sum(1 for r in rows if r['severity']=='serious' and not r['ok'])} "
            f"verified={sum(1 for r in rows if r['actual_status']=='VERIFIED')}/{len(rows)}"
        )

    if blocker_fail:
        return 1
    if serious_fail:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
