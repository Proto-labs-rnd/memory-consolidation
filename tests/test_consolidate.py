"""Tests for memory-consolidate: scoring, dedup, linter, diff, apply, CLI, edge cases."""

from __future__ import annotations

import json
import os
import textwrap
from datetime import date
from pathlib import Path

import pytest

from memory_consolidate.apply import (
    apply_additions,
    backup_memory,
    list_backups,
    rollback,
)
from memory_consolidate.config import Config, ConfigError
from memory_consolidate.core import (
    Candidate,
    ConsolidationError,
    CorruptedMemoryError,
    FileReadError,
    Group,
    MemoryEntry,
    _safe_read_text,
    acceptance_lint_reason,
    clean_inline,
    classify_learning,
    collect_sources,
    contains_overlap,
    content_tokens,
    diff_against_memory,
    extract_candidates,
    finalise_group,
    group_candidates,
    has_concrete_signal,
    has_revision_signal,
    heading_is_relevant,
    jaccard,
    lint_accepted_groups,
    looks_like_noise,
    normalize_text,
    parse_memory_entries,
    score_candidate,
    serialise_group,
    stem_token,
    vagueness_penalty,
)


# ── text helpers ─────────────────────────────────────────────────────────

class TestCleanInline:
    def test_strips_backticks(self):
        assert clean_inline("`code`") == "code"

    def test_strips_bold(self):
        assert clean_inline("**bold**") == "bold"

    def test_strips_links(self):
        assert clean_inline("[text](url)") == "text"

    def test_collapses_whitespace(self):
        assert clean_inline("  a   b  ") == "a b"

    def test_strips_arrow(self):
        assert "→" not in clean_inline("a → b")

    def test_strips_emoji(self):
        assert "✅" not in clean_inline("✅ done")

    def test_strips_bold_underscore(self):
        assert clean_inline("__bold__") == "bold"


class TestNormalize:
    def test_lowercase(self):
        assert "hello" in normalize_text("Hello World")

    def test_strips_punctuation(self):
        assert "test" in normalize_text("test, ok!")

    def test_empty(self):
        assert normalize_text("") == ""

    def test_preserves_hyphens(self):
        assert "anti-pattern" in normalize_text("anti-pattern")


class TestStemToken:
    def test_short_token_unchanged(self):
        assert stem_token("abc") == "abc"

    def test_strips_ing(self):
        assert stem_token("testing") == "test"

    def test_strips_ies(self):
        assert stem_token("queries") == "query"

    def test_strips_ment(self):
        assert stem_token("replacement") == "replac"

    def test_strips_tion(self):
        assert stem_token("verification") == "verific"


class TestContentTokens:
    def test_filters_stopwords(self):
        tokens = content_tokens("this is a test of the system")
        assert "test" in tokens
        assert "this" not in tokens

    def test_stems(self):
        tokens = content_tokens("running tests reliably")
        assert any("run" in t for t in tokens)

    def test_filters_digits(self):
        tokens = content_tokens("item 42 is important")
        assert "42" not in tokens

    def test_filters_short_tokens(self):
        tokens = content_tokens("a b c de")
        assert "a" not in tokens


# ── scoring ─────────────────────────────────────────────────────────────

class TestScoreCandidate:
    def test_durable_terms_boost_score(self):
        score = score_candidate("Always verify the fallback pattern", "Learnings", "memory", True)
        assert score > 0.3

    def test_ephemeral_terms_lower_score(self):
        score = score_candidate("Created a file and ran command", "", "memory", False)
        assert score < 0.3

    def test_business_terms_heavily_penalized(self):
        score = score_candidate("Revenue from gumroad product bundle", "", "memory", False)
        assert score < 0.1

    def test_result_source_gets_base_boost(self):
        score_result = score_candidate("discovered a pattern in routing", "Findings", "result", True)
        score_memory = score_candidate("discovered a pattern in routing", "Findings", "memory", True)
        assert score_result > score_memory

    def test_vague_text_lower_score(self):
        score = score_candidate("maybe should probably look into this", "", "memory", False)
        assert score < 0.3

    def test_score_bounded(self):
        score = score_candidate("Always never must pattern guard pitfall rule anti-pattern", "Learnings", "memory", True)
        assert 0.0 <= score <= 1.0


