"""CLI entry point for memory-consolidate.

Subcommands:
  analyze        — dry-run analysis (no writes)
  apply          — apply accepted candidates to MEMORY.md
  rollback       — restore MEMORY.md from backup
  watch          — daemon mode, periodically consolidating
  list-backups   — list available backups
  rotate-backups — remove old backups
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path

from . import __version__
from .apply import apply_additions, list_backups, rollback
from .config import Config, ConfigError
from .core import (
    ConsolidationError,
    collect_sources,
    diff_against_memory,
    extract_candidates,
    group_candidates,
    lint_accepted_groups,
    parse_memory_entries,
    serialise_group,
)
from .rotation import rotate_backups
from .watch import get_metrics, run_watch_cycle, watch_loop

logger = logging.getLogger("memory_consolidate")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="memory-consolidate",
        description="Extract durable learnings from daily notes into long-term memory.",
        epilog="Run 'memory-consolidate <command> --help' for command details.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--workspace", default=".", help="Workspace root directory (default: .)")
    parser.add_argument("--today", default=None, help="Override date (YYYY-MM-DD)")
    parser.add_argument("--config", default=None, help="Path to config file (YAML/TOML)")
    parser.add_argument("--memory-days", type=int, default=None, help="Lookback days for memory files (default: 7)")
    parser.add_argument("--result-days", type=int, default=None, help="Lookback days for experiment results (default: 14)")
    parser.add_argument("--max-candidates", type=int, default=None, help="Max accepted candidates (default: 12)")
    parser.add_argument("--output-json", default=None, metavar="PATH", help="Write JSON report to file")
    parser.add_argument("--output-md", default=None, metavar="PATH", help="Write Markdown report to file")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable debug logging")

    sub = parser.add_subparsers(dest="command", help="Available commands")

    analyze = sub.add_parser("analyze", help="Dry-run analysis (no writes)")
    analyze.add_argument("--diff", action="store_true", help="Compare against existing MEMORY.md")

    apply_cmd = sub.add_parser("apply", help="Apply accepted candidates to MEMORY.md")
    apply_cmd.add_argument("--no-backup", action="store_true", help="Skip backup creation")
    apply_cmd.add_argument("--dry-run", action="store_true", help="Show what would be applied without writing")
    apply_cmd.add_argument("--interactive", "-i", action="store_true", help="Review each candidate before applying")

    rollback_cmd = sub.add_parser("rollback", help="Restore MEMORY.md from backup")
    rollback_cmd.add_argument("backup_path", nargs="?", help="Specific backup file (auto-detect if omitted)")

    sub.add_parser("list-backups", help="List available MEMORY.md backups")

    watch_cmd = sub.add_parser("watch", help="Run as daemon, periodically consolidating")
    watch_cmd.add_argument("--interval", type=int, default=300, help="Poll interval in seconds (default: 300)")
    watch_cmd.add_argument("--apply", action="store_true", help="Auto-apply accepted candidates (default: dry-run)")
    watch_cmd.add_argument("--once", action="store_true", help="Run single cycle then exit")

    rotate_cmd = sub.add_parser("rotate-backups", help="Remove old backups, keep most recent N")
    rotate_cmd.add_argument("--keep", type=int, default=10, help="Number of backups to keep (default: 10)")

    sub.add_parser("metrics", help="Show accumulated watch metrics")

    return parser


def _build_config(args: argparse.Namespace) -> Config:
    overrides: dict = {}
    for key in ("workspace", "memory_days", "result_days", "max_candidates"):
        val = getattr(args, key, None)
        if val is not None:
            overrides[key] = val
    config_path = getattr(args, "config", None)
    if config_path:
        overrides["config_path"] = config_path
    return Config.from_env(**overrides)


def _run_analysis(config: Config, today: date, diff: bool = False) -> dict:
    """Core analysis pipeline shared by analyze and apply."""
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

    accepted = [g for g in groups if g.accepted][: config.max_candidates]
    deferred = [g for g in groups if not g.accepted]

    theme_counts = Counter(g.theme for g in accepted)

    report: dict = {
        "metadata": {
            "version": __version__,
            "workspace": str(config.workspace),
            "today": today.isoformat(),
            "memory_days": config.memory_days,
            "result_days": config.result_days,
            "files_read": len(sources),
        },
        "summary": {
            "raw_candidates": sum(len(g.members) for g in groups),
            "deduped_groups": len(groups),
            "accepted": len(accepted),
            "deferred": len(deferred),
            "top_themes": [{"theme": t, "count": c} for t, c in theme_counts.most_common(5)],
        },
        "accepted": [serialise_group(g) for g in accepted],
        "deferred": [
            {**serialise_group(g), "rejection_reason": g.rejection_reason}
            for g in deferred[: config.max_candidates]
        ],
    }

    if diff:
        entries = parse_memory_entries(config.workspace)
        report["diff"] = diff_against_memory(groups, entries, config.max_candidates)

    return report


def cmd_analyze(args: argparse.Namespace, config: Config, today: date) -> int:
    report = _run_analysis(config, today, diff=getattr(args, "diff", False))
    _write_outputs(report, args)
    print(json.dumps(report["summary"], indent=2, ensure_ascii=False))
    return 0


def _interactive_review(groups: list) -> list:
    """Present each accepted candidate for user review. Returns filtered list."""
    accepted: list = []
    print(f"\nReviewing {len(groups)} candidates:\n")
    for i, group in enumerate(groups, 1):
        print(f"  [{i}/{len(groups)}] {group.representative}")
        print(f"    score={group.score:.2f}  type={group.learning_type}")
        try:
            answer = input("    Apply? [Y/n/q(uit all)]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nAborted.")
            return accepted
        if answer in ("q", "quit"):
            print(f"  Stopped. {len(accepted)} candidates will be applied.")
            break
        if answer in ("n", "no"):
            group.accepted = False
            continue
        accepted.append(group)
    if not accepted:
        print("  No candidates selected.")
    return accepted


def cmd_apply(args: argparse.Namespace, config: Config, today: date) -> int:
    report = _run_analysis(config, today, diff=True)
    groups = _rebuild_groups_from_report(report)

    if getattr(args, "no_backup", False):
        config.backup = False

    if getattr(args, "interactive", False) and groups:
        groups = _interactive_review(groups)

    result = apply_additions(
        config.workspace, groups, config,
        dry_run=getattr(args, "dry_run", False),
    )
    report["apply_result"] = result
    _write_outputs(report, args)
    print(json.dumps({"apply": result, "summary": report["summary"]}, indent=2, ensure_ascii=False))
    return 0


def cmd_rollback(args: argparse.Namespace, config: Config) -> int:
    backup_path = getattr(args, "backup_path", None)
    if backup_path:
        bp = Path(backup_path)
    else:
        backups = list_backups(config.workspace, config.backup_suffix)
        if not backups:
            print("No backups found.", file=sys.stderr)
            return 1
        bp = backups[0]
        print(f"Using latest backup: {bp}")
    rollback(config.workspace, bp)
    print(f"Rolled back from {bp}")
    return 0


def cmd_list_backups(config: Config) -> int:
    backups = list_backups(config.workspace, config.backup_suffix)
    if not backups:
        print("No backups found.")
        return 0
    for bp in backups:
        size = bp.stat().st_size
        print(f"  {bp.name}  ({size:,} bytes)")
    return 0


def cmd_watch(args: argparse.Namespace, config: Config, today: date) -> int:
    """Run watch daemon or single cycle."""
    interval = getattr(args, "interval", 300)
    apply_mode = getattr(args, "apply", False)

    if getattr(args, "once", False):
        result = run_watch_cycle(config, today, apply=apply_mode)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    try:
        watch_loop(config, interval_seconds=interval, apply=apply_mode)
    except KeyboardInterrupt:
        pass
    return 0


def cmd_rotate_backups(args: argparse.Namespace, config: Config) -> int:
    """Rotate old backups."""
    keep = getattr(args, "keep", 10)
    removed = rotate_backups(config.workspace, keep=keep, suffix=config.backup_suffix)
    if removed:
        print(f"Removed {len(removed)} old backup(s):")
        for p in removed:
            print(f"  {p.name}")
    else:
        print("No backups to remove.")
    return 0


def _rebuild_groups_from_report(report: dict) -> list:
    """Minimal reconstruction for apply — just need accepted flag."""
    from .core import Group

    groups: list[Group] = []
    for item in report.get("accepted", []):
        g = Group(
            representative=item["text"],
            normalized="",
            tokens=[],
            learning_type=item.get("learning_type", "learning"),
            score=item.get("confidence", 0.5),
            accepted=True,
        )
        groups.append(g)
    return groups


def _write_outputs(report: dict, args: argparse.Namespace) -> None:
    if getattr(args, "output_json", None):
        p = Path(args.output_json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if getattr(args, "output_md", None):
        p = Path(args.output_md)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(_render_markdown(report), encoding="utf-8")


def _render_markdown(report: dict) -> str:
    lines = [
        "# Memory Consolidation — Report",
        "",
        f"- Workspace: `{report['metadata']['workspace']}`",
        f"- Files read: {report['metadata']['files_read']}",
        f"- Accepted: {report['summary']['accepted']}",
        f"- Deferred: {report['summary']['deferred']}",
        "",
        "## Accepted",
    ]
    for i, item in enumerate(report.get("accepted", []), 1):
        lines.append(f"{i}. {item['text']} (confidence: {item['confidence']})")
    lines.extend(["", "## Deferred"])
    for item in report.get("deferred", []):
        lines.append(f"- [{item.get('rejection_reason', '?')}] {item['text']}")
    return "\n".join(lines) + "\n"


def cmd_metrics(config: Config) -> int:
    """Show accumulated watch metrics."""
    metrics = get_metrics(config.workspace)
    print(json.dumps(metrics, indent=2, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )

    def _sigterm_handler(signum: int, frame: object) -> None:
        logger.info("Received SIGTERM, shutting down gracefully")
        sys.exit(130)

    signal.signal(signal.SIGTERM, _sigterm_handler)

    try:
        config = _build_config(args)
    except (ConfigError, ValueError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    today = datetime.strptime(args.today, "%Y-%m-%d").date() if args.today else date.today()

    command = getattr(args, "command", None)
    if command == "analyze":
        return cmd_analyze(args, config, today)
    elif command == "apply":
        return cmd_apply(args, config, today)
    elif command == "rollback":
        return cmd_rollback(args, config)
    elif command == "list-backups":
        return cmd_list_backups(config)
    elif command == "watch":
        return cmd_watch(args, config, today)
    elif command == "rotate-backups":
        return cmd_rotate_backups(args, config)
    elif command == "metrics":
        return cmd_metrics(config)
    else:
        parser.print_help()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
