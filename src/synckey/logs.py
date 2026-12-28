"""Compact rotating gateway logging with age- and size-based retention.

Logs live at ``$SYNCKEY_HOME/gateway.log`` (plus rotated ``gateway.log.1`` ..).
Entries are single-line, compact, and never contain API keys, prompts, or
response bodies.

Defaults keep disk usage small:
    log_level          = "info"   (debug | info | warning | error)
    log_retention_days = 30       (auto-delete rotated files & prune old lines)
    log_max_mb         = 5.0      (rotate once gateway.log reaches this size)
    log_backups        = 2        (max ~15 MB total across active + rotated)
"""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_NAME = "gateway.log"
LOGGER_NAME = "synckey"
_LEVEL_SHORT = {"DEBUG": "D", "INFO": "I", "WARNING": "W", "ERROR": "E", "CRITICAL": "C"}
_LINE_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
_TIME_FMT = "%Y-%m-%d %H:%M:%S"


class _CompactFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=timezone.utc).strftime(_TIME_FMT)
        lvl = _LEVEL_SHORT.get(record.levelname, record.levelname[:1])
        msg = record.getMessage().replace("\n", " ").strip()
        if record.exc_info and record.levelno >= logging.ERROR:
            exc_type = record.exc_info[0].__name__ if record.exc_info[0] else "Error"
            msg = f"{msg} ({exc_type})"
        return f"{ts} {lvl} {msg}"


def log_path(home_dir: Path) -> Path:
    return Path(home_dir) / LOG_NAME


def log_files(home_dir: Path) -> list[Path]:
    """Return gateway.log and any rotated gateway.log.* files, newest first."""
    base = Path(home_dir)
    if not base.exists():
        return []
    files: list[Path] = []
    primary = base / LOG_NAME
    if primary.is_file():
        files.append(primary)
    rotated = sorted(
        (p for p in base.iterdir() if p.is_file() and p.name.startswith(LOG_NAME + ".")),
        key=lambda p: p.name,
    )
    return files + rotated


def _parse_line_ts(line: str) -> float | None:
    m = _LINE_TS_RE.match(line)
    if not m:
        return None
    try:
        dt = datetime.strptime(m.group(1), _TIME_FMT).replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def prune_old_logs(home_dir: Path, retention_days: int) -> int:
    """Remove rotated logs and trim lines older than ``retention_days``.

    Setting ``retention_days`` to ``0`` disables age-based deletion.
    Returns the number of rotated files removed.
    """
    if retention_days <= 0:
        return 0
    cutoff = time.time() - retention_days * 86400
    removed = 0
    base = Path(home_dir)
    if not base.exists():
        return 0

    for path in list(base.iterdir()):
        if path.is_file() and path.name.startswith(LOG_NAME + "."):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                pass

    primary = base / LOG_NAME
    if primary.is_file():
        try:
            with primary.open("r", encoding="utf-8", errors="replace") as fh:
                first = fh.readline()
                first_ts = _parse_line_ts(first)
                if first_ts is None or first_ts >= cutoff:
                    return removed
                kept = []
                for line in fh:
                    ts = _parse_line_ts(line)
                    if ts is None or ts >= cutoff:
                        kept.append(line)
                        kept.extend(fh)
                        break
            tmp = primary.with_suffix(".log.prune.tmp")
            tmp.write_text("".join(kept), encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(primary)
        except OSError:
            pass
    return removed


@dataclass
class LogStorageInfo:
    path: Path
    files: list[Path]
    total_bytes: int
    retention_days: int
    max_mb: float
    backups: int
    max_total_mb: float
    level: str
    oldest_ts: float | None


def log_storage_stats(home_dir: Path, settings) -> LogStorageInfo:
    files = log_files(home_dir)
    total = 0
    oldest: float | None = None
    for f in files:
        try:
            st = f.stat()
            total += st.st_size
            with f.open("r", encoding="utf-8", errors="replace") as fh:
                first = fh.readline()
            ts = _parse_line_ts(first) or st.st_mtime
            if oldest is None or ts < oldest:
                oldest = ts
        except OSError:
            continue
    max_mb = float(settings.log_max_mb)
    backups = int(settings.log_backups)
    return LogStorageInfo(
        path=log_path(home_dir),
        files=files,
        total_bytes=total,
        retention_days=int(settings.log_retention_days),
        max_mb=max_mb,
        backups=backups,
        max_total_mb=max_mb * (backups + 1),
        level=str(settings.log_level).lower(),
        oldest_ts=oldest,
    )


def configure_logging(settings, home_dir: Path, *, to_stdout: bool = False) -> logging.Logger:
    """Attach compact rotating file logging to the ``synckey`` logger."""
    home_dir = Path(home_dir)
    home_dir.mkdir(parents=True, exist_ok=True)
    prune_old_logs(home_dir, int(settings.log_retention_days))

    level_name = str(getattr(settings, "log_level", "info")).upper()
    level = getattr(logging, level_name, logging.INFO)

    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False

    # Avoid duplicating handlers if create_app() is called multiple times (tests).
    for handler in list(logger.handlers):
        if getattr(handler, "_synckey_managed", False):
            logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass

    fmt = _CompactFormatter()
    target = log_path(home_dir)
    max_bytes = max(64 * 1024, int(float(settings.log_max_mb) * 1024 * 1024))
    backup_count = max(0, int(settings.log_backups))

    file_handler = RotatingFileHandler(
        target,
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(fmt)
    file_handler._synckey_managed = True  # type: ignore[attr-defined]
    logger.addHandler(file_handler)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass

    if to_stdout:
        stream_handler = logging.StreamHandler()
        stream_handler.setLevel(level)
        stream_handler.setFormatter(fmt)
        stream_handler._synckey_managed = True  # type: ignore[attr-defined]
        logger.addHandler(stream_handler)

    for noisy in ("httpx", "httpcore", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    return logger


def format_bytes(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.2f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes} B"


def log_request_line(
    *,
    method: str,
    path: str,
    status: int,
    elapsed_ms: int,
    provider: str | None = None,
    model: str | None = None,
    key_id: int | None = None,
    tokens: int | None = None,
    error: str | None = None,
) -> None:
    """Emit one short, secret-free request summary line."""
    log = logging.getLogger(LOGGER_NAME + ".gateway")
    parts = [f"{method} {path} {status}"]
    if provider or model:
        target = f"{provider}/{model}" if (provider and model) else (provider or model)
        parts.append(str(target))
    if key_id is not None:
        parts.append(f"k#{key_id}")
    parts.append(f"{elapsed_ms}ms")
    if tokens:
        parts.append(f"{tokens}tok")
    if error:
        short = error.replace("\n", " ").strip()[:80]
        parts.append(f"err={short}")
    msg = " ".join(parts)
    if status >= 500:
        log.error(msg)
    elif status >= 400:
        log.warning(msg)
    else:
        log.info(msg)


def read_log_lines(home_dir: Path, *, limit: int = 50, errors_only: bool = False) -> list[str]:
    """Read the last ``limit`` lines across rotated logs + active gateway.log."""
    files = list(reversed(log_files(home_dir)))  # oldest first
    if not files:
        return []
    lines: list[str] = []
    for f in files:
        try:
            with f.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.rstrip("\n")
                    if not line:
                        continue
                    if errors_only and not (" W " in line[:26] or " E " in line[:26] or " C " in line[:26]):
                        continue
                    lines.append(line)
        except OSError:
            continue
    return lines[-max(1, limit):]
