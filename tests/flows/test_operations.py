import json
import time

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from synckey.cli import app
from synckey.config import Settings, config_path
from synckey.policy import ordered, update_catalog, CATALOG_URL
from synckey.server import create_app
from synckey.tiers import model_price, model_tier, load_overrides, HIGH

from .helpers import AUTH, BODY, CHAT, URL, add_key


def issue(name, *options):
    result = CliRunner().invoke(app, ["clients", "create", name, *options])
    assert result.exit_code == 0, result.output
    return {"Authorization": "Bearer " + result.output.strip()}


@respx.mock
def test_application_budget_trace_isolation_and_revocation(ctx):
    add_key(ctx)
    owner = issue("editor", "--daily", "0.001")
    other = issue("reader")
    ctx.settings.json_logs = True
    upstream = respx.post(URL).respond(200, json={"choices": [], "usage": {"prompt_tokens": 100000}})
    with TestClient(create_app(ctx)) as client:
        result = client.post(CHAT, headers=owner, json={**BODY, "messages": [{"role":"user","content":"private-text"}]})
        assert result.status_code == 200
        trace = "/v1/traces/" + result.headers["x-request-id"]
        detail = client.get(trace, headers=owner)
        assert detail.status_code == 200 and "private-text" not in detail.text
        assert detail.json()["attempts"][0]["provider"] == "groq"
        assert client.get(trace, headers=other).status_code == 404
        assert client.get("/v1/status", headers=owner).status_code == 401
        assert client.get("/metrics", headers=owner).status_code == 401
        assert "synckey_jobs_queued" in client.get("/metrics", headers=AUTH).text
        assert client.post(CHAT, headers=owner, json=BODY).status_code == 402
        assert upstream.call_count == 1
        assert CliRunner().invoke(app, ["clients", "revoke", "editor"]).exit_code == 0
        assert client.get(trace, headers=owner).status_code == 401


@respx.mock
def test_batch_is_atomic_scoped_and_returns_mixed_results(ctx):
    add_key(ctx)
    owner, other = issue("batcher", "--batch"), issue("other", "--batch")
    denied = issue("interactive")
    ctx.settings.deferred_poll = 0.05
    requests = [{"custom_id": "a", "body": BODY}, {"custom_id": "b", "body": {"model":"invalid-model"}}]
    respx.post(URL).respond(200, json={"choices": []})
    with TestClient(create_app(ctx)) as client:
        def submit(headers, items):
            return client.post("/v1/batches", headers=headers, json={"requests": items})
        assert submit(denied, requests).status_code == 401
        assert submit(owner, [requests[0]]*2).status_code == 400
        assert ctx.db.count_deferred() == 0
        response = submit(owner, requests)
        assert response.status_code == 202
        url = response.json()["result_url"]
        assert client.get(url, headers=other).status_code == 404
        deadline = time.monotonic()+5
        while True:
            poll = client.get(url, headers=owner)
            if poll.status_code != 202:
                break
            assert time.monotonic() < deadline
            time.sleep(0.02)
        assert poll.status_code == 200
        assert poll.json()["counts"] == {"done":1,"error":1}
        good, bad = poll.json()["items"]
        assert good["response"]["choices"] == [] and bad["status_code"] == 404
        assert client.get("/v1/requests/"+good["id"], headers=other).status_code == 404


def test_admin_controls_do_not_allow_client_mutation(ctx):
    kid = add_key(ctx)
    owner = issue("editor")
    with TestClient(create_app(ctx), headers=AUTH) as client:
        url = f"/v1/admin/keys/{kid}/"
        assert client.post(url+"disable", headers=owner).status_code == 401
        assert client.post(url+"disable").status_code == 200
        assert not ctx.pool.candidates("groq")
        assert client.post(url+"enable").status_code == 200
        assert ctx.pool.candidates("groq")
        ctx.db.create_deferred(id="job",path="/completions",body="{}",model="x",
                               provider_hint=None,floor=None,eta=time.time()+300)
        assert client.post("/v1/admin/jobs/job/cancel").status_code == 200
        assert client.post("/v1/admin/jobs/job/retry").status_code == 200
        assert ctx.db.get_deferred("job")["status"] == "queued"


@respx.mock
async def test_price_catalog_exact_match_manual_precedence_and_outage(ctx):
    ctx.settings.price_tiers = True
    route = respx.get(CATALOG_URL).respond(200, json={"data":[
        {"id":"demo/model","pricing":{"prompt":"0.000002","completion":"0.000006"}}]})
    assert await update_catalog(ctx) == 1
    assert model_price("demo/model") == (2, 6)
    assert model_price("model") is None
    assert model_tier("demo/model") == HIGH
    route.respond(503)
    assert await update_catalog(ctx) == 0
    assert model_price("demo/model") == (2, 6)
    load_overrides({}, {"demo/model":[9,10]})
    assert model_price("demo/model") == (9,10)


@pytest.mark.parametrize("strategy,first", [("priority","a"),("latency","b"),("reliability","a"),("cost","b")])
def test_policy_orders_providers_by_selected_measure(ctx, strategy, first):
    ctx.settings.strategy = strategy
    load_overrides({}, {"a/model":[4,8],"b/model":[1,2]})
    with ctx.db.conn:
        ctx.db.conn.executemany("INSERT INTO usage(ts,provider,model,latency_ms,status_code) VALUES(1,?,'model',?,?)",
                                [("a",100,200),("b",10,500)])
    assert ordered(ctx,"model",["a","b"])[0] == first


def test_invalid_settings_do_not_replace_config(synckey_home):
    settings = Settings(strategy="cost",budgets={"groq":{"monthly":12}})
    settings.save()
    before = config_path().read_bytes()
    settings.strategy = "invalid"
    with pytest.raises(ValueError):
        settings.save()
    assert config_path().read_bytes() == before
    assert CliRunner().invoke(app, ["config", "validate"]).exit_code == 0
