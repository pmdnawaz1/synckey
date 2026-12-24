---
title: Providers and keys
description: Add upstream credentials and connect custom OpenAI-compatible endpoints.
section: Configure
nav_order: 40
---

Run `synckey providers` to list built-in provider IDs and signup links. A provider must support the requested endpoint and model, and your account must have access to both.

## Add and check a key

```bash
synckey keys add groq
synckey keys --provider groq
synckey test
synckey models --refresh
```

The first command prompts for a provider credential. For automation, `synckey keys add groq --from-env` imports from the provider's configured environment variables, such as `GROQ_API_KEY`. For bulk import, `--file PATH` accepts keys separated by lines or commas. Store and handle that file as a secret.

## Manage capacity

Use the numeric ID from `synckey keys` for key management. Replace `3` with the ID you intend to change.

| Command | Effect |
| --- | --- |
| `synckey keys --disable 3` | Take the key out of rotation and retain it in the database. |
| `synckey keys --enable 3` | Return a disabled or dead key to rotation after fixing its credential or access. |
| `synckey keys --rm 3` | Remove the stored key. Revoke it at the provider if it was exposed. |
| `synckey keys --limits 3 --rpm 60 --tpm 100000 --weight 2` | Set local request and estimated token caps and adjust routing weight. Use zero to clear a cap. |

Local caps help control traffic. The upstream provider still applies its own quotas.

## Add a custom provider

Add an entry to `config.toml` and use a unique lowercase ID. Set `base_url` to the upstream API base. synckey appends paths such as `/chat/completions` to it.

```toml
[[providers]]
id = "localai"
name = "Local AI"
base_url = "http://127.0.0.1:1234/v1"
models_path = "/models"
env = ["LOCALAI_API_KEY"]
auth = "bearer"
```

The supported auth styles are `bearer`, `x-api-key`, and `query:PARAMETER`. Add the provider credential with `synckey keys add localai`, refresh the index, and restart the gateway after TOML changes. If the upstream model list is unavailable, try `localai/MODEL_ID` using the model ID the endpoint accepts.

You can add `patterns` for model IDs that synckey should recognize before discovery. These are regular expressions searched within the model name. For transcription, use `transcription_path` and `transcription_models` instead. Those patterns must match the entire model ID. See [Audio transcription](transcription.html) for a multipart request example.
