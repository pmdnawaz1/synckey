# Contributing to synckey

Start with the [developer setup](docs/development.md) for Windows commands and a gateway isolated from your personal keys. From the repository root on macOS or Linux, use Python 3.12.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]" build
python -m pytest -q
```

## Choose the right check

- **Gateway changes** — Add a regression test for the behavior, run `python -m pytest tests/flows -v` and then the full suite. Use temporary state and mock provider calls. See the [test conventions](tests/README.md).
- **Queue changes** — Check immediate success, opt-in acceptance, polling, ownership and failures. Assert the number of upstream calls and stored jobs to catch duplicate work.
- **CLI changes** — Exercise help, output and exit codes. Use `GITHUB_ACTIONS=true python -m pytest tests/test_cli.py -q` to reproduce CI rendering on Unix.
- **Packaging changes** — Run `python -m build` and inspect the wheel and source distribution.
- **Docs changes** — Run `python -m pip install -r requirements-docs.txt` and preview with `zensical serve`. Check navigation, mobile layout and links, then run `zensical build --clean`. Keep generated files out of Git.

## Open a pull request

Branch from an updated `main`. Use a descriptive name such as `fix/queue-poll-timeout` or `docs/provider-setup`. Describe the user-visible change, how to reproduce it and which checks passed. Update examples and the relevant guide when changing an endpoint, command or default. Add new guides to `zensical.toml`.

Keep credentials, state databases, prompts and private traces out of commits, screenshots and issues. Review `git diff --cached` before committing. Leave package version changes to the release workflow. GitHub Pages has its own deployment workflow.
