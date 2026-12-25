# Queued responses

Use the queue for background work such as summarizing documents or generating embeddings. When every eligible key is temporarily busy, synckey saves the request and gives you a job ID. Your app can close the connection and collect the answer later.

**Queueing is opt-in per request.** The server allows it by default. Clients upgrading from v0.2.3 must send the header below or `Prefer: respond-async`. Streaming and audio uploads always run inline.

## Submit once

After [setup](quickstart.md), send a non-streaming chat request. The same header works with `/v1/completions` and `/v1/embeddings`.

```bash
curl -i http://127.0.0.1:8787/v1/chat/completions \
  -H "Authorization: Bearer $SYNCKEY_API_KEY" \
  -H 'Content-Type: application/json' \
  -H 'X-Synckey-Defer: true' \
  -d '{"model":"default","messages":[{"role":"user","content":"Explain DNS in one sentence."}],"stream":false}'
```

- **200 OK** means capacity was available. Read the usual JSON answer and stop.
- **202 Accepted** means synckey saved the job. Store `result_url` before leaving the process. Sending the POST again can create a duplicate.
- **429 Too Many Requests** means no job was accepted. The queue may be full or the upstream may have rejected an attempt. Respect `Retry-After` before deciding whether to resubmit.

A 202 response includes these fields. The delay is an estimate in seconds.

```json
{
  "id": "defer_abc123",
  "object": "chat.deferred",
  "status": "queued",
  "model": "my-chat-model",
  "retry_after": 28,
  "result_url": "/v1/requests/defer_abc123"
}
```

## Collect the answer

Wait for `Retry-After` or `retry_after`. Copy the actual path from your response and use the same credential. The path already includes `/v1`.

```bash
RESULT_URL='/v1/requests/defer_abc123'
curl -i "http://127.0.0.1:8787$RESULT_URL" \
  -H "Authorization: Bearer $SYNCKEY_API_KEY"
```

| GET status | Next step |
| --- | --- |
| 202 | Still queued or running. Wait for the new delay, then repeat the GET. |
| 200 | Read the original endpoint's JSON response. Save it before expiry. |
| 404 | Check the ID, credential and retention window. |
| Other errors | Inspect `error.type` and `error.message`. A `deferred_error` is a terminal job failure. |

## Run the Python example

From a checkout with synckey installed, run [queued_chat.py](https://github.com/pmdnawaz1/synckey/blob/main/examples/queued_chat.py). It uses HTTPX, prints the path when queued and stops polling after five minutes. A client timeout leaves the job on the gateway. Resume with the saved path.

```bash
python examples/queued_chat.py
```

To exercise the busy path, use a **test gateway** with one eligible key and a configured chat default. Find the key ID with `synckey keys`. Set `synckey keys --limits 3 --rpm 1` before starting the gateway, replacing `3` with that ID. Run the example twice within a minute. The first call consumes the slot and the second should queue. Both calls can incur provider charges. Restore the previous limit afterward, using `--rpm 0` for an uncapped key.

For multiple inputs in a single submission, [send a batch](batches.md). Batches always enter the queue.

## Inspect jobs and control retention

```bash
synckey deferred list
synckey deferred get defer_abc123
```

Administrators can also [cancel or retry jobs in the dashboard](deployment.md#dashboard-controls). A retry can incur another upstream charge.

By default the worker checks every five seconds, accepts up to 1,000 waiting jobs and limits queue age to 24 hours. Completed results expire after one hour. Change [deferred settings](configuration.md#deferred-request-defaults) and restart to adjust these limits or disable new queue submissions.

**Data handling.** SQLite stores queued prompts and results without the encryption used for provider keys. Restrict access to the state directory and backups. Leave the queue header off for sensitive requests that must stay out of job storage.
