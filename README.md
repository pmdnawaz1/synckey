# synckey

Route OpenAI-compatible requests through one local gateway. Manage provider credentials centrally, switch keys when a provider rate-limits you, and **queue background work** until capacity returns.

[Documentation](https://pmdnawaz1.github.io/synckey/) · [Queued responses](https://pmdnawaz1.github.io/synckey/deferred-requests.html) · [Batch jobs](https://pmdnawaz1.github.io/synckey/batches.html) · [HTTP API](https://pmdnawaz1.github.io/synckey/api-reference.html) · [CLI](https://pmdnawaz1.github.io/synckey/cli-reference.html)

## Start the gateway

Use Python 3.10 or later and a provider key with access to a chat model. Choose that model as the default during setup. Save the setup key for administration, then issue a separate key for your app. Each secret is shown once.

```bash
python -m pip install synckey
synckey setup
synckey clients create my-app
synckey serve
curl -fsS http://127.0.0.1:8787/healthz
```

Set your SDK base URL to `http://127.0.0.1:8787/v1` and use the application key. For the Bash examples below, enter that key when prompted.

```bash
read -rs -p 'Application key: ' SYNCKEY_API_KEY
echo
export SYNCKEY_API_KEY
```

## Send once and collect the answer later

Send `X-Synckey-Defer: true` for non-streaming chat, completions or embeddings when your client can poll. A ready key still answers immediately.

```bash
curl -i http://127.0.0.1:8787/v1/chat/completions \
  -H "Authorization: Bearer $SYNCKEY_API_KEY" \
  -H 'Content-Type: application/json' \
  -H 'X-Synckey-Defer: true' \
  -d '{"model":"default","messages":[{"role":"user","content":"Explain DNS in one sentence."}],"stream":false}'
```

| HTTP status | Next step |
| --- | --- |
| **200** | Read the completed response. |
| **202** | Save `result_url`. Wait for `Retry-After` seconds, then GET that path with the same key. Repeat the GET while pending. Resubmitting the POST can duplicate work. |
| **429** | No job was accepted. Respect `Retry-After` before retrying. |

```bash
# Replace the example with the result_url returned by the POST.
RESULT_URL='/v1/requests/defer_abc123'
curl -i "http://127.0.0.1:8787$RESULT_URL" \
  -H "Authorization: Bearer $SYNCKEY_API_KEY"
```

Try the [runnable Python client](https://github.com/pmdnawaz1/synckey/blob/main/examples/queued_chat.py) or follow the [queue walkthrough](https://pmdnawaz1.github.io/synckey/deferred-requests.html). Queued prompts and results are stored in SQLite. Protect the database and its backups.

Leave the header off for interactive SDKs. By default the gateway can wait up to 30 seconds for local capacity. Streaming and audio run inline. For many inputs, [submit a batch](https://pmdnawaz1.github.io/synckey/batches.html) with a batch-enabled key.

## Run and troubleshoot

| Task | Command | Guide |
| --- | --- | --- |
| Connect a client | `synckey models --refresh` | [Python, JavaScript and LangChain](https://pmdnawaz1.github.io/synckey/clients.html) |
| Manage keys | `synckey keys` | [Providers and rate limits](https://pmdnawaz1.github.io/synckey/providers.html) |
| Preview a route | `synckey explain MODEL` | [Fallback and pricing](https://pmdnawaz1.github.io/synckey/routing.html) |
| Inspect queued jobs | `synckey deferred list` | [Dashboard controls](https://pmdnawaz1.github.io/synckey/deployment.html#dashboard-controls) |
| Check spending | `synckey usage --spend` | [Application keys and budgets](https://pmdnawaz1.github.io/synckey/configuration.html#application-keys-and-spending) |
| Diagnose errors | `synckey doctor` | [Troubleshooting](https://pmdnawaz1.github.io/synckey/troubleshooting.html) |
| Stop the gateway | `synckey stop` | [Service deployment](https://pmdnawaz1.github.io/synckey/deployment.html) |

## Development

Follow the [developer setup](https://pmdnawaz1.github.io/synckey/development.html) for an editable install, isolated state, tests, package builds and Zensical preview. See [Contributing](https://github.com/pmdnawaz1/synckey/blob/main/CONTRIBUTING.md) for pull request guidelines.

Licensed under MIT.
