"""Safe write mode — apply consolidation to MEMORY.md with backup and rollback.

Guarantees:
- Backup before any write (configurable)
- Atomic write via temp file + rename
- Rollback from any backup
- No partial writes on crash
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .config import Config
from .core import CorruptedMemoryError, Group, MemoryEntry, parse_memory_entries

logger = logging.getLogger(__name__)

# Sentinel: max MEMORY.md size we'll write (10 MiB)
MAX_MEMORY_SIZE = 10 * 1024 * 1024


def backup_memory(workspace: Path, suffix: str = ".bak") -> Path | None:
    """Create a timestamped backup of MEMORY.md. Returns backup path or None."""
    memory_path = workspace / "MEMORY.md"
    if not memory_path.exists():
        return None
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_path = memory_path.with_name(f"MEMORY.md{suffix}.{timestamp}")
    shutil.copy2(memory_path, backup_path)
    logger.info("Backup created: %s", backup_path)
    return backup_path


def _atomic_write(path: Path, content: str) -> None:
    """Write content to path atomically via temp file + rename."""
    if len(content.encode("utf-8")) > MAX_MEMORY_SIZE:
        raise ValueError(f"Refusing to write MEMORY.md > {MAX_MEMORY_SIZE} bytes")
    dir_path = path.parent
    dir_path.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=dir_path, prefix=".memory-consolidate-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_path, path)
    except BaseException:
        # Clean up temp file on any error
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _validate_memory_integrity(path: Path) -> None:
    """Quick sanity check that MEMORY.md is readable and not binary garbage."""
    if not path.exists():
        return
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise CorruptedMemoryError(f"MEMORY.md has encoding errors: {exc}") from exc
    # Check for null bytes (binary corruption signal)
    if "\x00" in text:
        raise CorruptedMemoryError("MEMORY.md contains null bytes — possible corruption")


def apply_additions(
    workspace: Path,
    groups: list[Group],
    config: Config,
    *,
    dry_run: bool = False,
) -> dict:
    """Apply accepted groups to MEMORY.md.

    Strategy:
    - New entries are appended under a dated "Consolidated YYYY-MM-DD" section.
    - Backup is created before any write if config.backup is True.
    - Atomic write ensures no partial state.

    Returns a summary dict with counts.
    """
    memory_path = workspace / "MEMORY.md"
    accepted = [g for g in groups if g.accepted][: config.max_candidates]

    if not accepted:
        logger.info("No accepted candidates to apply")
        return {"added": 0, "skipped": len(groups), "backup": None}

    # Validate existing MEMORY.md before touching it
    if memory_path.exists():
        _validate_memory_integrity(memory_path)

    # Backup
    backup_path = None
    if config.backup and memory_path.exists():
        backup_path = backup_memory(workspace, config.backup_suffix)

    if dry_run:
        logger.info("Dry run: would apply %d entries", len(accepted))
        return {"added": len(accepted), "skipped": len(groups) - len(accepted), "backup": None, "dry_run": True}

    # Build new section
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    new_lines: list[str] = [
        "",
        f"## Consolidated {today}",
        "",
    ]
    for group in accepted:
        bullet = f"- {group.representative}"
        new_lines.append(bullet)

    # Compose final content
    if memory_path.exists():
        existing = memory_path.read_text(encoding="utf-8")
        if not existing.endswith("\n"):
            existing += "\n"
        final_content = existing + "\n".join(new_lines) + "\n"
    else:
        header = "# MEMORY.md — Long-Term Memory\n"
        final_content = header + "\n".join(new_lines) + "\n"

    # Atomic write
    _atomic_write(memory_path, final_content)

    logger.info("Applied %d entries to %s", len(accepted), memory_path)
    return {
        "added": len(accepted),
        "skipped": len(groups) - len(accepted),
        "backup": str(backup_path) if backup_path else None,
    }


def rollback(workspace: Path, backup_path: Path) -> None:
    """Restore MEMORY.md from a backup."""
    memory_path = workspace / "MEMORY.md"
    if not backup_path.exists():
        raise FileNotFoundError(f"Backup not found: {backup_path}")
    # Validate backup before restoring
    _validate_memory_integrity(backup_path)
    shutil.copy2(backup_path, memory_path)
    logger.info("Rolled back %s from %s", memory_path, backup_path)


def list_backups(workspace: Path, suffix: str = ".bak") -> list[Path]:
    """List available MEMORY.md backups, newest first."""
    return sorted(workspace.glob(f"MEMORY.md{suffix}.*"), reverse=True)