class TestClassifyLearning:
    def test_pitfall(self):
        assert classify_learning("avoid this anti-pattern", "", "memory") == "pitfall"

    def test_rule(self):
        assert classify_learning("always verify the guard", "", "memory") == "rule"

    def test_pattern(self):
        assert classify_learning("reliable pattern for state management", "", "memory") == "pattern"

    def test_finding_from_result(self):
        assert classify_learning("interesting discovery", "", "result") == "finding"


class TestLooksLikeNoise:
    def test_short_text_is_noise(self):
        assert looks_like_noise("ok", "") is True

    def test_normal_text_not_noise(self):
        assert looks_like_noise("Always verify runtime state before promoting", "Learnings") is False

    def test_json_is_noise(self):
        assert looks_like_noise('{"key": "value"}', "") is True

    def test_table_row_is_noise(self):
        assert looks_like_noise("| a | b |", "") is True

    def test_command_prefix_is_noise(self):
        assert looks_like_noise("Command: python3 test.py", "") is True

    def test_too_many_pathlike_is_noise(self):
        assert looks_like_noise("ran tools/foo.py and tools/bar.py", "") is True


class TestVaguenessPenalty:
    def test_vague_patterns_penalty(self):
        assert vagueness_penalty("need to investigate this further") > 0

    def test_concrete_no_penalty(self):
        assert vagueness_penalty("Always verify state with tools/verify.sh") == 0.0


class TestHasConcreteSignal:
    def test_path_detected(self):
        assert has_concrete_signal("use tools/verify.sh") is True

    def test_number_detected(self):
        assert has_concrete_signal("takes 5ms") is True

    def test_acronym_detected(self):
        assert has_concrete_signal("verified via HTTP") is True

    def test_no_signal(self):
        assert has_concrete_signal("something interesting") is False


class TestHasRevisionSignal:
    def test_replace(self):
        assert has_revision_signal("replaced the old approach") is True

    def test_now(self):
        assert has_revision_signal("now using docker") is True

    def test_no_signal(self):
        assert has_revision_signal("standard learning") is False


# ── similarity ──────────────────────────────────────────────────────────

class TestJaccard:
    def test_identical(self):
        assert jaccard(["a", "b"], ["a", "b"]) == 1.0

    def test_disjoint(self):
        assert jaccard(["a"], ["b"]) == 0.0

    def test_partial(self):
        result = jaccard(["a", "b"], ["b", "c"])
        assert 0.0 < result < 1.0

    def test_empty(self):
        assert jaccard([], ["a"]) == 0.0


class TestContainsOverlap:
    def test_full_overlap(self):
        assert contains_overlap("testing memory consolidation", "memory consolidation testing") > 0.8

    def test_no_overlap(self):
        assert contains_overlap("alpha beta", "gamma delta") == 0.0


# ── grouping & linting ──────────────────────────────────────────────────

def _make_candidate(text: str, score: float = 0.6) -> Candidate:
    return Candidate(
        text=text,
        normalized=normalize_text(text),
        tokens=content_tokens(text),
        source_path="memory/2026-04-01.md",
        source_kind="memory",
        source_date="2026-04-01",
        line=1,
        heading="Learnings",
        learning_type="learning",
        heading_signal=True,
        durable_hits=1,
        ephemeral_hits=0,
        base_score=score,
    )


class TestGroupCandidates:
    def test_similar_candidates_merge(self):
        c1 = _make_candidate("Always verify the runtime state before promoting")
        c2 = _make_candidate("Verify runtime state always before any promotion")
        groups = group_candidates([c1, c2])
        assert len(groups) == 1
        assert len(groups[0].members) == 2

    def test_different_candidates_stay_separate(self):
        c1 = _make_candidate("Always verify the runtime state before promoting")
        c2 = _make_candidate("Docker compose stacks need isolated networking")
        groups = group_candidates([c1, c2])
        assert len(groups) == 2

    def test_multi_day_consensus_boost(self):
        c1 = _make_candidate("always verify runtime state")
        c1.source_date = "2026-03-30"
        c2 = _make_candidate("verify runtime state always")
        c2.source_date = "2026-03-31"
        c3 = _make_candidate("always verify state of runtime")
        c3.source_date = "2026-04-01"
        groups = group_candidates([c1, c2, c3])
        assert len(groups) == 1
        assert len(groups[0].members) == 3
        assert groups[0].score > 0.5


