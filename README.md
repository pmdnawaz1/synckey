# synckey

<h1 align="center">
  <img src="https://img.shields.io/github/stars/pmdnawaz1/synckey?style=flat&color=20MDFF" alt="Stars"/>
  <img src="https://img.shields.io/pypi/v/synckey?style=flat&color=20MDFF" alt="PyPI"/>
  <img src="https://img.shields.io/pypi/pyversions/synckey?style=flat&color=20MDFF" alt="Python versions"/>
  <img src="https://img.shields.io/pypi/l/synckey?style=flat&color=20MDFF" alt="License"/>
  <img src="https://img.shields.io/badge/PRs-welcome-brightgreen.svg?style=flat" alt="PRs welcome"/>
  <br/>
  One API key. Every AI model. Zero headaches.
</h1>

<p align="center">
  <img src="https://raw.githubusercontent.com/pmdnawaz1/synckey/main/assets/demo.gif" alt="synckey demo: status, keys cooling, tier-fallback events, live dashboard" width="720"/>
</p>

**synckey** lets your app use Gemini, Groq, OpenAI, Anthropic, Cerebras, Mistral, DeepSeek, xAI, and more — through a single OpenAI-compatible API key. No code changes. No rate limit nightmares. Just one endpoint.

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:8787/v1",
    api_key="sk-synckey-abc123..."      # ← one key for everything
)

# Just works. synckey routes to whichever provider has the model.
client.chat.completions.create(
    model="claude-sonnet-4-6",
    messages=[{"role": "user", "content": "Write me a poem"}]
)
```

---

## Why synckey?

| Problem | synckey Solution |
|---------|------------------|
| Managing 10 different API keys | **One key** for all providers |
| Rate limits breaking production | **Automatic failover** to the next available provider |
| Expensive models during peak | **Tier-based fallback** → uses cheaper models when others are throttled |
| Switching providers mid-code | **Zero code changes** — just change the model name |
| Key rotation nightmares | **One command** to rotate: `synckey renew` |

### Features at a glance

- **One OpenAI-compatible endpoint** — point any SDK at `http://localhost:8787/v1` and forget provider-specific auth.
- **Automatic failover** — retries other keys/providers when one is rate-limited or down.
- **Tier-aware fallback** — FRONTIER → HIGH → MID → LOW, never silently dropping quality below your floor.
- **Deferred requests** — when every key is cooling, synckey queues the request and hands back a poll URL.
- **Live dashboard** — `synckey dash` shows health, cooldowns, usage and cost in real time.
- **Zero secret leakage** — only a SHA-256 hash of your unified key is stored; provider keys are sealed at rest.
- **Bring your own provider** — any OpenAI-compatible endpoint can be added via `config.toml`.

New here? Run `synckey --guide` for a short interactive walkthrough, or `synckey setup` to get running in 30 seconds.

---

## Quick Start

```bash
# 1. Install
pip install synckey
# …or globally, isolated from your system Python:
pipx install synckey  # (install pipx first: python -m pip install pipx && pipx ensurepath)

# 2. Guided setup (30 seconds)
synckey setup

# 3. Start the gateway (detaches once it is listening)
synckey serve

# …or keep it in the foreground (Ctrl+C to stop):
synckey serve --foreground
```

Your app now uses `http://localhost:8787/v1` with the unified key from setup.

**That's it.** Your OpenAI SDK, LangChain agent, or curl command now routes to 40+ models across all providers automatically.

---

## How to Connect Your App

### Python OpenAI SDK

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:8787/v1",
    api_key="sk-synckey-xxx"
)

# Use the default model configured during setup
client.chat.completions.create(
    model="default",
    messages=[{"role": "user", "content": "Hello!"}]
)

# Specify a model - synckey routes automatically
client.chat.completions.create(
    model="gpt-4o",
    messages=[{"role": "user", "content": "Hello!"}]
)

# Streaming responses
stream = client.chat.completions.create(
    model="gpt-4o",
    messages=[{"role": "user", "content": "Tell me a story"}],
    stream=True
)
for chunk in stream:
    print(chunk.choices[0].delta.content, end="")
```

### Node.js

```javascript
import OpenAI from 'openai';

const client = new OpenAI({
  baseURL: 'http://localhost:8787/v1',
  apiKey: 'sk-synckey-xxx'
});

const response = await client.chat.completions.create({
  model: 'gpt-4o',
  messages: [{ role: 'user', content: 'Hello!' }]
});
```

### Go

```go
package main

import (
    "github.com/sashabaranov/go-openai"
)

