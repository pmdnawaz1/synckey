# Developer setup

Use Python 3.12 to work on the gateway and docs together. The gateway test matrix covers Python 3.10, 3.11 and 3.12. You can run tests and preview docs without provider credentials.

## Install from source

```bash
git clone https://github.com/pmdnawaz1/synckey.git
cd synckey
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]" build
synckey version
```

In Windows PowerShell activate with `.\.venv\Scripts\Activate.ps1`. The editable install picks up source edits when you restart the process.

## Run the checks

```bash
python -m pytest tests/flows -v
python -m pytest -q
python -m build
```

The first command exercises gateway scenarios. The full suite includes the component tests. The build creates a wheel and source archive under `dist/`. Follow the [testing conventions](https://github.com/pmdnawaz1/synckey/blob/main/tests/README.md) when adding coverage.

## Start an isolated gateway

For manual integration testing, choose a fresh directory and clear any database override. Use these settings in each terminal that manages this gateway. Setup needs a provider credential for live inference, which may incur charges.

```bash
unset SYNCKEY_DB SYNCKEY_API_KEY
export SYNCKEY_HOME="$PWD/.synckey"
synckey setup
synckey serve --foreground --port 8788
```

In PowerShell use `Remove-Item Env:SYNCKEY_DB, Env:SYNCKEY_API_KEY -ErrorAction SilentlyContinue` and `$env:SYNCKEY_HOME = "$PWD\.synckey"`. Check `curl http://127.0.0.1:8788/healthz` from another terminal. Change the port in [request examples](quickstart.md) to 8788. Stop with Ctrl+C.

## Preview the documentation

```bash
python -m pip install -r requirements-docs.txt
zensical serve
```

Open the local URL printed by Zensical. Edit Markdown in `docs/` and add new pages to `nav` in `zensical.toml`. Use relative `.md` links between guides. Stop the server and run `zensical build --clean` to check the generated `site/`. GitHub Actions publishes that directory to [GitHub Pages](https://pmdnawaz1.github.io/synckey/).

Read [Contributing](https://github.com/pmdnawaz1/synckey/blob/main/CONTRIBUTING.md) before opening a pull request.
