# memory-consolidate

Extract durable learnings from daily notes and experiment results into long-term memory.

Scans workspace `memory/` logs and `experiments/` results within a configurable lookback window, scores and groups candidates using semantic similarity (Jaccard + stemming), applies an acceptance linter to reject noise, and writes accepted learnings to `MEMORY.md` with atomic writes and automatic backup.

## Features

- **Dry-run by default** — `analyze` never writes; `apply` requires explicit opt-in
- **Semantic deduplication** — groups similar learnings via Jaccard similarity + token stemming
- **Acceptance linter** — rejects generic enumerations, self-referential meta, heading restatements
- **Diff mode** — compares candidates against existing MEMORY.md (add / modify / stale / defer)
- **Atomic writes** — temp file + rename; no partial state on crash
- **Backup + rollback** — timestamped backups before every write; restore from any backup
- **Watch mode** — daemon that periodically consolidates with change detection
- **Backup rotation** — keep the last N backups, remove the rest
- **Interactive review** — review each candidate before applying
- **Configurable** — CLI flags, environment variables, YAML/TOML config files

## Install

```bash
pip install -e .
```

Requires Python 3.11+.

## Quick Start

```bash
# Dry-run analysis of current workspace
memory-consolidate analyze

# Analyze with diff against existing MEMORY.md
memory-consolidate analyze --diff

# Apply accepted candidates to MEMORY.md
memory-consolidate apply

# Apply interactively (review each candidate)
memory-consolidate apply --interactive

# Apply without creating backup (use with caution)
memory-consolidate apply --no-backup

# Run single watch cycle
memory-consolidate watch --once

# Run as daemon with 5-minute interval
memory-consolidate watch --interval 300 --apply

# List available backups
memory-consolidate list-backups

# Restore from latest backup
memory-consolidate rollback

# Rotate old backups (keep last 10)
memory-consolidate rotate-backups --keep 10
```

## CLI Reference

| Command | Description |
|---------|-------------|
| `analyze` | Dry-run analysis. No writes. |
| `apply` | Apply accepted candidates to MEMORY.md |
| `rollback` | Restore MEMORY.md from backup |
| `list-backups` | Show available backups with sizes |
| `watch` | Daemon mode with periodic consolidation |
| `rotate-backups` | Remove old backups |
| `metrics` | Show accumulated watch statistics |

### Global Options

| Flag | Default | Description |
|------|---------|-------------|
| `--workspace` | `.` | Workspace root directory |
| `--today` | today | Override date (YYYY-MM-DD) |
| `--config` | — | Path to YAML/TOML config file |
| `--memory-days` | 7 | Lookback for memory/ files |
| `--result-days` | 14 | Lookback for experiments/ results |
| `--max-candidates` | 12 | Maximum accepted candidates |
| `--output-json` | — | Write JSON report to file |
| `--output-md` | — | Write Markdown report to file |
| `--verbose`, `-v` | off | Enable debug logging |

### Apply Options

| Flag | Description |
|------|-------------|
| `--no-backup` | Skip backup creation |
| `--dry-run` | Show what would be applied without writing |
| `--interactive`, `-i` | Review each candidate before applying |

### Watch Options

| Flag | Default | Description |
|------|---------|-------------|
| `--interval` | 300 | Poll interval in seconds |
| `--apply` | off | Auto-apply candidates (default: dry-run) |
| `--once` | off | Run single cycle then exit |

## Configuration

### Config File

Create `consolidate.yaml` or `consolidate.toml`:

```yaml
# consolidate.yaml
workspace: /path/to/workspace
memory_days: 7
result_days: 14
max_memory_files: 6
max_result_files: 12
max_candidates: 12
min_confidence: 0.50
backup: true
```

```toml
# consolidate.toml
workspace = "/path/to/workspace"
memory_days = 7
result_days = 14
max_candidates = 12
backup = true
```

### Environment Variables

All settings available as `MEMORY_CONSOLIDATE_<KEY>`:

```bash
export MEMORY_CONSOLIDATE_WORKSPACE=/path/to/workspace
export MEMORY_CONSOLIDATE_MEMORY_DAYS=14
export MEMORY_CONSOLIDATE_CONFIG=/path/to/consolidate.yaml
```

### Priority

CLI flags > environment variables > config file > defaults.

## Architecture

```
┌──────────────┐     ┌──────────────────┐     ┌──────────────┐
│  Source Files │────▶│  Candidate       │────▶│  Grouping &   │
│  memory/*.md  │     │  Extraction      │     │  Dedup        │
│  experiments/ │     │  (scoring)       │     │  (Jaccard)    │
└──────────────┘     └──────────────────┘     └──────┬───────┘
                                                      │
                                              ┌───────▼───────┐
                                              │  Acceptance    │
                                              │  Linter        │
                                              └───────┬───────┘
                                                      │
                                              ┌───────▼───────┐
                                              │  Diff / Apply  │
                                              │  (atomic write)│
                                              └───────────────┘
```

### Modules

| Module | Responsibility |
|--------|---------------|
| `core.py` | Extraction, scoring, grouping, dedup, diff — all pure functions |
| `apply.py` | Safe write mode with atomic writes, backup, rollback |
| `config.py` | Configuration with defaults, env vars, config file, validation |
| `cli.py` | CLI entry point with 6 subcommands |
| `watch.py` | Daemon mode with fingerprint-based change detection + metrics tracking |
| `rotation.py` | Backup rotation / cleanup |

### Scoring Pipeline

1. **Extract** bullets from source files, filter noise (tables, code blocks, short lines)
2. **Score** each candidate based on: durable terms, technical priority, heading signal, length, minus ephemeral/business penalties
3. **Group** similar candidates via Jaccard similarity (threshold 0.62)
4. **Finalise** groups with consensus scoring (cross-source bonus, unique days bonus)
5. **Lint** accepted groups — reject generic enumerations, self-referential meta, duplicates

## Examples

See `examples/` directory:

- `basic_usage.py` — Simple analyze + apply
- `multi_scenario.py` — Full demo covering all 5 scenarios (analyze, diff, apply, watch, rotation)

## Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Success |
| 1 | No backups found / rollback error |
| 2 | Configuration error |
| 130 | SIGTERM received |

## License

MIT