func main() {
    client := openai.NewClient("sk-synckey-xxx")
    client.BaseURL = "http://localhost:8787/v1"

    resp, err := client.CreateChatCompletion(
        context.Background(),
        openai.ChatCompletionRequest{
            Model: "gpt-4o",
            Messages: []openai.ChatMessage{
                {Role: "user", Content: "Hello!"},
            },
        },
    )
}
```

### curl

```bash
# Basic request
curl http://localhost:8787/v1/chat/completions \
  -H "Authorization: Bearer sk-synckey-xxx" \
  -H "Content-Type: application/json" \
  -d '{"model": "gpt-4o", "messages": [{"role": "user", "content": "Hello"}]}'

# Streaming
curl http://localhost:8787/v1/chat/completions \
  -H "Authorization: Bearer sk-synckey-xxx" \
  -H "Content-Type: application/json" \
  -d '{"model": "gpt-4o", "messages": [{"role": "user", "content": "Hello"}], "stream": true}'

# Use default model (omit model)
curl http://localhost:8787/v1/chat/completions \
  -H "Authorization: Bearer sk-synckey-xxx" \
  -H "Content-Type: application/json" \
  -d '{"messages": [{"role": "user", "content": "Hello"}]}'

# Force specific provider
curl http://localhost:8787/v1/chat/completions \
  -H "Authorization: Bearer sk-synckey-xxx" \
  -H "X-Provider: groq" \
  -H "Content-Type: application/json" \
  -d '{"model": "llama-3.3-70b-versatile", "messages": [{"role": "user", "content": "Hello"}]}'
```

### LangChain

```python
from langchain_openai import ChatOpenAI

llm = ChatOpenAI(
    base_url="http://localhost:8787/v1",
    api_key="sk-synckey-xxx",
    model="gpt-4o"
)

response = llm.invoke("Hello!")
```

---

## API Reference

### Endpoints

| Endpoint | Method | Auth | Description |
|----------|--------|------|-------------|
| `/v1/chat/completions` | POST | Yes | Chat completions (streaming supported) |
| `/v1/embeddings` | POST | Yes | Embeddings |
| `/v1/completions` | POST | Yes | Legacy completions |
| `/v1/audio/transcriptions` | POST | Yes | Speech-to-text through a transcription provider |
| `/v1/audio/translations` | POST | Yes | Audio translation through a translation provider |
| `/v1/audio/speech` | POST | Yes | Text-to-speech with streaming binary audio response |
| `/v1/images/understand` | POST | Yes | Multimodal image understanding via vision models |
| `/v1/images/generations` | POST | Yes | Text-to-image generation |
| `/v1/images/edits` | POST | Yes | Multipart image editing |
| `/v1/rerank` | POST | Yes | Document reranking |
| `/v1/moderations` | POST | Yes | Content moderation |
| `/v1/models` | GET | Yes | List available models |
| `/v1/usage` | GET | Yes | Token usage and transcription duration totals |
| `/v1/events` | GET | Yes | Recent routing events |
| `/v1/requests/{id}` | GET | Yes | Poll deferred request status |
| `/healthz` | GET | No | Health check |

### Headers

| Header | Values | Description |
|--------|--------|-------------|
| `Authorization` | `Bearer sk-synckey-xxx` | **Required.** Your unified API key |
| `X-Quality-Floor` | `frontier`, `high`, `mid`, `low` | Minimum tier to use (never drop below this) |
| `X-Provider` | Provider ID (e.g., `groq`, `gemini`) | Hint to prefer this provider first |

For speech-to-text, send a multipart request with a `file` upload and a
`model` field. SyncKey recognizes models such as `gpt-transcribe` (OpenAI),
`whisper-large-v3` (Groq), and `voxtral-mini-transcribe-3` (Mistral).
Use `model=provider/model-id` or the `X-Provider` header to pin a provider.
For an OpenRouter model with a namespaced ID, send
`X-Provider: openrouter` with `model=openai/whisper-1`.

To enable a custom multipart transcription endpoint, set
`transcription_path = "/audio/transcriptions"` in its `[[providers]]` entry.
Set `transcription_models = ["my-stt-model"]` to route bare model IDs
automatically. These patterns match the entire model ID. You can also pin
the custom provider by ID.

The full multipart body may be up to 26 MiB. SyncKey forwards the file and
form options unchanged, applying each provider's authentication and model
ID. Key failover also applies to transcription. An unpinned request can fail
over across providers that serve the same model when cross-provider fallback
is enabled. Supported audio formats and form options depend on the upstream.

Successful transcriptions and translations contribute to `audio_seconds` in
`/v1/usage` and `synckey usage` when the provider reports a duration or SyncKey
can read it from the upload. On upstreams with verbose JSON support, you can
request `response_format=verbose_json` to get provider-supplied duration
metadata.

### Specialized Capability Endpoints

SyncKey classifies models per capability (`chat`, `completion`, `reasoning`,
`embedding`, `rerank`, `transcription`, `translation`, `speech`, `vision`,
`image_generation`, `image_editing`, `moderation`, `tool_calling`, `planning`)
separately from general provider ownership `patterns`. Runtime catalog metadata
is used when available (OpenRouter, GitHub Models, Ollama) alongside verified
per-provider model patterns.

- **`POST /v1/audio/translations`**: Multipart upload (`file`, `model`) routed
  strictly to `translation`-capable models (e.g., `whisper-1` on OpenAI,
  `whisper-large-v3` on Groq). Records `audio_seconds` and tokens if returned.
- **`POST /v1/audio/speech`**: JSON (`model`, `input`, `voice`, etc.) routed to
  `speech` models (e.g., `tts-1`, `tts-1-hd`, `gpt-4o-mini-tts`). Streams binary
  audio directly without buffering and records input `characters`.
- **`POST /v1/images/understand`**: JSON (`model`, `prompt`, plus `image_url`,
  `image`, or `images` with `http(s)://` URLs or `data:image/...;base64,...`
  URIs). Blocks private/loopback/link-local SSRF URLs and non-vision models.
  Routes through the provider's chat endpoint (`/chat/completions`) and returns
  `object: "image.understanding"` with top-level `text`, `choices`, and `usage`.
