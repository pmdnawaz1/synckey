---
title: Troubleshooting
description: Check the gateway, credentials, and provider limits.
nav_order: 50
---

By Mahammed Sarfaraz Nawaz Pagala

| What happened | What to check |
| --- | --- |
| Connection refused | Start the gateway and check the host and port with `curl http://localhost:8787/healthz`. |
| HTTP 401 | Check that your app sends the current unified synckey key. If you ran `synckey renew`, update your app with the new key. |
| HTTP 429 | Wait for the duration in `Retry-After` when present. Run `synckey status` or `synckey dash` to check provider key cooldowns. |
| Model unavailable | Run `synckey models --refresh` and check that your provider account can use the model. |
| HTTP 202 | Follow the returned `result_url` to check the queued request. |

Run `synckey events` to see recent rate limits and fallbacks. Use `synckey usage` to review recorded usage.
