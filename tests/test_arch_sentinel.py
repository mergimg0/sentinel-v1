"""Tests for arch_sentinel_heuristics.py."""

import pytest
from arch_sentinel_heuristics import detect_large_module, detect_circular_import


class TestLargeModule:
    def test_triggers_at_501(self):
        result = detect_large_module("src/big.py", 501)
        assert result is not None
        assert result.pattern == "large_module"
        assert "501 lines" in result.injectable_text

    def test_no_trigger_at_500(self):
        assert detect_large_module("src/ok.py", 500) is None

    def test_skips_node_modules(self):
        assert detect_large_module("node_modules/pkg/index.js", 1000) is None

    def test_skips_pycache(self):
        assert detect_large_module("__pycache__/mod.cpython-311.pyc", 600) is None

    def test_skips_dist(self):
        assert detect_large_module("dist/bundle.min.js", 2000) is None

    def test_skips_vendor(self):
        assert detect_large_module("vendor/lib/utils.go", 800) is None


class TestCircularImport:
    def test_detected_from_cache(self):
        cache = {"src/utils.py": "import main\nfrom main import App\n"}
        result = detect_circular_import(
            "src/main.py",
            "from utils import helper\n",
            cache,
        )
        assert result is not None
        assert result.pattern == "circular_import"
        assert "main.py" in result.injectable_text
        assert "utils.py" in result.injectable_text

    def test_no_match_when_not_in_cache(self):
        result = detect_circular_import(
            "src/main.py",
            "from utils import helper\n",
            {},  # empty cache
        )
        assert result is None

    def test_detects_absolute_reverse_import(self):
        """Absolute 'import main' in cache is detected."""
        cache = {"src/utils.py": "import main\n"}
        result = detect_circular_import(
            "src/main.py",
            "from .utils import helper\n",
            cache,
        )
        assert result is not None

    def test_no_false_positive_on_unrelated(self):
        cache = {"src/db.py": "import sqlalchemy\n"}
        result = detect_circular_import(
            "src/main.py",
            "from db import connect\n",
            cache,
        )
        assert result is None  # db.py doesn't import main
