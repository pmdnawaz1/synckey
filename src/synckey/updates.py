"""Cached, offline-safe PyPI update check and install-method detection."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .catalog import load_protocols_seed
from .config import home

PYPI_URL = str(load_protocols_seed().get("sources", {}).get("pypi", "https://pypi.org/pypi/synckey/json"))
CACHE_FILE = "update_check.json"
DEFAULT_TTL_SECONDS = 24 * 3600
REQUEST_TIMEOUT = 1.5


@dataclass(frozen=True)
class UpdateInfo:
    current: str
    latest: str
    upgrade_cmd: str


def _parse_version(ver: str) -> tuple[int, ...] | None:
    if not ver or ver.startswith("0+"):
        return None
    parts = re.findall(r"\d+", ver.split("+", 1)[0].split("-", 1)[0])
    if not parts:
        return None
    return tuple(int(p) for p in parts[:4])


def is_newer(latest: str, current: str) -> bool:
    lv = _parse_version(latest)
    cv = _parse_version(current)
    if lv is None or cv is None:
        return False
    width = max(len(lv), len(cv))
    return lv + (0,) * (width - len(lv)) > cv + (0,) * (width - len(cv))


def detect_upgrade_command(executable: str | None = None) -> str:
    exe = (executable or sys.executable).replace("\\", "/").lower()
    if "/pipx/venvs/" in exe or "/pipx/" in exe:
        return "pipx upgrade synckey"
    if "/uv/tools/" in exe:
        return "uv tool upgrade synckey"
    return "pip install -U synckey"


def _cache_path() -> Path:
    return home() / CACHE_FILE


def _read_cache() -> dict | None:
    path = _cache_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_cache(latest: str | None) -> None:
    path = _cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"checked_at": time.time(), "latest": latest}),
            encoding="utf-8",
        )
    except OSError:
        pass


def fetch_latest_version(timeout: float = REQUEST_TIMEOUT) -> str | None:
    """Query PyPI for the latest synckey release. Returns None on any error."""
    import urllib.request

    req = urllib.request.Request(
        PYPI_URL,
        headers={"Accept": "application/json", "User-Agent": f"synckey/{__version__}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            payload = json.loads(resp.read().decode("utf-8"))
        latest = payload.get("info", {}).get("version")
        return str(latest).strip() if latest else None
    except Exception:
        return None


def check_for_update(
    *,
    current: str | None = None,
    ttl: float = DEFAULT_TTL_SECONDS,
    allow_network: bool = True,
    force: bool = False,
) -> UpdateInfo | None:
    """Return ``UpdateInfo`` when a newer PyPI release is known, else None.

    Never raises and never blocks startup if offline. Opt out with
    ``SYNCKEY_NO_UPDATE_CHECK=1``.
    """
    if os.environ.get("SYNCKEY_NO_UPDATE_CHECK", "").strip().lower() in ("1", "true", "yes"):
        return None

    cur = current or __version__
    if _parse_version(cur) is None:
        return None

    cached = _read_cache()
    latest: str | None = None
    fresh = False
    if cached and not force:
        checked_at = cached.get("checked_at", 0)
        if isinstance(checked_at, (int, float)) and time.time() - checked_at < ttl:
            latest = cached.get("latest")
            fresh = True

    if not fresh and allow_network:
        latest = fetch_latest_version()
        _write_cache(latest)
    elif not fresh and cached:
        latest = cached.get("latest")

    if isinstance(latest, str) and is_newer(latest, cur):
        return UpdateInfo(current=cur, latest=latest, upgrade_cmd=detect_upgrade_command())
    return None


def format_update_text(info: UpdateInfo) -> str:
    return f"Update available: {info.current} -> {info.latest}. Upgrade: {info.upgrade_cmd}"


def format_update_markup(info: UpdateInfo) -> str:
    return (
        f"[yellow]Update available:[/] {info.current} -> [bold green]{info.latest}[/]  "
        f"Run: [bold cyan]{info.upgrade_cmd}[/]"
    )
