---
title: Configuration
description: Find the settings file, environment variables, and gateway defaults.
---

synckey reads TOML from `~/.synckey/config.toml` by default. Create the file if it does not exist. Keep one copy of each named table and restart after changing gateway, queue or provider settings. Settings left out use the defaults below.

## Files and environment

| Variable or file | Purpose |
| --- | --- |
| `SYNCKEY_HOME` | State directory. Defaults to `~/.synckey`. Use the same value for the gateway and management commands. |
| `SYNCKEY_DB` | Override the SQLite path. Defaults to `synckey.db` inside the state directory. |
| `config.toml` | Gateway settings and custom provider definitions. |
| `secret.key` | Encryption key for stored upstream credentials. Keep it with the database when moving an installation. |
| `gateway.log` | Gateway log when running in detached mode. |

Provider environment variables can be used for model discovery and key imports. Import the key into the pool with `synckey keys add PROVIDER --from-env` before relying on it for gateway requests. See [Providers and keys](providers.md).

## Gateway defaults

```toml
[gateway]
host = "127.0.0.1"
port = 8787
request_timeout = 120.0
max_connections = 600
max_keepalive = 300
max_json_body_bytes = 8388608
capacity_wait = 30.0
history_days = 0
```

`request_timeout` is in seconds. The connection limits apply to the gateway's upstream HTTP client. The JSON body limit is in bytes and must be a positive integer. Audio uploads have a separate limit. The `serve --host` and `serve --port` flags override the corresponding file values for that run.

`capacity_wait` sets the maximum local capacity wait in seconds for interactive JSON calls. Zero returns a rate limit immediately when capacity is unavailable. [Queue-aware clients](deferred-requests.md) can accept a job ID instead. `history_days` defaults to unlimited usage and event history. Set a positive number of days to enable pruning.

## Routing defaults

```toml
[routing]
priority = []
cross_provider_fallback = true
tier_fallback = true
max_retries = 6
default_cooldown = 20.0
deep_cooling_threshold = 60.0
```

`priority` lists preferred provider IDs in order. `max_retries` controls extra upstream attempts after the initial attempt. The cooldown settings are in seconds. See [Models and routing](routing.md) for how these settings interact.

## Model tiers and prices

```toml
[tiers]
overrides = { "my-model" = "frontier" }
prices = { "my-model" = [1.0, 3.0] }
```

These values are examples. Pricing entries are USD per million input and output tokens, in that order. A tier set with `synckey tier set` is stored in the database and takes precedence over a TOML override for the same model.

## Deferred request defaults

```toml
[deferred]
enabled = true
ttl = 3600.0
poll = 5.0
max_queue = 1000
max_queue_age = 86400.0
```

`ttl` controls retention of finished responses, `poll` controls the worker's scan interval, and `max_queue_age` limits how long jobs may wait. All three use seconds. `max_queue` is the number of waiting requests admitted to the queue. See [Deferred requests](deferred-requests.md) for the client flow.

## Application keys and spending

Keep the setup key for administration. Issue a separate credential for each app.
The create command prints the secret once. SyncKey stores only its hash.

```bash
synckey clients create editor --daily 5 --monthly 40
synckey clients create labeler --batch
synckey clients list
synckey clients revoke editor
```

Application keys can call inference, list models and retrieve their own jobs
and traces. Add `--batch` to submit and poll batches. The setup key can access
all jobs, metrics, dashboard data and administrative actions.

Set provider budgets in `config.toml` and restart the gateway.

```toml
[budgets.groq]
daily = 10
monthly = 100
```

**Budget behavior** — SyncKey checks reported USD costs for the current UTC
day and calendar month before dispatch. Once a limit is reached, other eligible
providers can still serve the request. If all are excluded, the gateway returns
402. These are soft limits. In-flight requests can overshoot them. Missing
prices, missing token usage and audio charges are unaccounted for. Keep
provider-side spending controls in place. Daily spend aggregates survive
history cleanup so that pruning cannot reset a monthly budget.
