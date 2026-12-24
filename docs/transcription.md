---
title: Audio transcription
description: Send audio through a supported speech-to-text provider.
section: Reference
nav_order: 80
---

Send an audio file and an explicit model as multipart form fields to `POST /v1/audio/transcriptions`. The provider decides which audio formats, languages, and optional fields it accepts.

## Transcribe a file

This example uses a configured OpenAI key and the `whisper-1` model.

```bash
curl -i http://127.0.0.1:8787/v1/audio/transcriptions \
  -H "Authorization: Bearer ${SYNCKEY_API_KEY}" \
  -F 'model=openai/whisper-1' \
  -F 'file=@recording.wav'
```

The multipart body, including the form overhead, may be up to 26 MiB. Use the limit of your upstream provider as well.

## Choose a route

Built-in route patterns include OpenAI's `whisper-1` and `gpt-transcribe` families, Groq's `whisper-large-v3`, and Mistral's Voxtral transcription models. Availability depends on the provider account. An explicit `X-Provider` header or `provider/model-id` selects one provider while still allowing key failover within it.

For an OpenRouter model with a namespaced ID, send `X-Provider: openrouter` and keep the complete upstream model ID in the form, such as `model=openai/whisper-1`. For a custom provider, set `transcription_path` to its multipart endpoint, for example `/audio/transcriptions`. Set `transcription_models = ["my-stt-model"]` if you want the unqualified ID to route automatically.

## Handle cooldown and usage

Audio requests are processed inline. If the eligible keys are cooling and synckey can estimate the wait, expect HTTP 429 with a `Retry-After` header in seconds. A retry must upload the file again.

Successful requests add to `audio_seconds` when the upstream reports a duration or synckey can read it from the file. On an upstream that supports it, `-F 'response_format=verbose_json'` can include duration metadata. Check totals using `synckey usage` or `GET /v1/usage`.
