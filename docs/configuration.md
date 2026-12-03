---
title: Configuration
description: Manage provider keys, choose a default model, and control fallback.
nav_order: 30
---

By Mahammed Sarfaraz Nawaz Pagala

Run `synckey keys add groq` to add a Groq key interactively, or replace `groq` with another provider ID. Run `synckey providers` to list providers and `synckey models --refresh` to check the models your keys can call.

Use `synckey config set-default MODEL_ID` to choose the model used when a chat request omits the model or asks for `default`. Replace `MODEL_ID` with a model available to your configured providers.

## Edit the gateway settings

The default configuration file is `~/.synckey/config.toml`. If a section already exists, edit that section in place. Restart the gateway after editing the file.

```toml
[gateway]
host = "127.0.0.1"
port = 8787

[routing]
priority = ["groq", "gemini"]
cross_provider_fallback = true
tier_fallback = true
```

Provider priority controls which providers synckey considers first. Cross-provider fallback lets it try another eligible provider. Tier fallback lets it try models from other eligible tiers. Set the `X-Quality-Floor` request header to `frontier`, `high`, `mid`, or `low` when you need a minimum tier for a request that supports tier fallback.
