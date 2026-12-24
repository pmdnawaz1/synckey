# Submit and collect a batch

Use the setup key or an application key issued with `synckey clients create NAME --batch`.
Batch submission uses inline JSON. The queue must be enabled.

```bash
curl -s http://127.0.0.1:8787/v1/batches \
  -H "Authorization: Bearer $SYNCKEY_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"requests":[
    {"custom_id":"a","url":"/v1/chat/completions","body":{"model":"groq/llama-3.3-70b-versatile","messages":[{"role":"user","content":"Summarize snow in one word."}]}},
    {"custom_id":"b","url":"/v1/embeddings","body":{"model":"openai/text-embedding-3-small","input":"snow"}}
  ]}'
```

Submit 1–1,000 items within the configured request size and queue capacity.
Each item needs a unique `custom_id` and a non-streaming `body` with a model.
The default method is POST. Supported paths are chat completions, completions
and embeddings. Validation is atomic. Each item runs independently after admission.

HTTP 202 includes `id`, `total` and `result_url`. Poll `GET /v1/batches/{id}`
with the same credential. Use `offset` and `limit` to page through items
(default 50, maximum 100). The response includes status counts and item results.
HTTP 202 means work remains. HTTP 200 means every item is terminal. Check each
item for a response or error. The result TTL starts when the last item finishes.
Queued inputs and completed results are stored in the local SQLite database.

For a single job that can run immediately, use [queued responses](deferred-requests.md).
