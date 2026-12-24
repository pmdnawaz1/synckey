---
title: Streaming and request limits
description: Diagnose failed streams and oversized requests from clients such as OpenCode.
section: Operate
nav_order: 130
---

Long agent sessions can send tool outputs, past messages, and other context in every chat request. If a stream fails or reports `All N attempts failed`, inspect the same request without streaming to see the HTTP error and response body.

## Reproduce without streaming

Save a sanitized copy of the failing JSON request as `request.json` and set `"stream": false`. Keep its model and routing headers when they matter to the reproduction. Remove credentials and private data from any copy you share.

```bash
curl -i http://127.0.0.1:8787/v1/chat/completions \
  -H "Authorization: Bearer ${SYNCKEY_API_KEY}" \
  -H 'Content-Type: application/json' \
  --data-binary @request.json
```

## Distinguish the limits

| Limit | How to respond |
| --- | --- |
| Gateway JSON byte limit | The default is 8 MiB. Remove large fields or tune `gateway.max_json_body_bytes` if your service should accept larger bodies. |
| Provider per-request limit | Reduce the context sent in one request or use a model and provider that support it. Raising the gateway body limit does not change provider quotas. |
| Provider rate limit | Follow `Retry-After` when present. Check cooldown and local caps with `synckey status` and `synckey keys`. |
| Rejected message field | Check the upstream error for a field name. For example, some providers reject replayed reasoning fields in assistant messages. Verify the gateway version and inspect the exact payload if that error persists. |

For long-running agents, start a fresh conversation when context grows too large, compact the history if your client supports it, and keep tool outputs bounded. Check `synckey version` in the service's Python environment if your terminal and gateway appear to behave differently.
