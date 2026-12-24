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
