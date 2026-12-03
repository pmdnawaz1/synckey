---
title: Quickstart
description: Install synckey, add a provider, and send a chat request.
nav_order: 20
---

By Mahammed Sarfaraz Nawaz Pagala

You need Python 3.10 or newer and an API key from at least one AI provider.

1. Install synckey.

   ```bash
   python -m pip install synckey
   ```

2. Run setup and follow the prompts to add your provider key. Save the unified key shown during setup.

   ```bash
   synckey setup
   ```

3. Start the gateway. Leave this terminal open while testing.

   ```bash
   synckey serve --foreground
   ```

4. Open another terminal and send a chat request. Replace `YOUR_SYNCKEY_KEY` with the unified key from setup.

   ```bash
   curl http://localhost:8787/v1/chat/completions \
     -H 'Authorization: Bearer YOUR_SYNCKEY_KEY' \
     -H 'Content-Type: application/json' \
     -d '{"model":"default","messages":[{"role":"user","content":"Hello!"}]}'
   ```

To connect an OpenAI-compatible SDK, set its base URL to `http://localhost:8787/v1` and its API key to your unified key.