- **`POST /v1/images/generations`**: JSON (`model`, `prompt`, `n`, `size`, etc.)
  routed to `image_generation` models (`dall-e-2`, `dall-e-3`, `gpt-image-1`,
  `grok-2-image`, `imagen-*`, `FLUX.1-*`). Records generated `images` count.
- **`POST /v1/images/edits`**: Multipart upload (`model`, `prompt`, `image`,
  optional `mask`) up to 26 MiB, routed strictly to `image_editing` models
  (`dall-e-2`, `gpt-image-1`). Records edited `images` count.
- **`POST /v1/rerank`** & **`POST /v1/moderations`**: JSON endpoints routed to
  `rerank` (e.g., Cohere `/rerank`, NVIDIA `/ranking`) and `moderation`
  (OpenAI, Mistral `/moderations`) models, recording `documents` and tokens.

Custom providers in `config.toml` (`[[providers]]`) can declare a
`[providers.capabilities.<name>]` table with `path` and `models` regexes.

### Built-in Providers

| Provider ID | Type | Auth | Discovery | Env Variables | Supported Capabilities |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `openai` | OpenAI-compatible | Bearer | `GET /models` | `OPENAI_API_KEY` | `chat`, `completion`, `reasoning`, `vision`, `tool_calling`, `planning`, `embedding`, `transcription`, `translation`, `speech`, `image_generation`, `image_editing`, `moderation` |
| `gemini` | OpenAI-compatible | Bearer | `GET /models` | `GEMINI_API_KEY`, `GOOGLE_API_KEY` | `chat`, `reasoning`, `vision`, `tool_calling`, `planning`, `embedding`, `image_generation` |
| `anthropic` | OpenAI-compatible | `x-api-key` | `GET /models` | `ANTHROPIC_API_KEY` | `chat`, `reasoning`, `vision`, `tool_calling`, `planning` |
| `groq` | OpenAI-compatible | Bearer | `GET /models` | `GROQ_API_KEY` | `chat`, `reasoning`, `vision`, `tool_calling`, `transcription`, `translation` |
| `mistral` | OpenAI-compatible | Bearer | `GET /models` | `MISTRAL_API_KEY` | `chat`, `reasoning`, `vision`, `tool_calling`, `embedding`, `moderation`, `transcription` |
| `cohere` | OpenAI-compatible | Bearer | `GET /models` | `COHERE_API_KEY`, `CO_API_KEY` | `chat`, `vision`, `tool_calling`, `embedding`, `rerank` |
| `cerebras` | OpenAI-compatible | Bearer | `GET /models` | `CEREBRAS_API_KEY` | `chat`, `reasoning`, `tool_calling` |
| `nvidia` | OpenAI-compatible | Bearer | `GET /models` | `NVIDIA_API_KEY`, `NVIDIA_NIM_API_KEY` | `chat`, `reasoning`, `embedding`, `rerank`, `vision`, `tool_calling` |
| `github` | OpenAI-compatible | Bearer | `GET /catalog/models` | `GITHUB_TOKEN`, `GITHUB_MODELS_TOKEN` | `chat`, `reasoning`, `vision`, `tool_calling` (+ runtime metadata) |
| `openrouter` | OpenAI-compatible | Bearer | `GET /models` | `OPENROUTER_API_KEY` | `transcription` (pinned) + runtime catalog capabilities |
| `together` | OpenAI-compatible | Bearer | `GET /models` | `TOGETHER_API_KEY` | `chat`, `reasoning`, `vision`, `tool_calling`, `embedding`, `image_generation` |
| `deepseek` | OpenAI-compatible | Bearer | `GET /models` | `DEEPSEEK_API_KEY` | `chat`, `reasoning`, `tool_calling`, `planning` |
| `xai` | OpenAI-compatible | Bearer | `GET /models` | `XAI_API_KEY` | `chat`, `reasoning`, `vision`, `tool_calling`, `image_generation` |
| `sambanova` | OpenAI-compatible | Bearer | `GET /models` | `SAMBANOVA_API_KEY` | `chat`, `reasoning`, `vision`, `tool_calling` |
| `ollama` | OpenAI-compatible | None | `GET /models` | `OLLAMA_HOST` | Runtime catalog capabilities |
| `fireworks` | OpenAI-compatible | Bearer | `GET /models` | `FIREWORKS_API_KEY` | `chat`, `reasoning`, `vision`, `tool_calling`, `embedding` |
| `deepinfra` | OpenAI-compatible | Bearer | `GET /models` | `DEEPINFRA_API_KEY`, `DEEPINFRA_TOKEN` | `chat`, `reasoning`, `vision`, `tool_calling`, `embedding` |
| `nebius` | OpenAI-compatible | Bearer | `GET /models` | `NEBIUS_API_KEY` | `chat`, `reasoning`, `vision`, `tool_calling`, `embedding` |
| `huggingface` | OpenAI-compatible | Bearer | `GET /models` | `HF_TOKEN`, `HUGGINGFACE_API_KEY` | Runtime `/models` catalog + explicit `huggingface/` prefix |
| `cloudflare` | Partial OpenAI-compat | Bearer + `CLOUDFLARE_ACCOUNT_ID` | Paginated `/models/search` | `CLOUDFLARE_API_TOKEN` | `chat`, `reasoning`, `embedding` |
| `bedrock` | Native (Converse) | AWS SigV4 (`access_key:secret_key[:token]`) | `GET /foundation-models` | `AWS_ACCESS_KEY_ID`, `AWS_REGION` | `chat`, `reasoning`, `vision`, `tool_calling` (non-streaming) |
| `minimax` | OpenAI-compatible | Bearer | None | `MINIMAX_API_KEY` | `chat`, `reasoning`, `tool_calling` |
| `alibaba` | OpenAI-compatible | Bearer | `GET /models` | `DASHSCOPE_API_KEY`, `ALIBABA_API_KEY` | `chat`, `reasoning`, `vision`, `tool_calling`, `embedding` |
| `moonshot` | OpenAI-compatible | Bearer | `GET /models` | `MOONSHOT_API_KEY` | `chat`, `reasoning`, `vision`, `tool_calling` |
| `zai` | OpenAI-compatible | Bearer | None | `ZAI_API_KEY`, `ZHIPU_API_KEY` | `chat`, `reasoning`, `vision`, `tool_calling`, `embedding` |
| `novita` | OpenAI-compatible | Bearer | `GET /models` | `NOVITA_API_KEY` | `chat`, `reasoning`, `tool_calling` |
| `hyperbolic` | OpenAI-compatible | Bearer | `GET /models` | `HYPERBOLIC_API_KEY` | `chat`, `reasoning`, `vision` |
| `baseten` | OpenAI-compatible | Bearer | `GET /models` | `BASETEN_API_KEY` | `chat`, `reasoning`, `tool_calling` |
| `friendli` | OpenAI-compatible | Bearer | `GET /models` | `FRIENDLI_TOKEN`, `FRIENDLI_API_KEY` | `chat`, `reasoning`, `tool_calling` |
| `siliconflow` | OpenAI-compatible | Bearer | `GET /models` | `SILICONFLOW_API_KEY` | `chat`, `reasoning`, `vision`, `tool_calling`, `embedding`, `rerank` |
| `perplexity` | Partial OpenAI-compat | Bearer | None | `PERPLEXITY_API_KEY`, `PPLX_API_KEY` | `chat`, `reasoning` (search-grounded; no generic `tool_calling`) |
| `elevenlabs` | Specialist Audio | `xi-api-key` | `GET /models` | `ELEVENLABS_API_KEY` | `speech`, `transcription` |
| `deepgram` | Specialist Audio | `Token` | None | `DEEPGRAM_API_KEY` | `transcription`, `speech` |
| `cartesia` | Specialist Audio | `X-API-Key` + `Cartesia-Version` | None | `CARTESIA_API_KEY` | `speech` |
| `fal` | Specialist Async | `Key` | None | `FAL_KEY` | `image_generation` (async queue polling); `video_generation` classified only |
| `replicate` | Specialist Async | Bearer | Paginated `GET /models` | `REPLICATE_API_TOKEN` | `image_generation` (async prediction polling) |

