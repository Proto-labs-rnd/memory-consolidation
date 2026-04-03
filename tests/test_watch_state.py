"""Tests for watch mode state management, fingerprinting, and metrics."""

from __future__ import annotations

import json
import textwrap
from datetime import date
from pathlib import Path

import pytest

from memory_consolidate.config import Config
from memory_consolidate.core import Group
from memory_consolidate.watch import (
    STATE_FILENAME,
    _file_fingerprint,
    _has_changes,
    _load_state,
    _save_state,
    _source_fingerprints,
    run_watch_cycle,
)


# ── fingerprint helpers ──────────────────────────────────────────────────

class TestFileFingerprint:
    def test_deterministic(self, tmp_path):
        p = tmp_path / "test.md"
        p.write_text("hello world")
        assert _file_fingerprint(p) == _file_fingerprint(p)

    def test_different_content(self, tmp_path):
        p1 = tmp_path / "a.md"
        p2 = tmp_path / "b.md"
        p1.write_text("hello")
        p2.write_text("world")
        assert _file_fingerprint(p1) != _file_fingerprint(p2)


class TestStateManagement:
    def test_load_empty_state(self, tmp_path):
        state = _load_state(tmp_path)
        assert state == {}

    def test_save_and_load(self, tmp_path):
        data = {"fingerprints": {"a.md": "abc123"}, "last_run": "2026-01-01"}
        _save_state(tmp_path, data)
        loaded = _load_state(tmp_path)
        assert loaded["fingerprints"]["a.md"] == "abc123"

    def test_load_corrupted_state(self, tmp_path):
        state_file = tmp_path / STATE_FILENAME
        state_file.write_text("{invalid json")
        state = _load_state(tmp_path)
        assert state == {}

    def test_has_changes_new_file(self):
        prev = {}
        current = {"a.md": "abc"}
        assert _has_changes(prev, current) is True

    def test_has_changes_file_removed(self):
        prev = {"a.md": "abc"}
        current = {}
        assert _has_changes(prev, current) is True

    def test_has_changes_content_changed(self):
        prev = {"a.md": "abc"}
        current = {"a.md": "def"}
        assert _has_changes(prev, current) is True

    def test_no_changes(self):
        prev = {"a.md": "abc"}
        current = {"a.md": "abc"}
        assert _has_changes(prev, current) is False


class TestSourceFingerprints:
    def test_empty_workspace(self, tmp_path):
        config = Config(workspace=tmp_path)
        fps = _source_fingerprints(tmp_path, config, date(2026, 4, 2))
        assert fps == {}

    def test_memory_files_fingerprinted(self, tmp_path):
        mem_dir = tmp_path / "memory"
        mem_dir.mkdir()
        (mem_dir / "2026-03-30.md").write_text("- learned something new about X\n")
        (mem_dir / "2026-04-01.md").write_text("- another learning about Y\n")
        config = Config(workspace=tmp_path, memory_days=7)
        fps = _source_fingerprints(tmp_path, config, date(2026, 4, 2))
        assert len(fps) == 2

    def test_old_files_excluded(self, tmp_path):
        mem_dir = tmp_path / "memory"
        mem_dir.mkdir()
        (mem_dir / "2026-01-01.md").write_text("- old stuff\n")
        (mem_dir / "2026-04-01.md").write_text("- recent stuff\n")
        config = Config(workspace=tmp_path, memory_days=7)
        fps = _source_fingerprints(tmp_path, config, date(2026, 4, 2))
        assert len(fps) == 1

    def test_experiment_results_fingerprinted(self, tmp_path):
        exp_dir = tmp_path / "experiments" / "2026-03-29-test-exp"
        exp_dir.mkdir(parents=True)
        (exp_dir / "RESULT.md").write_text("# Result\n- Validated X pattern\n")
        config = Config(workspace=tmp_path, result_days=14)
        fps = _source_fingerprints(tmp_path, config, date(2026, 4, 2))
        assert len(fps) == 1


class TestWatchCycle:
    def test_unchanged_skips(self, tmp_path):
        """If fingerprints match previous run, cycle returns unchanged."""
        # Set up previous state
        mem_dir = tmp_path / "memory"
        mem_dir.mkdir()
        (mem_dir / "2026-04-01.md").write_text("- learning about caching\n")

        config = Config(workspace=tmp_path, memory_days=7)
        today = date(2026, 4, 2)

        # First run to establish state
        result1 = run_watch_cycle(config, today, apply=False)
        assert result1["status"] == "changed"

        # Second run — same fingerprints
        result2 = run_watch_cycle(config, today, apply=False)
        assert result2["status"] == "unchanged"

    def test_changed_runs_analysis(self, tmp_path):
        """New or modified files trigger analysis."""
        mem_dir = tmp_path / "memory"
        mem_dir.mkdir()
        (mem_dir / "2026-04-01.md").write_text("- discovered that embedding search is fragile at threshold 0.05\n")

        config = Config(workspace=tmp_path, memory_days=7)
        today = date(2026, 4, 2)
        result = run_watch_cycle(config, today, apply=False)

        assert result["status"] == "changed"
        assert result["files_checked"] >= 1

    def test_state_persists(self, tmp_path):
        """State file is written after each cycle."""
        mem_dir = tmp_path / "memory"
        mem_dir.mkdir()
        (mem_dir / "2026-04-01.md").write_text("- a durable learning about testing\n")

        config = Config(workspace=tmp_path, memory_days=7)
        run_watch_cycle(config, date(2026, 4, 2), apply=False)

        state_file = tmp_path / STATE_FILENAME
        assert state_file.exists()
        state = json.loads(state_file.read_text())
        assert "fingerprints" in state
        assert "last_run" in state

    def test_no_sources(self, tmp_path):
        """Empty workspace returns unchanged."""
        config = Config(workspace=tmp_path)
        result = run_watch_cycle(config, date(2026, 4, 2), apply=False)
        assert result["status"] == "unchanged"


class TestMetrics:
    def test_empty_metrics(self, tmp_path):
        from memory_consolidate.watch import get_metrics, _empty_metrics
        metrics = get_metrics(tmp_path)
        assert metrics["total_cycles"] == 0
        assert metrics["total_applied"] == 0

    def test_metrics_updated_after_cycle(self, tmp_path):
        from memory_consolidate.watch import get_metrics
        mem_dir = tmp_path / "memory"
        mem_dir.mkdir()
        (mem_dir / "2026-04-01.md").write_text("- validated pattern for embedding dedup with Jaccard 0.62 threshold\n")

        config = Config(workspace=tmp_path, memory_days=7)
        run_watch_cycle(config, date(2026, 4, 2), apply=False)

        metrics = get_metrics(tmp_path)
        assert metrics["total_cycles"] == 1
        assert metrics["last_status"] == "changed"

    def test_metrics_file_created(self, tmp_path):
        from memory_consolidate.watch import METRICS_FILENAME, get_metrics
        mem_dir = tmp_path / "memory"
        mem_dir.mkdir()
        (mem_dir / "2026-04-01.md").write_text("- finding about semantic search recall\n")

        config = Config(workspace=tmp_path, memory_days=7)
        run_watch_cycle(config, date(2026, 4, 2), apply=False)

        assert (tmp_path / METRICS_FILENAME).exists()

    def test_metrics_corrupted_file(self, tmp_path):
        from memory_consolidate.watch import METRICS_FILENAME, get_metrics
        (tmp_path / METRICS_FILENAME).write_text("{bad json")
        metrics = get_metrics(tmp_path)
        assert metrics["total_cycles"] == 0
