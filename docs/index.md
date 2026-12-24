---
title: Overview
description: Use one local gateway to connect your app to multiple AI providers.
section: Get started
nav_order: 10
---

synckey gives your app one OpenAI-compatible URL and one gateway key. You add your provider keys to synckey, choose a model in your request, and let the gateway handle the upstream credentials and routing.

## Start here

1. [Install synckey and send a request](quickstart.html).
2. [Connect your app](clients.html) with an existing OpenAI-compatible client.
3. [Add provider keys](providers.html) and [choose how fallback works](routing.html).

## What the gateway does

Your app sends a request to synckey. The gateway checks your unified key, resolves the model, and picks an eligible provider key. It forwards the request, returns the provider's response, and records usage and routing events. If capacity runs out, it can try other eligible keys or [queue a JSON request](deferred-requests.html) for later.

The [gateway and its SQLite database](architecture.html) run on your machine or server. Inference runs wherever the selected provider runs. A local provider can keep inference on your machine.

## Where to go next

- [Configuration](configuration.html) covers the settings file, environment variables, and defaults.
- [API reference](api-reference.html) covers HTTP endpoints, headers, and response codes.
- [Deploy and operate](deployment.html) covers service setup, storage, and restarts.
- [Troubleshooting](troubleshooting.html) walks through common failures.