JSON request bodies are limited to 8 MiB by default. Set
`gateway.max_json_body_bytes` in `config.toml` to change the limit.
When every eligible key is cooling, transcription requests and JSON
requests with deferral disabled return HTTP 429 with `Retry-After` in
seconds. With deferral enabled, JSON requests can still queue and return
HTTP 202 with a polling hint.

### POST /v1/chat/completions

**Request:**
```json
{
  "model": "gpt-4o",
  "messages": [
    {"role": "system", "content": "You are a helpful assistant."},
    {"role": "user", "content": "Hello!"}
  ],
  "temperature": 0.7,
  "max_tokens": 1000,
  "stream": false
}
```

**Response (non-streaming):**
```json
{
  "id": "chatcmpl-xxx",
  "object": "chat.completion",
  "created": 1700000000,
  "model": "gpt-4o",
  "choices": [{
    "index": 0,
    "message": {
      "role": "assistant",
      "content": "Hello! How can I help you today?"
    },
    "finish_reason": "stop"
  }],
  "usage": {
    "prompt_tokens": 20,
    "completion_tokens": 15,
    "total_tokens": 35
  }
}
```

**Response (deferred/queued - 202):**
```json
{
  "id": "defer_abc123",
  "object": "chat.deferred",
  "status": "queued",
  "result_url": "/v1/requests/defer_abc123",
  "retry_after": 28
}
```