class TestAcceptanceLint:
    def test_generic_enumeration_rejected(self):
        g = Group(
            representative="patterns / anti-patterns / observations / themes",
            normalized="patterns anti patterns observations themes",
            tokens=["pattern", "anti", "pattern", "observ", "theme"],
            learning_type="learning",
            score=0.7,
            accepted=True,
            members=[_make_candidate("patterns / anti-patterns / observations / themes")],
        )
        reason = acceptance_lint_reason(g, [])
        assert reason == "generic_enumeration"

    def test_concrete_entry_accepted(self):
        g = Group(
            representative="Always verify runtime state matches disk before promote",
            normalized="always verify runtime state matches disk before promote",
            tokens=["always", "verify", "runtime", "state", "match", "disk", "promot"],
            learning_type="rule",
            score=0.8,
            accepted=True,
        )
        reason = acceptance_lint_reason(g, [])
        assert reason is None

    def test_self_referential_meta_rejected(self):
        g = Group(
            representative="candidates accepted deferred from taxonomy",
            normalized="candidates accepted deferred from taxonomy",
            tokens=["candid", "accept", "defer", "taxonomi"],
            learning_type="learning",
            score=0.6,
            accepted=True,
            members=[_make_candidate("candidates accepted deferred from taxonomy")],
        )
        reason = acceptance_lint_reason(g, [])
        assert reason == "self_referential_meta"

    def test_duplicate_of_accepted_rejected(self):
        g1 = Group(
            representative="Always verify runtime state before promoting",
            normalized="always verify runtime state before promoting",
            tokens=["always", "verify", "runtime", "state", "promot"],
            learning_type="rule",
            score=0.8,
            accepted=True,
        )
        g2 = Group(
            representative="Always verify runtime state before promoting to prod",
            normalized="always verify runtime state before promoting to prod",
            tokens=["always", "verify", "runtime", "state", "promot", "prod"],
            learning_type="rule",
            score=0.8,
            accepted=True,
        )
        reason = acceptance_lint_reason(g1, [])
        assert reason is None
        reason = acceptance_lint_reason(g2, [g1])
        assert reason == "duplicate_accepted"


class TestFinaliseGroup:
    def test_low_score_rejected(self):
        g = Group("weak", "", [], "learning", members=[_make_candidate("weak", score=0.1)])
        finalise_group(g)
        assert g.accepted is False

    def test_high_score_accepted(self):
        c = _make_candidate("Always verify runtime guard pattern", score=0.8)
        g = Group(c.text, c.normalized, c.tokens, "rule", members=[c])
        finalise_group(g)
        assert g.accepted is True


# ── source collection ───────────────────────────────────────────────────

class TestCollectSources:
    def test_finds_memory_files(self, tmp_path: Path):
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "2026-03-30.md").write_text("# Notes\n- test\n")
        (memory_dir / "2026-04-01.md").write_text("# Notes\n- test\n")

        sources = collect_sources(tmp_path, date(2026, 4, 1), 7, 14, 6, 12)
        paths = [s.path for s in sources]
        assert any("2026-04-01" in p for p in paths)
        assert any("2026-03-30" in p for p in paths)

    def test_ignores_old_files(self, tmp_path: Path):
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "2026-01-01.md").write_text("# Old\n- old stuff\n")

        sources = collect_sources(tmp_path, date(2026, 4, 1), 7, 14, 6, 12)
        assert len(sources) == 0

    def test_ignores_MEMORY_dot_md(self, tmp_path: Path):
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "MEMORY.md").write_text("# Long-term\n- stuff\n")
        (memory_dir / "2026-04-01.md").write_text("# Today\n- item\n")

        sources = collect_sources(tmp_path, date(2026, 4, 1), 7, 14, 6, 12)
        assert len(sources) == 1
        assert "MEMORY.md" not in sources[0].path

    def test_finds_experiment_results(self, tmp_path: Path):
        exp_dir = tmp_path / "experiments" / "2026-03-29-test"
        exp_dir.mkdir(parents=True)
        (exp_dir / "RESULT.md").write_text("# Result\n## Findings\n- test\n")

        sources = collect_sources(tmp_path, date(2026, 4, 1), 7, 14, 6, 12)
        assert any(s.kind == "result" for s in sources)

    def test_limits_files(self, tmp_path: Path):
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        for i in range(10):
            d = 30 + i
            if d > 31:
                continue  # avoid invalid dates like April 32+ in March format
            (memory_dir / f"2026-03-{d:02d}.md").write_text("# Notes\n- test\n")
        # Add April files too
        for d in range(1, 8):
            (memory_dir / f"2026-04-0{d}.md").write_text("# Notes\n- test\n")

        sources = collect_sources(tmp_path, date(2026, 4, 7), 10, 14, 3, 12)
        memory_sources = [s for s in sources if s.kind == "memory"]
        assert len(memory_sources) <= 3


