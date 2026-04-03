"""Tests for watch mode, backup rotation, and additional edge cases."""

from __future__ import annotations

import json
import time
from datetime import date
from pathlib import Path

import pytest

from memory_consolidate.apply import backup_memory, list_backups
from memory_consolidate.config import Config
from memory_consolidate.core import collect_sources, Candidate, Group
from memory_consolidate.rotation import rotate_backups
from memory_consolidate.watch import (
    _file_fingerprint,
    _has_changes,
    _load_state,
    _save_state,
    _source_fingerprints,
    run_watch_cycle,
)


# ── helpers ──────────────────────────────────────────────────────────

def _make_workspace(tmp_path: Path, files: dict[str, str]) -> Config:
    """Create a workspace with given files and return a Config."""
    for relpath, content in files.items():
        p = tmp_path / relpath
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return Config.from_env(workspace=str(tmp_path))


# ── fingerprint tests ────────────────────────────────────────────────

class TestFingerprint:
    def test_same_content_same_fingerprint(self, tmp_path: Path):
        p = tmp_path / "test.md"
        p.write_text("hello world")
        assert _file_fingerprint(p) == _file_fingerprint(p)

    def test_different_content_different_fingerprint(self, tmp_path: Path):
        p1 = tmp_path / "a.md"
        p2 = tmp_path / "b.md"
        p1.write_text("hello")
        p2.write_text("world")
        assert _file_fingerprint(p1) != _file_fingerprint(p2)

    def test_empty_file_fingerprint(self, tmp_path: Path):
        p = tmp_path / "empty.md"
        p.write_text("")
        fp = _file_fingerprint(p)
        assert isinstance(fp, str)
        assert len(fp) == 32  # MD5 hex digest


class TestChangeDetection:
    def test_no_changes(self):
        prev = {"a.md": "abc123", "b.md": "def456"}
        current = {"a.md": "abc123", "b.md": "def456"}
        assert _has_changes(prev, current) is False

    def test_content_changed(self):
        prev = {"a.md": "abc123"}
        current = {"a.md": "xyz789"}
        assert _has_changes(prev, current) is True

    def test_file_added(self):
        prev = {"a.md": "abc123"}
        current = {"a.md": "abc123", "b.md": "def456"}
        assert _has_changes(prev, current) is True

    def test_file_removed(self):
        prev = {"a.md": "abc123", "b.md": "def456"}
        current = {"a.md": "abc123"}
        assert _has_changes(prev, current) is True

    def test_empty_states(self):
        assert _has_changes({}, {}) is False
        assert _has_changes({}, {"a.md": "abc"}) is True


# ── state persistence tests ──────────────────────────────────────────

class TestStatePersistence:
    def test_save_and_load(self, tmp_path: Path):
        state = {"last_run": "2026-04-01T12:00:00Z", "fingerprints": {"a.md": "abc"}}
        _save_state(tmp_path, state)
        loaded = _load_state(tmp_path)
        assert loaded["last_run"] == state["last_run"]
        assert loaded["fingerprints"] == state["fingerprints"]

    def test_load_missing_state(self, tmp_path: Path):
        state = _load_state(tmp_path)
        assert state == {}

    def test_load_corrupted_state(self, tmp_path: Path):
        (tmp_path / ".consolidate-watch-state.json").write_text("not valid json{{{")
        state = _load_state(tmp_path)
        assert state == {}


# ── source fingerprints tests ────────────────────────────────────────

class TestSourceFingerprints:
    def test_finds_memory_files(self, tmp_path: Path):
        config = _make_workspace(tmp_path, {
            "memory/2026-03-30.md": "## Learnings\n- test learning",
            "memory/2026-03-29.md": "## Notes\n- old note",
        })
        fps = _source_fingerprints(tmp_path, config, date(2026, 4, 1))
        assert len(fps) == 2

    def test_skips_memory_md(self, tmp_path: Path):
        config = _make_workspace(tmp_path, {
            "memory/MEMORY.md": "# Long term",
            "memory/2026-03-30.md": "## Learnings\n- test",
        })
        fps = _source_fingerprints(tmp_path, config, date(2026, 4, 1))
        assert "memory/MEMORY.md" not in fps

    def test_skips_out_of_range(self, tmp_path: Path):
        config = _make_workspace(tmp_path, {
            "memory/2026-01-01.md": "## Old\n- very old",
        })
        fps = _source_fingerprints(tmp_path, config, date(2026, 4, 1))
        assert len(fps) == 0


# ── watch cycle tests ────────────────────────────────────────────────

class TestWatchCycle:
    def test_empty_workspace_unchanged(self, tmp_path: Path):
        config = Config.from_env(workspace=str(tmp_path))
        result = run_watch_cycle(config, date(2026, 4, 1))
        assert result["status"] == "unchanged"

    def test_first_run_detects_sources(self, tmp_path: Path):
        config = _make_workspace(tmp_path, {
            "memory/2026-03-30.md": "## Learnings\n- Always verify state before deploy\n",
        })
        result = run_watch_cycle(config, date(2026, 4, 1))
        assert result["status"] == "changed"
        assert result["raw_candidates"] > 0

    def test_second_run_no_changes(self, tmp_path: Path):
        config = _make_workspace(tmp_path, {
            "memory/2026-03-30.md": "## Learnings\n- Always verify state before deploy\n",
        })
        run_watch_cycle(config, date(2026, 4, 1))
        result = run_watch_cycle(config, date(2026, 4, 1))
        assert result["status"] == "unchanged"

    def test_apply_mode_writes(self, tmp_path: Path):
        config = _make_workspace(tmp_path, {
            "memory/2026-03-30.md": "## Learnings\n- Always verify state before deploy\n",
        })
        result = run_watch_cycle(config, date(2026, 4, 1), apply=True)
        assert result["status"] == "changed"
        assert (tmp_path / "MEMORY.md").exists()

    def test_state_file_created(self, tmp_path: Path):
        config = _make_workspace(tmp_path, {
            "memory/2026-03-30.md": "## Learnings\n- test learning durable\n",
        })
        run_watch_cycle(config, date(2026, 4, 1))
        state_file = tmp_path / ".consolidate-watch-state.json"
        assert state_file.exists()
        state = json.loads(state_file.read_text())
        assert "fingerprints" in state
        assert "last_run" in state


