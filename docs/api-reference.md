---
title: API reference
description: Find gateway endpoints and see how deferred requests work.
section: Reference
nav_order: 40
---

The gateway runs at `http://localhost:8787` by default. Send your unified key as `Authorization: Bearer YOUR_SYNCKEY_KEY` for every endpoint except `/healthz`.

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/healthz` | Check whether the gateway is up. |
| GET | `/v1/models` | List models. |
| POST | `/v1/chat/completions` | Send chat messages. Set `stream` to `true` for streaming. |
| POST | `/v1/embeddings` | Turn input into vectors. |
| POST | `/v1/completions` | Send a legacy text completion request. |
| POST | `/v1/audio/transcriptions` | Turn audio into text. |
| GET | `/v1/status` | Read live key health, RPM and recent traffic. |
| GET | `/v1/usage` | Check usage totals. |
| GET | `/v1/events` | Read recent routing events. |
| GET | `/v1/requests/{id}` | Check a deferred request. |

## Transcribe audio

Send a multipart form with a file and a transcription model supported by one of your configured providers. This example uses OpenAI.

```bash
curl http://localhost:8787/v1/audio/transcriptions \
  -H 'Authorization: Bearer YOUR_SYNCKEY_KEY' \
  -F 'model=openai/whisper-1' \
  -F 'file=@recording.wav'
```

## Check a deferred request

By default JSON requests wait up to 30 seconds for capacity. Set `capacity_wait` under `[gateway]` to change this. If the wait would exceed the limit, retry after the number of seconds in the HTTP 429 `Retry-After` header.

Clients upgrading from v0.2.3 must add `X-Synckey-Defer: true` or `Prefer: respond-async` to opt into queueing. This applies to non-streaming JSON requests when the queue is enabled. A ready key still serves the request immediately.

If the gateway returns HTTP 202 with a `result_url`, wait the number of seconds in `retry_after` and send an authenticated GET to that URL. A 202 means the request is still waiting or running. A 200 contains the finished JSON response.

## Submit and collect a batch

Use the setup key or an application key issued with `synckey clients create NAME --batch`.
Batch submission uses inline JSON. The queue must be enabled.

```bash
curl -s http://127.0.0.1:8787/v1/batches \
  -H "Authorization: Bearer $SYNCKEY_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"requests":[
    {"custom_id":"a","url":"/v1/chat/completions","body":{"model":"groq/llama-3.3-70b-versatile","messages":[{"role":"user","content":"Summarize snow in one word."}]}},
    {"custom_id":"b","url":"/v1/embeddings","body":{"model":"openai/text-embedding-3-small","input":"snow"}}
  ]}'
```

Submit 1–1,000 items within the configured request size and queue capacity.
Each item needs a unique `custom_id` and a non-streaming `body` with a model.
The default method is POST. Supported paths are chat completions, completions
and embeddings. Validation is atomic. Each item runs independently after admission.

HTTP 202 includes `id`, `total` and `result_url`. Poll `GET /v1/batches/{id}`
with the same credential. Use `offset` and `limit` to page through items
(default 50, maximum 100). The response includes status counts and item results.
HTTP 202 means work remains. HTTP 200 means every item is terminal. Check each
item for a response or error. The result TTL starts when the last item finishes.
Queued inputs and completed results are stored in the local SQLite database.

## Trace a request

Read `X-Request-ID` on an inference response, then call `GET /v1/traces/{id}`.
Wait until the stream finishes before retrieving its trace. Each trace contains
the requested model, actual attempts, selected providers, key IDs and status.
A queued submission records its job ID. The worker records execution separately.

## Administration

The setup key is required for the following routes.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/metrics` | Prometheus gauges for retained requests, tokens, costs, errors and jobs |
| POST | `/v1/admin/jobs/{id}/cancel` | Cancel a queued job |
| POST | `/v1/admin/jobs/{id}/retry` | Requeue a failed or cancelled job |
| POST | `/v1/admin/keys/{id}/disable` | Exclude a key from new requests |
| POST | `/v1/admin/keys/{id}/enable` | Clear the stored unhealthy state and enable a key |
