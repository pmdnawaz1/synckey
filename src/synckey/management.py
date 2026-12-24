"""Batch submission, owner-isolated results and local operational controls."""

import json
import secrets
import time

from fastapi import Request
from fastapi.responses import JSONResponse, PlainTextResponse

from .deferred import new_request_id
from .request_body import BodyTooLarge, InvalidBody, read_body

PATHS = {"/v1/chat/completions", "/v1/completions", "/v1/embeddings"}


def queue_summary(ctx):
    return [dict(r) for r in ctx.db.conn.execute(
        "SELECT id,status,eta,model,attempts,batch,item FROM deferred "
        "ORDER BY status IN ('queued','running') DESC, created_at DESC LIMIT 30"
    )]


def install_routes(app, ctx):
    from .server import authorized, unauthorized, err

    conn = ctx.db.conn

    @app.get("/v1/traces/{trace_id}")
    async def trace(trace_id: str, request: Request):
        if not authorized(ctx, request):
            return unauthorized()
        row = conn.execute("SELECT owner,data FROM traces WHERE id=?", (trace_id,)).fetchone()
        if not row or request.state.owner and row["owner"] != request.state.owner:
            return err("Trace not found", "not_found_error", 404)
        return json.loads(row["data"])

    @app.post("/v1/batches")
    async def submit(request: Request):
        if not authorized(ctx, request):
            return unauthorized()
        if not ctx.settings.deferred_enabled:
            return err("Queue disabled", "queue_disabled", 409)
        try:
            payload = json.loads(await read_body(request, ctx.settings.max_json_body_bytes))
        except BodyTooLarge:
            return err("Batch too large", "request_too_large", 413)
        except (InvalidBody, ValueError):
            return err("Invalid JSON", "invalid_request_error", 400)
        items = payload.get("requests") if isinstance(payload, dict) else None
        if not isinstance(items, list) or not 1 <= len(items) <= 1000:
            return err("Expected 1 to 1000 requests", "invalid_request_error", 400)
        batch = "batch_" + secrets.token_hex(16)
        rows, seen = [], set()
        for entry in items:
            if not isinstance(entry, dict):
                return err("Expected request objects", "invalid_request_error", 400)
            name, body = entry.get("custom_id"), entry.get("body")
            path = entry.get("url", "/v1/chat/completions")
            if (not isinstance(name, str) or not name or len(name) > 128 or name in seen
                    or not isinstance(path, str) or path not in PATHS or entry.get("method", "POST") != "POST"
                    or not isinstance(body, dict) or body.get("stream")
                    or not isinstance(body.get("model"), str) or not body["model"]
                    or not isinstance(body.get("provider", ""), str)):
                return err("Use unique custom_id values and non-streaming POST bodies with models",
                           "invalid_request_error", 400)
            seen.add(name)
            hint = body.pop("provider", None)
            rows.append((new_request_id(), time.time(), path[3:], json.dumps(body), body["model"],
                         hint, request.state.owner, batch, name))
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if ctx.db.count_deferred("queued") + len(rows) > ctx.settings.deferred_max_queue:
                return err("Queue full", "queue_full", 429, retry_after=max(1, int(ctx.settings.deferred_poll)))
            conn.executemany(
                "INSERT INTO deferred(id,created_at,path,body,model,provider_hint,owner,batch,item,status) "
                "VALUES(?,?,?,?,?,?,?,?,?,'queued')", rows)
        return JSONResponse({"id": batch, "total": len(rows), "result_url": f"/v1/batches/{batch}"}, 202)

    @app.get("/v1/batches/{batch}")
    async def results(batch: str, request: Request, offset: int = 0, limit: int = 50):
        if not authorized(ctx, request):
            return unauthorized()
        owner = request.state.owner
        params = (batch, owner, owner)
        where = " WHERE batch=? AND (?=0 OR owner=?)"
        counts = dict(conn.execute("SELECT status,count(*) FROM deferred"+where+" GROUP BY status", params))
        if not counts:
            return err("Batch not found", "not_found_error", 404)
        rows = conn.execute("SELECT id,item,status,status_code,response,error FROM deferred"+where+
                            " ORDER BY rowid LIMIT ? OFFSET ?", (*params, min(100, max(1, limit)), max(0, offset)))
        items = []
        for row in rows:
            item = {"custom_id": row["item"], "id": row["id"], "status": row["status"],
                    "status_code": row["status_code"], "error": row["error"]}
            if row["response"]:
                try:
                    item["response"] = json.loads(row["response"])
                except ValueError:
                    item["error"] = "Provider returned invalid JSON"
            items.append(item)
        pending = counts.get("queued", 0) + counts.get("running", 0)
        return JSONResponse({"id": batch, "counts": counts, "total": sum(counts.values()), "items": items},
                            202 if pending else 200)

    @app.post("/v1/admin/jobs/{job}/{action}")
    async def control(job: str, action: str, request: Request):
        if not authorized(ctx, request):
            return unauthorized()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if action == "cancel":
                result = conn.execute("UPDATE deferred SET status='error', status_code=409, error='Cancelled', "
                                      "completed_at=? WHERE id=? AND status='queued'", (time.time(), job))
            elif action == "retry" and ctx.settings.deferred_enabled:
                if ctx.db.count_deferred("queued") >= ctx.settings.deferred_max_queue:
                    return err("Queue full", "queue_full", 429, retry_after=1)
                result = conn.execute("UPDATE deferred SET status='queued', failures=0, completed_at=NULL, "
                                      "status_code=NULL, error=NULL, created_at=?, eta=NULL WHERE id=? "
                                      "AND status='error'", (time.time(), job))
            else:
                return err("Action unavailable", "invalid_request_error", 400)
        if not result.rowcount:
            return err("Job is not in the required state", "conflict", 409)
        return {"id": job, "status": "queued" if action == "retry" else "error"}

    @app.post("/v1/admin/keys/{kid}/{action}")
    async def key_control(kid: int, action: str, request: Request):
        if not authorized(ctx, request):
            return unauthorized()
        if action not in ("enable", "disable"):
            return err("Invalid key action", "invalid_request_error", 400)
        if not conn.execute("SELECT 1 FROM keys WHERE id=?", (kid,)).fetchone():
            return err("Key not found", "not_found_error", 404)
        if action == "enable":
            ctx.states.set_live(kid)
        ctx.db.set_key_enabled(kid, action == "enable")
        return {"id": kid, "enabled": action == "enable"}

    @app.get("/metrics")
    async def metrics(request: Request):
        if not authorized(ctx, request):
            return unauthorized()
        from .history import read_history
        from .db import Database
        import asyncio
        usage = await asyncio.to_thread(read_history, ctx.db.path, Database.usage_totals)
        values = {"requests": usage["requests"], "tokens": usage["total_tokens"],
                  "errors": usage["errors"], "cost_usd": usage["cost_usd"]}
        for status in ("queued", "running", "done", "error"):
            values["jobs_"+status] = ctx.db.count_deferred(status)
        lines = []
        for name, value in values.items():
            lines.extend([f"# TYPE synckey_{name} gauge", f"synckey_{name} {value or 0}"])
        return PlainTextResponse("\n".join(lines)+"\n", media_type="text/plain; version=0.0.4")
