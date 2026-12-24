---
title: Troubleshooting
description: Diagnose connection, authentication, routing, and provider failures.
---

## Check the gateway first

```bash
curl -i http://127.0.0.1:8787/healthz
synckey status
synckey keys
synckey events --limit 20
```

Run the CLI under the gateway's state directory. A service may have a different home directory from your terminal account.

## Connection refused

Start `synckey serve --foreground` and read its startup output. By default it binds to `127.0.0.1:8787`. If another process owns that port, use `synckey serve --port 9000` and set the client URL to match. For remote access, check the reverse proxy and its connection to the gateway.

## HTTP 401

If the gateway rejects the unified key, verify that the client sends the current key with the `Bearer` scheme. A provider key cannot authenticate to the gateway. If the problem started after `synckey renew` or `synckey setup --force`, update your app's secret. If the error is from the upstream, use `synckey test` and inspect the provider key state in `synckey keys`.

## Model not found or no available keys

Run `synckey models --refresh`, verify the exact upstream model ID, and check that your provider account has access. A model in the index can still have no usable key. Check for disabled or dead keys and confirm that the model supports the endpoint you are calling.

## HTTP 202 or HTTP 429

A 202 means your [opt-in request](deferred-requests.md) is queued or running. Poll the path in the response with the same credential. A 429 means the request was rate limited. Wait for `Retry-After` when present. For repeated cooldowns, inspect recent events, reduce concurrency, and compare local key caps with the provider account's limits.

## HTTP 413 or a failed stream

For JSON, check the body limit in `gateway.max_json_body_bytes`; for audio, check the multipart size. Providers can also enforce per-request token or file limits. [Troubleshoot streaming and request limits](opencode-and-request-limits.md) to separate the gateway limit from the provider's limit and recover the upstream error.

## Diagnostics

```bash
synckey config validate
synckey doctor
synckey explain groq/llama-3.3-70b-versatile
```

Doctor checks the database, stored credentials and local gateway health without
sending inference requests. Explain previews stored routes without consuming
quota. Inference responses include `X-Request-ID` for trace lookup. Set
`json_logs = true` under `[gateway]` to emit JSON request records on stdout.
These include identifiers, models, timing, attempts and statuses. Keep logs
private. Prompts, response text and API credentials are excluded.
