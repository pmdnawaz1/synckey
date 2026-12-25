"""Run with SYNCKEY_API_KEY set and a default chat model configured."""

import os
import sys
import time

import httpx


def chat(client: httpx.Client, poll_seconds: float = 300) -> dict:
    response = client.post(
        "/v1/chat/completions",
        headers={"X-Synckey-Defer": "true"},
        json={
            "model": "default",
            "messages": [{"role": "user", "content": "Explain DNS in one sentence."}],
            "stream": False,
        },
    )
    deadline = time.monotonic() + poll_seconds
    if response.status_code == 202:
        path = response.json()["result_url"]
        if not path.startswith("/v1/requests/defer_"):
            raise ValueError("Unexpected result path")
        print(f"Queued. Resume with GET {path}", file=sys.stderr, flush=True)
        while response.status_code == 202:
            retry = response.headers.get("Retry-After", response.json().get("retry_after", 5))
            delay = max(1, int(retry))
            if time.monotonic() + delay >= deadline:
                raise TimeoutError(f"Polling stopped. Resume with GET {path}")
            time.sleep(delay)
            response = client.get(path, timeout=max(0.1, deadline - time.monotonic()))
    if response.status_code != 200:
        retry = response.headers.get("Retry-After")
        hint = f" Retry after {retry}s." if retry else ""
        raise RuntimeError(f"HTTP {response.status_code}.{hint} {response.text}")
    return response.json()


if __name__ == "__main__":
    with httpx.Client(
        base_url="http://127.0.0.1:8787",
        headers={"Authorization": f"Bearer {os.environ['SYNCKEY_API_KEY']}"},
        timeout=150,
    ) as gateway:
        print(chat(gateway)["choices"][0]["message"]["content"])
