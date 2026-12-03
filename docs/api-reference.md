---
title: API reference
description: Find gateway endpoints and see how deferred requests work.
nav_order: 40
---

By Mahammed Sarfaraz Nawaz Pagala

The gateway runs at `http://localhost:8787` by default. Send your unified key as `Authorization: Bearer YOUR_SYNCKEY_KEY` for every endpoint except `/healthz`.

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/healthz` | Check whether the gateway is up. |
| GET | `/v1/models` | List models. |
| POST | `/v1/chat/completions` | Send chat messages. Set `stream` to `true` for streaming. |
| POST | `/v1/embeddings` | Turn input into vectors. |
| POST | `/v1/completions` | Send a legacy text completion request. |
| POST | `/v1/audio/transcriptions` | Turn audio into text. |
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

If the gateway returns HTTP 202 with a `result_url`, wait the number of seconds in `retry_after` and send an authenticated GET to that URL. A 202 means the request is still waiting or running. A 200 contains the finished JSON response.
