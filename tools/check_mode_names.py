"""Guard that mode template directories use canonical config.ALL_MODES names."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402


def main() -> int:
    modes_dir = ROOT / "modes"
    expected = set(config.ALL_MODES)
    present = {p.name for p in modes_dir.iterdir() if p.is_dir()}
    ignored = {"counterpart_analyst", "interview_copilot", "rubber_duck", "silent_attend"}
    missing = sorted(expected - present)
    hyphenated = sorted(p.name for p in modes_dir.iterdir() if p.is_dir() and "-" in p.name)
    unexpected = sorted(present - expected - ignored)
    if missing or hyphenated or unexpected:
        if missing:
            print(f"missing config modes: {missing}")
        if hyphenated:
            print(f"hyphenated mode dirs: {hyphenated}")
        if unexpected:
            print(f"unexpected mode dirs: {unexpected}")
        return 1
    print("mode names ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
