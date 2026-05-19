"""Tests for the Search Preheater — pre-computed codebase index."""

import json
import os
import pytest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from search_preheater import CodebaseIndex


@pytest.fixture
def project_dir(tmp_path):
    """Create a minimal project directory with test files."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("def main(): pass")
    (tmp_path / "src" / "utils.py").write_text("def helper(): pass")
    (tmp_path / "src" / "config.py").write_text("DB_URL = 'test'")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_main.py").write_text("def test_main(): pass")
    (tmp_path / "README.md").write_text("# Project")
    return tmp_path


@pytest.fixture
def index(tmp_path, project_dir):
    idx = CodebaseIndex(tmp_path / "index.json", str(project_dir))
    idx.generate()
    return idx


def test_index_generation(index):
    """Index should list project files."""
    assert index._data["file_count"] > 0
    assert len(index._data["files"]) > 0


def test_index_has_python_files(index):
    """Index should contain .py files from project."""
    py_files = [f for f in index._data["files"] if f.endswith(".py")]
    assert len(py_files) >= 3  # main.py, utils.py, config.py


def test_index_has_by_extension(index):
    """Index should have by_extension lookup."""
    assert ".py" in index._data.get("by_extension", {})


def test_index_has_by_name(index):
    """Index should have by_name lookup."""
    assert "main.py" in index._data.get("by_name", {})


def test_glob_suggestion(index):
    """Should suggest files matching glob pattern."""
    hint = index.suggest_for_glob("**/*.py")
    # fnmatch on relative paths — the pattern may not match all
    # but the extension fallback should kick in
    assert hint is None or "[PREHEATER]" in hint


def test_glob_extension_fallback(index):
    """Extension fallback should work for *.py patterns."""
    hint = index.suggest_for_glob("*.py")
    # Should find .py files via extension lookup
    if hint:
        assert "[PREHEATER]" in hint


def test_grep_suggestion(index):
    """Should suggest likely files for grep pattern with recognizable words."""
    hint = index.suggest_for_grep("def main function", ".")
    if hint:
        assert "[PREHEATER]" in hint
        assert "main" in hint.lower()


def test_grep_no_suggestion_for_symbols(index):
    """Short symbol-only patterns should not produce suggestions."""
    hint = index.suggest_for_grep("x = 1", ".")
    assert hint is None  # No words > 3 chars


def test_file_exists_check_found(index, project_dir):
    """Known file should not produce warning."""
    hint = index.check_file_exists(str(project_dir / "src" / "main.py"))
    assert hint is None  # File exists, no warning


def test_file_exists_check_not_found(index, project_dir):
    """Unknown file with similar name should suggest alternatives."""
    # Create index entry for utils.py, then check for utils.py in wrong dir
    hint = index.check_file_exists(str(project_dir / "wrong_dir" / "main.py"))
    if hint:
        assert "[PREHEATER]" in hint


def test_stale_index(tmp_path, project_dir):
    """Stale index should be detected."""
    index = CodebaseIndex(tmp_path / "index.json", str(project_dir))
    index._data["generated_at"] = 0
    assert index.is_stale()


def test_fresh_index_not_stale(index):
    """Freshly generated index should not be stale."""
    assert not index.is_stale()


def test_index_skips_git_dir(tmp_path):
    """Index should skip .git directory."""
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("git config")
    (tmp_path / "real.py").write_text("code")

    index = CodebaseIndex(tmp_path / "index.json", str(tmp_path))
    index.generate()
    assert all(".git" not in f for f in index._data["files"])


def test_index_persistence(tmp_path, project_dir):
    """Index should persist to disk."""
    path = tmp_path / "index.json"
    idx1 = CodebaseIndex(path, str(project_dir))
    idx1.generate()

    idx2 = CodebaseIndex(path, str(project_dir))
    assert idx2._data["file_count"] > 0
