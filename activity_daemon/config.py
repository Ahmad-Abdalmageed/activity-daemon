"""
config.py — Load, save, and manage ~/.activity-daemon/config.yaml
"""

import os
import yaml
from pathlib import Path

DAEMON_DIR = Path.home() / ".activity-daemon"
CONFIG_PATH = DAEMON_DIR / "config.yaml"

DEFAULT_CONFIG = {
    "github": {
        "token": "",
        "username": "",
        "repos": [],
        "poll_interval_seconds": 120,
    },
    "slack": {
        "enabled": True,
        "poll_interval_seconds": 15,
        "sustain_seconds": 10,
        "udp_threshold": 3,
    },
    "log_file": str(Path.home() / ".activity_log.csv"),
    "notifications": {
        "enabled": True,
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge override into base, returning a new dict."""
    result = base.copy()
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def load() -> dict:
    """Load config from disk, filling in missing keys with defaults."""
    DAEMON_DIR.mkdir(parents=True, exist_ok=True)
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH) as f:
            user_cfg = yaml.safe_load(f) or {}
        return _deep_merge(DEFAULT_CONFIG, user_cfg)
    return DEFAULT_CONFIG.copy()


def save(cfg: dict) -> None:
    """Save config dict to disk."""
    DAEMON_DIR.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_PATH, "w") as f:
        yaml.dump(cfg, f, default_flow_style=False, sort_keys=False)


def get(key_path: str, default=None):
    """Get a nested config value using dot notation, e.g. 'github.token'."""
    cfg = load()
    keys = key_path.split(".")
    val = cfg
    for k in keys:
        if isinstance(val, dict) and k in val:
            val = val[k]
        else:
            return default
    return val


def set_value(key_path: str, value) -> None:
    """Set a nested config value using dot notation and persist to disk."""
    cfg = load()
    keys = key_path.split(".")
    node = cfg
    for k in keys[:-1]:
        node = node.setdefault(k, {})
    node[keys[-1]] = value
    save(cfg)


def repos_add(repo: str) -> bool:
    """Add a repo to the watch list. Returns False if already present."""
    cfg = load()
    repos = cfg["github"].setdefault("repos", [])
    if repo in repos:
        return False
    repos.append(repo)
    save(cfg)
    return True


def repos_remove(repo: str) -> bool:
    """Remove a repo from the watch list. Returns False if not found."""
    cfg = load()
    repos = cfg["github"].get("repos", [])
    if repo not in repos:
        return False
    repos.remove(repo)
    save(cfg)
    return True


def slack_enable(enabled: bool) -> None:
    set_value("slack.enabled", enabled)
