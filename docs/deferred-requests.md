---
title: Deferred requests
description: Handle HTTP 202 when the gateway queues a JSON request.
section: Reference
nav_order: 90
---

When eligible keys exist but none has immediate capacity, synckey can store a JSON request in SQLite and process it once capacity returns. The caller gets HTTP 202 and a request ID.

## Read the queue response

A response can look like this. Treat `result_url` as the relative path to poll on the same gateway.

```json
{
  "id": "defer_abc123",
  "object": "chat.deferred",
  "status": "queued",
  "model": "my-chat-model",
  "retry_after": 28,
  "result_url": "/v1/requests/defer_abc123"
}
```

Wait for the delay in `Retry-After` or `retry_after`. Then send an authenticated GET using the same unified key.

```bash
curl -i http://127.0.0.1:8787/v1/requests/defer_abc123 \
  -H "Authorization: Bearer ${SYNCKEY_API_KEY}"
```

## Interpret the poll result

| Status | Client action |
| --- | --- |
| 202 | The job is queued or running. Wait for the latest retry interval and poll again. |
| 200 | Read the completed JSON response. |
| 404 | The ID may be wrong or the stored result may have expired. |
| Other 4xx or 5xx | Read the error envelope. A terminal deferred error includes the request ID. |

Keep a client-side polling deadline. A 202 means the original POST was accepted, so sending the same POST again can create a duplicate request. Deferred responses are complete JSON even if the initial client requested streaming.

## Operate the queue

Use `synckey deferred list` to inspect recent jobs and `synckey deferred get ID` to inspect a specific job. The waiting limit defaults to 1,000 jobs. Completed responses are retained for one hour by default. See [Configuration](configuration.html) to tune the queue or disable it if your client needs an immediate success or error.

Queued request bodies and stored results can contain prompts and other application data. Protect the SQLite file and any backups accordingly.