### GET /v1/requests/{id}

Poll for deferred request completion:

```bash
curl http://localhost:8787/v1/requests/defer_abc123 \
  -H "Authorization: Bearer sk-synckey-xxx"
```

**Queued/running response (202):**
```json
{
  "id": "defer_abc123",
  "object": "chat.deferred",
  "status": "queued",
  "retry_after": 15,
  "result_url": "/v1/requests/defer_abc123"
}
```

**Done response (200):** the upstream completion is returned directly — the body is
exactly what the provider sent (a standard `chat.completion` JSON object), so your
client parses it as if it had never been queued.

**Error response (4xx/5xx):** a standard error envelope with the upstream status code:
```json
{"error": {"message": "...", "type": "deferred_error", "request_id": "defer_abc123"}}
```

Deferred requests always run **non-streaming**: the polled result is the complete
JSON response, ready to use.

---

## Architecture

```
┌────────────────────────────────────────────────────────────────────────┐
│                           Your Application                             │
│                   (OpenAI SDK, LangChain, curl, any)                   │
└─────────────────────────────────────┬──────────────────────────────────┘
                                      │
                                      ▼
                    ┌─────────────────────────────────┐
                    │       synckey Gateway           │
                    │   http://localhost:8787/v1      │
                    │                                 │
                    │  ┌─────────────────────────┐    │
                    │  │  1. Auth Middleware     │    │
                    │  │     (unified key)       │    │
                    │  └─────────────────────────┘    │
                    │               │                 │
                    │               ▼                 │
                    │  ┌─────────────────────────┐    │
                    │  │  2. Router              │    │
                    │  │  - resolve model        │    │
                    │  │  - check tier floor     │    │
                    │  │  - priority ordering    │    │
                    │  └─────────────────────────┘    │
                    │               │                 │
                    │               ▼                 │
                    │  ┌─────────────────────────┐    │
                    │  │  3. Key Pool            │    │
                    │  │  - per-key buckets      │    │
                    │  │  - RPM/TPM tracking     │    │
                    │  │  - health states        │    │
                    │  └─────────────────────────┘    │
                    │               │                 │
                    │               ▼                 │
                    │  ┌─────────────────────────┐    │
                    │  │  4. Proxy Layer         │    │
                    │  │  - forward to upstream  │    │
                    │  │  - stream passthrough   │    │
                    │  │  - log usage/cost       │    │
                    │  └─────────────────────────┘    │
                    │               │                 │
                    │               ▼                 │
                    │  ┌─────────────────────────┐    │
                    │  │  5. Deferred Queue      │    │
                    │  │  - 202 + poll           │    │
                    │  │  - auto-retry           │    │
                    │  └─────────────────────────┘    │
                    └──────────────────────┬──────────┘
                                           │
               ┌───────────────────────────┼───────────────────────────┐
               ▼                           ▼                           ▼
          ┌─────────┐                ┌─────────┐                ┌─────────┐
          │  Groq   │                │ Gemini  │                │Anthropic│
          └─────────┘                └─────────┘                └─────────┘
```

### Internal Components

