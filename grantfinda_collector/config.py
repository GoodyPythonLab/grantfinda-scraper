"""Load and check config/sources.yaml."""

from __future__ import annotations

import os
from typing import Any

import yaml

from .sources import COLLECTORS
from .textutil import domain_of

DEFAULTS: dict[str, Any] = {
    "bot": {"name": "GrantFindaBot", "version": "1.0", "repo_url": "https://github.com/YOUR_GITHUB_USERNAME/grantfinda-scraper"},
    "fetch": {"delay_min_seconds": 1.5, "delay_max_seconds": 2.0, "timeout_seconds": 20, "max_retries": 2, "max_crawl_delay_seconds": 10},
    "limits": {
        "max_pages_per_run": 120,
        "max_items_total": 2000,
        "page_size": 300,
        "closing_soon_days": 14,
        "priority_deadline_days": 60,
        "stale_no_deadline_days": 90,
        "state_forget_days": 180,
    },
    "ai": {"enabled": True, "default_model": "gemini-flash-latest", "max_calls_per_run": 40, "min_seconds_between_calls": 7, "max_input_chars": 12000},
    "official_domains": [],
    "sources": [],
}


class ConfigError(ValueError):
    pass


def load_config(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    cfg = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULTS.items()}
    for key, value in data.items():
        if isinstance(value, dict) and isinstance(cfg.get(key), dict):
            cfg[key] = {**cfg[key], **value}
        else:
            cfg[key] = value
    check_sources(cfg["sources"])
    return cfg


def check_sources(sources: list) -> None:
    names = set()
    for i, s in enumerate(sources):
        where = f"sources[{i}]"
        if not isinstance(s, dict):
            raise ConfigError(f"{where} must be a mapping")
        for key in ("name", "type", "url"):
            if not s.get(key):
                raise ConfigError(f"{where} is missing '{key}'")
        if s["type"] not in COLLECTORS:
            raise ConfigError(f"{where} ({s['name']}): unknown type {s['type']!r}; use one of {sorted(COLLECTORS)}")
        if s["name"] in names:
            raise ConfigError(f"duplicate source name {s['name']!r}")
        names.add(s["name"])
        s.setdefault("enabled", True)
        s.setdefault("country", "NG")


def enabled_sources(cfg: dict) -> list[dict]:
    return [s for s in cfg["sources"] if s.get("enabled", True)]


def official_domains(cfg: dict) -> set[str]:
    domains = {d.lower() for d in cfg.get("official_domains") or []}
    for s in cfg["sources"]:
        if s["type"] == "watchlist":
            domains.add(domain_of(s["url"]))
    return {d for d in domains if d}


def repo_url(cfg: dict) -> str:
    server, repo = os.environ.get("GITHUB_SERVER_URL"), os.environ.get("GITHUB_REPOSITORY")
    if server and repo:
        return f"{server}/{repo}"
    return cfg["bot"]["repo_url"]


def user_agent(cfg: dict) -> str:
    bot = cfg["bot"]
    return f"{bot['name']}/{bot['version']} (+{repo_url(cfg)})"
