import time
from threading import Event

import pytest
from fastapi.testclient import TestClient

from synckey import history
from synckey.server import create_app

from .helpers import AUTH


@pytest.mark.parametrize(("days", "expected"), [
    pytest.param(0, 2, id="disabled-by-default"),
    pytest.param(7, 1, id="expire-older-than-week"),
])
def test_gateway_startup_applies_retention_to_reported_usage(ctx, monkeypatch, days, expected):
    now = time.time()
    with ctx.db.conn:
        ctx.db.conn.executemany(
            "INSERT INTO usage(ts, provider, model, total_tokens) VALUES (?, 'groq', 'demo', 10)",
            [(now - 8 * 86400,), (now,)],
        )
    if days:
        ctx.settings.history_days = days

    finished = Event()
    purge = history.purge_batch

    def observe_cleanup(*args):
        removed = purge(*args)
        if not removed:
            finished.set()
        return removed

    monkeypatch.setattr(history, "purge_batch", observe_cleanup)
    with TestClient(create_app(ctx), headers=AUTH) as client:
        if days:
            assert finished.wait(timeout=5), "Startup retention never finished"
        usage = client.get("/v1/usage")
        status = client.get("/v1/status")
        assert usage.status_code == status.status_code == 200
        assert usage.json()["requests"] == expected
        assert usage.json()["total_tokens"] == 10 * expected
        assert len(status.json()["recent"]) == expected
    assert ctx.db.usage_totals()["requests"] == expected