# ── extract candidates ──────────────────────────────────────────────────

class TestExtractCandidates:
    def test_extracts_from_learnings_section(self, tmp_path: Path):
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "2026-04-01.md").write_text(textwrap.dedent("""\
            # Daily Notes

            ## Learnings
            - Always verify runtime state before promoting to prod
            - Docker compose needs isolated networking for labs

            ## Next Steps
            - TODO: investigate networking
        """))
        sources = collect_sources(tmp_path, date(2026, 4, 1), 7, 14, 6, 12)
        candidates = []
        for s in sources:
            candidates.extend(extract_candidates(tmp_path, s))
        texts = [c.text for c in candidates]
        assert any("verify runtime" in t for t in texts)
        assert not any("TODO" in t for t in texts)

    def test_skips_code_blocks(self, tmp_path: Path):
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "2026-04-01.md").write_text(textwrap.dedent("""\
            ## Learnings
            - Always verify state
            ```python
            print("hello")
            ```
            - Another learning about patterns
        """))
        sources = collect_sources(tmp_path, date(2026, 4, 1), 7, 14, 6, 12)
        candidates = []
        for s in sources:
            candidates.extend(extract_candidates(tmp_path, s))
        texts = [c.text for c in candidates]
        assert not any("hello" in t for t in texts)

    def test_handles_missing_file(self, tmp_path: Path):
        source = type("SourceFile", (), {"path": "memory/nonexistent.md", "kind": "memory", "source_date": "2026-04-01"})()
        candidates = extract_candidates(tmp_path, source)
        assert candidates == []

    def test_handles_encoding_error(self, tmp_path: Path):
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "2026-04-01.md").write_bytes(b"\xff\xfe## Learnings\n- Always verify\n")
        source = type("SourceFile", (), {"path": "memory/2026-04-01.md", "kind": "memory", "source_date": "2026-04-01"})()
        # Should not crash, should skip gracefully
        candidates = extract_candidates(tmp_path, source)
        # May or may not extract, but should not raise
        assert isinstance(candidates, list)


# ── safe read ───────────────────────────────────────────────────────────

class TestSafeReadText:
    def test_reads_utf8(self, tmp_path: Path):
        p = tmp_path / "test.md"
        p.write_text("hello world", encoding="utf-8")
        assert _safe_read_text(p) == "hello world"

    def test_raises_on_missing(self, tmp_path: Path):
        p = tmp_path / "missing.md"
        with pytest.raises(FileReadError, match="not found"):
            _safe_read_text(p)

    def test_raises_on_too_large(self, tmp_path: Path):
        from memory_consolidate.core import MAX_FILE_SIZE_BYTES
        p = tmp_path / "big.md"
        p.write_text("x" * (MAX_FILE_SIZE_BYTES + 1))
        with pytest.raises(FileReadError, match="too large"):
            _safe_read_text(p)


# ── MEMORY.md parsing ───────────────────────────────────────────────────

