import json
import os
import sys

import pytest
from fastapi.testclient import TestClient

from synckey import dashboard
from synckey.server import create_app

from .helpers import AUTH, add_key


def test_dashboard_requires_auth_and_shows_live_rpm_without_secrets(ctx):
    kid = add_key(ctx)
    with TestClient(create_app(ctx)) as client:
        assert client.get("/v1/status").status_code == 401
        client.headers.update(AUTH)
        first = dashboard.snapshot(client)
        assert first["keys"][0]["rpm"] == 0
        ctx.pool.consume(kid)
        ctx.pool.on_rate_limit(kid, 60)
        second = dashboard.snapshot(client)
        assert second["keys"][0]["rpm"] == 1
        assert second["keys"][0]["health"] == "COOLING"
        assert second["keys"][0]["cooldown"] > 0
        assert "private-" not in json.dumps(second)
        assert not ctx.pool._cursor


@pytest.mark.skipif(os.name == "nt", reason="POSIX terminal")
def test_keyboard_restores_terminal_after_interrupt(monkeypatch):
    import pty
    import termios

    master, slave = pty.openpty()
    with os.fdopen(master, "wb", buffering=0) as output, os.fdopen(slave) as terminal:
        monkeypatch.setattr(sys, "stdin", terminal)
        before = termios.tcgetattr(slave)
        with pytest.raises(KeyboardInterrupt), dashboard.keyboard():
            output.write(b"1234PRQ")
            assert "".join(dashboard._read_key(1) for _ in range(7)) == "1234prq"
            raise KeyboardInterrupt
        assert termios.tcgetattr(slave) == before