| Component | Purpose | Resources |
|-----------|---------|-----------|
| **Auth Middleware** | Validates unified key (SHA-256 hash) | ~1MB RAM |
| **Router** | Resolves model → provider, enforces tier floor | ~5MB RAM |
| **Key Pool** | Tracks per-key state (LIVE/COOLING/DEAD), RPM/TPM buckets | ~10KB per key |
| **Proxy Layer** | Forwards requests, handles streaming, logs responses | Scales with concurrency |
| **Deferred Queue** | SQLite-backed queue for when all keys are cooling | ~1MB RAM + disk |

### Resource Usage

| Metric | Typical | Under Load |
|--------|---------|------------|
| **RAM** | 50-100MB | 200MB max |
| **CPU** | <1% idle | Scales with concurrent requests |
| **Disk** | SQLite DB (~1MB per 10K requests) | Configurable TTL |
| **Latency Overhead** | 2-5ms | Adds ~10ms at 100 concurrent |

synckey is designed for **minimal footprint**. The gateway is single-process async by default (uvicorn with 1 worker), which handles hundreds of concurrent requests. For CPU-bound throughput you can add workers:

```bash
synckey serve --foreground --workers 4   # 4 uvicorn worker processes
```

> **Note:** each worker keeps its own in-memory key pool, so per-key rate
> limits apply *per worker* (4 workers × 60 RPM cap ≈ 240 RPM total). Durable
> health state (cooling/dead keys) is still shared via SQLite.

---

## Smart Routing

synckey doesn't just blindly forward requests. It intelligently manages the entire lifecycle:

### Automatic Failover

```python
# You request: claude-opus-4-8
# Groq has it and is fast → routes there
# Groq hits rate limit → automatically tries Anthropic
# Anthropic succeeds → returns response, logs the fallback
```

### Tier-Based Fallback

Every model is classified into a quality tier. If your preferred model is unavailable, synckey finds alternatives at the **same tier first** — never drops you to a cheaper tier unless explicitly configured.

```
FRONTIER: claude-opus-4-8, gpt-5, gemini-2.5-pro
HIGH:     claude-sonnet-4-6, gpt-4o, gemini-1.5-pro
MID:      gpt-4o-mini, llama-3.3-70b, gemini-2.0-flash
LOW:      gemma-2b, llama-3.2-1b
```

### Deferred Requests (Queue)

When **every** key is rate-limited, synckey queues the request instead of failing:

```json
{
  "id": "defer_abc123",
  "status": "queued",
  "result_url": "/v1/requests/defer_abc123",
  "retry_after": 28
}
```

Poll the result URL — synckey runs the request automatically when a key frees up and serves the stored response on your next poll.

---

## Use Cases

### Load Balance Across Providers

```python
# All these route intelligently based on your configured priority
client.chat.completions.create(model="gpt-4o")        # Groq → Gemini → OpenAI
client.chat.completions.create(model="claude-sonnet-4-6")  # Anthropic → Groq → Gemini
client.chat.completions.create(model="llama-3.3-70b")     # Groq → Cerebras → Together
```

### Cost Optimization

```bash
# Set your default to a tier, not a specific model
synckey config set-default mid

# synckey picks the best MID-tier model that's available and affordable
# Falls back to HIGH tier only if MID is completely unavailable
```

### Zero-Downtime Deployments

```python
# When OpenAI has an outage, your app keeps working
# synckey automatically routes to the next available provider
# Your users never see an error
```

---

## Live Dashboard

```bash
synckey dash
```

```
┌──────────────────────────────────────────────────────────────┐
│  synckey dashboard                             [1]overview   │
├──────────────────────────────────────────────────────────────┤
│                                                              │
│  Keys (3)        Requests Today          Events              │
│  ┌──────────┐    1,247                 12 rate limits        │
│  │ ● Groq   │    Avg: 142ms            2 tier fallbacks      │
│  │ ○ Gemini │    Errors: 0.2%           0 key deaths         │
│  │ ● Cohere │                                                │
│  └──────────┘    Last Request                                │
│                  Model: gpt-4o-mini                          │
│                  Provider: Groq                              │
│                  Latency: 89ms                               │
│                                                              │
│  [1]overview  [2]keys  [3]events  [4]routing  [q]quit        │
└──────────────────────────────────────────────────────────────┘
```

---

## Supported Providers

15 providers supported out of the box:

| Category | Providers |
|----------|-----------|
| **Fast/Cheap** | Groq, Cerebras, GitHub Models, DeepSeek |
| **Frontier** | OpenAI, Anthropic, Google Gemini, xAI |
| **Local** | Ollama — plus any custom OpenAI-compatible endpoint (see `[[providers]]` in config) |
| **Aggregators** | OpenRouter, Together AI, SambaNova |
| **Specialty** | Mistral, Cohere, NVIDIA NIM |