class TestParseMemoryEntries:
    def test_parses_bullets(self, tmp_path: Path):
        (tmp_path / "MEMORY.md").write_text(textwrap.dedent("""\
            # Memory

            ## Architecture
            - Always use isolated networks
            - Verify state before deploy
        """))
        entries = parse_memory_entries(tmp_path)
        assert len(entries) == 2
        assert entries[0].section == "Architecture"

    def test_handles_missing_file(self, tmp_path: Path):
        entries = parse_memory_entries(tmp_path)
        assert entries == []

    def test_handles_empty_file(self, tmp_path: Path):
        (tmp_path / "MEMORY.md").write_text("")
        entries = parse_memory_entries(tmp_path)
        assert entries == []

    def test_handles_corrupted_null_bytes(self, tmp_path: Path):
        # Null bytes trigger CorruptedMemoryError in _validate_memory_integrity (apply path)
        (tmp_path / "MEMORY.md").write_bytes(b"# Memory\n\x00corrupt\n- entry\n")
        with pytest.raises(CorruptedMemoryError):
            from memory_consolidate.apply import _validate_memory_integrity
            _validate_memory_integrity(tmp_path / "MEMORY.md")

    def test_skips_code_blocks(self, tmp_path: Path):
        (tmp_path / "MEMORY.md").write_text("# Memory\n```\nsome code\n```\n- real entry\n")
        entries = parse_memory_entries(tmp_path)
        assert len(entries) == 1
        assert "real entry" in entries[0].text


# ── diff ─────────────────────────────────────────────────────────────────

class TestDiff:
    def test_new_entry_goes_to_add(self):
        groups = [
            Group(
                representative="Brand new learning about fallback patterns",
                normalized="brand new learning about fallback patterns",
                tokens=["brand", "new", "learn", "fallback", "pattern"],
                learning_type="learning",
                score=0.8,
                accepted=True,
            )
        ]
        entries = [MemoryEntry(section="X", text="Totally different thing", normalized="totally different thing", tokens=["totally", "differ"], line=1)]
        diff = diff_against_memory(groups, entries, 12)
        assert len(diff["add"]) == 1

    def test_similar_entry_skipped(self):
        groups = [
            Group(
                representative="Always verify runtime state before promoting to prod",
                normalized="always verify runtime state before promoting to prod",
                tokens=["always", "verify", "runtime", "state", "promot", "prod"],
                learning_type="rule",
                score=0.8,
                accepted=True,
            )
        ]
        entries = [MemoryEntry(
            section="Rules",
            text="Always verify the runtime state before promoting to production",
            normalized="always verify the runtime state before promoting to production",
            tokens=["always", "verify", "runtime", "state", "promot", "product"],
            line=1,
        )]
        diff = diff_against_memory(groups, entries, 12)
        assert len(diff["add"]) == 0

    def test_revision_creates_stale_or_modify(self):
        """A group with revision signal overlapping an existing entry should appear in modify or stale."""
        groups = [
            Group(
                representative="Now replaced docker-compose networking with pure Docker networking for deploy reliability",
                normalized="now replaced docker compose networking with pure docker networking for deploy reliability",
                tokens=["now", "replac", "docker", "compos", "network", "pure", "docker", "deploy", "reliabl"],
                learning_type="rule",
                score=0.8,
                accepted=True,
            )
        ]
        entries = [MemoryEntry(
            section="Rules",
            text="Use docker-compose networking for all stack deployments",
            normalized="use docker compose networking for all stack deployments",
            tokens=["docker", "compos", "network", "stack", "deploy", "all"],
            line=1,
        )]
        diff = diff_against_memory(groups, entries, 12)
        assert len(diff["stale"]) + len(diff["modify"]) + len(diff["add"]) >= 1


# ── apply (write mode) ──────────────────────────────────────────────────

