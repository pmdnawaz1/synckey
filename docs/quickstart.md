---
title: Quickstart
description: Install synckey, add a provider, and send a chat request.
---

Use Python 3.11 or newer for these instructions. You also need an API key and access to a chat model from at least one provider.

## Install and configure

```bash
python -m pip install synckey
synckey version
synckey setup
```

During setup, save the unified key shown by synckey, add a provider credential, and enter a chat model you can access when asked for the global default. You can also install with `pipx install synckey` if you use pipx.

Keep the unified setup key for administration. Run `synckey clients create quickstart` and save the application key when printed. The upstream credential stays in synckey.

If you skip setting a default, enter the exact model ID in each request or run `synckey config set-default MODEL_ID` later.

## Start and check the gateway

```bash
synckey serve --foreground
```

Leave this terminal open. In another terminal, check the local endpoint.

```bash
curl -fsS http://127.0.0.1:8787/healthz
```

A response with `"status":"ok"` confirms that the gateway is listening. It also includes the provider IDs with stored keys and counts of live, cooling, and dead keys. Use `synckey test` to check provider credentials.

## Send a chat request

Store the quickstart application key in an environment variable called `SYNCKEY_API_KEY` for these examples. In Bash, you can enter it without echoing it or putting it in shell history.

```bash
read -rs -p 'synckey key: ' SYNCKEY_API_KEY
printf '\n'
export SYNCKEY_API_KEY

curl -i http://127.0.0.1:8787/v1/chat/completions \
  -H "Authorization: Bearer ${SYNCKEY_API_KEY}" \
  -H 'Content-Type: application/json' \
  -d '{"model":"default","messages":[{"role":"user","content":"Say hello in one sentence."}]}'
```

HTTP 200 returns a chat response. If the gateway is busy, this call may wait or return HTTP 429. To accept a job ID instead, [opt in to queued responses](deferred-requests.md). If routing fails, run `synckey models --refresh` and retry with a chat model that your provider account can access.

Press Ctrl+C to stop a foreground gateway. For a detached gateway, run `synckey serve` to start it and `synckey stop` to stop it.
