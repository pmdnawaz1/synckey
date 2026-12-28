"""Scoped application identities, usage accounting and request traces."""

import hmac
import json
import logging
import secrets
import sqlite3
import time
from contextvars import ContextVar
from datetime import datetime, timezone

from .db import sha256
from .logs import log_request_line

current = ContextVar("gateway_request", default=None)
INFERENCE = {"/v1/chat/completions", "/v1/completions", "/v1/embeddings", "/v1/audio/transcriptions"}


def authenticate(ctx, request):
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header[:7].lower() == "bearer " else header.strip()
    if not token:
        return False
    digest = sha256(token)
    if hmac.compare_digest(digest, ctx.unified_key_hash() or ""):
        request.state.owner = 0
    else:
        row = ctx.db.conn.execute(
            "SELECT id,batch FROM clients WHERE digest=? AND enabled=1", (digest,)
        ).fetchone()
        if not row:
            return False
        path = request.scope["path"]
        if path.startswith("/v1/batches") and not row["batch"]:
            return False
        if path not in INFERENCE and path not in ("/v1/models", "/v1/batches") and not path.startswith(
            ("/v1/requests/", "/v1/batches/", "/v1/traces/")
        ):
            return False
        request.state.owner = row["id"]
    if current.get() is not None:
        current.get()["owner"] = request.state.owner
    return True


def can_spend(ctx, provider):
    owner = (current.get() or {}).get("owner", 0)
    limits = ctx.settings.budgets.get(provider, {})
    client = None
    if owner:
        client = ctx.db.conn.execute("SELECT * FROM clients WHERE id=? AND enabled=1", (owner,)).fetchone()
        if not client:
            return False
    today = datetime.now(timezone.utc).date().isoformat()
    for column, key, budget in (("owner", owner, client), ("provider", provider, limits)):
        if not budget or not any(dict(budget).get(k) for k in ("daily", "monthly")):
            continue
        daily, monthly = ctx.db.conn.execute(
            f"SELECT SUM(CASE WHEN day=? THEN usd ELSE 0 END), SUM(usd) FROM spend "
            f"WHERE {column}=? AND day>=?", (today, key, today[:7]+"-01")
        ).fetchone()
        for period, total in (("daily", daily), ("monthly", monthly)):
            if period in budget.keys() and budget[period] and (total or 0) >= budget[period]:
                return False
    return True


def begin(ctx, path, owner=0, job=None):
    return current.set({
        "id": "req_"+secrets.token_hex(16), "ts": time.time(), "path": path,
        "owner": owner, "job": job, "attempts": [], "_ctx": ctx,
    })


def attempt_started(attempt, model):
    trace = current.get()
    if trace is not None:
        trace["attempts"].append({"provider": attempt.provider_id, "model": model,
                                  "key_id": attempt.key_id, "status": 502})


def outcome(status, cost, latency, tokens: int = 0, error: str | None = None):
    trace = current.get()
    if not trace or not trace["attempts"]:
        return
    item = trace["attempts"][-1]
    item.update(status=status, latency_ms=latency, cost_usd=cost, tokens=tokens)
    if error:
        trace["error"] = error[:120]
    if cost and cost > 0:
        db = trace["_ctx"].db.conn
        day = datetime.now(timezone.utc).date().isoformat()
        with db:
            db.execute(
                "INSERT INTO spend VALUES (?,?,?,?) ON CONFLICT(day,owner,provider) "
                "DO UPDATE SET usd=usd+excluded.usd", (day, trace["owner"], item["provider"], cost)
            )


def finish(token, status):
    trace = current.get()
    current.reset(token)
    ctx = trace.pop("_ctx")
    trace["status"] = status
    trace["elapsed_ms"] = int((time.time() - trace["ts"]) * 1000)
    if trace["attempts"] and status == 200:
        trace["status"] = trace["attempts"][-1]["status"]
    if ctx.settings.json_logs:
        print(json.dumps(trace, separators=(",", ":")), flush=True)
    last_attempt = trace["attempts"][-1] if trace["attempts"] else {}
    tokens = last_attempt.get("tokens")
    log_request_line(
        method=trace.get("method", "POST"),
        path=trace["path"],
        status=trace["status"],
        elapsed_ms=trace["elapsed_ms"],
        provider=last_attempt.get("provider"),
        model=last_attempt.get("model") or trace.get("requested_model"),
        key_id=last_attempt.get("key_id"),
        tokens=tokens,
        error=trace.get("error"),
    )
    if trace["path"] not in INFERENCE or status == 401:
        return
    try:
        with ctx.db.conn:
            ctx.db.conn.execute("INSERT INTO traces VALUES(?,?,?,?,?)", (
                trace["id"], trace["ts"], trace["owner"], trace["status"], json.dumps(trace)))
    except sqlite3.Error:
        logging.getLogger(__name__).warning("Could not persist request trace")


class TraceMiddleware:
    def __init__(self, app, ctx):
        self.app, self.ctx = app, ctx

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        method = scope.get("method", "GET")
        is_inference = path in INFERENCE
        if not is_inference:
            started = time.perf_counter()
            status = 500

            async def wrapped_other(message):
                nonlocal status
                if message["type"] == "http.response.start":
                    status = message["status"]
                await send(message)

            try:
                await self.app(scope, receive, wrapped_other)
            finally:
                # Keep logs tiny: skip 2xx polling reads unless log_level=debug.
                if (
                    status >= 400
                    or path.startswith("/v1/admin/")
                    or (method == "POST" and path == "/v1/batches")
                    or self.ctx.settings.log_level == "debug"
                ):
                    log_request_line(
                        method=method,
                        path=path,
                        status=status,
                        elapsed_ms=int((time.perf_counter() - started) * 1000),
                    )
            return
        token = begin(self.ctx, path)
        current.get()["method"] = method
        status = 500

        async def wrapped(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message["headers"].append((b"x-request-id", current.get()["id"].encode()))
            await send(message)

        try:
            await self.app(scope, receive, wrapped)
        finally:
            finish(token, status)
