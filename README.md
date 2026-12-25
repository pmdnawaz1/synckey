# synckey

<h1 align="center">
  <img src="https://img.shields.io/github/stars/pmdnawaz1/synckey?style=flat&color=20MDFF" alt="Stars"/>
  <img src="https://img.shields.io/pypi/v/synckey?style=flat&color=20MDFF" alt="PyPI"/>
  <img src="https://img.shields.io/pypi/pyversions/synckey?style=flat&color=20MDFF" alt="Python versions"/>
  <img src="https://img.shields.io/pypi/l/synckey?style=flat&color=20MDFF" alt="License"/>
  <img src="https://img.shields.io/badge/PRs-welcome-brightgreen.svg?style=flat" alt="PRs welcome"/>
  <br/>
  One API key. Every AI model. Zero headaches.
</h1>

<p align="center">
  <img src="https://raw.githubusercontent.com/pmdnawaz1/synckey/main/assets/demo.gif" alt="synckey demo: status, keys cooling, tier-fallback events, live dashboard" width="720"/>
</p>

**synckey** lets your app use Gemini, Groq, OpenAI, Anthropic, Cerebras, Mistral, DeepSeek, xAI, and more — through a single OpenAI-compatible API key. No code changes. No rate limit nightmares. Just one endpoint.

