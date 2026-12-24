import json
import time

import respx
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from synckey import refresh
from synckey.cli import app
from synckey.config import config_path
from synckey.server import create_app

from .helpers import AUTH, CHAT, URL, add_key


def wait_for_status(client, field, expected):
    deadline = time.monotonic() + 5
    while True:
        response = client.get("/v1/status")
        assert response.status_code == 200
        actual = response.json()[field]
        if expected(actual):
            return
        assert time.monotonic() < deadline, (field, actual)
        time.sleep(0.02)


@respx.mock
def test_running_gateway_applies_cli_default_and_keeps_it_during_invalid_reload(ctx, monkeypatch):
    monkeypatch.setattr(refresh, "POLL_SECONDS", 0.02)
    add_key(ctx)
    ctx.router.merge_provider_models("groq", ["custom-model"])
    upstream = respx.post(URL).respond(200, json={"choices": []})
    runner = CliRunner()

    with TestClient(create_app(ctx), headers=AUTH) as client:
        assert client.post(CHAT, json={"messages": []}).status_code == 400
        for args in (["alias", "quick", "custom-model"], ["set-default", "quick"]):
            result = runner.invoke(app, ["config", *args])
            assert result.exit_code == 0, result.output
        wait_for_status(client, "default", lambda value: value == "quick")

        config_path().write_text("[invalid", encoding="utf-8")
        wait_for_status(client, "settings_error", bool)
        response = client.post(CHAT, json={"messages": []})
        assert response.status_code == 200
        assert json.loads(upstream.calls.last.request.content)["model"] == "custom-model"

        config_path().write_text("[routing]\npriority = ['groq']", encoding="utf-8")
        wait_for_status(client, "settings_error", lambda value: value is None)
        assert client.get("/v1/status").json()["default"] == "quick"
