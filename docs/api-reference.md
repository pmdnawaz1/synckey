---
title: API reference
description: Look up gateway endpoints, request headers, and HTTP status codes.
---

Use `http://127.0.0.1:8787` as the base URL for raw HTTP calls with the default settings. Use `http://127.0.0.1:8787/v1` for OpenAI-compatible SDKs.

## Endpoints

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/healthz` | Reports gateway health, provider IDs, indexed model count, and key counts. |
| GET | `/v1/status` | Inspect live gateway status with the unified key. |
| GET | `/v1/models` | Lists indexed model and provider pairs, including known tier labels. |
| POST | `/v1/chat/completions` | Sends chat messages. Supports streaming with `"stream": true`. |
| POST | `/v1/embeddings` | Forwards supported embedding inputs. |
| POST | `/v1/completions` | Forwards legacy text completion prompts. Supports streaming when the provider does. |
| POST | `/v1/audio/transcriptions` | Accepts multipart audio and returns a transcription. |
| GET | `/v1/requests/{id}` | Returns the state or result of a deferred request. |
| POST | `/v1/batches` | Submit a [batch](batches.md). |
| GET | `/v1/batches/{id}` | Page through results and errors. |
| GET | `/v1/traces/{id}` | Inspect attempts for a request ID. |
| GET | `/v1/usage` | Returns recorded totals for requests, errors, tokens, audio duration, and estimated cost. |
| GET | `/v1/events?limit=50` | Lists recent routing and key events. |

Use an application key for inference, models and its own jobs and traces. [Batch submission and polling](batches.md) require batch permission. Status, usage, events, metrics and administrative routes require the setup key.

## Request headers

| Header | When to send it |
| --- | --- |
| `Authorization: Bearer YOUR_SYNCKEY_KEY` | All listed endpoints except `/healthz`. |
| `Content-Type: application/json` | Chat, embeddings, and legacy completion POSTs. |
| `X-Synckey-Defer: true` or `Prefer: respond-async` | Allow [queued responses](deferred-requests.md) for non-streaming JSON when capacity runs out. |
| `X-Provider: PROVIDER_ID` | Optionally prefer a provider for JSON requests or pin one for transcription. |
| `X-Quality-Floor: TIER` | Optionally set the model substitution floor on JSON requests. Use `frontier`, `high`, `mid`, or `low`. |

For multipart requests, let your HTTP client set the content type and boundary. See [Audio transcription](transcription.md).

## JSON bodies

Chat requests accept an OpenAI-style `messages` array. An explicit `model` is recommended unless you configured a default. Embeddings accept `input`, and legacy completions accept `prompt`. Provider-specific options are subject to the upstream API and model.

```bash
curl -i http://127.0.0.1:8787/v1/chat/completions \
  -H "Authorization: Bearer ${SYNCKEY_API_KEY}" \
  -H 'Content-Type: application/json' \
  -d '{"model":"default","messages":[{"role":"user","content":"Hello!"}],"stream":false}'
```

Swap in an embedding model your account has access to when using `/v1/embeddings`. For example, send `{"model":"EMBEDDING_MODEL_ID","input":"hello"}` to that endpoint.

## Responses and errors

| Status | Meaning |
| --- | --- |
| 200 | Success. Typical JSON responses use the upstream format. Active streams send chunks. |
| 202 | Queued or running. Send an authenticated GET to `result_url`. |
| 400 | Invalid body, missing model and default, or a request the upstream rejected. |
| 401 | The gateway could not authenticate the request, or an upstream authentication error was returned. Check the response and key state. |
| 402 | Eligible routes exceed a configured spending limit. |
| 404 | The model could not be routed, the upstream did not find it, or the deferred ID is unknown or expired. |
| 413 | The body exceeded a gateway limit or the request exceeded a provider's request limit. |
| 429 | Rate limited or queue full. Use `Retry-After` when supplied. |
| 503 | The route has no usable key or the upstream is unavailable. |

Gateway-generated errors use an `error` object with a `message` and `type`. Some upstream errors pass through in the upstream format. Use the HTTP status and response body together for diagnostics.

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
