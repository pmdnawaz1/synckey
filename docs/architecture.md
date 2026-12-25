---
title: How the gateway works
description: Follow a request through authentication, routing, provider calls, and storage.
---

synckey runs an HTTP gateway in front of your AI providers. Your application owns the request. The gateway owns route selection, upstream credentials, and retries. The selected provider runs inference.

## Follow a request

1. **Authenticate.** The gateway checks your setup or application key against its stored hash. Provider credentials stay on the gateway side.
2. **Resolve the route.** For JSON requests, the router expands defaults and aliases, looks up the model, and orders eligible providers. Audio uses separate transcription routing.
3. **Select an upstream key.** The key pool looks at available credentials, cooldowns, and local request and token limits. If a route has been blocked long enough, eligible JSON requests can use an alternative model under the tier fallback rules.
4. **Forward the request.** The gateway sends the data to the provider API using that provider's authentication scheme. JSON and stream chunks come back to your app. Retryable failures can lead to another upstream attempt.
5. **Record the outcome.** The gateway records usage and routing events so the CLI and API can show what happened.

An accepted deferred request takes an extra step. The gateway stores the request body, a background worker attempts it when eligible capacity returns, and the polling endpoint serves its stored response. See [Deferred requests](deferred-requests.md).

## State and concurrency

SQLite stores encrypted credentials, model preferences, routing events, usage, durable key state, and deferred requests. The local encryption key lives separately in the state directory. Workers keep a model index in memory and coordinate rate limits and job claims through the same local SQLite database.

A provider can enforce stricter limits than the local pool. Local token accounting estimates the size of a request for routing purposes. The usage totals use the data recorded from completed attempts. Use [Deploy and operate](deployment.md) when monitoring or moving an existing instance.
