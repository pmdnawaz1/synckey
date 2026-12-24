# One gateway for your AI providers

Point your app at synckey with one API key. It selects an eligible provider key, tracks rate limits and can **queue background requests** until capacity returns.

[Send your first request](quickstart.md){ .md-button .md-button--primary }
[Queue a request](deferred-requests.md){ .md-button }

## What happens when keys are busy?

Interactive calls wait up to 30 seconds by default when a slot is expected soon. For background work, add `X-Synckey-Defer: true` to a non-streaming JSON request. Check the HTTP status before reading the response.

| Status | What your app should do |
| --- | --- |
| **200 OK** | Use the answer immediately. |
| **202 Accepted** | Save `result_url`. [Poll for the answer](deferred-requests.md#collect-the-answer) without resending the prompt. |
| **429 Too Many Requests** | Check `Retry-After` before retrying. No job ID was issued. |

## Find a guide

| I want to… | Start here |
| --- | --- |
| Connect an app | [Python, JavaScript and LangChain](clients.md) · [Audio transcription](transcription.md) |
| Process background work | [Queued responses](deferred-requests.md) · [Batch jobs](batches.md) |
| Manage capacity | [Provider keys and limits](providers.md) · [Model fallback](routing.md) |
| Run the gateway | [Deployment and monitoring](deployment.md) · [Configuration](configuration.md) |
| Diagnose a failure | [Troubleshooting](troubleshooting.md) · [OpenCode and request limits](opencode-and-request-limits.md) |
| Look up a command or endpoint | [CLI](cli-reference.md) · [HTTP API](api-reference.md) |
| Work on synckey | [Developer setup](development.md) · [Request lifecycle](architecture.md) |
