import sqlite3

import pytest

from synckey.config import Settings
from synckey.history import dashboard_rows, purge_batch, read_history


def test_history_disabled_by_default(synckey_home):
    assert Settings.load().history_days == 0
    for invalid in (-1, True, 0.5):
        with pytest.raises(ValueError):
            Settings(history_days=invalid)
    Settings(history_days=90).save()
    assert Settings.load().history_days == 90


def test_cleanup_is_bounded_and_preserves_jobs(ctx):
    db = ctx.db
    db.add_key("groq", "test", ctx.box.seal("key"))
    db.create_deferred(id="pending", path="/chat/completions", body="{}", model=None,
                       provider_hint=None, floor=None, eta=None)
    with db.conn:
        for ts in (1, 2, 3):
            db.conn.execute("INSERT INTO usage(ts,provider,model) VALUES(?,'groq','demo')", (ts,))
            db.conn.execute("INSERT INTO events(ts,type) VALUES(?,'example')", (ts,))
            db.conn.execute("INSERT INTO routing_chains(ts,provider,model,chain) VALUES(?,'groq','demo','ok')", (ts,))
    assert purge_batch(db.path, 3, limit=1) == 3
    assert purge_batch(db.path, 3) == 3
    assert purge_batch(db.path, 3) == 0
    _, recent, chains = read_history(db.path, dashboard_rows)
    for rows in (recent, chains, db.recent_events()):
        assert [row["ts"] for row in rows] == [3]
    assert db.get_deferred("pending")["status"] == "queued"
    assert len(db.list_keys()) == 1
    with pytest.raises(sqlite3.OperationalError):
        read_history(db.path, lambda reader: reader.conn.execute("DELETE FROM keys"))
