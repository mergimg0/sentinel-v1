"""Tests for the Verification Oracle — prevents 17% verification spirals."""

import json
import pytest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from verification_oracle import VerificationCache, get_cache, on_post_tool, on_pre_tool


@pytest.fixture
def cache(tmp_path):
    return VerificationCache(tmp_path / "cache.json")


def test_cache_read_and_check(cache):
    """Cache a Read result, verify it's returned on re-read."""
    cache.record_read("/foo/bar.py", turn=5, offset=0, limit=100, content_preview="def foo(): pass")
    hint = cache.check_read("/foo/bar.py", current_turn=7)
    assert hint is not None
    assert "[ORACLE]" in hint
    assert "turn 5" in hint


def test_cache_ttl_expiry(cache):
    """Cached entry should expire after CACHE_TTL_TURNS."""
    cache.record_read("/foo/bar.py", turn=1, offset=0, limit=100, content_preview="x")
    hint = cache.check_read("/foo/bar.py", current_turn=100)  # Way past TTL
    assert hint is None


def test_cache_invalidation_on_edit(cache):
    """Editing a file should invalidate its cache entry."""
    cache.record_read("/foo/bar.py", turn=5, offset=0, limit=100, content_preview="x")
    cache.invalidate_file("/foo/bar.py")
    hint = cache.check_read("/foo/bar.py", current_turn=6)
    assert hint is None


def test_cache_eviction(tmp_path):
    """Cache should evict oldest entries when full."""
    cache = VerificationCache(tmp_path / "cache.json")
    for i in range(210):
        cache.record_read(f"/file_{i}.py", turn=i, offset=0, limit=100, content_preview="x")
    assert len(cache._data["reads"]) <= 200


def test_min_reinject_gap(cache):
    """Don't re-inject for the same file within MIN_REINJECT_GAP turns."""
    cache.record_read("/foo.py", turn=5, offset=0, limit=100, content_preview="x")
    hint1 = cache.check_read("/foo.py", current_turn=7)
    assert hint1 is not None
    hint2 = cache.check_read("/foo.py", current_turn=8)  # Only 1 turn later
    assert hint2 is None


def test_grep_cache_and_check(cache):
    """Cache a Grep result, verify it's returned on re-search."""
    cache.record_grep("def process", ".", turn=3, file_count=2, files=["a.py", "b.py"])
    hint = cache.check_grep("def process", ".", current_turn=5)
    assert hint is not None
    assert "[ORACLE]" in hint
    assert "def process" in hint


def test_glob_cache_and_check(cache):
    """Cache a Glob result, verify it's returned on re-glob."""
    cache.record_glob("**/*.py", turn=2, file_count=5, files=["a.py", "b.py", "c.py"])
    hint = cache.check_glob("**/*.py", current_turn=4)
    assert hint is not None
    assert "[ORACLE]" in hint


def test_invalidation_cascades_to_grep(cache):
    """Editing a file should invalidate grep entries that reference it."""
    cache.record_grep("pattern", ".", turn=1, file_count=1, files=["/foo/bar.py"])
    cache.invalidate_file("/foo/bar.py")
    hint = cache.check_grep("pattern", ".", current_turn=3)
    assert hint is None


def test_invalidation_cascades_to_glob(cache):
    """Editing a file should invalidate glob entries that reference it."""
    cache.record_glob("**/*.py", turn=1, file_count=1, files=["/foo/bar.py"])
    cache.invalidate_file("/foo/bar.py")
    hint = cache.check_glob("**/*.py", current_turn=3)
    assert hint is None


def test_stats(cache):
    """Stats should report counts."""
    cache.record_read("/a.py", turn=1, offset=0, limit=100, content_preview="x")
    cache.record_grep("p", ".", turn=1, file_count=1, files=[])
    stats = cache.stats()
    assert stats["reads_cached"] == 1
    assert stats["searches_cached"] == 1
    assert stats["globs_cached"] == 0


def test_persistence(tmp_path):
    """Cache should persist across instances."""
    path = tmp_path / "cache.json"
    c1 = VerificationCache(path)
    c1.record_read("/x.py", turn=1, offset=0, limit=50, content_preview="hello")

    c2 = VerificationCache(path)
    hint = c2.check_read("/x.py", current_turn=3)
    assert hint is not None


def test_on_post_tool_read(tmp_path):
    """Module-level on_post_tool should cache Read results."""
    on_post_tool(tmp_path, "sess1", 5, "Read", {"file_path": "/a.py", "offset": 0, "limit": 100}, "content")
    hint = on_pre_tool(tmp_path, "sess1", 7, "Read", {"file_path": "/a.py"})
    assert hint is not None
    assert "[ORACLE]" in hint


def test_on_post_tool_edit_invalidates(tmp_path):
    """Module-level on_post_tool should invalidate on Edit."""
    on_post_tool(tmp_path, "sess1", 5, "Read", {"file_path": "/a.py"}, "content")
    on_post_tool(tmp_path, "sess1", 6, "Edit", {"file_path": "/a.py"}, "")
    hint = on_pre_tool(tmp_path, "sess1", 7, "Read", {"file_path": "/a.py"})
    assert hint is None


def test_zero_age_not_cached(cache):
    """Same turn should not trigger oracle (age <= 0)."""
    cache.record_read("/a.py", turn=5, offset=0, limit=100, content_preview="x")
    hint = cache.check_read("/a.py", current_turn=5)
    assert hint is None
