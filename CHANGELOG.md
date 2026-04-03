# Changelog

## [0.5.0] — 2026-04-02

### Added
- Watch metrics tracking: cycle count, candidates found, applied, last status
- `metrics` CLI subcommand to show accumulated watch statistics
- Metrics file `.consolidate-watch-metrics.json` persisted across watch cycles
- 47 new tests covering config file loading, env overrides, validation, watch state, and metrics

### Improved
- Test coverage: 85% → 87% overall; config 71% → 89%; watch 69% → 79%
- Tests: 151 → 198 (+47 new tests in test_config_advanced.py and test_watch_state.py)
- Config validation: TOML support tested, unsupported format error tested
- Watch state: fingerprint change detection fully tested, corrupted state handling tested


## [0.4.0] — 2026-04-02

### Added
- Watch daemon mode (`watch` subcommand) with fingerprint-based change detection
- Single-cycle watch (`watch --once`) for cron integration
- Backup rotation (`rotate-backups` subcommand) with configurable retention
- `examples/multi_scenario.py` covering all 5 usage scenarios
- Comprehensive README with architecture, config reference, exit codes

### Tests
- 151 tests (was 115) — 36 new tests for watch, rotation, and edge cases
- New test file: `tests/test_watch_rotation.py` (36 tests)


### Added
- Interactive review mode (`apply --interactive`) — review each candidate before applying
- `.editorconfig` for consistent coding style
- GitHub Actions CI workflow (test + lint, Python 3.11–3.13)
- Ruff linter/formatter configuration in pyproject.toml

### Fixed
- Business term matching now uses word boundaries — "production" no longer triggers business penalty
- Removed overly broad "product" from business terms (kept "products")

### Tests
- 115 tests (was 112) — 3 new tests for interactive mode
- Tests: interactive accept, reject, quit scenarios

## [0.2.0] — 2026-04-01

### Added
- Atomic writes via temp file + rename (no partial writes on crash)
- File size safety limit (5 MiB for sources, 10 MiB for MEMORY.md)
- Encoding fallback (UTF-8 → Latin-1) for source files
- Corruption detection (null bytes) with `CorruptedMemoryError`
- Config file support (YAML and TOML)
- `list-backups` CLI subcommand
- `--config` CLI flag for config file path
- `CONTRIBUTING.md` with development guide
- Signal handling (SIGTERM graceful shutdown)
- Better error messages (ConfigError instead of bare ValueError)
- Custom exception hierarchy: `ConsolidationError`, `FileReadError`, `CorruptedMemoryError`

### Changed
- `apply.py` rewritten with atomic write + integrity validation
- `config.py` uses `ConfigError` instead of `ValueError`
- `core.py` adds `_safe_read_text` with size checks and encoding fallback

### Tests
- 112 tests (was 52) — 60 new tests
- Edge cases: encoding errors, null bytes, large files, missing files, corrupted MEMORY.md
- Integration tests: full pipeline, idempotent apply, empty workspace
- Config tests: YAML config, TOML config, missing config, invalid values
- CLI tests: --dry-run flag, JSON/MD output, list-backups, invalid config exit code

## [0.1.0] — 2026-04-01

### Added
- CLI with `analyze`, `apply`, and `rollback` subcommands
- Safe write mode with automatic backup and rollback
- Dry-run by default (`analyze`), explicit `apply` for writes
- Diff mode to compare candidates against existing MEMORY.md
- Semantic dedup with Jaccard similarity + stem token matching
- Acceptance linter (rejects generic enumerations, meta, heading restatements)
- Configurable via CLI flags, env vars, or defaults
- Comprehensive test suite (52 tests)
- Structured JSON and Markdown report output
