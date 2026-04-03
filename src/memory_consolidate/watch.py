"""Watch mode — daemon that periodically consolidates memory files.

Runs the analysis pipeline on a schedule and optionally applies accepted
candidates. Designed for long-running background use (e.g. cron alternative).

Features:
- Configurable poll interval
- Graceful shutdown on SIGTERM/SIGINT
- Dry-run by default; explicit --apply to enable writes
- Deduplication: skips if no new files since last run
- Structured logging with run summaries
"""

from __future__ import annotations

import hashlib
import json
import logging
import signal
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

from .apply import apply_additions, backup_memory
from .config import Config, ConfigError
from .core import (
    collect_sources,
    diff_against_memory,
    extract_candidates,
    group_candidates,
    lint_accepted_groups,
    parse_memory_entries,
    serialise_group,
)

logger = logging.getLogger(__name__)

# State file to track what we've already processed
STATE_FILENAME = ".consolidate-watch-state.json"
METRICS_FILENAME = ".consolidate-watch-metrics.json"


def _file_fingerprint(path: Path) -> str:
    """MD5 fingerprint of file contents for change detection."""
    return hashlib.md5(path.read_bytes()).hexdigest()


def _load_state(workspace: Path) -> dict:
    """Load previous watch state."""
    state_path = workspace / STATE_FILENAME
    if state_path.exists():
        try:
            return json.loads(state_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _save_state(workspace: Path, state: dict) -> None:
    """Persist watch state."""
    state_path = workspace / STATE_FILENAME
    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def _source_fingerprints(workspace: Path, config: Config, today: date) -> dict[str, str]:
    """Compute fingerprints for all source files."""
    from .core import parse_date_from_path, within_lookback
    fingerprints: dict[str, str] = {}

    memory_dir = workspace / "memory"
    if memory_dir.is_dir():
        for path in sorted(memory_dir.glob("*.md")):
            if path.name == "MEMORY.md":
                continue
            path_date = parse_date_from_path(path)
            if within_lookback(path_date, today, config.memory_days):
                try:
                    fingerprints[str(path.relative_to(workspace))] = _file_fingerprint(path)
                except OSError:
                    pass

    experiments_dir = workspace / "experiments"
    if experiments_dir.is_dir():
        for path in sorted(experiments_dir.glob("*/RESULT.md")):
            if "archive" in path.parts:
                continue
            path_date = parse_date_from_path(path)
            if within_lookback(path_date, today, config.result_days):
                try:
                    fingerprints[str(path.relative_to(workspace))] = _file_fingerprint(path)
                except OSError:
                    pass

    return fingerprints


def _has_changes(prev: dict[str, str], current: dict[str, str]) -> bool:
    """Check if source files have changed since last run."""
    if set(prev.keys()) != set(current.keys()):
        return True
    return any(prev.get(k) != v for k, v in current.items())


def run_watch_cycle(config: Config, today: date, *, apply: bool = False) -> dict:
    """Run a single watch cycle. Returns summary dict."""
    state = _load_state(config.workspace)
    fingerprints = _source_fingerprints(config.workspace, config, today)

    if not _has_changes(state.get("fingerprints", {}), fingerprints):
        logger.info("No source changes detected, skipping")
        return {"status": "unchanged", "files_checked": len(fingerprints)}

    # Run analysis
    sources = collect_sources(
        config.workspace, today,
        config.memory_days, config.result_days,
        config.max_memory_files, config.max_result_files,
    )
    candidates = []
    for source in sources:
        candidates.extend(extract_candidates(config.workspace, source))

    groups = group_candidates(candidates)
    groups.sort(key=lambda g: g.score, reverse=True)
    groups = lint_accepted_groups(groups)

    accepted = [g for g in groups if g.accepted]

    result: dict = {
        "status": "changed",
        "files_checked": len(fingerprints),
        "raw_candidates": sum(len(g.members) for g in groups),
        "accepted": len(accepted),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    if apply and accepted:
        apply_result = apply_additions(config.workspace, accepted, config)
        result["apply"] = apply_result
    elif accepted:
        result["pending"] = len(accepted)

    # Update state
    state["fingerprints"] = fingerprints
    state["last_run"] = datetime.now(timezone.utc).isoformat()
    _save_state(config.workspace, state)

    # Update metrics
    _update_metrics(config.workspace, result)

    return result


def watch_loop(config: Config, interval_seconds: int = 300, *, apply: bool = False) -> None:
    """Main watch loop. Blocks until SIGTERM or SIGINT."""
    running = True

    def _shutdown(signum: int, frame: object) -> None:
        nonlocal running
        logger.info("Received signal %d, shutting down watch daemon", signum)
        running = False

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    logger.info(
        "Watch daemon started: interval=%ds, apply=%s, workspace=%s",
        interval_seconds, apply, config.workspace,
    )

    cycle = 0
    while running:
        cycle += 1
        try:
            today = date.today()
            result = run_watch_cycle(config, today, apply=apply)
            logger.info("Cycle %d: %s", cycle, json.dumps(result, default=str))
        except Exception:
            logger.exception("Watch cycle %d failed", cycle)

        # Sleep in small chunks for responsive shutdown
        for _ in range(interval_seconds):
            if not running:
                break
            time.sleep(1)

    logger.info("Watch daemon stopped after %d cycles", cycle)


def get_metrics(workspace: Path) -> dict:
    """Load accumulated watch metrics from workspace."""
    metrics_path = workspace / METRICS_FILENAME
    if metrics_path.exists():
        try:
            return json.loads(metrics_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return _empty_metrics()
    return _empty_metrics()


def _empty_metrics() -> dict:
    return {
        "total_cycles": 0,
        "total_candidates_found": 0,
        "total_applied": 0,
        "last_run": None,
        "last_status": None,
    }


def _update_metrics(workspace: Path, cycle_result: dict) -> None:
    """Update accumulated metrics after a cycle."""
    metrics = get_metrics(workspace)
    metrics["total_cycles"] += 1
    metrics["total_candidates_found"] += cycle_result.get("raw_candidates", 0)
    if "apply" in cycle_result:
        metrics["total_applied"] += cycle_result["apply"].get("added", 0)
    metrics["last_run"] = cycle_result.get("timestamp")
    metrics["last_status"] = cycle_result.get("status")
    metrics_path = workspace / METRICS_FILENAME
    metrics_path.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
