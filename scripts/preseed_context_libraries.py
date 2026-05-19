#!/usr/bin/env python3
"""Pre-seed context libraries for modes with 0 entries.

Run once after initial deployment or after wiping state:
    python3 scripts/preseed_context_libraries.py
"""

import json
import os
import sys
from pathlib import Path

# Resolve daemon token
token_path = Path.home() / ".claude" / "state" / "sentinel" / "daemon-token"
if not token_path.exists():
    print("ERROR: daemon-token not found. Is the daemon running?")
    sys.exit(1)
TOKEN = token_path.read_text().strip()
PORT = os.environ.get("SENTINEL_PORT", "9100")
BASE = f"http://127.0.0.1:{PORT}"

SEEDS = {
    "prompt_forge": {
        "content": "User values specificity and explicit constraints over simplification. specificity weight dominant at 0.267.",
        "confidence": 0.8,
        "tags": ["specificity", "adopted"],
        "entry_type": "learning",
    },
    "orange_team": {
        "content": "Edge case detection adopted more than generic security warnings. edge_cases weight dominant at 0.232.",
        "confidence": 0.8,
        "tags": ["edge_cases", "adopted"],
        "entry_type": "learning",
    },
    "arch_sentinel": {
        "content": "Integration mapping catches blockers that synthesis and adversarial testing miss. Found scoring.py attribution blocker.",
        "confidence": 0.9,
        "tags": ["coherence", "adopted"],
        "entry_type": "learning",
    },
    "token_economist": {
        "content": "daemon.py re-reads were 37% of all waste. File splitting reduces re-read cost by 70%. read_efficiency is top priority.",
        "confidence": 0.9,
        "tags": ["read_efficiency", "adopted"],
        "entry_type": "learning",
    },
}


def main():
    try:
        import httpx
    except ImportError:
        print("ERROR: httpx not installed. Run: pip install httpx")
        sys.exit(1)

    client = httpx.Client(timeout=5.0)
    headers = {
        "Authorization": f"Bearer {TOKEN}",
        "Content-Type": "application/json",
    }

    for mode, entry in SEEDS.items():
        # Check if library already has entries
        resp = client.get(f"{BASE}/context_library/{mode}", headers=headers)
        if resp.status_code == 200 and resp.json().get("count", 0) > 0:
            print(f"  {mode}: already has {resp.json()['count']} entries, skipping")
            continue

        resp = client.post(
            f"{BASE}/context_library/{mode}",
            json=entry,
            headers=headers,
        )
        if resp.status_code == 200:
            print(f"  {mode}: seeded ({entry['tags'][0]})")
        else:
            print(f"  {mode}: FAILED ({resp.status_code}: {resp.text})")

    print("\nDone. Context libraries pre-seeded.")


if __name__ == "__main__":
    main()
