"""Shared test fixtures for Sentinel tests."""

import sys
from pathlib import Path

# Add sentinel source to path
sys.path.insert(0, str(Path(__file__).parent.parent))
