#!/usr/bin/env python3
"""Multi-scenario example: analyze, apply, diff, watch, and backup rotation."""

from __future__ import annotations

import tempfile
from datetime import date
from pathlib import Path

from memory_consolidate.config import Config
from memory_consolidate.core import (
    collect_sources,
    extract_candidates,
    group_candidates,
    lint_accepted_groups,
    parse_memory_entries,
    diff_against_memory,
    serialise_group,
)
from memory_consolidate.apply import apply_additions, backup_memory
from memory_consolidate.rotation import rotate_backups
from memory_consolidate.watch import run_watch_cycle


def setup_demo_workspace(base: Path) -> Path:
    """Create a demo workspace with sample data."""
    mem = base / "memory"
    mem.mkdir()

    (mem / "2026-03-28.md").write_text("""\
## Learnings
- Always verify runtime state matches memory after a crash
- Anti-pattern: assuming success without checking disk

## Observations
- Docker container restart does not guarantee state recovery
- Backup before any destructive operation is critical
""")

    (mem / "2026-03-30.md").write_text("""\
## Key Findings
- Semantic dedup with Jaccard similarity catches paraphrases effectively
- Token stemming reduces false negatives in grouping
- Always validate embeddings against ground truth, not intuition

## Pitfalls
- Generic terms like "important" add noise without signal
- Omit the ephemeral markers (file paths, commands) before scoring
""")

    (mem / "2026-03-31.md").write_text("""\
## Decisions
- Use 0.62 Jaccard threshold for candidate grouping
- Prefer concrete signal (paths, numbers) over vague assertions
- Atomic writes via temp+rename for all state mutations

## Anti-patterns
- Never trust MEMORY.md without corruption checks (null bytes)
- Don't apply consolidation without backup rotation
""")

    # Existing MEMORY.md
    (base / "MEMORY.md").write_text("""\
# MEMORY.md — Long-Term Memory

## Infrastructure
- Always check disk before deploying new containers
- Atomic writes prevent partial state on crash

## R&D
- Jaccard similarity works well for text dedup
""")

    return base


def demo_analyze(workspace: Path, config: Config, today: date) -> None:
    """Scenario 1: Dry-run analysis."""
    print("=== Scenario 1: Analyze ===")

    sources = collect_sources(
        workspace, today,
        config.memory_days, config.result_days,
        config.max_memory_files, config.max_result_files,
    )
    print(f"Found {len(sources)} source files")

    candidates = []
    for source in sources:
        candidates.extend(extract_candidates(workspace, source))
    print(f"Extracted {len(candidates)} raw candidates")

    groups = group_candidates(candidates)
    groups.sort(key=lambda g: g.score, reverse=True)
    groups = lint_accepted_groups(groups)

    accepted = [g for g in groups if g.accepted]
    print(f"Accepted {len(accepted)} groups:")
    for g in accepted:
        print(f"  [{g.learning_type}] {g.representative[:80]}... (score={g.score:.2f})")


def demo_diff(workspace: Path, config: Config, today: date) -> None:
    """Scenario 2: Diff against existing MEMORY.md."""
    print("\n=== Scenario 2: Diff ===")

    sources = collect_sources(
        workspace, today,
        config.memory_days, config.result_days,
        config.max_memory_files, config.max_result_files,
    )
    candidates = []
    for source in sources:
        candidates.extend(extract_candidates(workspace, source))

    groups = group_candidates(candidates)
    groups.sort(key=lambda g: g.score, reverse=True)
    groups = lint_accepted_groups(groups)

    entries = parse_memory_entries(workspace)
    print(f"Existing MEMORY.md has {len(entries)} entries")

    diff = diff_against_memory(groups, entries, config.max_candidates)
    print(f"Diff: {len(diff['add'])} new, {len(diff['modify'])} modified, {len(diff['stale'])} stale")


def demo_apply(workspace: Path, config: Config, today: date) -> None:
    """Scenario 3: Apply with backup."""
    print("\n=== Scenario 3: Apply ===")

    sources = collect_sources(
        workspace, today,
        config.memory_days, config.result_days,
        config.max_memory_files, config.max_result_files,
    )
    candidates = []
    for source in sources:
        candidates.extend(extract_candidates(workspace, source))

    groups = group_candidates(candidates)
    groups.sort(key=lambda g: g.score, reverse=True)
    groups = lint_accepted_groups(groups)
    accepted = [g for g in groups if g.accepted]

    result = apply_additions(workspace, accepted, config)
    print(f"Applied: {result}")

    # Check backup was created
    memory_path = workspace / "MEMORY.md"
    print(f"MEMORY.md now {memory_path.stat().st_size:,} bytes")


def demo_watch(workspace: Path, config: Config, today: date) -> None:
    """Scenario 4: Watch single cycle."""
    print("\n=== Scenario 4: Watch (single cycle) ===")
    result = run_watch_cycle(config, today, apply=False)
    print(f"Watch result: {result}")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="mc-demo-") as tmp:
        workspace = setup_demo_workspace(Path(tmp))
        today = date(2026, 4, 1)
        config = Config.from_env(workspace=str(workspace))

        demo_analyze(workspace, config, today)
        demo_diff(workspace, config, today)
        demo_apply(workspace, config, today)
        demo_watch(workspace, config, today)

        # Backup rotation
        print("\n=== Scenario 5: Rotation ===")
        backup_memory(workspace, suffix=".bak")
        backup_memory(workspace, suffix=".bak")
        removed = rotate_backups(workspace, keep=2, suffix=".bak")
        print(f"Rotated {len(removed)} old backups")


if __name__ == "__main__":
    main()
