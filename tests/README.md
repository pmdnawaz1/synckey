# Testing SyncKey

Install with `python -m pip install -e '.[dev]'`. Run `python -m pytest -q` for the suite or `python -m pytest tests/flows -v` for gateway scenarios. To reproduce GitHub Actions terminal rendering locally, run `GITHUB_ACTIONS=true python -m pytest tests/test_cli.py -q`.

## Writing a regression test

- Put focused checks in `test_<component>.py`. Put multi-component scenarios in `flows/test_<behavior>.py`. Avoid release numbers, ticket IDs and priority labels in filenames.
- Use `test_<condition>_<expected_outcome>`, for example `test_full_queue_rejects_opt_in_without_creating_another_job`. Give parameter cases readable IDs so a failing scenario can run alone.
- Start from the isolated `ctx` or `synckey_home` fixture. Use a real temporary database. Mock external providers with RESPX or HTTPX MockTransport. Never depend on live credentials or internet access.
- Exercise the public CLI or gateway when checking a user flow. Check the response and relevant side effects, such as the number of upstream calls or queued jobs. Use exact outcomes for each scenario.
- Use a client context manager for startup and shutdown. Wait for an observable condition with a deadline when checking background work. For persisted usage, shutdown drains the writer.
- Check CLI exit status and plain text after decoding ANSI styles. Verify files or database state when a command changes them.
- Replace obsolete assertions with coverage of the new contract in the same change. Keep independent regression checks and reproduce the original failure before fixing it.

## References

[pytest collection conventions](https://docs.pytest.org/en/stable/explanation/goodpractices.html), [HTTPX parameter IDs](https://github.com/encode/httpx/blob/master/tests/client/test_async_client.py), [OpenAI client retry tests](https://github.com/openai/openai-python/blob/main/tests/test_client.py) and [LiteLLM saturation scenarios](https://github.com/BerriAI/litellm/blob/main/tests/integration/routing/test_fallback_on_saturation.py) informed these conventions.