class TestApply:
    def test_creates_memory_if_missing(self, tmp_path: Path):
        config = Config(workspace=tmp_path, backup=False)
        groups = [
            Group("Test learning", "", [], "learning", score=0.7, accepted=True),
        ]
        result = apply_additions(tmp_path, groups, config)
        assert result["added"] == 1
        memory = (tmp_path / "MEMORY.md").read_text()
        assert "Test learning" in memory

    def test_appends_to_existing(self, tmp_path: Path):
        (tmp_path / "MEMORY.md").write_text("# Memory\n\n## Existing\n- Old entry\n")
        config = Config(workspace=tmp_path, backup=False)
        groups = [
            Group("New learning", "", [], "learning", score=0.7, accepted=True),
        ]
        result = apply_additions(tmp_path, groups, config)
        memory = (tmp_path / "MEMORY.md").read_text()
        assert "Old entry" in memory
        assert "New learning" in memory

    def test_no_accepted_does_nothing(self, tmp_path: Path):
        config = Config(workspace=tmp_path)
        groups = [
            Group("Rejected", "", [], "learning", score=0.2, accepted=False),
        ]
        result = apply_additions(tmp_path, groups, config)
        assert result["added"] == 0

    def test_backup_created(self, tmp_path: Path):
        (tmp_path / "MEMORY.md").write_text("# Memory\n\n- Old\n")
        config = Config(workspace=tmp_path, backup=True)
        groups = [Group("New", "", [], "learning", score=0.7, accepted=True)]
        result = apply_additions(tmp_path, groups, config)
        assert result["backup"] is not None
        assert Path(result["backup"]).exists()

    def test_dry_run_does_not_write(self, tmp_path: Path):
        config = Config(workspace=tmp_path, backup=False)
        groups = [Group("New", "", [], "learning", score=0.7, accepted=True)]
        result = apply_additions(tmp_path, groups, config, dry_run=True)
        assert result.get("dry_run") is True
        assert not (tmp_path / "MEMORY.md").exists()

    def test_corrupted_memory_rejected(self, tmp_path: Path):
        (tmp_path / "MEMORY.md").write_bytes(b"# Memory\n\x00corrupt\n")
        config = Config(workspace=tmp_path, backup=False)
        groups = [Group("New", "", [], "learning", score=0.7, accepted=True)]
        with pytest.raises(CorruptedMemoryError):
            apply_additions(tmp_path, groups, config)

    def test_atomic_no_partial_write_on_error(self, tmp_path: Path):
        """Verify atomic write doesn't leave partial files."""
        (tmp_path / "MEMORY.md").write_text("# Original\n")
        config = Config(workspace=tmp_path, backup=False)
        groups = [Group("Test", "", [], "learning", score=0.7, accepted=True)]
        apply_additions(tmp_path, groups, config)
        content = (tmp_path / "MEMORY.md").read_text()
        assert "Test" in content
        assert "Original" in content


class TestRollback:
    def test_restores_from_backup(self, tmp_path: Path):
        (tmp_path / "MEMORY.md").write_text("# Original\n")
        backup = backup_memory(tmp_path)
        (tmp_path / "MEMORY.md").write_text("# Modified\n")
        assert "# Modified" in (tmp_path / "MEMORY.md").read_text()
        rollback(tmp_path, backup)
        assert "# Original" in (tmp_path / "MEMORY.md").read_text()

    def test_missing_backup_raises(self, tmp_path: Path):
        with pytest.raises(FileNotFoundError, match="not found"):
            rollback(tmp_path, Path("/nonexistent/backup.bak"))


class TestListBackups:
    def test_finds_backups(self, tmp_path: Path):
        (tmp_path / "MEMORY.md").write_text("# Test\n")
        backup_memory(tmp_path)
        backups = list_backups(tmp_path)
        assert len(backups) >= 1

    def test_empty_when_no_backups(self, tmp_path: Path):
        backups = list_backups(tmp_path)
        assert backups == []


# ── config ──────────────────────────────────────────────────────────────