# ── backup rotation tests ────────────────────────────────────────────

class TestBackupRotation:
    def test_no_backups_to_remove(self, tmp_path: Path):
        removed = rotate_backups(tmp_path, keep=5)
        assert removed == []

    def test_keeps_recent_backups(self, tmp_path: Path):
        (tmp_path / "MEMORY.md").write_text("# Memory")
        backups = []
        for i in range(5):
            bp = backup_memory(tmp_path, suffix=f".bak{i}")
            assert bp is not None
            backups.append(bp)

        # All have different suffixes so they don't overwrite
        # Rotate only on .bak0 suffix (only 1 backup)
        removed = rotate_backups(tmp_path, keep=0, suffix=f".bak0")
        assert len(removed) == 1

    def test_keep_zero_removes_all(self, tmp_path: Path):
        (tmp_path / "MEMORY.md").write_text("# Memory")
        backup_memory(tmp_path, suffix=".t1")
        backup_memory(tmp_path, suffix=".t2")

        # .t1 has 1 backup, .t2 has 1 backup
        removed = rotate_backups(tmp_path, keep=0, suffix=".t1")
        assert len(removed) == 1
        remaining = list_backups(tmp_path, ".t1")
        assert len(remaining) == 0

    def test_fewer_than_keep(self, tmp_path: Path):
        (tmp_path / "MEMORY.md").write_text("# Memory")
        backup_memory(tmp_path, suffix=".bak")

        removed = rotate_backups(tmp_path, keep=10, suffix=".bak")
        assert removed == []


# ── CLI watch/rotate integration tests ───────────────────────────────

class TestCLIWatch:
    def test_watch_once(self, tmp_path: Path):
        from memory_consolidate.cli import main
        (tmp_path / "memory").mkdir()
        (tmp_path / "memory" / "2026-03-30.md").write_text(
            "## Learnings\n- Always verify state before deploy\n"
        )
        rc = main(["--workspace", str(tmp_path), "--today", "2026-04-01", "watch", "--once"])
        assert rc == 0

    def test_watch_once_empty(self, tmp_path: Path):
        from memory_consolidate.cli import main
        rc = main(["--workspace", str(tmp_path), "--today", "2026-04-01", "watch", "--once"])
        assert rc == 0

    def test_rotate_backups_none(self, tmp_path: Path):
        from memory_consolidate.cli import main
        rc = main(["--workspace", str(tmp_path), "rotate-backups"])
        assert rc == 0

    def test_rotate_backups_with_files(self, tmp_path: Path):
        from memory_consolidate.cli import main
        (tmp_path / "MEMORY.md").write_text("# Memory")
        backup_memory(tmp_path, suffix=".bak")
        backup_memory(tmp_path, suffix=".bak")
        rc = main(["--workspace", str(tmp_path), "rotate-backups", "--keep", "1"])
        assert rc == 0


# ── additional core edge cases ───────────────────────────────────────

class TestCoreEdgeCases:
    def test_candidate_with_only_stopwords(self):
        from memory_consolidate.core import content_tokens
        tokens = content_tokens("the and for that this with")
        assert tokens == []

    def test_normalize_unicode(self):
        from memory_consolidate.core import normalize_text
        result = normalize_text("café résumé")
        assert "cafe" in result or "caf" in result

    def test_clean_inline_code(self):
        from memory_consolidate.core import clean_inline
        assert "hello" == clean_inline("`hello`")
        assert "bold" == clean_inline("**bold**")

    def test_jaccard_empty(self):
        from memory_consolidate.core import jaccard
        assert jaccard([], []) == 0.0
        assert jaccard(["a"], []) == 0.0

    def test_heading_restatement_group(self):
        from memory_consolidate.core import heading_restatement, Group
        g = Group(
            representative="a very long heading about memory management",
            normalized="a very long heading about memory management",
            tokens=["memory", "management"],
            learning_type="learning",
        )
        assert heading_restatement(g) is False

    def test_score_candidate_maxes_out(self):
        from memory_consolidate.core import score_candidate
        # Very high-signal text
        score = score_candidate(
            "Always verify runtime state before deploy — critical anti-pattern guard",
            "Learnings",
            "memory",
            True,
        )
        assert 0.0 <= score <= 1.0

    def test_collect_sources_sorted_by_date(self, tmp_path: Path):
        (tmp_path / "memory").mkdir()
        (tmp_path / "memory" / "2026-03-28.md").write_text("old")
        (tmp_path / "memory" / "2026-03-30.md").write_text("new")
        (tmp_path / "memory" / "2026-03-29.md").write_text("mid")
        sources = collect_sources(tmp_path, date(2026, 4, 1), 7, 0, 10, 0)
        dates = [s.source_date for s in sources]
        assert dates == sorted(dates, reverse=True)

    def test_config_default_values(self, tmp_path: Path):
        config = Config.from_env(workspace=str(tmp_path))
        assert config.memory_days == 7
        assert config.result_days == 14
        assert config.max_candidates == 12
        assert config.backup is True

    def test_config_env_override(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("MEMORY_CONSOLIDATE_MEMORY_DAYS", "30")
        config = Config.from_env(workspace=str(tmp_path))
        assert config.memory_days == 30
