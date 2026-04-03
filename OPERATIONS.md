# OPERATIONS.md — Memory Consolidation

## Installation

```bash
cd projects/memory-consolidation
pip install -e .
```

Requires: Python 3.11+

## Configuration

| Setting | Default | Override |
|---------|---------|----------|
| Workspace | `.` | `--workspace /path` |
| Date | today | `--today YYYY-MM-DD` |
| Config file | none | `--config config.yaml` |

Supports YAML/TOML config files and env vars for all CLI options. Dry-run is the default — `analyze` never writes.

## Usage

```bash
# Dry-run analysis (safe, no writes)
memory-consolidate analyze

# Apply accepted learnings to MEMORY.md
memory-consolidate apply

# Diff mode — compare candidates vs existing MEMORY.md
memory-consolidate analyze --diff
```

## Health Check

```bash
memory-consolidate analyze --workspace .
# Expected: lists candidates with scores, no errors
```

## Troubleshooting

- **"No candidates found"** — Check `--workspace` path; needs `memory/` or `experiments/` dirs with recent files
- **Accidental apply** — Use `memory-consolidate rollback` to restore from latest backup
