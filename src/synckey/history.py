"""Bounded cleanup and independent read connections for dashboard queries."""

import asyncio
import logging
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .db import Database

log = logging.getLogger(__name__)


def purge_batch(path: Path, cutoff: float, limit: int = 500) -> int:
    """Delete at most one batch per history table, never queue or key records."""
    with closing(sqlite3.connect(path, timeout=1)) as conn:
        for table in ("usage", "events", "routing_chains", "traces"):
            with conn:
                conn.execute(
                    f"DELETE FROM {table} WHERE id IN "
                    f"(SELECT id FROM {table} WHERE ts < ? ORDER BY ts LIMIT ?)",
                    (cutoff, limit),
                )
        return conn.total_changes


async def maintain_history(path: Path, days: int):
    while True:
        cutoff = time.time() - days * 86400
        try:
            while await asyncio.to_thread(purge_batch, path, cutoff):
                await asyncio.sleep(0.05)
        except sqlite3.Error:
            log.exception("History cleanup failed, retrying in one hour")
        await asyncio.sleep(3600)


def read_history(path: Path, query, *args):
    with closing(Database(path, read_only=True)) as db:
        return query(db, *args)


def dashboard_rows(db):
    return db.key_stats(), db.recent_usage(6), db.recent_routing_chains(15)