Run `synckey providers` to see the full list with signup links.

---

## CLI Reference

```bash
# First time setup
synckey setup                      # guided interactive setup
synckey setup --force              # regenerate unified key

# Gateway
synckey serve                      # detach once listening; logs to ~/.synckey/gateway.log
synckey serve --foreground         # keep in foreground (Ctrl+C to stop)
synckey serve --port 9000          # custom port
synckey serve --foreground --workers 4  # multi-process (foreground only; see Resource Usage)
synckey stop                       # stop the background gateway

# Key management
synckey keys                       # list all keys
synckey keys add groq --key gsk_...            # add a key non-interactively
synckey keys add groq --key "k1,k2,k3"         # bulk add (comma-separated)
synckey keys add groq --file keys.txt          # bulk import from a file
synckey keys add groq --from-env               # read from $GROQ_API_KEY
synckey keys --rm <id>            # remove a key
synckey keys --disable <id>       # temporarily disable
synckey keys --enable <id>       # re-enable a disabled key
synckey keys --limits <id> --rpm 60 --tpm 100000 --weight 2   # set caps

# Testing
synckey test                       # health check all keys
synckey test groq llama-3.3-70b-versatile 5  # test a route

# Routing
synckey routing priority              # show provider order
synckey routing priority groq gemini  # set preference
synckey routing preset reliable       # never drop tier
synckey routing preset cheap          # prefer cost over quality

# Config
synckey config set-default gemini-2.0-flash    # set default model
synckey config provider-default groq llama-3.3-70b-versatile  # per-provider
synckey config alias fast mid         # create alias

# Tiers
synckey tier set my-model frontier    # override tier
synckey tier list                    # show all overrides

# Monitoring
synckey dash                        # live dashboard
synckey status                      # quick overview
synckey usage                       # totals
synckey usage --spend              # cost breakdown
synckey usage --recent              # last 25 requests
synckey events                      # rate limits, fallbacks, deaths
synckey deferred list               # queued requests

# Key rotation
synckey renew                       # regenerate unified key

# Discovery
synckey providers                   # list supported providers
synckey models --refresh            # fetch models your keys can call
synckey version                     # print version
synckey --guide                     # interactive walkthrough
```

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `SYNCKEY_HOME` | `~/.synckey/` | Config and state directory |
| `SYNCKEY_DB` | `{SYNCKEY_HOME}/synckey.db` | SQLite database path |
| Provider env vars | — | `GROQ_API_KEY`, `ANTHROPIC_API_KEY`, etc. |

---

## Configuration

Config file: `~/.synckey/config.toml`

```toml
[gateway]
host = "127.0.0.1"
port = 8787
request_timeout = 120
max_connections = 600
max_json_body_bytes = 8388608
max_keepalive = 300

[routing]
priority = ["groq", "gemini"]
tier_fallback = true
cross_provider_fallback = true
max_retries = 6
default_cooldown = 20
deep_cooling_threshold = 60

[tiers]
overrides = { "my-model" = "frontier" }     # manual tier assignments
prices = { "my-model" = [1.0, 3.0] }        # $/M tokens: input, output

[deferred]
enabled = true
ttl = 3600
poll = 5
max_queue = 1000
max_queue_age = 86400

# Custom OpenAI-compatible providers:
# [[providers]]
# id = "lmstudio"
# name = "LM Studio"
# base_url = "http://localhost:1234/v1"
# patterns = ["^lmstudio/"]
# auth = "bearer"
```

---

## Production Deployment

### PM2 (Recommended for all platforms)

Use `synckey serve --foreground` under a process supervisor — that keeps the
process attached to PM2/systemd, which expects a long-running foreground
command. PM2 keeps synckey running 24/7, auto-restarts on crash, and survives
server reboots. (Do **not** use the default background mode under PM2/systemd;
that mode is only for running without a supervisor.)

```bash
# Install PM2
npm install -g pm2

# Start synckey (runs in background, daemonized)
pm2 start examples/ecosystem.config.js

# Save current process list (persists across reboots)
pm2 save

# Generate startup script for your OS
pm2 startup

# Other useful commands
pm2 logs synckey        # view logs
pm2 restart synckey       # restart
pm2 stop synckey          # stop
pm2 monit                 # real-time dashboard
```

**ecosystem.config.js** (included in `examples/`):
```javascript
module.exports = {
  apps: [{
    name: 'synckey',
    script: 'python.exe',
    args: '-m synckey serve --foreground',
    cwd: 'C:\\path\\to\\synckey',
    interpreter: 'none',
    watch: false,
    autorestart: true,
    restart_delay: 10000,
    max_restarts: 10,
    min_uptime: 5000,
  }]
};
```

