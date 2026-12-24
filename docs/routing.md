---
title: Models and routing
description: Understand model selection, provider hints, and fallback.
---

## Choose the model

| Request | How synckey selects a model |
| --- | --- |
| A concrete model ID | Looks it up in the model index, then tries a recognized provider prefix or name pattern. |
| An alias or tier | Resolves the alias or selects an indexed model in the requested tier. |
| `default`, `auto`, or no model | Uses the named provider's default if one exists, then the global default. |

```bash
synckey models --refresh
synckey config set-default mid
synckey config alias fast mid
synckey routing priority groq gemini
```

The latter commands set examples for the default, a reusable alias, and provider order. Choose values that fit your configured accounts. The gateway checks defaults, aliases, routing preferences, tiers and prices every two seconds. A failed reload keeps the last working settings. Model discovery runs every 45 minutes and when enabled keys change. A failed refresh can leave cached models visible.

## Prefer a provider

For JSON requests, use `X-Provider` or a top-level `provider` field. When both are supplied with nonempty values, the body field takes precedence. A hint moves an eligible provider first. It can also route an otherwise unknown model to that provider. A recognized explicit model still determines which providers are eligible.

A qualified model such as `groq/llama-3.3-70b-versatile` can select a provider. synckey first checks the full name in its index, since some upstream model IDs already contain a slash. Audio has its own provider selection rules described in [Audio transcription](transcription.md).

## Understand fallback

- **Key fallback** tries other eligible credentials when a key is cooling or a retryable upstream error occurs.
- **Cross-provider fallback** allows another eligible provider serving the same model. `routing.cross_provider_fallback = false` restricts attempts to the first resolved provider.
- **Tier fallback** can select a different indexed model when the primary route has no candidates or every candidate has a long cooldown. The tiers from highest to lowest are `frontier`, `high`, `mid`, and `low`.

By default, the fallback floor is the requested model's tier. If you send `X-Quality-Floor: mid` for a `high` model, fallback can consider `high` and `mid` alternatives. The header filters substitutions. It does not reject a directly requested model whose tier is below the header value. Set `routing.tier_fallback = false` when your workload needs the same model throughout, such as when comparing embeddings.

When eligible keys exist but have no immediate capacity, the gateway can [defer a JSON request](deferred-requests.md). When there are no usable keys for the route, it returns HTTP 503.
