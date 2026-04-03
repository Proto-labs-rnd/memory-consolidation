"""Tests for config edge cases: file loading, env overrides, validation errors."""

from __future__ import annotations

import os
import textwrap
from pathlib import Path

import pytest

from memory_consolidate.config import Config, ConfigError, _load_config_file


class TestConfigFileLoading:
    """Test YAML and TOML config file parsing."""

    def test_load_yaml_config(self, tmp_path):
        cfg_file = tmp_path / "consolidate.yaml"
        cfg_file.write_text(textwrap.dedent("""\
            workspace: /tmp/test
            memory_days: 14
            result_days: 30
            max_candidates: 20
            min_confidence: 0.75
            backup: false
        """))
        data = _load_config_file(cfg_file)
        assert data["workspace"] == "/tmp/test"
        assert data["memory_days"] == 14
        assert data["backup"] is False

    def test_load_toml_config(self, tmp_path):
        cfg_file = tmp_path / "consolidate.toml"
        cfg_file.write_text(textwrap.dedent("""\
            workspace = "/tmp/test"
            memory_days = 14
            backup = true
        """))
        data = _load_config_file(cfg_file)
        assert data["memory_days"] == 14

    def test_load_missing_config_file(self, tmp_path):
        with pytest.raises(ConfigError, match="not found"):
            _load_config_file(tmp_path / "nonexistent.yaml")

    def test_load_unsupported_format(self, tmp_path):
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text("{}")
        with pytest.raises(ConfigError, match="Unsupported config format"):
            _load_config_file(cfg_file)

    def test_load_invalid_yaml(self, tmp_path):
        cfg_file = tmp_path / "bad.yaml"
        cfg_file.write_text(":\n  :\n    invalid: [")
        with pytest.raises(ConfigError, match="Invalid YAML"):
            _load_config_file(cfg_file)

    def test_load_non_dict_yaml(self, tmp_path):
        cfg_file = tmp_path / "list.yaml"
        cfg_file.write_text("- item1\n- item2\n")
        with pytest.raises(ConfigError, match="must be a mapping"):
            _load_config_file(cfg_file)

    def test_load_invalid_toml(self, tmp_path):
        cfg_file = tmp_path / "bad.toml"
        cfg_file.write_text("invalid toml [[[\n")
        with pytest.raises(ConfigError, match="Invalid TOML"):
            _load_config_file(cfg_file)


class TestConfigFromEnv:
    """Test Config.from_env with various override sources."""

    def test_workspace_override(self, tmp_path):
        cfg = Config.from_env(workspace=str(tmp_path))
        assert cfg.workspace == tmp_path.resolve()

    def test_env_var_override(self, tmp_path, monkeypatch):
        monkeypatch.setenv("MEMORY_CONSOLIDATE_MEMORY_DAYS", "21")
        cfg = Config.from_env(workspace=str(tmp_path))
        assert cfg.memory_days == 21

    def test_env_var_bool(self, tmp_path, monkeypatch):
        monkeypatch.setenv("MEMORY_CONSOLIDATE_BACKUP", "false")
        cfg = Config.from_env(workspace=str(tmp_path))
        assert cfg.backup is False

    def test_env_var_bool_true(self, tmp_path, monkeypatch):
        monkeypatch.setenv("MEMORY_CONSOLIDATE_BACKUP", "yes")
        cfg = Config.from_env(workspace=str(tmp_path))
        assert cfg.backup is True

    def test_explicit_override_beats_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("MEMORY_CONSOLIDATE_MEMORY_DAYS", "21")
        cfg = Config.from_env(workspace=str(tmp_path), memory_days=5)
        assert cfg.memory_days == 5

    def test_config_file_via_env(self, tmp_path, monkeypatch):
        cfg_file = tmp_path / "consolidate.yaml"
        cfg_file.write_text("memory_days: 42\n")
        monkeypatch.setenv("MEMORY_CONSOLIDATE_CONFIG", str(cfg_file))
        cfg = Config.from_env(workspace=str(tmp_path))
        assert cfg.memory_days == 42

    def test_backup_suffix_from_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("MEMORY_CONSOLIDATE_BACKUP_SUFFIX", ".snap")
        cfg = Config.from_env(workspace=str(tmp_path))
        assert cfg.backup_suffix == ".snap"

    def test_defaults(self, tmp_path):
        cfg = Config.from_env(workspace=str(tmp_path))
        assert cfg.memory_days == 7
        assert cfg.result_days == 14
        assert cfg.max_candidates == 12
        assert cfg.min_confidence == 0.50
        assert cfg.backup is True
        assert cfg.backup_suffix == ".bak"


class TestConfigValidation:
    """Test config validation errors."""

    def test_missing_workspace(self, tmp_path):
        with pytest.raises(ConfigError, match="does not exist"):
            Config.from_env(workspace=str(tmp_path / "nonexistent"))

    def test_memory_days_too_low(self, tmp_path):
        with pytest.raises(ConfigError, match="memory_days"):
            Config.from_env(workspace=str(tmp_path), memory_days=0)

    def test_result_days_too_low(self, tmp_path):
        with pytest.raises(ConfigError, match="result_days"):
            Config.from_env(workspace=str(tmp_path), result_days=-1)

    def test_max_candidates_too_low(self, tmp_path):
        with pytest.raises(ConfigError, match="max_candidates"):
            Config.from_env(workspace=str(tmp_path), max_candidates=0)

    def test_min_confidence_out_of_range(self, tmp_path):
        with pytest.raises(ConfigError, match="min_confidence"):
            Config.from_env(workspace=str(tmp_path), min_confidence=1.5)

    def test_min_confidence_negative(self, tmp_path):
        with pytest.raises(ConfigError, match="min_confidence"):
            Config.from_env(workspace=str(tmp_path), min_confidence=-0.1)

    def test_valid_min_confidence_zero(self, tmp_path):
        cfg = Config.from_env(workspace=str(tmp_path), min_confidence=0.0)
        assert cfg.min_confidence == 0.0

    def test_valid_min_confidence_one(self, tmp_path):
        cfg = Config.from_env(workspace=str(tmp_path), min_confidence=1.0)
        assert cfg.min_confidence == 1.0


class TestConfigDirectConstruction:
    """Test direct Config instantiation and validate()."""

    def test_direct_instantiation(self):
        cfg = Config()
        assert cfg.workspace == Path(".")
        assert cfg.memory_days == 7

    def test_validate_explicitly(self, tmp_path):
        cfg = Config(workspace=tmp_path)
        cfg.validate()  # Should not raise

    def test_validate_invalid_memory_days(self, tmp_path):
        cfg = Config(workspace=tmp_path, memory_days=0)
        with pytest.raises(ConfigError):
            cfg.validate()