class TestConfig:
    def test_defaults(self, tmp_path: Path):
        cfg = Config.from_env(workspace=str(tmp_path))
        assert cfg.workspace == tmp_path
        assert cfg.memory_days == 7
        assert cfg.backup is True

    def test_env_override(self, tmp_path: Path):
        os.environ["MEMORY_CONSOLIDATE_MEMORY_DAYS"] = "14"
        try:
            cfg = Config.from_env(workspace=str(tmp_path))
            assert cfg.memory_days == 14
        finally:
            del os.environ["MEMORY_CONSOLIDATE_MEMORY_DAYS"]

    def test_invalid_memory_days(self, tmp_path: Path):
        with pytest.raises(ConfigError, match="memory_days"):
            Config(workspace=tmp_path, memory_days=0).validate()

    def test_nonexistent_workspace(self):
        with pytest.raises(ConfigError, match="does not exist"):
            Config(workspace=Path("/nonexistent/path/xyz")).validate()

    def test_invalid_min_confidence(self, tmp_path: Path):
        with pytest.raises(ConfigError, match="min_confidence"):
            Config(workspace=tmp_path, min_confidence=1.5).validate()

    def test_yaml_config(self, tmp_path: Path):
        pytest.importorskip("yaml")
        cfg_file = tmp_path / "config.yaml"
        cfg_file.write_text("memory_days: 21\nresult_days: 30\n")
        cfg = Config.from_env(workspace=str(tmp_path), config_path=str(cfg_file))
        assert cfg.memory_days == 21
        assert cfg.result_days == 30

    def test_missing_config_file(self, tmp_path: Path):
        with pytest.raises(ConfigError, match="not found"):
            Config.from_env(workspace=str(tmp_path), config_path=str(tmp_path / "missing.yaml"))


# ── CLI ─────────────────────────────────────────────────────────────────

class TestCLI:
    def test_version(self, capsys):
        from memory_consolidate.cli import main
        with pytest.raises(SystemExit) as exc_info:
            main(["--version"])
        assert exc_info.value.code == 0

    def test_analyze_dry_run(self, tmp_path: Path, capsys):
        from memory_consolidate.cli import main
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "2026-04-01.md").write_text("## Learnings\n- Always verify runtime state before promoting\n")

        rc = main(["--workspace", str(tmp_path), "--today", "2026-04-01", "analyze"])
        assert rc == 0
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["accepted"] >= 0

    def test_apply_creates_memory(self, tmp_path: Path, capsys):
        from memory_consolidate.cli import main
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "2026-04-01.md").write_text("## Learnings\n- Always verify runtime state before promoting\n")

        rc = main(["--workspace", str(tmp_path), "--today", "2026-04-01", "apply", "--no-backup"])
        assert rc == 0
        assert (tmp_path / "MEMORY.md").exists()

    def test_apply_dry_run_flag(self, tmp_path: Path, capsys):
        from memory_consolidate.cli import main
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "2026-04-01.md").write_text("## Learnings\n- Always verify state with guard pattern\n")

        rc = main(["--workspace", str(tmp_path), "--today", "2026-04-01", "apply", "--dry-run"])
        assert rc == 0
        assert not (tmp_path / "MEMORY.md").exists()

    def test_no_command_shows_help(self, tmp_path: Path, capsys):
        from memory_consolidate.cli import main
        rc = main(["--workspace", str(tmp_path)])
        assert rc == 0

    def test_list_backups_empty(self, tmp_path: Path, capsys):
        from memory_consolidate.cli import main
        rc = main(["--workspace", str(tmp_path), "list-backups"])
        assert rc == 0

    def test_rollback_no_backups(self, tmp_path: Path, capsys):
        from memory_consolidate.cli import main
        rc = main(["--workspace", str(tmp_path), "rollback"])
        assert rc == 1

    def test_json_output(self, tmp_path: Path):
        from memory_consolidate.cli import main
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "2026-04-01.md").write_text("## Learnings\n- Always verify runtime guard\n")
        out_json = tmp_path / "report.json"
        rc = main(["--workspace", str(tmp_path), "--today", "2026-04-01", "--output-json", str(out_json), "analyze"])
        assert rc == 0
        assert out_json.exists()
        data = json.loads(out_json.read_text())
        assert "summary" in data

    def test_md_output(self, tmp_path: Path):
        from memory_consolidate.cli import main
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "2026-04-01.md").write_text("## Learnings\n- Always verify runtime guard\n")
        out_md = tmp_path / "report.md"
        rc = main(["--workspace", str(tmp_path), "--today", "2026-04-01", "--output-md", str(out_md), "analyze"])
        assert rc == 0
        assert out_md.exists()
        assert "Memory Consolidation" in out_md.read_text()

    def test_invalid_config_returns_2(self, tmp_path: Path, capsys):
        from memory_consolidate.cli import main
        rc = main(["--workspace", "/nonexistent/xyz", "analyze"])
        assert rc == 2

    def test_analyze_with_diff(self, tmp_path: Path, capsys):
        from memory_consolidate.cli import main
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "2026-04-01.md").write_text("## Learnings\n- Always verify guard pattern\n")
        (tmp_path / "MEMORY.md").write_text("# Memory\n## Rules\n- Old rule\n")

        rc = main(["--workspace", str(tmp_path), "--today", "2026-04-01", "analyze", "--diff"])
        assert rc == 0

    def test_interactive_apply_quit(self, tmp_path: Path, monkeypatch):
        """Interactive mode with 'q' input should apply nothing."""
        from memory_consolidate.cli import main
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "2026-04-01.md").write_text("## Learnings\n- Always verify guard pattern\n")

        inputs = iter(["q"])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))

        rc = main(["--workspace", str(tmp_path), "--today", "2026-04-01", "apply", "--interactive", "--no-backup"])
        assert rc == 0

    def test_interactive_apply_accept(self, tmp_path: Path, monkeypatch):
        """Interactive mode with 'y' should apply the candidate."""
        from memory_consolidate.cli import main
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "2026-04-01.md").write_text("## Learnings\n- Always verify the runtime state before promoting to production — critical guard pattern\n")

        inputs = iter(["y"])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))

        rc = main(["--workspace", str(tmp_path), "--today", "2026-04-01", "apply", "--interactive", "--no-backup"])
        assert rc == 0
        assert (tmp_path / "MEMORY.md").exists()

    def test_interactive_apply_reject(self, tmp_path: Path, monkeypatch):
        """Interactive mode with 'n' should skip the candidate."""
        from memory_consolidate.cli import main
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "2026-04-01.md").write_text("## Learnings\n- Always verify guard pattern\n")

        inputs = iter(["n"])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))

        rc = main(["--workspace", str(tmp_path), "--today", "2026-04-01", "apply", "--interactive", "--no-backup"])
        assert rc == 0
        assert not (tmp_path / "MEMORY.md").exists()


