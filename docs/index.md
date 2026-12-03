---
title: Overview
description: Use one local gateway to connect your app to multiple AI providers.
nav_order: 10
---

By Mahammed Sarfaraz Nawaz Pagala

synckey is a gateway for AI APIs. Your app sends requests to one OpenAI-compatible URL using one synckey key. synckey uses the provider keys you configure to send those requests upstream.

If a provider rate-limits a key, synckey can try another eligible key. You can also configure it to use other providers or model tiers. When eligible keys are cooling down, some requests can wait in a queue.

Start with **Quickstart** to install synckey and send your first request.
