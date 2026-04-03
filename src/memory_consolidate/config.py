"""Configuration management with defaults, env overrides, config file, and validation."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(ValueError):
    """Raised for invalid configuration."""


@dataclass
class Config:
    """Consolidation configuration with sensible defaults."""

    workspace: Path = field(default_factory=lambda: Path("."))

    # Lookback windows
    memory_days: int = 7
    result_days: int = 14

    # File limits
    max_memory_files: int = 6
    max_result_files: int = 12
    max_candidates: int = 12

    # Scoring thresholds
    min_confidence: float = 0.50

    # Write mode
    backup: bool = True
    backup_suffix: str = ".bak"

    # Diff mode
    diff: bool = False

    @classmethod
    def from_env(cls, **overrides: object) -> Config:
        """Build config from env vars with optional overrides.

        Priority: explicit overrides > env vars > defaults.
        """
        workspace = Path(
            overrides.get("workspace")
            or os.environ.get("MEMORY_CONSOLIDATE_WORKSPACE", ".")
        ).resolve()

        # Check for config file
        config_path = overrides.get("config_path") or os.environ.get("MEMORY_CONSOLIDATE_CONFIG")
        file_overrides: dict = {}
        if config_path:
            file_overrides = _load_config_file(Path(config_path))

        def _int(name: str, default: int) -> int:
            val = overrides.get(name)
            if val is not None:
                return int(val)
            if name in file_overrides:
                return int(file_overrides[name])
            env_val = os.environ.get(f"MEMORY_CONSOLIDATE_{name.upper()}")
            return int(env_val) if env_val else default

        def _float(name: str, default: float) -> float:
            val = overrides.get(name)
            if val is not None:
                return float(val)
            if name in file_overrides:
                return float(file_overrides[name])
            env_val = os.environ.get(f"MEMORY_CONSOLIDATE_{name.upper()}")
            return float(env_val) if env_val else default

        def _bool_env(name: str, default: bool) -> bool:
            val = overrides.get(name)
            if val is not None:
                return bool(val)
            if name in file_overrides:
                return bool(file_overrides[name])
            env_val = os.environ.get(f"MEMORY_CONSOLIDATE_{name.upper()}")
            if env_val is not None:
                return env_val.lower() in ("1", "true", "yes")
            return default

        cfg = cls(
            workspace=workspace,
            memory_days=_int("memory_days", 7),
            result_days=_int("result_days", 14),
            max_memory_files=_int("max_memory_files", 6),
            max_result_files=_int("max_result_files", 12),
            max_candidates=_int("max_candidates", 12),
            min_confidence=_float("min_confidence", 0.50),
            backup=_bool_env("backup", True),
            backup_suffix=os.environ.get("MEMORY_CONSOLIDATE_BACKUP_SUFFIX", ".bak"),
            diff=_bool_env("diff", False),
        )
        cfg.validate()
        return cfg

    def validate(self) -> None:
        """Validate config values, raising ConfigError on invalid."""
        if not self.workspace.exists():
            raise ConfigError(f"Workspace does not exist: {self.workspace}")
        if self.memory_days < 1:
            raise ConfigError(f"memory_days must be >= 1, got {self.memory_days}")
        if self.result_days < 1:
            raise ConfigError(f"result_days must be >= 1, got {self.result_days}")
        if self.max_candidates < 1:
            raise ConfigError(f"max_candidates must be >= 1, got {self.max_candidates}")
        if not 0.0 <= self.min_confidence <= 1.0:
            raise ConfigError(f"min_confidence must be 0.0-1.0, got {self.min_confidence}")
        # Path traversal check
        try:
            self.workspace.resolve().relative_to("/")
        except ValueError:
            raise ConfigError(f"Invalid workspace path: {self.workspace}")


def _load_config_file(path: Path) -> dict:
    """Load config from YAML or TOML file. Returns flat dict of overrides."""
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}")
    text = path.read_text(encoding="utf-8")
    name = path.name.lower()

    if name.endswith((".yaml", ".yml")):
        try:
            import yaml  # type: ignore[import-untyped]
            data = yaml.safe_load(text)
        except ImportError:
            raise ConfigError("PyYAML required for YAML config: pip install pyyaml")
        except Exception as exc:
            raise ConfigError(f"Invalid YAML config: {exc}") from exc
    elif name.endswith(".toml"):
        try:
            import tomllib
        except ImportError:
            try:
                import tomli as tomllib  # type: ignore[no-redef]
            except ImportError:
                raise ConfigError("tomllib/tomli required for TOML config (Python 3.11+ or pip install tomli)")
        try:
            data = tomllib.loads(text)
        except Exception as exc:
            raise ConfigError(f"Invalid TOML config: {exc}") from exc
    else:
        raise ConfigError(f"Unsupported config format: {path.suffix} (use .yaml or .toml)")

    if not isinstance(data, dict):
        raise ConfigError("Config file must be a mapping")
    return data