[Documentation](https://pmdnawaz1.github.io/synckey/) · [Queued responses](https://pmdnawaz1.github.io/synckey/deferred-requests.html) · [Batch jobs](https://pmdnawaz1.github.io/synckey/batches.html) · [HTTP API](https://pmdnawaz1.github.io/synckey/api-reference.html) · [CLI](https://pmdnawaz1.github.io/synckey/cli-reference.html)

## Why synckey?

| When you need to… | How synckey helps |
| --- | --- |
| Keep a job moving when all keys are busy | [Queue the request](#send-once-and-collect-the-answer-later) and poll for the result, or [submit a batch](https://pmdnawaz1.github.io/synckey/batches.html). |
| Recover from a rate limit | Try another eligible key or provider and put the affected key on cooldown. |
| Switch models across apps | Change an alias or default centrally and set a quality floor for fallback. |
| Share a gateway with a team | Issue separate application keys, restrict batch access and set daily or monthly spending limits. |
| Understand a slow request | Inspect provider latency, key health and queued jobs in the [live dashboard](#live-dashboard). |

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

For an isolated install, use `pipx install synckey`. Run `synckey --guide` for an interactive walkthrough or `synckey serve --foreground` to watch the gateway in your terminal.

### Python OpenAI SDK

Install the SDK with `python -m pip install openai`.

```python
import os

from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8787/v1",
    api_key=os.environ["SYNCKEY_API_KEY"],
)
response = client.chat.completions.create(
    model="default",
    messages=[{"role": "user", "content": "Explain DNS in one sentence."}],
)
print(response.choices[0].message.content)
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

## Connect another client

<details>
<summary>Node.js with the OpenAI SDK</summary>

Install the SDK with `npm install openai` and run the example as an ES module.

```javascript
import OpenAI from "openai";

const client = new OpenAI({
  baseURL: "http://127.0.0.1:8787/v1",
  apiKey: process.env.SYNCKEY_API_KEY,
});
const response = await client.chat.completions.create({
  model: "default",
  messages: [{ role: "user", content: "Explain DNS in one sentence." }],
});
console.log(response.choices[0].message.content);
```

</details>

<details>
<summary>Go with net/http</summary>

This example uses only the Go standard library. Save it as `main.go` and run `go run main.go`.

```go
package main

import (
    "fmt"
    "io"
    "log"
    "net/http"
    "os"
    "strings"
    "time"
)

func main() {
    body := `{"model":"default","messages":[{"role":"user","content":"Hello!"}]}`
    req, err := http.NewRequest("POST", "http://127.0.0.1:8787/v1/chat/completions", strings.NewReader(body))
    if err != nil {
        log.Fatal(err)
    }
    req.Header.Set("Authorization", "Bearer "+os.Getenv("SYNCKEY_API_KEY"))
    req.Header.Set("Content-Type", "application/json")
    client := &http.Client{Timeout: 3 * time.Minute}
    resp, err := client.Do(req)
    if err != nil {
        log.Fatal(err)
    }
    defer resp.Body.Close()
    fmt.Println(resp.Status)
    if _, err := io.Copy(os.Stdout, resp.Body); err != nil {
        log.Fatal(err)
    }
}
```

</details>

<details>
<summary>LangChain with Python</summary>

Install the integration with `python -m pip install langchain-openai`.

```python
import os

from langchain_openai import ChatOpenAI

model = ChatOpenAI(
    base_url="http://127.0.0.1:8787/v1",
    api_key=os.environ["SYNCKEY_API_KEY"],
    model="default",
)
print(model.invoke("Explain DNS in one sentence.").content)
```

</details>

## Supported providers

The 15 built-in providers are **Gemini, Groq, Cerebras, NVIDIA NIM, GitHub Models, Cohere, OpenRouter, Together AI, Mistral, DeepSeek, xAI, SambaNova, Anthropic, OpenAI and Ollama**. Available models and endpoints depend on your provider account.

```bash
synckey providers
synckey keys add groq
synckey test
synckey models --refresh
```

You can also [register a custom OpenAI-compatible endpoint](https://pmdnawaz1.github.io/synckey/providers.html#add-a-custom-provider) in `~/.synckey/config.toml`.

## Smart routing

Give your app a stable model name such as `fast`. Replace `MODEL_ID` with a model from `synckey models`. The provider order below assumes you have keys for both services.

```bash
synckey config alias fast MODEL_ID
synckey routing priority groq gemini
synckey explain fast
```

When a key cools down, synckey can try another eligible key for the same model. If a route stays blocked, tier fallback can substitute another model. By default the requested tier sets the floor. Send `X-Quality-Floor: mid` to allow a high-tier request to fall back to mid. Disable `routing.tier_fallback` for workloads that require a specific model.

## Live dashboard

Run `synckey dash` in a separate terminal with your **setup key**. If you exported the application key above, run `(unset SYNCKEY_API_KEY && synckey dash)` in Bash to prompt for the setup key without changing your app's environment.

| Key | Action |
| --- | --- |
| `5` / `6` | View queued and batch jobs or inspect provider health and latency. |
| `j` / `k` | Select a row in the keys or queue view. |
| `c` / `t` | Cancel a waiting job or retry a failed job. |
| `e` / `d` | Enable or disable the selected provider key. |
| `y` | Confirm the pending action. |

## Configuration and security

Keep the setup key for administration. Give each application its own key and revoke it independently with `synckey clients revoke NAME`. The gateway stores key hashes and encrypts upstream credentials using `secret.key`. Restrict access to the database, encryption key and backups.

| Setting | Purpose |
| --- | --- |
| `SYNCKEY_HOME` | State directory, defaults to `~/.synckey`. Use the same directory for the CLI and service. |
| `SYNCKEY_DB` | Override the SQLite path, which defaults to `synckey.db` in the state directory. |
| `config.toml` | Configure provider endpoints, routing, budgets, queue capacity and result retention. |

<details>
<summary>Application keys and spending limits</summary>

Keep the setup key for administration. Issue a separate credential for each app.
The create command prints the secret once. SyncKey stores only its hash.

```bash
synckey clients create editor --daily 5 --monthly 40
synckey clients create labeler --batch
synckey clients list
# To remove access later, run synckey clients revoke editor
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

</details>

<details>
<summary>Provider selection and pricing</summary>

Under `[routing]`, set `strategy` to `priority` (the default), `latency`,
`reliability` or `cost`. Latency and reliability use mean response time and error
rate over the latest 1,000 recorded attempts. Cost compares the sum of input and
output rates. Ties preserve provider order. Ready keys take precedence.

```toml
[routing]
strategy = "reliability"

[tiers]
live_prices = true
price_tiers = false
prices = { "groq/example-model" = [0.25, 1.00] }
```

Live pricing is off by default. When enabled, the gateway downloads the
[OpenRouter model catalog](https://openrouter.ai/docs/api/api-reference/models/list-all-models-and-their-properties)
daily without sending prompts or keys. It caches exact model IDs and retains
the last valid catalog on failure. Prices are estimates in USD per million
tokens. A provider-specific price can be set as `provider/model`. Explicit
overrides take precedence. Restart after changing catalog options.

Enable `price_tiers` with `live_prices` to infer tiers from catalog output
prices. The low, mid, high and frontier bands start at $0, $1, $4 and $15 per
million output tokens. Cost is only a proxy for quality. Set explicit tier
overrides for models with strict quality requirements.

</details>

<details>
<summary>History retention, request limits and live routing updates</summary>

### History retention

To keep 90 days of history, set `history_days = 90` under `[gateway]` and restart.
Cleanup permanently deletes older usage, event, trace and routing records in small
batches at startup and hourly. Back up the database first if you need these
records. Totals reflect retained history. Keys and deferred jobs are unaffected.
The default of zero disables cleanup. SQLite can reuse freed space without
shrinking the database file.

### Request limits

SyncKey estimates text and tool definitions from their JSON size and budgets
1,024 tokens per image content part. This is an estimate. Provider accounting
can vary with image dimensions and detail. The gateway still applies the raw
body size limit to the full upload.

Custom providers can set `max_request_tokens`, `request_limit_note` and
`strip_assistant_reasoning`. After a 429, SyncKey reuses the observed RPM
for up to 24 hours, starting at 80% and relaxing after successful requests.
A configured RPM limit remains the ceiling.

### Live routing updates

The gateway checks defaults, aliases, routing preferences, tier overrides and
prices every two seconds. Restart after changing gateway, queue or provider
configuration. If a reload fails, the last working settings stay active.

The gateway refreshes models every 45 minutes and when the enabled key list
changes. Run `synckey models --refresh` for a manual update. A failed or empty
provider response keeps that provider’s previous models. Check `synckey dash`
or the authenticated `/v1/status` fields `index_age_seconds`, `model_refresh_errors`
and `settings_error` for freshness and failures.

</details>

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

## License

MIT.
