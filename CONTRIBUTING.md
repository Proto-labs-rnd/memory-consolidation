# Contributing to Memory Consolidate

## Development Setup

```bash
git clone <repo>
cd memory-consolidate
pip install -e ".[dev]"
```

## Running Tests

```bash
# Full suite
pytest tests/ -v

# With coverage
pytest tests/ --cov=memory_consolidate --cov-report=term-missing

# Single test
pytest tests/test_consolidate.py::TestApply::test_creates_memory_if_missing -v
```

## Code Style

- Python 3.11+
- Type hints on all public functions
- Docstrings on public functions/classes
- Max line length: 120 characters
- No `__pycache__` or `.pytest_cache` committed (in `.gitignore`)

## Project Structure

```
src/memory_consolidate/
  __init__.py    — version
  core.py        — extraction, scoring, grouping, diff (pure logic, no I/O)
  config.py      — configuration with validation
  apply.py       — safe write mode with backup/rollback (all I/O here)
  cli.py         — CLI entry point
tests/
  test_consolidate.py
examples/
  basic_usage.py
```

## Making Changes

1. Create a feature branch
2. Write tests first (TDD preferred)
3. Implement the change
4. Ensure all tests pass: `pytest tests/ -v`
5. Bump version in `src/memory_consolidate/__init__.py`
6. Add entry to `CHANGELOG.md`
7. Commit with conventional commit message: `feat:`, `fix:`, `docs:`, `test:`

## Release Process

1. Update `__version__` in `__init__.py`
2. Update `CHANGELOG.md` with dated entry
3. Commit: `feat: description v<version>`
4. Tag: `git tag v<version>`
