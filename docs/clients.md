---
title: Connect your app
description: Configure Python, Node.js, and LangChain clients to use the gateway.
section: Get started
nav_order: 30
---

Set the client's base URL to `http://127.0.0.1:8787/v1` and pass your unified key as its API key. These examples use the environment variable from the [Quickstart](quickstart.html). For a gateway on another server, use its HTTPS URL with the same `/v1` suffix.

Replace `default` with a model ID or alias if you want the application to choose a specific route. Run `synckey models` to inspect the model index.

## Python OpenAI SDK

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

## Node.js OpenAI SDK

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

## LangChain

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

## Streaming and deferred responses

For chat streaming, pass `stream=True` in Python or `stream: true` in JavaScript. An active stream sends chunks as the provider generates them. If the gateway returns HTTP 202 before streaming begins, the queued request later returns a complete JSON response.

Many clients expect a completion object directly from the POST. If your client does, either handle HTTP 202 with a separate HTTP call or set `deferred.enabled = false` in the gateway configuration and handle retryable errors in your app. See [Deferred requests](deferred-requests.html) for the polling contract.