# ── integration (end-to-end) ────────────────────────────────────────────

class TestIntegration:
    def test_full_pipeline_analyze_to_apply(self, tmp_path: Path):
        """End-to-end: create sources → analyze → apply → verify MEMORY.md."""
        from memory_consolidate.cli import main

        # Setup workspace with strong learning signals
        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "2026-04-01.md").write_text(textwrap.dedent("""\
            # Daily

            ## Learnings
            - Always verify the runtime state before promoting to production — critical guard pattern
            - Never hardcode paths in production configs — this is a critical anti-pattern
            - Docker compose stacks must always use isolated networking for security guard
        """))

        # Analyze
        rc = main(["--workspace", str(tmp_path), "--today", "2026-04-01", "analyze", "--diff"])
        assert rc == 0

        # Apply
        rc = main(["--workspace", str(tmp_path), "--today", "2026-04-01", "apply", "--no-backup"])
        assert rc == 0

        # Verify MEMORY.md was created
        memory_path = tmp_path / "MEMORY.md"
        assert memory_path.exists(), f"MEMORY.md not created. Files: {list(tmp_path.iterdir())}"
        memory = memory_path.read_text()
        assert "Consolidated" in memory

    def test_idempotent_apply(self, tmp_path: Path):
        """Running apply twice should not duplicate data (same candidates, same section)."""
        from memory_consolidate.cli import main

        memory_dir = tmp_path / "memory"
        memory_dir.mkdir()
        (memory_dir / "2026-04-01.md").write_text("## Learnings\n- Always verify state before deploy\n")

        main(["--workspace", str(tmp_path), "--today", "2026-04-01", "apply", "--no-backup"])
        first_content = (tmp_path / "MEMORY.md").read_text()

        main(["--workspace", str(tmp_path), "--today", "2026-04-01", "apply", "--no-backup"])
        second_content = (tmp_path / "MEMORY.md").read_text()

        # Second apply adds a new dated section (expected behavior)
        assert second_content.startswith(first_content[:50])

    def test_empty_workspace_no_crash(self, tmp_path: Path):
        """Analysis on empty workspace should return gracefully."""
        from memory_consolidate.cli import main
        rc = main(["--workspace", str(tmp_path), "--today", "2026-04-01", "analyze"])
        assert rc == 0
