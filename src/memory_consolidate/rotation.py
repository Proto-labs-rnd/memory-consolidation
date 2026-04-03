"""Backup rotation and cleanup for MEMORY.md backups.

Keeps the last N backups and removes older ones to prevent unbounded disk growth.
"""

from __future__ import annotations

import logging
from pathlib import Path

from .apply import list_backups

logger = logging.getLogger(__name__)


def rotate_backups(workspace: Path, keep: int = 10, suffix: str = ".bak") -> list[Path]:
    """Remove old backups, keeping the most recent `keep` count.

    Returns list of removed backup paths.
    """
    backups = list_backups(workspace, suffix)
    if len(backups) <= keep:
        return []

    to_remove = backups[keep:]
    for bp in to_remove:
        try:
            bp.unlink()
            logger.info("Removed old backup: %s", bp.name)
        except OSError:
            logger.warning("Failed to remove backup: %s", bp)

    return to_remove