### systemd (Linux/WSL)

For servers running systemd:

```bash
# 1. Install synckey
pip install synckey

# 2. Create dedicated user (optional but recommended)
sudo useradd -r -s /bin/false synckey
sudo mkdir /var/lib/synckey /run/synckey
sudo chown synckey:synckey /var/lib/synckey /run/synckey

# 3. Install service file
sudo cp examples/synckey.service /etc/systemd/system/
sudo systemctl daemon-reload

# 4. Enable and start
sudo systemctl enable synckey
sudo systemctl start synckey
sudo systemctl status synckey
```

**synckey.service** (included in `examples/`):
```ini
[Unit]
Description=synckey unified AI gateway
Documentation=https://github.com/pmdnawaz1/synckey
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=synckey
Group=synckey
WorkingDirectory=/opt/synckey
ExecStart=/usr/bin/python3 -m synckey serve --foreground
ExecReload=/bin/kill -HUP $MAINPID
Restart=on-failure
RestartSec=10
StandardOutput=journal
StandardError=journal
SyslogIdentifier=synckey

# Security hardening
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/lib/synckey /run/synckey
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
```

### Windows Service (NSSM)

```bash
nssm install synckey "C:\path\to\python.exe" "-m synckey serve --foreground"
nssm set synckey AppDirectory "C:\path\to\synckey"
nssm set synckey Start SERVICE_AUTO_START
nssm start synckey
```

### Auto-Restart Behavior

| Event | Action |
|-------|--------|
| Server reboot | PM2/systemd auto-starts synckey |
| Crash (OOM, segfault) | Auto-restart after 10s delay |
| All keys cooling | synckey returns 202 + poll URL (no crash) |
| Manual stop (no supervisor) | `synckey stop` (kills the `--background` process) |

### Expose on Domain

```bash
synckey serve --host 0.0.0.0 --port 8787
```

**nginx:**
```nginx
server {
    listen 443 ssl;
    server_name ai.example.com;
    ssl_certificate /etc/ssl/certs/ai.example.com.crt;
    ssl_certificate_key /etc/ssl/private/ai.example.com.key;

    location / {
        proxy_pass http://127.0.0.1:8787;
        proxy_set_header Host $host;
        proxy_buffering off;
        proxy_read_timeout 300s;
    }
}
```

**Caddy:**
```caddyfile
ai.example.com {
    reverse_proxy localhost:8787 {
        flush_interval -1
    }
}
```

---

## Security

- Provider secrets are **Fernet-encrypted** at rest
- Unified key stored as **SHA-256 hash** (not reversible)
- Gateway binds to `localhost` by default
- Secrets directory is `0700` permissions

---

## Troubleshooting

### 401 Unauthorized
- Verify your unified key is correct: `synckey status`
- Regenerate if needed: `synckey renew`

### Connection refused
- Ensure synckey is running: `synckey serve`
- Check if port is in use: `netstat -an | grep 8787`

### All requests returning 202 queued
- Keys may be in cooldown: `synckey status`
- Check events: `synckey events`

### Streaming requests fail with `All N attempts failed ... Last: unknown`
- Not a quota problem by itself: check the real error by sending the same request with `"stream": false`.
- Common causes: request over the provider's per-request token limit (HTTP 413), or `reasoning_content` on assistant messages (HTTP 400).
- Make sure the gateway you are running is the version you think it is: `pip show synckey`.
- Details, measurements and fixes: [docs/opencode-and-request-limits.md](docs/opencode-and-request-limits.md)

### Model not found (404)
- Model may not be in index: `synckey models --refresh`
- Provider may not have the model

---

## Compare

| Feature | synckey | LiteLLM | Portkey | Direct |
|---------|---------|---------|---------|--------|
| One API key | ✅ | ✅ | ✅ | ❌ |
| Auto-failover | ✅ | ✅ | ✅ | ❌ |
| Tier fallback | ✅ | ❌ | ❌ | ❌ |
| Deferred queue | ✅ | ❌ | ❌ | ❌ |
| Local gateway | ✅ | ❌ | ❌ | ✅ |
| Zero config | ✅ | ❌ | ❌ | ✅ |

synckey keeps its state in a local SQLite database (`~/.synckey/synckey.db`) — no
external database server required.

---

## License

MIT

## Documentation

Read the [synckey documentation](https://pmdnawaz1.github.io/synckey/).

To add a page, copy an existing Markdown file in [docs/](docs/). Update its title and description, choose a sidebar section, and set its `nav_order` to place it in the menu. GitHub Pages builds the site from `docs/`.
