"""synckey command-line interface."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import __version__, commands
from .config import ensure_home, generate_unified_key, home
from .context import Context
from .db import sha256
from .logs import format_bytes, log_storage_stats, prune_old_logs, read_log_lines
from .models_dev import (
    MIN_QUERY_LEN,
    CatalogProvider,
    fetch_catalog,
    parse_selection,
    search_providers,
)
from .state import Health
from .tiers import (
    TIER_BY_NAME,
    TIER_NAMES,
    model_price_info,
    model_tier,
    model_tier_info,
)
from .updates import check_for_update, format_update_markup, format_update_text


def _help_epilog() -> str | None:
    info = check_for_update(allow_network=False)
    return format_update_text(info) if info else None


app = typer.Typer(
    name="synckey",
    help="Merge every AI provider key behind one unified, OpenAI-compatible API key.",
    epilog=_help_epilog(),
    no_args_is_help=False,
    add_completion=False,
)


@app.callback(invoke_without_command=True)
def synckey_main(ctx: typer.Context, guide: bool = typer.Option(False, "--guide", help="Interactive walkthrough of synckey concepts.")):
    """synckey merge every AI provider behind one key."""
    if guide:
        _run_guide()
        raise typer.Exit(0)
    if ctx.invoked_subcommand is not None:
        return
    console.print(ctx.command.get_help(ctx))
    upd = check_for_update(allow_network=True)
    if upd:
        console.print(f"\n{format_update_markup(upd)}")


config_app = typer.Typer(help="View and edit routing preferences (defaults, aliases).")
app.add_typer(config_app, name="config")
tier_app = typer.Typer(
    help="Inspect and override model quality tiers and prices.",
    invoke_without_command=True,
    no_args_is_help=False,
)
app.add_typer(tier_app, name="tier")
routing_app = typer.Typer(help="Routing preferences: provider priority and fallback presets.")
app.add_typer(routing_app, name="routing")

app.add_typer(commands.clients, name="clients")
app.command()(commands.doctor)
app.command()(commands.explain)
config_app.command("validate")(commands.validate)

console = Console()
err_con = Console(stderr=True)


def load_ctx() -> Context:
    ensure_home()
    try:
        return Context()
    except (ValueError, TypeError, OSError) as exc:
        err_con.print(
            f"[red]Configuration error:[/] {exc}\n"
            "[dim]Check config.toml with `synckey config validate`.[/]"
        )
        raise typer.Exit(1)


def _print_update_notice(*, allow_network: bool = True) -> None:
    upd = check_for_update(allow_network=allow_network)
    if upd:
        console.print(format_update_markup(upd))


def fmt_num(n: int | None) -> str:
    n = n or 0
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def fmt_cost(usd: float | None, *, default: str = "—") -> str:
    if usd is None:
        return default
    if usd == 0:
        return "$0.00"
    if usd < 0.001:
        return f"${usd * 1000:.3f}m"  # milli-dollars
    return f"${usd:.4f}"


def fmt_ago(ts: float | None) -> str:
    if not ts:
        return "never"
    secs = max(0, int(time.time() - ts))
    if secs < 5:
        return "just now"
    if secs < 60:
        return f"{secs}s ago"
    if secs < 3600:
        return f"{secs // 60}m ago"
    if secs < 86400:
        return f"{secs // 3600}h ago"
    return f"{secs // 86400}d ago"


def mask_secret(secret: str) -> str:
    """Mask the middle of a single key while keeping recognizable start and end."""
    s = secret.strip()
    if not s:
        return ""
    if len(s) <= 4:
        return "•" * len(s)
    if len(s) <= 10:
        return f"{s[:2]}{'•' * (len(s) - 4)}{s[-2:]}"
    head = s[:6] if len(s) >= 14 else s[:4]
    tail = s[-4:]
    mid = min(10, max(3, len(s) - len(head) - len(tail)))
    return f"{head}{'•' * mid}{tail}"


def mask_multi_input(raw: str) -> str:
    """Mask each comma-separated segment in a live key input buffer."""
    parts = raw.split(",")
    out = []
    for part in parts:
        lead = len(part) - len(part.lstrip())
        trail = len(part) - len(part.rstrip())
        core = part.strip()
        if not core:
            out.append(part)
        else:
            out.append((" " * lead) + mask_secret(core) + (" " * trail))
    return ",".join(out)


def _prompt_masked_keys(prompt_text: str) -> str:
    """Read a key (or comma-separated keys) while echoing start•••end live."""
    if not sys.stdin.isatty():
        return typer.prompt(prompt_text, hide_input=True)

    prefix = f"{prompt_text}: "
    if os.name == "nt":
        import msvcrt

        buf: list[str] = []
        sys.stdout.write(prefix)
        sys.stdout.flush()
        while True:
            ch = msvcrt.getwch()
            if ch in ("\r", "\n"):
                sys.stdout.write("\n")
                sys.stdout.flush()
                return "".join(buf)
            if ch == "\x03":
                sys.stdout.write("\n")
                raise KeyboardInterrupt
            if ch in ("\x08", "\x7f"):
                if buf:
                    buf.pop()
            elif ch == "\x15":
                buf.clear()
            elif ch in ("\x00", "\xe0"):
                msvcrt.getwch()
                continue
            elif ch >= " ":
                buf.append(ch)
            masked = mask_multi_input("".join(buf))
            sys.stdout.write(f"\r{prefix}{masked}   ")
            sys.stdout.write(f"\r{prefix}{masked}")
            sys.stdout.flush()

    import select
    import termios
    import tty

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    buf = []
    sys.stdout.write(prefix)
    sys.stdout.flush()
    try:
        tty.setraw(fd)
        while True:
            raw = os.read(fd, 4096)
            if not raw:
                break
            # Drain any immediate paste chunks so bulk pastes render once.
            while select.select([fd], [], [], 0.01)[0]:
                more = os.read(fd, 4096)
                if not more:
                    break
                raw += more
            text = raw.decode("utf-8", errors="ignore")
            done = False
            i = 0
            while i < len(text):
                ch = text[i]
                if ch in ("\r", "\n"):
                    done = True
                    break
                if ch == "\x03":
                    raise KeyboardInterrupt
                if ch == "\x04" and not buf:
                    raise EOFError
                if ch in ("\x7f", "\x08"):
                    if buf:
                        buf.pop()
                elif ch == "\x15":
                    buf.clear()
                elif ch == "\x1b":
                    # Skip ANSI escape sequences (e.g. bracketed paste markers, arrows).
                    j = i + 1
                    while j < len(text) and text[j] not in "~ABCDEFGHJKSTfmin":
                        j += 1
                    i = j
                elif ch >= " ":
                    buf.append(ch)
                i += 1
            masked = mask_multi_input("".join(buf))
            sys.stdout.write(f"\r\033[2K{prefix}{masked}")
            sys.stdout.flush()
            if done:
                sys.stdout.write("\r\n")
                sys.stdout.flush()
                return "".join(buf)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    return "".join(buf)


def health_text(h: Health, remaining: float = 0) -> Text:
    if h == Health.DEAD:
        return Text("DEAD", style="bold red")
    if h == Health.COOLING:
        return Text(f"COOLING {int(remaining)}s", style="yellow")
    return Text("LIVE", style="green")


providers_app = typer.Typer(
    help="List, add (with models.dev lookup), or remove custom providers.",
    invoke_without_command=True,
    no_args_is_help=False,
)
app.add_typer(providers_app, name="providers")


@providers_app.callback()
def providers_main(ctx_: typer.Context):
    """List every supported provider (built-in and custom) with protocol and status."""
    if ctx_.invoked_subcommand is not None:
        return
    ctx = load_ctx()
    configured = set(ctx.db.providers_with_keys())
    table = Table(title="Supported providers  (add: synckey providers add <name|url>  ·  inspect: synckey providers show <id>)")
    table.add_column("id", style="cyan", no_wrap=True)
    table.add_column("name")
    table.add_column("protocol", no_wrap=True)
    table.add_column("src", style="dim", no_wrap=True)
    table.add_column("keys", justify="right")
    table.add_column("auth", style="dim")
    table.add_column("latency", justify="right", style="dim")
    for pid, prov in sorted(ctx.providers.items()):
        n = len(ctx.db.list_keys(provider=pid))
        flag = f"[green]{n}[/]" if pid in configured else str(n)
        lat = f"{prov.last_latency_ms}ms" if prov.last_latency_ms is not None else "—"
        table.add_row(pid, prov.name, prov.protocol, prov.source, flag, prov.auth, lat)
    console.print(table)
    ctx.close()


def _save_custom_provider(ctx: Context, spec: dict) -> None:
    """Persist a custom provider in SQLite (live-reloaded by gateway, zero restart)."""
    ctx.db.upsert_custom_provider(spec)
    ctx.reload_providers()


def _read_json_prompt(label: str) -> dict:
    """Prompt for a single-line or pasted JSON object with strict validation + retry."""
    import json as _json

    while True:
        console.print(f"[bold]{label}[/] (paste valid JSON, then Enter; empty line to cancel)")
        raw = typer.prompt(">", default="", show_default=False).strip()
        if not raw:
            raise typer.Abort()
        try:
            obj = _json.loads(raw)
        except ValueError as exc:
            err_con.print(f"[red]Invalid JSON:[/] {exc}. Fix trailing commas/comments and try again.")
            continue
        if not isinstance(obj, dict):
            err_con.print("[red]Expected a JSON object ({...}).[/]")
            continue
        return obj


def _run_custom_mapping_wizard(base_url: str, default_auth: str) -> tuple[str, dict] | None:
    """Hardened wizard for non-standard REST APIs: ranked choices, preserved statics, dry-run."""
    from .adapters import (
        AdapterError,
        dry_run_custom_spec,
        find_text_candidates,
        find_token_candidates,
    )

    console.print(
        Panel.fit(
            "This endpoint doesn't look like OpenAI, Anthropic, or Gemini.\n"
            "We'll map its request & response with a safe JSON template (zero eval, dry-run verified).",
            title="Custom API mapping",
            border_style="yellow",
        )
    )
    if not typer.confirm("Set up a custom API mapping now?", default=False):
        return None

    chat_path = typer.prompt("POST path (e.g. /v2/generate)", default="/chat/completions").strip()
    if not chat_path.startswith("/"):
        chat_path = "/" + chat_path

    auth_header = typer.prompt(
        "Auth header name (e.g. X-API-Token, or Enter for standard auth)",
        default="",
        show_default=False,
    ).strip()
    auth_prefix = ""
    auth_style = default_auth
    if auth_header:
        auth_prefix = typer.prompt(
            f"Prefix before key in {auth_header} (e.g. 'Bearer ' or Enter for none)",
            default="",
            show_default=False,
        )
        auth_style = f"header:{auth_header}"

    try:
        sample_req = _read_json_prompt("Sample REQUEST JSON from the provider's docs")
        sample_res = _read_json_prompt("Sample RESPONSE JSON from the provider's docs")
    except typer.Abort:
        return None

    # Preserve every static field in sample_req; only swap fields the user picks.
    tmpl = dict(sample_req)
    req_keys = list(tmpl.keys())
    console.print("\n[bold]Request fields found:[/] " + ", ".join(f"[cyan]{i+1}[/] {k}" for i, k in enumerate(req_keys)))

    def _pick_req_key(purpose: str, required: bool = False) -> str | None:
        while True:
            raw = typer.prompt(
                f"Which field is {purpose}? (number or key name" + ("" if required else ", Enter to skip") + ")",
                default="",
                show_default=False,
            ).strip()
            if not raw and not required:
                return None
            if raw.isdigit() and 1 <= int(raw) <= len(req_keys):
                return req_keys[int(raw) - 1]
            if raw in tmpl:
                return raw
            err_con.print("[yellow]Pick a valid field number or key name.[/]")

    model_key = _pick_req_key("model")
    if model_key:
        tmpl[model_key] = "{{model}}"
    msg_key = _pick_req_key("messages (full array) OR prompt (last user text)", required=True)
    if msg_key:
        is_list = isinstance(sample_req.get(msg_key), list)
        tmpl[msg_key] = "{{messages}}" if is_list else "{{prompt}}"
    sys_key = _pick_req_key("system prompt")
    if sys_key:
        tmpl[sys_key] = "{{system}}"
    max_key = _pick_req_key("max_tokens")
    if max_key:
        tmpl[max_key] = "{{max_tokens}}"

    # Ranked response text candidates — user ALWAYS picks explicitly.
    text_cands = find_text_candidates(sample_res)
    if not text_cands:
        err_con.print("[red]No string fields found in sample response JSON.[/]")
        return None
    console.print("\n[bold]Reply text candidates (ranked):[/]")
    for idx, (path, prev) in enumerate(text_cands[:12], start=1):
        console.print(f"  [cyan]{idx:2d}[/] {path}  [dim]= {prev!r}[/]")
    pick = typer.prompt("Pick reply text field number (or type exact dot path)").strip()
    if pick.isdigit() and 1 <= int(pick) <= len(text_cands[:12]):
        res_text_path = text_cands[int(pick) - 1][0]
    else:
        res_text_path = pick

    # Optional token fields — only suggest token-named numeric keys.
    tok_cands = find_token_candidates(sample_res)
    res_in = res_out = res_err = ""
    if tok_cands:
        console.print("\n[bold]Token count candidates (optional):[/]")
        for idx, (path, val) in enumerate(tok_cands[:10], start=1):
            console.print(f"  [cyan]{idx:2d}[/] {path}  [dim]= {val}[/]")
        p_in = typer.prompt("Input tokens field (number/path, Enter to skip)", default="", show_default=False).strip()
        if p_in:
            res_in = tok_cands[int(p_in) - 1][0] if (p_in.isdigit() and 1 <= int(p_in) <= len(tok_cands[:10])) else p_in
        p_out = typer.prompt("Output tokens field (number/path, Enter to skip)", default="", show_default=False).strip()
        if p_out:
            res_out = tok_cands[int(p_out) - 1][0] if (p_out.isdigit() and 1 <= int(p_out) <= len(tok_cands[:10])) else p_out

    res_err = typer.prompt(
        "Optional error field path (e.g. error.message, Enter to skip)",
        default="",
        show_default=False,
    ).strip()

    spec: dict = {
        "chat_path": chat_path,
        "req_template": tmpl,
        "res_text_path": res_text_path,
    }
    if auth_header:
        spec["auth_header"] = auth_header
        spec["auth_prefix"] = auth_prefix
    if res_in:
        spec["res_in_tokens_path"] = res_in
    if res_out:
        spec["res_out_tokens_path"] = res_out
    if res_err:
        spec["res_error_path"] = res_err

    # Mandatory dry-run preview against the user's sample response.
    import json as _json

    try:
        preview_text, preview_tok = dry_run_custom_spec(spec, sample_res)
    except AdapterError as exc:
        err_con.print(f"[red]Dry-run failed:[/] {exc}")
        return None

    console.print(
        Panel.fit(
            f"POST {base_url.rstrip('/')}{chat_path}\n"
            f"req template: {_json.dumps(tmpl)}\n"
            f"extracted reply: [green]{preview_text[:120]!r}[/]\n"
            f"extracted tokens: in={preview_tok[0]} out={preview_tok[1]} total={preview_tok[2]}",
            title="Dry-run preview",
            border_style="green",
        )
    )
    if not typer.confirm("Save this custom mapping?", default=True):
        return None
    return auth_style, spec


def _pick_catalog_models(cp: CatalogProvider) -> list:
    """Let the user choose models (with optional filter) from a models.dev provider."""
    models = list(cp.models)
    if not models:
        console.print(f"[dim]No models listed in models.dev for {cp.name}.[/]")
        return []

    filtered = models
    if len(models) > 25:
        q = typer.prompt(
            f"{cp.name} has {len(models)} models — filter by keyword (Enter to show first 25)",
            default="",
            show_default=False,
        ).strip().lower()
        if q:
            filtered = [m for m in models if q in m.id.lower() or q in m.name.lower()]
            if not filtered:
                console.print(f"[yellow]No models matched '{q}'. Showing first 25.[/]")
                filtered = models[:25]
        else:
            filtered = models[:25]

    table = Table(title=f"{cp.name} models from models.dev ({len(filtered)} shown / {len(models)} total)")
    table.add_column("#", justify="right", style="cyan", no_wrap=True)
    table.add_column("model id", style="cyan")
    table.add_column("tier")
    table.add_column("in $/M", justify="right")
    table.add_column("out $/M", justify="right")
    for idx, m in enumerate(filtered, start=1):
        t_val = model_tier(m.id) or m.suggested_tier
        t_name = TIER_NAMES.get(t_val or 0, "—")
        in_s = f"${m.cost_in:g}" if m.cost_in is not None else "—"
        out_s = f"${m.cost_out:g}" if m.cost_out is not None else "—"
        table.add_row(str(idx), m.id, t_name, in_s, out_s)
    console.print(table)

    raw = typer.prompt(
        "Select models (e.g. 1,3,5 or 1-4 or 'all', Enter to skip)",
        default="",
        show_default=False,
    ).strip()
    indices = parse_selection(raw, len(filtered))
    return [filtered[i] for i in indices]


def _apply_models_dev_selection(ctx: Context, pid: str, chosen: list) -> None:
    """Save chosen models.dev models into the live index plus tier/price overrides."""
    if not chosen:
        return
    ctx.router.merge_provider_models(pid, [m.id for m in chosen])
    priced = 0
    tiered = 0
    for m in chosen:
        if m.cost_in is not None and m.cost_out is not None:
            ctx.prefs.set_price_override(m.id, m.cost_in, m.cost_out)
            priced += 1
        if model_tier(m.id) is None and m.suggested_tier is not None:
            t_name = TIER_NAMES.get(m.suggested_tier)
            if t_name:
                ctx.prefs.set_tier_override(m.id, t_name)
                tiered += 1
    console.print(
        f"[green]Saved[/] {len(chosen)} model(s) for [cyan]{pid}[/] "
        f"({priced} with $/M prices, {tiered} with suggested tiers)."
    )


def _add_provider_from_url(ctx: Context, raw_url: str) -> str | None:
    """Probe an arbitrary URL, auto-detect protocol (or launch hardened custom wizard), and save to SQLite."""
    from .probe import probe_endpoint

    url = raw_url.strip().rstrip("/")
    pid = typer.prompt("Provider id (short lowercase slug, e.g. myapi)").strip().lower()
    if not pid or not all(c.isalnum() or c in "_-" for c in pid):
        err_con.print("[red]Invalid provider id (use letters, numbers, '-' or '_').[/]")
        return None
    name = typer.prompt("Display name", default=pid).strip() or pid
    secret = _prompt_masked_keys(f"{name} API key (Enter if local/no auth)").strip()

    console.print(f"[dim]Probing {url}...[/]")
    probe = probe_endpoint(url, secret=secret or None)
    custom_spec = None
    protocol = probe.protocol
    auth = probe.auth
    final_url = probe.base_url
    models_path = probe.models_path
    chat_path = ""
    source = "probe"

    if probe.ok and protocol:
        console.print(f"[green]Detected:[/] {probe.note} (auth={auth})")
    else:
        console.print(f"[yellow]Auto-probe did not match OpenAI/Anthropic/Gemini:[/] {probe.note}")
        wiz = _run_custom_mapping_wizard(url, auth)
        if wiz is None:
            return None
        auth, custom_spec = wiz
        protocol = "custom"
        chat_path = custom_spec["chat_path"]
        source = "custom"

    spec: dict = {
        "id": pid,
        "name": name,
        "base_url": final_url,
        "protocol": protocol,
        "auth": auth,
        "chat_path": chat_path,
        "models_path": models_path,
        "custom_spec": custom_spec,
        "source": source,
        "last_verified_at": time.time() if probe.ok else None,
        "last_latency_ms": probe.latency_ms,
        "caps": {"models_endpoint": probe.ok, "model_count": len(probe.models)},
    }
    _save_custom_provider(ctx, spec)
    console.print(f"[green]Saved provider[/] [cyan]{pid}[/] (protocol={protocol}, live-reloaded in gateway)")

    if secret:
        for s in (x.strip() for x in secret.split(",") if x.strip()):
            _add_one_key(ctx, pid, s, None, 1, None, None)

    if probe.models:
        ctx.router.merge_provider_models(pid, probe.models)
        console.print(f"[green]Indexed[/] {len(probe.models)} discovered model(s).")
        if not ctx.prefs.provider_default(pid):
            dflt = typer.prompt("Default model (Enter to skip)", default=probe.models[0]).strip()
            if dflt:
                ctx.prefs.set_provider_default(pid, dflt)
    return pid


def _add_provider_from_models_dev(
    ctx: Context,
    query: str,
    *,
    force_refresh: bool = False,
) -> str | None:
    """Search models.dev for providers matching query (>=4 letters) and walk through adding one."""
    from .probe import detect_protocol_from_models_dev

    if len(query.strip()) < MIN_QUERY_LEN:
        err_con.print(f"[yellow]Type at least {MIN_QUERY_LEN} letters to search models.dev.[/]")
        return None
    console.print(f"[dim]Searching models.dev for '{query}'...[/]")
    catalog = fetch_catalog(force=force_refresh)
    if catalog is None:
        err_con.print("[yellow]Could not reach models.dev (offline or disabled).[/]")
        return None
    matches = search_providers(query, catalog)
    if not matches:
        console.print(f"[yellow]No providers matched '{query}' on models.dev.[/]")
        return None

    table = Table(title=f"models.dev matches for '{query}'")
    table.add_column("#", justify="right", style="cyan", no_wrap=True)
    table.add_column("id", style="cyan", no_wrap=True)
    table.add_column("name")
    table.add_column("protocol")
    table.add_column("base_url", style="blue")
    table.add_column("env", style="dim")
    table.add_column("models", justify="right")
    for idx, cp in enumerate(matches, start=1):
        proto, _, note = detect_protocol_from_models_dev(cp.npm, cp.base_url)
        proto_cell = proto or "[red]unsupported[/]"
        table.add_row(
            str(idx),
            cp.id,
            cp.name,
            proto_cell,
            cp.base_url or "(enter manually)",
            ", ".join(cp.env[:2]),
            str(len(cp.models)),
        )
    console.print(table)

    pick = typer.prompt("Pick provider number (Enter to cancel)", default="", show_default=False).strip()
    if not pick:
        return None
    if not pick.isdigit() or not (1 <= int(pick) <= len(matches)):
        err_con.print("[red]Invalid selection.[/]")
        return None
    cp = matches[int(pick) - 1]

    proto, default_auth, proto_note = detect_protocol_from_models_dev(cp.npm, cp.base_url)
    if proto is None:
        err_con.print(f"[red]Unsupported protocol:[/] {proto_note}")
        if not typer.confirm("Enter an OpenAI-compatible proxy base URL instead?", default=False):
            return None
        proto = "openai"
        default_auth = "bearer"
    else:
        console.print(f"[dim]Detected protocol: {proto} ({proto_note})[/]")

    base_url = typer.prompt("Base URL (confirm or edit)", default=cp.base_url).strip().rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        err_con.print("[red]Base URL must start with http:// or https://[/]")
        return None

    auth = typer.prompt(
        "Auth style (bearer | x-api-key | x-goog-api-key | query:PARAM | none)",
        default=default_auth,
    ).strip()
    if auth not in ("bearer", "x-api-key", "x-goog-api-key", "none") and not auth.startswith("query:"):
        err_con.print("[red]Invalid auth style.[/]")
        return None

    pid = cp.id.lower()
    chat_path = "/messages" if proto == "anthropic" else ""
    spec: dict = {
        "id": pid,
        "name": cp.name,
        "base_url": base_url,
        "protocol": proto,
        "chat_path": chat_path,
        "models_path": "/models",
        "auth": auth,
        "env": list(cp.env),
        "signup": cp.doc,
        "source": "models.dev",
    }
    _save_custom_provider(ctx, spec)
    console.print(
        f"[green]Added provider[/] [cyan]{pid}[/] ({cp.name}) -> {base_url} "
        f"[dim](protocol={proto}, live-reloaded)[/]"
    )

    chosen = _pick_catalog_models(cp)
    _apply_models_dev_selection(ctx, pid, chosen)

    if auth != "none":
        entered = _prompt_masked_keys(
            f"{cp.name} API key (one or comma-separated, Enter to skip)"
        ).strip()
        if entered:
            for s in (x.strip() for x in entered.split(",") if x.strip()):
                _add_one_key(ctx, pid, s, None, 1, None, None)

    if chosen and not ctx.prefs.provider_default(pid):
        dflt = typer.prompt(
            f"Default model for {pid} (Enter to skip)",
            default=chosen[0].id,
            show_default=True,
        ).strip()
        if dflt:
            ctx.prefs.set_provider_default(pid, dflt)
            console.print(f"[green]Set {pid} default ->[/] [cyan]{dflt}[/]")
    return pid


@providers_app.command("add")
def providers_add(
    query: str = typer.Argument(None, help="Provider name (4+ letters searches models.dev), id, or base URL."),
    base_url: str = typer.Argument(None, help="Optional base URL (saves directly, skips models.dev)."),
    name: str = typer.Option(None, "--name", help="Display name (manual add)."),
    protocol: str = typer.Option("openai", "--protocol", help="openai | anthropic | gemini | custom"),
    auth: str = typer.Option("bearer", "--auth", help="bearer | x-api-key | x-goog-api-key | query:PARAM | none"),
    chat_path: str = typer.Option("", "--chat-path", help="Custom chat endpoint path."),
    env: str = typer.Option(None, "--env", help="Env var name for --from-env."),
    models_path: str = typer.Option("/models", "--models-path", help="Models endpoint path."),
    refresh: bool = typer.Option(False, "--refresh", "-r", help="Force re-fetch models.dev catalog."),
):
    """Add a provider (saved to SQLite, live-reloaded with zero restart).

    Examples:
      synckey providers add fire                          # search models.dev + pick models
      synckey providers add https://api.example.com/v1    # auto-probe URL & detect protocol
      synckey providers add localai http://127.0.0.1:1234/v1 --auth none
    """
    from .adapters import SUPPORTED_PROTOCOLS

    ctx = load_ctx()

    # Manual direct endpoint add.
    if query and base_url:
        pid = query.strip().lower()
        url = base_url.strip().rstrip("/")
        proto = protocol.strip().lower()
        if not url.startswith(("http://", "https://")):
            err_con.print("[red]Base URL must start with http:// or https://[/]")
            ctx.close()
            raise typer.Exit(1)
        if proto not in SUPPORTED_PROTOCOLS:
            err_con.print(f"[red]Protocol must be one of:[/] {', '.join(SUPPORTED_PROTOCOLS)}")
            ctx.close()
            raise typer.Exit(1)
        if auth not in ("bearer", "x-api-key", "x-goog-api-key", "none") and not auth.startswith("query:"):
            err_con.print("[red]Invalid --auth style.[/]")
            ctx.close()
            raise typer.Exit(1)
        spec: dict = {
            "id": pid,
            "name": name or pid,
            "base_url": url,
            "protocol": proto,
            "chat_path": chat_path,
            "models_path": models_path,
            "auth": auth,
            "env": [e.strip() for e in env.split(",") if e.strip()] if env else [],
            "source": "manual",
        }
        _save_custom_provider(ctx, spec)
        console.print(
            f"[green]Added provider[/] [cyan]{pid}[/] -> {url} "
            f"(protocol={proto}, auth={auth}, live-reloaded)"
        )
        ctx.close()
        return

    if not sys.stdin.isatty():
        err_con.print("[red]Pass <id> <base_url> for non-interactive use.[/]")
        ctx.close()
        raise typer.Exit(1)

    q = (query or "").strip()
    if q.startswith(("http://", "https://")):
        added = _add_provider_from_url(ctx, q)
        ctx.close()
        if added is None:
            raise typer.Exit(1)
        return

    while len(q) < MIN_QUERY_LEN:
        q = typer.prompt(
            f"Provider name ({MIN_QUERY_LEN}+ letters for models.dev) or http(s):// URL"
        ).strip()
        if not q:
            ctx.close()
            return
        if q.startswith(("http://", "https://")):
            added = _add_provider_from_url(ctx, q)
            ctx.close()
            if added is None:
                raise typer.Exit(1)
            return

    added = _add_provider_from_models_dev(ctx, q, force_refresh=refresh)
    ctx.close()
    if added is None:
        raise typer.Exit(1)


@providers_app.command("show")
def providers_show(provider_id: str = typer.Argument(..., help="Provider id to inspect.")):
    """Show a provider's protocol card, exact outbound URL, auth, and wire shape."""
    from .adapters import wire_preview

    pid = provider_id.strip().lower()
    ctx = load_ctx()
    prov = ctx.providers.get(pid)
    if not prov:
        err_con.print(f"[red]Unknown provider '{pid}'.[/]")
        ctx.close()
        raise typer.Exit(1)
    wp = wire_preview(prov)
    keys = ctx.db.list_keys(provider=pid)
    models = sorted(m for m, ps in ctx.router.index.items() if pid in ps)
    verified = fmt_ago(prov.last_verified_at) if prov.last_verified_at else "never"
    lat = f"{prov.last_latency_ms}ms" if prov.last_latency_ms is not None else "—"
    lines = [
        f"name:      [bold]{prov.name}[/]   source: [dim]{prov.source}[/]   keys: {len(keys)}",
        f"protocol:  [cyan]{wp['protocol']}[/]   verified: {verified}   latency: {lat}",
        f"chat URL:  POST [blue]{wp['chat_url']}[/]",
        f"models:    GET  [blue]{wp['models_url']}[/] ({len(models)} indexed)",
        f"auth:      [dim]{wp['auth']}[/]",
        f"wire req:  [dim]{wp['req']}[/]",
        f"wire res:  [dim]{wp['res']}[/]",
    ]
    if prov.extra_headers:
        lines.append(f"headers:   {', '.join(sorted(prov.extra_headers))}")
    if prov.strip_assistant_reasoning:
        lines.append("quirks:    strip_assistant_reasoning=true")
    if prov.max_request_tokens:
        lines.append(f"max req:   {prov.max_request_tokens} tokens ({prov.request_limit_note or 'limit'})")
    if prov.transcription_path:
        lines.append(f"audio:     POST {prov.base_url.rstrip('/')}{prov.transcription_path}")
    console.print(Panel.fit("\n".join(lines), title=f"Provider: {pid}", border_style="cyan"))
    ctx.close()


@providers_app.command("probe")
def providers_probe(provider_id: str = typer.Argument(..., help="Provider id to verify.")):
    """Re-verify a provider's endpoint, auth, latency, and models (read-only)."""
    from .probe import probe_provider

    pid = provider_id.strip().lower()
    ctx = load_ctx()
    prov = ctx.providers.get(pid)
    if not prov:
        err_con.print(f"[red]Unknown provider '{pid}'.[/]")
        ctx.close()
        raise typer.Exit(1)
    try:
        secret = ctx.first_secret(pid)
    except RuntimeError:
        secret = None
    console.print(f"[dim]Probing {pid} ({prov.base_url})...[/]")
    res = probe_provider(prov, secret=secret)
    color = "green" if res.ok else "red"
    console.print(f"[{color}]{'OK' if res.ok else 'FAILED'}[/]  {res.note}")
    if res.ok and res.models:
        ctx.router.merge_provider_models(pid, res.models)
    if ctx.db.get_custom_provider(pid):
        ctx.db.update_custom_provider_probe(
            pid,
            latency_ms=res.latency_ms,
            caps={"models_endpoint": res.ok, "model_count": len(res.models)},
        )
    ctx.close()
    if not res.ok:
        raise typer.Exit(1)


@providers_app.command("export")
def providers_export(provider_id: str = typer.Argument(..., help="Provider id to export from SQLite (no API keys).")):
    """Print a shareable, key-free JSON spec for a provider stored in SQLite."""
    import json as _json

    pid = provider_id.strip().lower()
    ctx = load_ctx()
    spec = ctx.db.get_custom_provider(pid)
    if not spec:
        err_con.print(f"[red]No provider '{pid}' in SQLite.[/]")
        ctx.close()
        raise typer.Exit(1)
    spec.pop("updated_at", None)
    spec.pop("last_verified_at", None)
    spec.pop("last_latency_ms", None)
    console.print(_json.dumps(spec, indent=2), soft_wrap=True)
    ctx.close()


@providers_app.command("import")
def providers_import(spec_file: Path = typer.Argument(..., help="Path to a provider JSON spec file.")):
    """Validate and import a custom provider JSON spec into SQLite (live-reloaded)."""
    import json as _json
    from .adapters import SUPPORTED_PROTOCOLS, validate_custom_spec

    try:
        spec = _json.loads(spec_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        err_con.print(f"[red]Cannot read spec file:[/] {exc}")
        raise typer.Exit(1)
    if not isinstance(spec, dict) or not spec.get("id") or not spec.get("base_url"):
        err_con.print("[red]Spec JSON must contain 'id' and 'base_url'.[/]")
        raise typer.Exit(1)
    url = str(spec["base_url"]).strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        err_con.print("[red]base_url must start with http:// or https://[/]")
        raise typer.Exit(1)
    proto = str(spec.get("protocol") or "openai").lower()
    if proto not in SUPPORTED_PROTOCOLS:
        err_con.print(f"[red]protocol must be one of:[/] {', '.join(SUPPORTED_PROTOCOLS)}")
        raise typer.Exit(1)
    if proto == "custom":
        errs = validate_custom_spec(spec.get("custom_spec") or {})
        if errs:
            for e in errs:
                err_con.print(f"[red]Invalid custom_spec:[/] {e}")
            raise typer.Exit(1)
    spec["id"] = str(spec["id"]).strip().lower()
    spec["base_url"] = url
    spec["protocol"] = proto
    spec["source"] = "import"

    ctx = load_ctx()
    _save_custom_provider(ctx, spec)
    console.print(f"[green]Imported provider[/] [cyan]{spec['id']}[/] (protocol={proto}, live-reloaded)")
    ctx.close()


@providers_app.command("rm")
def providers_rm(
    provider_id: str = typer.Argument(..., help="Provider id to remove from SQLite (and config.toml if defined there)."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt."),
):
    """Remove a provider from SQLite (and config.toml if defined there)."""
    pid = provider_id.strip().lower()
    ctx = load_ctx()
    in_db = ctx.db.get_custom_provider(pid) is not None
    remaining = [p for p in ctx.settings.custom_providers if str(p.get("id", "")).lower() != pid]
    in_toml = len(remaining) != len(ctx.settings.custom_providers)
    if not in_db and not in_toml:
        err_con.print(f"[red]No provider '{pid}'.[/]")
        ctx.close()
        raise typer.Exit(1)
    if not yes and sys.stdin.isatty():
        if not typer.confirm(f"Remove provider '{pid}'?", default=False):
            console.print("[dim]Aborted.[/]")
            ctx.close()
            return
    if in_db:
        ctx.db.delete_custom_provider(pid)
    if in_toml:
        ctx.settings.custom_providers = remaining
        ctx.settings.save()
    console.print(f"[green]Removed provider[/] [cyan]{pid}[/].")
    ctx.close()


@providers_app.command("reset")
def providers_reset():
    """Restore any deleted default providers from catalog/providers.json (never overwrites edits)."""
    ctx = load_ctx()
    added = ctx.db.seed_default_providers(force=True)
    ctx.reload_providers()
    console.print(f"[green]Restored[/] {added} default provider(s) from catalog.")
    ctx.close()


def _add_one_key(ctx, provider: str, secret: str, label: str | None, weight: int, rpm, tpm) -> int:
    existing = len(ctx.db.list_keys(provider=provider))
    lbl = label or f"{provider}-{existing + 1}"
    masked = mask_secret(secret)
    key_id = ctx.db.add_key(
        provider, lbl, ctx.box.seal(secret), weight=weight, rpm_limit=rpm, tpm_limit=tpm, hint=masked
    )
    limits = (f" RPM={rpm}" if rpm else "") + (f" TPM={fmt_num(int(tpm))}" if tpm else "")
    console.print(
        f"[green]Added[/] {ctx.providers[provider].name} key [cyan]#{key_id}[/] "
        f"(label={lbl}, weight={weight}{limits}). Key: [dim]{masked}[/]"
    )
    return key_id


def _read_key_file(path: Path) -> list[str]:
    """Read keys from a file: one per line and/or comma-separated, '#' comments ignored."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        err_con.print(f"[red]Cannot read file:[/] {exc}")
        raise typer.Exit(1)
    out: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        out.extend(s.strip() for s in line.split(",") if s.strip())
    return out


def _is_file_path(value: str) -> bool:
    try:
        return Path(value).is_file()
    except (OSError, ValueError):
        return False


def _collect_secrets(ctx, provider: str, key, file, from_env) -> list[str]:
    """Gather one or many secrets from --key (comma ok), --file, --from-env, or a prompt."""
    prov = ctx.providers[provider]
    secrets: list[str] = []
    if key:
        secrets = [s.strip() for s in key.split(",") if s.strip()]
    elif file:
        secrets = _read_key_file(file)
    elif from_env:
        for env in prov.env:
            val = os.environ.get(env, "").strip()
            if val:
                secrets.append(val)
                console.print(f"[dim]Read key from ${env}[/]")
        if not secrets:
            err_con.print(f"[red]No key in env vars:[/] {', '.join(prov.env) or '(none)'}")
            raise typer.Exit(1)
    else:
        entered = _prompt_masked_keys(
            f"{prov.name} API key (one key, comma-separated keys, or a file path)"
        ).strip()
        if entered and "," not in entered and _is_file_path(entered):
            secrets = _read_key_file(Path(entered))
        else:
            secrets = [s.strip() for s in entered.split(",") if s.strip()]
    if not secrets:
        err_con.print("[red]No keys provided.[/]")
        raise typer.Exit(1)
    return secrets


async def _models_per_key(ctx, provider: str) -> dict[int, list[str]]:
    """Query each enabled key's /models endpoint; returns {key_id: [models]}."""
    import httpx

    keys = ctx.db.list_keys(provider=provider, enabled_only=True)
    out: dict[int, list[str]] = {}
    async with httpx.AsyncClient(timeout=30.0) as client:
        for k in keys:
            try:
                secret = ctx.box.open(k.secret)
                out[k.id] = await ctx.router._fetch_models(client, provider, secret)
            except Exception:
                out[k.id] = []
    return out


def _show_models_per_key(ctx, provider: str, per_key: dict[int, list[str]]) -> list[str]:
    """Print fetched models (per-key when keys differ) and return the union."""
    keys = {k.id: k for k in ctx.db.list_keys(provider=provider)}
    sets = {kid: set(ms) for kid, ms in per_key.items()}
    union = sorted(set().union(*sets.values())) if sets else []
    differ = len({frozenset(s) for s in sets.values()}) > 1

    if not union:
        console.print(f"[yellow]No models returned for {provider}.[/] Check the key(s).")
        return []

    if differ:
        console.print(f"[yellow]Keys for {provider} expose different model sets:[/]")
        common = set.intersection(*sets.values()) if sets else set()
        for kid, ms in sets.items():
            lbl = keys[kid].label if kid in keys else f"#{kid}"
            extra = sorted(ms - common)
            console.print(
                f"  [cyan]#{kid}[/] {lbl}: {len(ms)} models"
                + (f"  [dim](unique: {', '.join(extra[:6])}{'...' if len(extra) > 6 else ''})[/]" if extra else "")
            )
    table = Table(title=f"{provider}: {len(union)} models")
    table.add_column("model", style="cyan")
    table.add_column("tier")
    for m in union:
        tn = TIER_NAMES.get(model_tier(m) or 0, "")
        table.add_row(m, tn)
    console.print(table)
    return union


def _post_add_flow(ctx, provider: str, fetch_opt: bool | None, default_opt: str | None) -> None:
    """After keys are added: optionally fetch models, then set this provider's default."""
    interactive = sys.stdin.isatty()
    union: list[str] = []

    do_fetch = fetch_opt
    if do_fetch is None:
        do_fetch = (
            typer.confirm(f"Fetch available models for {provider} now?", default=True)
            if interactive
            else False
        )

    if do_fetch:
        console.print(f"[dim]Querying {provider}...[/]")
        per_key = asyncio.run(_models_per_key(ctx, provider))
        union = _show_models_per_key(ctx, provider, per_key)
        if union:
            ctx.router.merge_provider_models(provider, union)

    default = default_opt
    if default is None and interactive:
        example = union[0] if union else "llama-3.3-70b"
        prompt_txt = f"Default model for {provider} (model id like '{example}', or tier: frontier/high/mid/low)"
        default = typer.prompt(prompt_txt, default="", show_default=False).strip() or None

    if default:
        if union and default not in union and default.lower() not in ("frontier", "high", "mid", "low"):
            console.print(f"[yellow]Note:[/] '{default}' wasn't in the fetched list; saving anyway.")
        ctx.prefs.set_provider_default(provider, default)
        console.print(f"[green]Set {provider} default ->[/] [cyan]{default}[/]")
        if not ctx.prefs.global_default():
            if not interactive or typer.confirm(
                f"No global default set. Use '{default}' as the global default too?", default=True
            ):
                ctx.prefs.set_global_default(default)
                console.print(f"[green]Set global default ->[/] [cyan]{default}[/]")


@app.command()
def models(
    provider: str = typer.Option(None, "--provider", "-p"),
    refresh: bool = typer.Option(False, "--refresh", "-r"),
    tier: str = typer.Option(None, "--tier", "-t", help="Filter by tier: frontier|high|mid|low"),
):
    """List the models your configured keys can actually call."""
    ctx = load_ctx()
    if refresh or not ctx.router.index:
        console.print("[dim]Querying providers...[/]")
        discovered = asyncio.run(ctx.router.refresh_index(ctx.discovery_keys))
        for pid, ms in discovered.items():
            color = "green" if ms else "red"
            console.print(f"  [{color}]{pid}[/]: {len(ms)} models")

    index = ctx.router.index
    if not index:
        console.print("[yellow]No models.[/] Add keys then run `synckey models -r`.")
        ctx.close()
        return

    rows = []
    for model, provs in sorted(index.items()):
        t = model_tier(model)
        tier_name = TIER_NAMES.get(t or 0, "unknown")
        if tier and tier_name != tier:
            continue
        for pid in sorted(provs):
            if provider and pid != provider.lower():
                continue
            rows.append((model, pid, tier_name))

    table = Table(title=f"Usable models ({len(rows)})")
    table.add_column("model", style="cyan")
    table.add_column("provider")
    table.add_column("tier")
    for model, pid, tier_name in rows:
        color = {"frontier": "red", "high": "magenta", "mid": "yellow", "low": "dim"}.get(tier_name, "")
        table.add_row(model, pid, f"[{color}]{tier_name}[/]" if color else tier_name)
    console.print(table)
    console.print(f"[dim]Index age: {ctx.router.index_age():.0f}s. Use --refresh to update.[/]")
    ctx.close()


@config_app.callback(invoke_without_command=True)
def config_main(ctx_: typer.Context):
    """Show routing preferences when called with no subcommand."""
    if ctx_.invoked_subcommand is not None:
        return
    ctx = load_ctx()
    s = ctx.settings
    p = ctx.prefs
    linfo = log_storage_stats(home(), s)
    lines = [
        f"global default:   [cyan]{p.global_default() or '(none)'}[/]",
        f"gateway:          http://{s.host}:{s.port}",
        f"strategy:         {s.strategy}",
        f"provider priority:{(' ' + ' > '.join(s.provider_priority)) if s.provider_priority else ' (none)'}",
        f"tier fallback:    {'on' if s.tier_fallback_enabled else 'off'}",
        f"cross-provider:   {'on' if s.cross_provider_fallback else 'off'}",
        f"live prices:      {'on' if s.live_prices else 'off'} (price tiers: {'on' if s.price_tiers else 'off'})",
        f"capacity wait:    {s.capacity_wait:g}s   history days: {s.history_days or 'unlimited'}",
        f"deferred queue:   {'on' if s.deferred_enabled else 'off'} (TTL {int(s.deferred_ttl)}s)",
        f"logs:             {s.log_level} · {format_bytes(linfo.total_bytes)} / {linfo.max_total_mb:.1f} MB max "
        f"({s.log_max_mb:g} MB x {s.log_backups + 1}) · auto-delete {s.log_retention_days}d · json={'on' if s.json_logs else 'off'}",
    ]
    console.print(Panel.fit("\n".join(lines), title="Settings", border_style="cyan"))

    pdefs = p.provider_defaults()
    if pdefs:
        t = Table(title="Per-provider defaults")
        t.add_column("provider", style="cyan")
        t.add_column("default model")
        for prov, model in sorted(pdefs.items()):
            t.add_row(prov, model)
        console.print(t)

    aliases = p.aliases()
    if aliases:
        t = Table(title="Aliases")
        t.add_column("alias", style="cyan")
        t.add_column("-> target")
        for name, target in sorted(aliases.items()):
            t.add_row(name, target)
        console.print(t)

    tov = {**s.tier_overrides, **p.tier_overrides()}
    if tov:
        t = Table(title="Tier overrides")
        t.add_column("model", style="cyan")
        t.add_column("tier")
        for model, tier in sorted(tov.items()):
            t.add_row(model, str(tier))
        console.print(t)

    pov = {**s.price_overrides, **p.price_overrides()}
    if pov:
        t = Table(title="Price overrides ($/M tokens)")
        t.add_column("model", style="cyan")
        t.add_column("input", justify="right")
        t.add_column("output", justify="right")
        for model, pair in sorted(pov.items()):
            if len(pair) == 2:
                t.add_row(model, f"${float(pair[0]):g}", f"${float(pair[1]):g}")
        console.print(t)

    if s.budgets:
        t = Table(title="Provider budgets (USD)")
        t.add_column("provider", style="cyan")
        t.add_column("daily", justify="right")
        t.add_column("monthly", justify="right")
        for prov, lim in sorted(s.budgets.items()):
            t.add_row(prov, str(lim.get("daily", "—")), str(lim.get("monthly", "—")))
        console.print(t)

    if not pdefs and not aliases:
        console.print(
            "[dim]No defaults or aliases yet. Try `synckey config set-default <model>` "
            "or `synckey config alias fast mid`.[/]"
        )
    ctx.close()


@config_app.command("set-default")
def config_set_default(model: str = typer.Argument(..., help="Model id (e.g. gpt-4o), a tier (frontier/high/mid/low), or an alias.")):
    """Set the global default model (used when a request names no model)."""
    ctx = load_ctx()
    ctx.prefs.set_global_default(model)
    console.print(f"[green]Global default ->[/] [cyan]{model}[/]")
    ctx.close()


@config_app.command("provider-default")
def config_provider_default(
    provider: str = typer.Argument(..., help="Provider id, e.g. groq."),
    model: str = typer.Argument(..., help="Model id (e.g. llama-3.3-70b), a tier (frontier/high/mid/low), or an alias."),
):
    """Set a provider's default model (used when a request names only that provider)."""
    ctx = load_ctx()
    if provider.lower() not in ctx.providers:
        err_con.print(f"[red]Unknown provider '{provider}'.[/]")
        raise typer.Exit(1)
    ctx.prefs.set_provider_default(provider, model)
    console.print(f"[green]{provider} default ->[/] [cyan]{model}[/]")
    ctx.close()


@config_app.command("alias")
def config_alias(
    name: str = typer.Argument(..., help="Alias name, e.g. fast."),
    target: str = typer.Argument(..., help="A model id or tier (frontier|high|mid|low)."),
):
    """Define an alias that clients can send as the model (e.g. fast -> mid)."""
    ctx = load_ctx()
    ctx.prefs.set_alias(name, target)
    console.print(f"[green]Alias[/] [cyan]{name}[/] -> [cyan]{target}[/]")
    ctx.close()


@config_app.command("unalias")
def config_unalias(name: str = typer.Argument(...)):
    """Remove an alias."""
    ctx = load_ctx()
    if ctx.prefs.remove_alias(name):
        console.print(f"[green]Removed alias[/] {name}.")
    else:
        err_con.print(f"[yellow]No alias '{name}'.[/]")
    ctx.close()


def _render_tier_table(ctx, *, overrides_only: bool = False, filter_tier: str | None = None, missing_only: bool = False) -> None:
    tier_ov = {**ctx.settings.tier_overrides, **ctx.prefs.tier_overrides()}
    price_ov = {**ctx.settings.price_overrides, **ctx.prefs.price_overrides()}
    models_map: dict[str, set[str]] = {m: set(ps) for m, ps in ctx.router.index.items()}
    for m in set(tier_ov) | set(price_ov):
        models_map.setdefault(m, set())

    rows = []
    for model, provs in sorted(models_map.items()):
        t_val, t_src = model_tier_info(model)
        t_name = TIER_NAMES.get(t_val or 0, "unknown")
        p_val, p_src = model_price_info(model)
        is_ov = (model.lower() in {k.lower() for k in tier_ov}) or (model.lower() in {k.lower() for k in price_ov})
        if overrides_only and not is_ov:
            continue
        if filter_tier and t_name != filter_tier.lower():
            continue
        if missing_only and t_val is not None and p_val is not None:
            continue
        rows.append((model, ",".join(sorted(provs)) or "—", t_name, t_src, p_val, p_src))

    if not rows:
        if overrides_only:
            console.print("[dim]No manual tier or price overrides yet.[/]")
        elif missing_only:
            console.print("[green]All indexed models have detected tiers and prices.[/]")
        else:
            console.print("[dim]No indexed models yet. Run `synckey models --refresh` after adding keys.[/]")
        console.print("[dim]Set tier + price:  synckey tier set <model> <tier> --in 0.5 --out 1.5[/]")
        console.print("[dim]Interactive mode:  synckey tier set[/]")
        console.print("[dim]Price only:        synckey tier price <model> <in> <out>[/]")
        return

    table = Table(title=f"Model tiers & prices ({len(rows)})")
    table.add_column("model", style="cyan")
    table.add_column("provider", style="dim")
    table.add_column("tier")
    table.add_column("src", style="dim")
    table.add_column("in $/M", justify="right")
    table.add_column("out $/M", justify="right")
    table.add_column("price src", style="dim")
    tier_colors = {"frontier": "red", "high": "magenta", "mid": "yellow", "low": "dim", "unknown": "bold red"}
    for model, prov, t_name, t_src, p_val, p_src in rows:
        tc = tier_colors.get(t_name, "")
        t_cell = f"[{tc}]{t_name}[/]" if tc else t_name
        src_cell = f"[green]{t_src}[/]" if t_src == "manual" else t_src
        psrc_cell = f"[green]{p_src}[/]" if p_src == "manual" else p_src
        in_cell = f"${p_val[0]:g}" if p_val is not None else "—"
        out_cell = f"${p_val[1]:g}" if p_val is not None else "—"
        table.add_row(model, prov, t_cell, src_cell, in_cell, out_cell, psrc_cell)
    console.print(table)
    console.print("[dim]Tip: `synckey tier set` (interactive)  ·  `synckey tier set <model> <tier> --in <usd> --out <usd>`  ·  `synckey tier price <model> <in> <out>`[/]")


@tier_app.callback()
def tier_main(
    ctx_: typer.Context,
    overrides: bool = typer.Option(False, "--overrides", "-o", help="Show only manual overrides."),
    tier: str = typer.Option(None, "--tier", "-t", help="Filter by tier: frontier|high|mid|low|unknown"),
    missing: bool = typer.Option(False, "--missing", "-m", help="Show models missing a tier or price."),
):
    """Show all models with their tier, source (auto/manual), and $/M prices."""
    if ctx_.invoked_subcommand is not None:
        return
    ctx = load_ctx()
    _render_tier_table(ctx, overrides_only=overrides, filter_tier=tier, missing_only=missing)
    ctx.close()


@tier_app.command("set")
def tier_set(
    model: str = typer.Argument(None, help="Model id (omit for interactive picker)."),
    tier: str = typer.Argument(None, help="frontier | high | mid | low"),
    price_in: float = typer.Option(None, "--in", help="Optional input price in USD per 1M tokens."),
    price_out: float = typer.Option(None, "--out", help="Optional output price in USD per 1M tokens."),
):
    """Set a model's quality tier (and optionally its $/M prices).

    Run with no arguments for an interactive picker.
    Examples:
      synckey tier set
      synckey tier set my-model frontier
      synckey tier set my-model mid --in 0.2 --out 0.8
    """
    ctx = load_ctx()
    if model is None:
        if not sys.stdin.isatty():
            err_con.print("[red]Provide <model> and <tier> for non-interactive use.[/]")
            ctx.close()
            raise typer.Exit(1)
        indexed = sorted(ctx.router.index.keys())
        if indexed:
            console.print("[bold]Available models:[/]")
            for idx, m in enumerate(indexed, start=1):
                t_val, _ = model_tier_info(m)
                p_val, _ = model_price_info(m)
                p_str = f"${p_val[0]:g}/${p_val[1]:g}" if p_val else "no price"
                console.print(f"  [cyan]{idx:2d}[/] {m}  [dim]({TIER_NAMES.get(t_val or 0, 'unknown')}, {p_str})[/]")
        choice = typer.prompt("Model number or model id").strip()
        if choice.isdigit() and indexed and 1 <= int(choice) <= len(indexed):
            model = indexed[int(choice) - 1]
        else:
            model = choice
        if not model:
            err_con.print("[red]No model selected.[/]")
            ctx.close()
            raise typer.Exit(1)

    if tier is None:
        if not sys.stdin.isatty():
            err_con.print("[red]Provide a tier:[/] frontier | high | mid | low")
            ctx.close()
            raise typer.Exit(1)
        console.print("[bold]Pick tier:[/]  [red]1[/] frontier   [magenta]2[/] high   [yellow]3[/] mid   [dim]4[/] low")
        pick = typer.prompt("Tier (1-4 or name)").strip().lower()
        tier = {"1": "frontier", "2": "high", "3": "mid", "4": "low"}.get(pick, pick)

    if tier.lower() not in TIER_BY_NAME:
        err_con.print(f"[red]Tier must be one of:[/] {', '.join(TIER_BY_NAME)}")
        ctx.close()
        raise typer.Exit(1)

    if (price_in is None) != (price_out is None):
        err_con.print("[red]Pass both --in and --out together.[/]")
        ctx.close()
        raise typer.Exit(1)

    if price_in is None and price_out is None and sys.stdin.isatty() and len(sys.argv) <= 3:
        raw_price = typer.prompt(
            "Optional price $/1M tokens as 'in,out' (e.g. 0.5,1.5 — Enter to skip)",
            default="",
            show_default=False,
        ).strip()
        if raw_price:
            parts = [p.strip().lstrip("$") for p in raw_price.replace("/", ",").split(",") if p.strip()]
            if len(parts) != 2:
                err_con.print("[red]Expected two numbers like 0.5,1.5[/]")
                ctx.close()
                raise typer.Exit(1)
            try:
                price_in, price_out = float(parts[0]), float(parts[1])
            except ValueError:
                err_con.print("[red]Prices must be valid numbers.[/]")
                ctx.close()
                raise typer.Exit(1)

    ctx.prefs.set_tier_override(model, tier.lower())
    msg = f"[green]Tier[/] [cyan]{model}[/] -> [bold]{tier.lower()}[/]"
    if price_in is not None and price_out is not None:
        if price_in < 0 or price_out < 0:
            err_con.print("[red]Prices must be >= 0.[/]")
            ctx.close()
            raise typer.Exit(1)
        ctx.prefs.set_price_override(model, price_in, price_out)
        msg += f"  [dim]price=${price_in:g}/${price_out:g} per 1M[/]"
    console.print(msg)
    ctx.close()


@tier_app.command("price")
def tier_price(
    model: str = typer.Argument(..., help="Model id."),
    price_in: float = typer.Argument(None, help="Input price in USD per 1M tokens."),
    price_out: float = typer.Argument(None, help="Output price in USD per 1M tokens."),
    unset: bool = typer.Option(False, "--unset", help="Remove manual price override for this model."),
):
    """Set or remove a model's $/1M token price override (persists; live-reloaded).

    Examples:
      synckey tier price my-model 0.5 1.5
      synckey tier price my-model --unset
    """
    ctx = load_ctx()
    if unset:
        if ctx.prefs.remove_price_override(model):
            console.print(f"[green]Removed price override[/] for [cyan]{model}[/].")
        else:
            err_con.print(f"[yellow]No price override for '{model}'.[/]")
        ctx.close()
        return
    if price_in is None or price_out is None:
        err_con.print("[red]Provide both input and output USD prices per 1M tokens (or use --unset).[/]")
        ctx.close()
        raise typer.Exit(1)
    if price_in < 0 or price_out < 0:
        err_con.print("[red]Prices must be >= 0.[/]")
        ctx.close()
        raise typer.Exit(1)
    ctx.prefs.set_price_override(model, price_in, price_out)
    console.print(f"[green]Price[/] [cyan]{model}[/] -> [bold]${price_in:g}[/] in / [bold]${price_out:g}[/] out per 1M")
    ctx.close()


@tier_app.command("unset")
def tier_unset(
    model: str = typer.Argument(None, help="Model id (or use --all)."),
    all_overrides: bool = typer.Option(False, "--all", help="Clear all manual DB tier overrides."),
    include_price: bool = typer.Option(False, "--price", help="Also remove manual price override."),
):
    """Remove a manual tier override (revert to auto-detection)."""
    ctx = load_ctx()
    if all_overrides:
        n = ctx.prefs.clear_tier_overrides()
        console.print(f"[green]Cleared[/] {n} tier override(s).")
        ctx.close()
        return
    if not model:
        err_con.print("[red]Provide a model id or --all.[/]")
        ctx.close()
        raise typer.Exit(1)
    removed = ctx.prefs.remove_tier_override(model)
    removed_price = ctx.prefs.remove_price_override(model) if include_price else False
    if removed or removed_price:
        console.print(f"[green]Reverted[/] {model} to auto-detected settings.")
    else:
        err_con.print(f"[yellow]No override for '{model}'.[/]")
    ctx.close()


@tier_app.command("list")
def tier_list(
    overrides: bool = typer.Option(False, "--overrides", "-o", help="Show only manual overrides."),
    tier: str = typer.Option(None, "--tier", "-t", help="Filter by tier: frontier|high|mid|low|unknown"),
    missing: bool = typer.Option(False, "--missing", "-m", help="Show models missing a tier or price."),
):
    """Show models with their tiers and $/M token prices."""
    ctx = load_ctx()
    _render_tier_table(ctx, overrides_only=overrides, filter_tier=tier, missing_only=missing)
    ctx.close()


keys_app = typer.Typer(
    help="Manage stored provider keys.",
    invoke_without_command=True,
    no_args_is_help=False,
)
app.add_typer(keys_app, name="keys")


@keys_app.callback()
def keys_main(
    ctx_: typer.Context,
    provider: str = typer.Option(None, "--provider", "-p", help="Only show keys for this provider."),
    detail: int = typer.Option(None, "--detail", "-d", help="Show full analytics & per-model breakdown for a key id."),
    hours: float = typer.Option(None, "--hours", help="Restrict analytics to the last N hours."),
    full: bool = typer.Option(False, "--full", "-a", help="Show extra columns (label, masked key, limits, last used)."),
    rm: int = typer.Option(None, "--rm", help="Remove a key by its id."),
    enable: int = typer.Option(None, "--enable", help="Re-enable a dead or disabled key."),
    disable: int = typer.Option(None, "--disable", help="Disable a key without deleting it."),
    limits: int = typer.Option(None, "--limits", help="Set caps on a key by its id."),
    rpm: float = typer.Option(None, "--rpm", help="Requests-per-minute cap (use with --limits; 0 clears)."),
    tpm: float = typer.Option(None, "--tpm", help="Tokens-per-minute cap (use with --limits; 0 clears)."),
    weight: int = typer.Option(None, "--weight", help="Routing weight (use with --limits)."),
):
    """List stored keys with full analytics, or manage them with flags.

    Examples:
      synckey keys              list all keys + analytics
      synckey keys --detail 1   detailed analytics & per-model breakdown for key #1
      synckey keys --hours 24   analytics for the last 24 hours
      synckey keys --rm 3       remove key #3
      synckey keys --enable 3   re-enable key #3
      synckey keys --disable 3  disable key #3
      synckey keys --limits 3 --rpm 60 --tpm 100000 --weight 2
    """
    if ctx_.invoked_subcommand is not None:
        return
    ctx = load_ctx()

    if rm is not None:
        if ctx.db.remove_key(rm):
            console.print(f"[green]Removed[/] key #{rm}.")
            ctx.close()
            return
        err_con.print(f"[red]No key #{rm}.[/]")
        ctx.close()
        raise typer.Exit(1)

    if enable is not None:
        if ctx.db.set_key_enabled(enable, True):
            ctx.states.set_live(enable)
            console.print(f"[green]Enabled[/] key #{enable}.")
            ctx.close()
            return
        err_con.print(f"[red]No key #{enable}.[/]")
        ctx.close()
        raise typer.Exit(1)

    if disable is not None:
        if ctx.db.set_key_enabled(disable, False):
            console.print(f"[yellow]Disabled[/] key #{disable}.")
            ctx.close()
            return
        err_con.print(f"[red]No key #{disable}.[/]")
        ctx.close()
        raise typer.Exit(1)

    if limits is not None or rpm is not None or tpm is not None or weight is not None:
        if limits is None:
            err_con.print("[red]--rpm/--tpm/--weight need --limits <id>.[/]")
            ctx.close()
            raise typer.Exit(1)
        recs = [k for k in ctx.db.list_keys() if k.id == limits]
        if not recs:
            err_con.print(f"[red]No key #{limits}.[/]")
            ctx.close()
            raise typer.Exit(1)
        rec = recs[0]
        ctx.db.set_key_limits(
            limits,
            rec.rpm_limit if rpm is None else (None if rpm <= 0 else rpm),
            rec.tpm_limit if tpm is None else (None if tpm <= 0 else tpm),
        )
        if weight is not None:
            if weight < 1:
                err_con.print("[red]Weight must be >= 1.[/]")
                ctx.close()
                raise typer.Exit(1)
            ctx.db.set_key_weight(limits, weight)
        console.print(f"[green]Updated[/] key #{limits}.")
        ctx.close()
        return

    since = time.time() - hours * 3600 if hours else None
    window = f"last {hours:g}h" if hours else "all time"
    states = ctx.states.all()
    stats = ctx.db.key_stats(since)

    if detail is not None:
        recs = [k for k in ctx.db.list_keys() if k.id == detail]
        if not recs:
            err_con.print(f"[red]No key #{detail}.[/]")
            ctx.close()
            raise typer.Exit(1)
        k = recs[0]
        from .state import KeyState
        ks = states.get(k.id, KeyState())
        ht = Text("DISABLED", style="dim") if not k.enabled else health_text(ks.health, ks.cooldown_remaining())
        s = stats.get(k.id, {})
        lim = []
        if k.rpm_limit:
            lim.append(f"{k.rpm_limit:g} rpm")
        if k.tpm_limit:
            lim.append(f"{fmt_num(int(k.tpm_limit))} tpm")
        lim.append(f"weight={k.weight}")
        lines = [
            f"provider:    [cyan]{k.provider}[/]   label: {k.label}   key: [dim]{k.hint or '—'}[/]",
            f"status:      {ht.markup}   limits: {', '.join(lim)}",
            f"requests:    [bold]{s.get('requests', 0)}[/]  ([green]{s.get('ok', 0)} ok[/], [red]{s.get('errors', 0)} err[/], {s.get('error_rate', 0.0):.1%})",
            f"rate limits: [yellow]{s.get('rate_limits', 0)}[/] (429)   auth errors: [red]{s.get('auth_errors', 0)}[/] (401/403)",
            f"tokens:      [cyan]{fmt_num(s.get('tokens', 0))}[/] ({fmt_num(s.get('prompt_tokens', 0))} prompt + {fmt_num(s.get('completion_tokens', 0))} completion)",
            f"avg latency: {s.get('avg_latency', 0.0):.0f} ms   audio: {s.get('audio_seconds', 0.0):.2f}s   cost: [green]{fmt_cost(s.get('cost', 0.0), default='$0.00')}[/]",
            f"last used:   {fmt_ago(s.get('last_used'))}   added: {fmt_ago(k.created_at)}",
        ]
        if ks.dead_reason:
            lines.append(f"dead reason: [red]{ks.dead_reason}[/]")
        if s.get("last_error"):
            lines.append(f"last error:  [red]{s['last_error']}[/]")
        console.print(Panel.fit("\n".join(lines), title=f"Key #{k.id} analytics ({window})", border_style="cyan"))

        mrows = ctx.db.key_model_stats(k.id, since)
        if mrows:
            mt = Table(title="By model")
            for col in ("model", "tier", "reqs", "errs", "429", "tokens", "avg ms", "cost", "last used"):
                mt.add_column(col)
            for mr in mrows:
                mt.add_row(
                    mr["model"],
                    TIER_NAMES.get(mr["tier"] or 0, "—"),
                    str(mr["requests"]),
                    str(mr["errors"] or 0),
                    str(mr["rate_limits"] or 0),
                    fmt_num(mr["tokens"]),
                    f"{mr['avg_latency']:.0f}" if mr["avg_latency"] else "—",
                    fmt_cost(mr["cost"]),
                    fmt_ago(mr["last_used"]),
                )
            console.print(mt)
        ctx.close()
        return

    keys = ctx.db.list_keys(provider=provider.lower() if provider else None)
    if not keys:
        console.print("[yellow]No keys stored.[/] Run `synckey setup` to add one.")
        ctx.close()
        return

    wide = full or console.width >= 115
    table = Table(title=f"Keys analytics ({window})  ·  details: synckey keys --detail <id>")
    table.add_column("id", style="cyan", no_wrap=True)
    table.add_column("provider", no_wrap=True)
    if wide:
        table.add_column("label", style="dim", no_wrap=True)
        table.add_column("key", style="dim", no_wrap=True)
    table.add_column("health", no_wrap=True)
    if wide:
        table.add_column("limits", no_wrap=True)
    table.add_column("reqs", justify="right", no_wrap=True)
    table.add_column("err%", justify="right", no_wrap=True)
    table.add_column("429", justify="right", no_wrap=True)
    table.add_column("tokens", justify="right", no_wrap=True)
    table.add_column("ms", justify="right", no_wrap=True)
    table.add_column("cost", justify="right", no_wrap=True)
    if wide:
        table.add_column("last used", justify="right", no_wrap=True)

    for k in keys:
        from .state import KeyState
        if not k.enabled:
            ht = Text("DISABLED", style="dim")
        else:
            ks = states.get(k.id, KeyState())
            ht = health_text(ks.health, ks.cooldown_remaining())
        s = stats.get(k.id, {})
        lim = []
        if k.rpm_limit:
            lim.append(f"{k.rpm_limit:g}rpm")
        if k.tpm_limit:
            lim.append(f"{fmt_num(int(k.tpm_limit))}tpm")
        if k.weight != 1:
            lim.append(f"w{k.weight}")
        reqs = s.get("requests", 0)
        err_pct = f"{s.get('error_rate', 0.0):.0%}" if reqs else "—"
        avg_ms = f"{s['avg_latency']:.0f}" if s.get("avg_latency") else "—"
        row = [str(k.id), k.provider]
        if wide:
            row.extend([k.label, k.hint or "—"])
        row.append(ht)
        if wide:
            row.append(" ".join(lim) or "—")
        row.extend([
            str(reqs),
            err_pct,
            str(s.get("rate_limits", 0)),
            fmt_num(s.get("tokens", 0)),
            avg_ms,
            fmt_cost(s.get("cost"), default="—"),
        ])
        if wide:
            row.append(fmt_ago(s.get("last_used")))
        table.add_row(*row)

    console.print(table)
    ctx.close()


@keys_app.command("add")
def keys_add(
    provider: str = typer.Argument(..., help="Provider id, e.g. groq."),
    key: str = typer.Option(None, "--key", "-k", help="API key(s); comma-separated for bulk."),
    file: Path = typer.Option(None, "--file", "-f", help="File of keys (one per line or comma-separated, '#' comments)."),
    from_env: bool = typer.Option(False, "--from-env", help="Read the key from the provider's env var(s)."),
    label: str = typer.Option(None, "--label", "-l", help="Label for the key (single-key adds)."),
    weight: int = typer.Option(1, "--weight", "-w", help="Routing weight."),
    rpm: float = typer.Option(None, "--rpm", help="Requests-per-minute cap for each added key."),
    tpm: float = typer.Option(None, "--tpm", help="Tokens-per-minute cap for each added key."),
    default: str = typer.Option(None, "--default", help="Set this provider's default model (id, tier, or alias)."),
    fetch: bool = typer.Option(None, "--fetch/--no-fetch", help="Fetch the provider's model list after adding."),
):
    """Add one or more keys for a provider (non-interactive).

    Examples:
      synckey keys add groq --key gsk_abc123
      synckey keys add groq --key "gsk_a,gsk_b,gsk_c" --rpm 60
      synckey keys add gemini --file keys.txt --default gemini-2.0-flash
      synckey keys add openai --from-env
    """
    provider = provider.lower()
    ctx = load_ctx()
    if provider not in ctx.providers:
        err_con.print(f"[red]Unknown provider '{provider}'.[/] Run `synckey providers` for the list.")
        raise typer.Exit(1)
    if weight < 1:
        err_con.print("[red]Weight must be >= 1.[/]")
        raise typer.Exit(1)
    secrets = _collect_secrets(ctx, provider, key, file, from_env)
    for s in secrets:
        _add_one_key(ctx, provider, s, label, weight, rpm, tpm)
    _post_add_flow(ctx, provider, fetch, default)
    ctx.close()


@app.command()
def setup(
    force: bool = typer.Option(False, "--force", help="Regenerate the unified API key."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt when regenerating the key."),
):
    """Add or update provider API keys (interactive guided setup)."""
    ensure_home()
    ctx = Context()

    # 1. Unified key
    if force:
        if ctx.unified_key_hash() and not yes and sys.stdin.isatty():
            if not typer.confirm(
                "Regenerate your unified API key? Your old key will stop working immediately.",
                default=False,
            ):
                console.print("[dim]Aborted — existing unified key kept.[/]")
                ctx.close()
                return
        unified = generate_unified_key()
        ctx.db.set_meta("unified_key_hash", sha256(unified))
        ctx.db.set_meta("unified_key_hint", mask_secret(unified))
        ctx.db.set_meta("created_at", str(time.time()))
        _ = ctx.box
        console.print(
            Panel.fit(
                f"Your new unified API key (shown once — store it now):\n\n  [bold cyan]{unified}[/]",
                title="Unified key regenerated",
                border_style="green",
            )
        )
    elif not ctx.unified_key_hash():
        unified = generate_unified_key()
        ctx.db.set_meta("unified_key_hash", sha256(unified))
        ctx.db.set_meta("unified_key_hint", mask_secret(unified))
        ctx.db.set_meta("created_at", str(time.time()))
        _ = ctx.box
        console.print(
            Panel.fit(
                f"Your unified API key (shown once — store it now):\n\n  [bold cyan]{unified}[/]",
                title="Unified key minted",
                border_style="green",
            )
        )
    else:
        hint = ctx.db.get_meta("unified_key_hint")
        suffix = f" ({hint})" if hint else ""
        console.print(f"[dim]Already initialized — keeping your existing unified key{suffix}.[/]")

    # 2. Add providers
    console.print("\n[bold]Add provider keys.[/]")
    added_any = False
    while True:
        if added_any:
            prompt = "Add another provider and keys?"
        else:
            prompt = "Add a provider and keys?"
        add_more = (
            typer.confirm(prompt, default=False)
            if sys.stdin.isatty()
            else False
        )
        if not add_more:
            break
        provider = typer.prompt(
            "Provider id (e.g. groq, gemini, openai)",
            default="", show_default=False,
        ).strip().lower()
        if not provider:
            break
        if provider not in ctx.providers:
            if len(provider) >= MIN_QUERY_LEN and typer.confirm(
                f"'{provider}' isn't built in. Search models.dev for '{provider}'?",
                default=True,
            ):
                added = _add_provider_from_models_dev(ctx, provider)
                if added:
                    added_any = True
                    console.print()
                continue
            err_con.print(f"[red]Unknown provider '{provider}'.[/] Run `synckey providers` for the list.")
            continue
        secrets = _collect_secrets(ctx, provider, None, None, False)
        for s in secrets:
            _add_one_key(ctx, provider, s, None, 1, None, None)
        _post_add_flow(ctx, provider, None, None)
        added_any = True
        console.print()
    if not ctx.prefs.global_default() and sys.stdin.isatty():
        pick = typer.prompt(
            "Global default model (model id like 'gpt-4o', or a tier: frontier/high/mid/low, or an alias)",
            default="", show_default=False,
        ).strip()
        if pick:
            ctx.prefs.set_global_default(pick)
            console.print(f"[green]Global default ->[/] [cyan]{pick}[/]")

    # 4. Summary
    configured = ctx.db.providers_with_keys()
    first_provider = configured[0] if configured else None
    default_model = ctx.prefs.global_default() or "llama-3.3-70b-versatile"

    curl_examples = ""
    if first_provider:
        curl_examples = (
            f"\n"
            f"[bold]Try it:[/]\n"
            f"  curl http://localhost:{ctx.settings.port}/v1/chat/completions \\\n"
            f"    -H 'Authorization: Bearer YOUR_SYNCKEY_KEY' \\\n"
            f"    -H 'Content-Type: application/json' \\\n"
            f"    -d '{{\"model\": \"{default_model}\", \"messages\": [{{\"role\": \"user\", \"content\": \"Hi\"}}]}}'\n\n"
            f"[bold]With a specific provider:[/]\n"
            f"  curl http://localhost:{ctx.settings.port}/v1/chat/completions \\\n"
            f"    -H 'Authorization: Bearer YOUR_SYNCKEY_KEY' \\\n"
            f"    -H 'Content-Type: application/json' \\\n"
            f"    -d '{{\"model\": \"{first_provider}/{default_model}\", \"messages\": [{{\"role\": \"user\", \"content\": \"Hi\"}}]}}'\n"
        )

    console.print(
        Panel.fit(
            f"providers:      {', '.join(configured) or '(none)'}\n"
            f"models indexed: {len(ctx.router.index)}\n"
            f"global default: {default_model}\n\n"
            f"Start the gateway:  [bold]synckey serve[/]\n"
            f"Health-check keys:  [bold]synckey test[/]\n"
            f"Watch it live:      [bold]synckey dash[/]"
            f"{curl_examples}",
            title="Setup complete",
            border_style="green",
        )
    )
    ctx.close()


def _run_guide():
    """Interactive walkthrough of synckey concepts."""
    console.print(Panel.fit(
        "[bold]synckey --guide[/] let's walk through how it all works.\n"
        "Press Enter at each step, or Ctrl+C to quit anytime.",
        border_style="cyan",
    ))
    time.sleep(0.5)

    console.print("\n[bold cyan]1. The unified key[/]")
    console.print("   synckey gives you ONE key that works with ALL providers.")
    console.print("   Your app uses this key synckey routes to the right provider.")
    input("\n   Press Enter to continue...")

    console.print("\n[bold cyan]2. How routing works[/]")
    console.print("   Send a model name → synckey finds which provider has it.")
    console.print("   Send 'provider/model' → forces that provider.")
    console.print("   Send nothing → uses your global default model.")
    console.print("   Send only provider → uses that provider's default model.")
    input("\n   Press Enter to continue...")

    console.print("\n[bold cyan]3. The fallback chain[/]")
    console.print("   Every model has a quality tier: FRONTIER > HIGH > MID > LOW")
    console.print("   If your first choice is rate-limited, synckey finds another at")
    console.print("   the SAME tier (never drops to a cheaper tier).")
    console.print("   Override per request: -H 'X-Quality-Floor: high'")
    input("\n   Press Enter to continue...")

    console.print("\n[bold cyan]4. When all keys are cooling[/]")
    console.print("   SyncKey waits briefly or returns 429 with Retry-After.")
    console.print("   For background JSON requests, send X-Synckey-Defer: true to allow queueing.")
    console.print("   GET /v1/requests/<id> to check the result.")
    input("\n   Press Enter to continue...")

    console.print("\n[bold cyan]5. Routing presets[/]")
    ctx = load_ctx()
    preset = "custom"
    if ctx.settings.tier_fallback_enabled and ctx.settings.deep_cooling_threshold == 60.0:
        preset = "reliable"
    elif not ctx.settings.tier_fallback_enabled:
        preset = "cheap"
    console.print(f"   Current preset: [cyan]{preset}[/]")
    console.print("   reliable = tier fallback on, deep_cooling_threshold=60s")
    console.print("   cheap    = tier fallback off (prefer cost over quality)")
    console.print("   Run `synckey routing preset reliable` or `synckey routing preset cheap`")
    ctx.close()
    input("\n   Press Enter to continue...")

    console.print("\n[bold cyan]6. Try it[/]")
    console.print("   synckey serve          start the gateway")
    console.print("   synckey dash           live dashboard")
    console.print("   synckey test groq llama-3.3-70b-versatile 5  test a route with 5 calls")
    console.print("   synckey models        see which models are available")
    console.print("")
    console.print(Panel.fit(
        "[bold green]That's it![/] Run `synckey --help` anytime for the full command reference.",
        border_style="green",
    ))


@routing_app.command("priority")
def routing_priority(
    providers: list[str] = typer.Argument(None, help="Provider list in preference order, e.g. groq gemini."),
):
    """Show or set provider priority order (first = preferred when multiple have the model)."""
    ctx = load_ctx()
    if providers:
        plist = [p.strip().lower() for chunk in providers for p in chunk.split() if p.strip()]
        for p in plist:
            if p not in ctx.providers:
                err_con.print(f"[red]Unknown provider:[/] {p}")
                err_con.print(f"[dim]Run `synckey providers` for the list.[/]")
                ctx.close()
                raise typer.Exit(1)
        ctx.settings.provider_priority = plist
        ctx.settings.save()
        console.print(f"[green]Priority ->[/] {' > '.join(plist)}")
    else:
        current = ctx.settings.provider_priority
        all_providers = sorted(ctx.providers.keys())
        if current:
            console.print(f"[cyan]Current priority:[/] {' > '.join(current)}")
        else:
            console.print("[dim]No priority set (uses provider order from config or default).[/]")
        console.print(f"[dim]All providers:[/] {', '.join(all_providers)}")
    ctx.close()


@routing_app.command("preset")
def routing_preset(
    name: str = typer.Argument(None, help="reliable | cheap | (empty to show current)"),
):
    """Set or show the routing fallback preset.

    reliable: tier fallback ON, deep_cooling_threshold=60s
              Never drops below the requested model's tier.
              Jumps to same-tier alternative after 60s of cooling.

    cheap:   tier fallback OFF
              Uses whatever key is available, regardless of tier.
              Can fall from FRONTIER to LOW if that's what's cheap/available.
    """
    ctx = load_ctx()
    if name is None:
        tfe = ctx.settings.tier_fallback_enabled
        dct = ctx.settings.deep_cooling_threshold
        if tfe and dct == 60.0:
            console.print(f"[cyan]Current preset:[/] [green]reliable[/]")
            console.print("  tier_fallback: on")
            console.print("  deep_cooling_threshold: 60s")
        elif not tfe:
            console.print(f"[cyan]Current preset:[/] [yellow]cheap[/]")
            console.print("  tier_fallback: off")
            console.print("  deep_cooling_threshold: 60s")
        else:
            console.print(f"[cyan]Current preset:[/] [dim]custom[/]")
            console.print(f"  tier_fallback: {tfe}")
            console.print(f"  deep_cooling_threshold: {dct}s")
        console.print("\n[dim]Set: synckey routing preset reliable | cheap[/]")
        ctx.close()
        return

    name = name.lower().strip()
    if name not in ("reliable", "cheap"):
        err_con.print("[red]Preset must be:[/] reliable | cheap")
        raise typer.Exit(1)

    if name == "reliable":
        ctx.settings.tier_fallback_enabled = True
        ctx.settings.deep_cooling_threshold = 60.0
    else:  # cheap
        ctx.settings.tier_fallback_enabled = False
        ctx.settings.deep_cooling_threshold = 60.0

    ctx.settings.save()
    console.print(f"[green]Preset set to:[/] [bold]{name}[/]")
    ctx.close()


def _pid_file() -> Path:
    return home() / "gateway.pid"


def _log_file() -> Path:
    return home() / "gateway.log"


def _port_in_use(host: str, port: int) -> bool:
    import socket

    target = "127.0.0.1" if host in ("0.0.0.0", "") else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        try:
            s.connect((target, port))
            return True
        except OSError:
            return False


@app.command()
def serve(
    host: str = typer.Option(None, "--host", "-h"),
    port: int = typer.Option(None, "--port", "-p"),
    background: bool = typer.Option(True, "--background/--foreground", "-b/-f", help="Detach once the gateway is listening (default); --foreground blocks until Ctrl+C."),
    workers: int = typer.Option(1, "--workers", "-w", help="Gateway worker processes sharing one SQLite database."),
):
    """Run the unified OpenAI-compatible gateway (background by default)."""
    import subprocess
    import sys
    import os
    import time

    if workers < 1:
        raise typer.BadParameter(
            "Use --workers 1 or a larger positive integer.",
            param_hint="--workers",
        )

    ctx = load_ctx()
    if not ctx.unified_key_hash():
        err_con.print("[red]Not initialized.[/] Run `synckey setup` first.")
        raise typer.Exit(1)
    if not ctx.db.providers_with_keys():
        err_con.print("[yellow]Warning:[/] no provider keys stored yet. Run `synckey setup` to add one.")

    bind_host = host or ctx.settings.host
    bind_port = port or ctx.settings.port

    if _port_in_use(bind_host, bind_port):
        err_con.print(
            f"[red]Port {bind_port} is already in use.[/] "
            "Stop it with `synckey stop` or pick another with --port."
        )
        ctx.close()
        raise typer.Exit(1)

    all_keys = ctx.db.list_keys()
    enabled_keys = [k for k in all_keys if k.enabled]
    disabled_count = len(all_keys) - len(enabled_keys)
    live, cooling, dead = ctx.states.counts(k.id for k in enabled_keys)
    linfo = log_storage_stats(home(), ctx.settings)
    upd = check_for_update(allow_network=True)
    upd_line = f"\n\n{format_update_markup(upd)}" if upd else ""

    console.print(
        Panel.fit(
            f"[bold green]synckey gateway {__version__}[/]\n\n"
            f"OpenAI base_url:  [cyan]http://{bind_host}:{bind_port}/v1[/]\n"
            f"providers:        {', '.join(ctx.db.providers_with_keys()) or '(none)'}\n"
            f"models indexed:   {len(ctx.router.index)}\n"
            f"keys:             [green]{live} live[/]  [yellow]{cooling} cooling[/]  [red]{dead} dead[/]"
            + (f"  [dim]{disabled_count} disabled[/]" if disabled_count else "")
            + "\n"
            f"default model:    {ctx.prefs.global_default() or '(none clients must send model)'}\n"
            f"max_retries:      {ctx.settings.max_retries}\n"
            f"tier fallback:    {'on' if ctx.settings.tier_fallback_enabled else 'off'}\n"
            f"deferred queue:   {'on' if ctx.settings.deferred_enabled else 'off'}"
            f" (opt-in 202 + poll when busy; TTL {int(ctx.settings.deferred_ttl)}s)\n"
            f"logs:             {ctx.settings.log_level} · max {linfo.max_total_mb:.1f} MB · auto-delete {ctx.settings.log_retention_days}d (`synckey logs`)\n"
            f"quality floor:    per-request via X-Quality-Floor header"
            f"{upd_line}",
            border_style="green",
        )
    )
    ctx.close()

    if background:
        ensure_home()
        if workers > 1:
            code = (
                "import uvicorn;"
                f"uvicorn.run('synckey.server:create_worker_app', factory=True, host={bind_host!r}, "
                f"port={bind_port}, workers={workers}, log_level='warning', access_log=False)"
            )
        else:
            code = (
                "import uvicorn;"
                "from synckey.server import create_app;"
                f"uvicorn.run(create_app(), host={bind_host!r}, "
                f"port={bind_port}, log_level='warning', access_log=False)"
            )
        log = open(_log_file(), "ab")
        proc_env = os.environ.copy()
        proc_env["SYNCKEY_BIND_HOST"] = bind_host
        proc_env["SYNCKEY_BIND_PORT"] = str(bind_port)
        kwargs = {
            "cwd": os.getcwd(),
            "env": proc_env,
            "stdin": subprocess.DEVNULL,
            "stdout": log,
            "stderr": subprocess.STDOUT,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen([sys.executable, "-c", code], **kwargs)

        deadline = time.monotonic() + 15
        while not _port_in_use(bind_host, bind_port):
            if proc.poll() is not None:
                err_con.print(
                    "[red]Gateway exited during startup[/] — check "
                    f"[cyan]{_log_file()}[/] for details."
                )
                raise typer.Exit(1)
            if time.monotonic() >= deadline:
                err_con.print(
                    "[red]Gateway did not start within 15s[/] — check "
                    f"[cyan]{_log_file()}[/] for details."
                )
                raise typer.Exit(1)
            time.sleep(0.1)

        _pid_file().write_text(str(proc.pid))
        console.print(
            f"\n[green]Gateway running in background[/] (pid {proc.pid}).\n"
            f"Logs: [cyan]synckey logs -f[/]  ([dim]{_log_file()}[/])\n"
            f"Stop: [bold]synckey stop[/]"
        )
        return

    import uvicorn
    from .server import create_app

    os.environ["SYNCKEY_LOG_STDOUT"] = "1"
    os.environ["SYNCKEY_BIND_HOST"] = bind_host
    os.environ["SYNCKEY_BIND_PORT"] = str(bind_port)
    try:
        uvicorn.run(
            "synckey.server:create_worker_app" if workers > 1 else create_app(),
            factory=workers > 1,
            host=bind_host,
            port=bind_port,
            workers=workers,
            log_level="warning",
            access_log=False,
        )
    except KeyboardInterrupt:
        pass


@app.command()
def logs(
    lines: int = typer.Option(50, "--lines", "-n", min=1, help="Number of recent lines to show."),
    follow: bool = typer.Option(False, "--follow", "-f", help="Stream new log lines live."),
    errors: bool = typer.Option(False, "--errors", "-e", help="Show only warnings and errors."),
    prune: bool = typer.Option(False, "--prune", help="Run log retention cleanup now."),
):
    """View gateway logs, disk usage, and retention settings."""
    ctx = load_ctx()
    h = home()
    s = ctx.settings
    if prune:
        removed = prune_old_logs(h, s.log_retention_days)
        console.print(f"[green]Pruned logs[/] (removed {removed} expired rotated file(s)).")

    info = log_storage_stats(h, s)
    oldest_str = fmt_ago(info.oldest_ts) if info.oldest_ts else "—"
    ret_str = f"{info.retention_days} days" if info.retention_days > 0 else "unlimited"
    console.print(
        Panel.fit(
            f"file:      [cyan]{info.path}[/] ({len(info.files)} file(s))\n"
            f"storage:   [bold]{format_bytes(info.total_bytes)}[/] / {info.max_total_mb:.1f} MB cap "
            f"({info.max_mb:g} MB x {info.backups + 1} files)   level: [cyan]{info.level}[/]\n"
            f"retention: auto-delete after [bold]{ret_str}[/]   oldest entry: {oldest_str}\n"
            f"[dim]Expand in {h / 'config.toml'} under [gateway]:  "
            f"log_max_mb = 20, log_backups = 5, log_retention_days = 90[/]",
            title="Gateway log storage",
            border_style="cyan",
        )
    )

    recent = read_log_lines(h, limit=lines, errors_only=errors)
    if not recent and not follow:
        console.print("[dim]No log entries yet. Start `synckey serve` and send requests.[/]")
        ctx.close()
        return

    for line in recent:
        style = "red" if " E " in line[:26] or " C " in line[:26] else ("yellow" if " W " in line[:26] else "")
        console.print(f"[{style}]{line}[/]" if style else line)

    if follow:
        target = info.path
        console.print("[dim]--- following (Ctrl+C to stop) ---[/]")
        try:
            pos = target.stat().st_size if target.is_file() else 0
            while True:
                if target.is_file():
                    size = target.stat().st_size
                    if size < pos:
                        pos = 0
                    if size > pos:
                        with target.open("r", encoding="utf-8", errors="replace") as fh:
                            fh.seek(pos)
                            for line in fh:
                                line = line.rstrip("\n")
                                if not line:
                                    continue
                                if errors and not (" W " in line[:26] or " E " in line[:26] or " C " in line[:26]):
                                    continue
                                style = "red" if " E " in line[:26] or " C " in line[:26] else (
                                    "yellow" if " W " in line[:26] else ""
                                )
                                console.print(f"[{style}]{line}[/]" if style else line)
                            pos = fh.tell()
                time.sleep(0.4)
        except KeyboardInterrupt:
            pass
    ctx.close()


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.is_file():
        try:
            text = stat_path.read_text(encoding="utf-8", errors="ignore")
            # Field 3 (after closing ')' of comm) is process state; 'Z' = zombie.
            rparen = text.rfind(")")
            if rparen != -1 and text[rparen + 2:rparen + 3] == "Z":
                return False
        except OSError:
            pass
    return True


@app.command()
def stop():
    """Stop a gateway started with `synckey serve` (background mode)."""
    import signal

    pid_file = _pid_file()
    if not pid_file.exists():
        err_con.print(
            "[yellow]No PID file found.[/] "
            "Only gateways started with `synckey serve` in background mode can be stopped this way."
        )
        raise typer.Exit(1)
    try:
        pid = int(pid_file.read_text().strip())
    except (ValueError, OSError):
        pid_file.unlink(missing_ok=True)
        err_con.print("[red]Corrupt PID file removed.[/]")
        raise typer.Exit(1)
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pid_file.unlink(missing_ok=True)
        err_con.print(f"[yellow]Process {pid} was not running; removed stale PID file.[/]")
        raise typer.Exit(1)

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            pid_file.unlink(missing_ok=True)
            console.print(f"[green]Stopped[/] gateway (pid {pid}).")
            return
        time.sleep(0.1)

    err_con.print(f"[yellow]Sent SIGTERM to pid {pid}, but it is still shutting down. PID file retained.[/]")
    raise typer.Exit(1)


@app.command()
def usage(
    hours: float = typer.Option(None, "--hours"),
    recent: bool = typer.Option(False, "--recent"),
    spend: bool = typer.Option(False, "--spend", help="Show cost breakdown by provider and model."),
):
    """Token usage, transcription duration, and request monitoring.

    Use --spend for cost breakdown, --recent for last 25 requests.
    """
    ctx = load_ctx()
    since = time.time() - hours * 3600 if hours else None
    totals = ctx.db.usage_totals(since)

    if spend:
        total_cost = totals["cost_usd"] or 0.0
        console.print(f"[bold]Total spend:[/] [green]{fmt_cost(total_cost)}[/]"
                      + (f" (last {hours}h)" if hours else " (all time)"))
        summary = ctx.db.usage_summary(since)
        if not summary:
            console.print("[dim]No usage data.[/]")
            ctx.close()
            return
        table = Table(title="Spend breakdown")
        for col in ("provider", "model", "tier", "requests", "tokens", "cost", "% total"):
            table.add_column(col)
        for r in summary:
            cost = r["cost_usd"] or 0.0
            pct = (cost / total_cost * 100) if total_cost else 0
            tier_name = TIER_NAMES.get(r["tier"] or 0, "")
            table.add_row(
                r["provider"], r["model"], tier_name,
                str(r["requests"]), fmt_num(r["total_tokens"]),
                fmt_cost(cost), f"{pct:.1f}%",
            )
        console.print(table)
        ctx.close()
        return

    if recent:
        table = Table(title="Recent requests")
        for col in ("when", "key", "provider", "model", "tier", "tokens", "audio s", "cost", "status", "ms"):
            table.add_column(col)
        for r in ctx.db.recent_usage(25):
            status = r["status_code"] or 0
            color = "green" if status == 200 else "red"
            tier_name = TIER_NAMES.get(r["tier"] or 0, "")
            kid = f"#{r['key_id']}" if r["key_id"] is not None else "—"
            table.add_row(
                fmt_ago(r["ts"]), kid, r["provider"], r["model"], tier_name,
                fmt_num(r["total_tokens"]),
                f"{r['audio_seconds']:.2f}" if r["audio_seconds"] is not None else "",
                fmt_cost(r["cost_usd"]),
                f"[{color}]{status}[/]", str(r["latency_ms"]),
            )
        console.print(table)
        ctx.close()
        return

    console.print(
        Panel.fit(
            f"requests:  [bold]{totals['requests'] or 0}[/]  ([red]{totals['errors'] or 0} errors[/])\n"
            f"tokens:    [bold cyan]{fmt_num(totals['total_tokens'])}[/] total "
            f"({fmt_num(totals['prompt_tokens'])} prompt + {fmt_num(totals['completion_tokens'])} completion)\n"
            f"audio:     [bold cyan]{totals['audio_seconds'] or 0.0:.2f}[/] seconds\n"
            f"cost:      [bold green]{fmt_cost(totals['cost_usd'] or 0.0, default='$0.00')}[/]",
            title=f"Usage{' (last {}h)'.format(hours) if hours else ' (all time)'}",
            border_style="cyan",
        )
    )
    summary = ctx.db.usage_summary(since)
    if summary:
        table = Table(title="By model")
        for col in ("provider", "model", "tier", "reqs", "tokens", "audio s", "cost", "errors", "avg ms"):
            table.add_column(col)
        for r in summary:
            tier_name = TIER_NAMES.get(r["tier"] or 0, "")
            table.add_row(
                r["provider"], r["model"], tier_name,
                str(r["requests"]), fmt_num(r["total_tokens"]),
                f"{r['audio_seconds']:.2f}" if r["audio_seconds"] is not None else "",
                fmt_cost(r["cost_usd"]),
                str(r["errors"] or 0),
                f"{r['avg_latency']:.0f}" if r["avg_latency"] else "",
            )
        console.print(table)
    ctx.close()


@app.command()
def events(
    type: str = typer.Option(None, "--type", "-t", help="Filter: rate_limited|key_dead|tier_fallback"),
    limit: int = typer.Option(50, "--limit", "-n"),
):
    """Routing events: rate limits, key deaths, tier fallbacks."""
    ctx = load_ctx()
    rows = ctx.db.recent_events(limit, event_type=type)
    if not rows:
        console.print("[dim]No events.[/]")
        ctx.close()
        return
    table = Table(title="Events")
    for col in ("when", "type", "provider", "model", "fallback_to", "message"):
        table.add_column(col)
    type_colors = {"rate_limited": "yellow", "key_dead": "red", "tier_fallback": "magenta"}
    for r in rows:
        ago = int(time.time() - r["ts"])
        etype = r["type"] or ""
        color = type_colors.get(etype, "")
        table.add_row(
            f"{ago}s ago",
            f"[{color}]{etype}[/]" if color else etype,
            r["provider"] or "",
            r["model"] or "",
            r["fallback_to"] or "",
            (r["message"] or "")[:80],
        )
    console.print(table)
    ctx.close()


deferred_app = typer.Typer(help="Inspect the deferred request queue.", no_args_is_help=True)
app.add_typer(deferred_app, name="deferred")


@deferred_app.command("list")
def deferred_list(limit: int = typer.Option(25, "--limit", "-n")):
    """Show queued/running/done deferred requests."""
    ctx = load_ctx()
    rows = ctx.db.recent_deferred(limit)
    if not rows:
        console.print("[dim]No deferred requests.[/]")
        ctx.close()
        return
    colors = {"queued": "yellow", "running": "cyan", "done": "green", "error": "red"}
    t = Table(title="Deferred queue")
    for col in ("id", "status", "model", "age", "eta", "code"):
        t.add_column(col)
    now = time.time()
    for r in rows:
        status_ = r["status"]
        eta = r["eta"] or 0
        eta_str = f"{int(eta - now)}s" if status_ in ("queued", "running") and eta > now else ""
        t.add_row(
            r["id"],
            f"[{colors.get(status_, '')}]{status_}[/]" if colors.get(status_) else status_,
            r["model"] or "",
            f"{int(now - r['created_at'])}s",
            eta_str,
            str(r["status_code"] or ""),
        )
    console.print(t)
    console.print(f"[dim]TTL after completion: {int(ctx.settings.deferred_ttl)}s. Poll: GET /v1/requests/<id>[/]")
    ctx.close()


@deferred_app.command("get")
def deferred_get(request_id: str = typer.Argument(...)):
    """Show a deferred request's status and stored response (if done)."""
    ctx = load_ctx()
    r = ctx.db.get_deferred(request_id)
    if r is None:
        err_con.print("[red]Unknown or expired request id.[/]")
        raise typer.Exit(1)
    console.print(
        Panel.fit(
            f"id:      [cyan]{r['id']}[/]\n"
            f"status:  [bold]{r['status']}[/]\n"
            f"model:   {r['model'] or ''}\n"
            f"code:    {r['status_code'] or ''}\n"
            f"attempts:{r['attempts']}",
            title="Deferred request",
            border_style="cyan",
        )
    )
    if r["status"] == "done" and r["response"]:
        body = r["response"].decode("utf-8", "replace")
        console.print(body[:2000] + ("..." if len(body) > 2000 else ""))
    elif r["status"] == "error":
        console.print(f"[red]{r['error'] or ''}[/]")
    ctx.close()


@app.command()
def status():
    """At-a-glance overview."""
    ctx = load_ctx()
    initialized = bool(ctx.unified_key_hash())
    keys = ctx.db.list_keys()
    enabled_keys = [k for k in keys if k.enabled]
    n_disabled = len(keys) - len(enabled_keys)
    configured = ctx.db.providers_with_keys()
    totals = ctx.db.usage_totals()
    linfo = log_storage_stats(home(), ctx.settings)
    key_hint = ctx.db.get_meta("unified_key_hint")

    n_live, n_cool, n_dead = ctx.states.counts(k.id for k in enabled_keys)
    init_str = "[green]yes[/]" + (f" [dim]({key_hint})[/]" if key_hint else "") if initialized else "[red]no, run synckey setup[/]"
    disabled_str = f"  [dim]{n_disabled} disabled[/]" if n_disabled else ""
    upd = check_for_update(allow_network=True)
    upd_line = f"\n{format_update_markup(upd)}" if upd else ""

    console.print(
        Panel.fit(
            f"home:         [cyan]{home()}[/]\n"
            f"initialized:  {init_str}\n"
            f"providers:    {len(configured)} ({', '.join(configured) or 'none'})\n"
            f"keys:         {len(keys)} stored  [green]{n_live} live[/]  [yellow]{n_cool} cooling[/]  [red]{n_dead} dead[/]{disabled_str}\n"
            f"models known: {len(ctx.router.index)}\n"
            f"default model:{(' ' + ctx.prefs.global_default()) if ctx.prefs.global_default() else ' (none)'}\n"
            f"lifetime:     {totals['requests'] or 0} requests, "
            f"{fmt_num(totals['total_tokens'])} tokens, {fmt_cost(totals['cost_usd'] or 0.0, default='$0.00')}\n"
            f"logs:         {format_bytes(linfo.total_bytes)} / {linfo.max_total_mb:.1f} MB cap · auto-delete {linfo.retention_days}d\n"
            f"gateway:      http://{ctx.settings.host}:{ctx.settings.port}/v1\n"
            f"quality floor: auto (inferred from model tier) + X-Quality-Floor header"
            f"{upd_line}",
            title=f"synckey {__version__}",
            border_style="magenta",
        )
    )
    ctx.close()


@app.command()
def test(
    provider: str = typer.Argument(None, help="Provider id (omit to health-check all)."),
    model: str = typer.Argument(None, help="Model id (with provider: makes actual test calls)."),
    calls: int = typer.Argument(1, help="Number of test calls to make."),
):
    """Health-check stored keys, or test a route with actual calls.

    Without model: hits each provider's /models endpoint (health check).

    With provider + model: makes `calls` actual API calls to that provider/model
    and shows per-call routing, latency, tokens, and status.
    """
    import httpx

    ctx = load_ctx()

    if model:
        _run_test_calls(ctx, provider, model, calls)
        ctx.close()
        return

    # Health-check mode (original behavior)
    targets = [provider.lower()] if provider else ctx.db.providers_with_keys()
    if not targets:
        console.print("[yellow]No providers to test.[/]")
        ctx.close()
        return

    table = Table(title="Key health check")
    for col in ("provider", "key", "current health", "api result"):
        table.add_column(col)

    all_states = ctx.states.all()
    for pid in targets:
        prov = ctx.providers.get(pid)
        if not prov:
            table.add_row(pid, "", "", "[red]unknown provider[/]")
            continue
        url = prov.base_url.rstrip("/") + prov.models_path
        for k in ctx.db.list_keys(provider=pid, enabled_only=True):
            st = all_states.get(k.id)
            from .state import KeyState
            ks = st if st else KeyState()
            cur = health_text(ks.health, ks.cooldown_remaining())
            try:
                secret = ctx.box.open(k.secret)
            except RuntimeError:
                table.add_row(pid, f"#{k.id} {k.label}", cur, "[red]key corrupt re-add with synckey setup[/]")
                continue
            try:
                resp = httpx.get(
                    url,
                    headers=prov.auth_headers(secret),
                    params=prov.auth_params(secret),
                    timeout=20.0,
                )
                if resp.status_code == 200:
                    result = "[green]ok[/]"
                elif resp.status_code == 401:
                    result = "[red]auth failed (key dead/expired)[/]"
                    ctx.pool.on_dead(k.id, f"HTTP {resp.status_code} during health check")
                elif resp.status_code == 429:
                    result = "[yellow]rate limited[/]"
                else:
                    result = f"[red]HTTP {resp.status_code}[/]"
            except httpx.HTTPError as exc:
                result = f"[red]{type(exc).__name__}[/]"
            table.add_row(pid, f"#{k.id} {k.label}", cur, result)
    console.print(table)
    ctx.close()


async def _call_model(ctx, provider, model, k, secret):
    """Make a single test call; returns (status_code, latency_ms, tokens, error, chain)."""
    import httpx
    prov = ctx.providers.get(provider)
    if not prov:
        return 0, 0, 0, f"unknown provider {provider}", ""

    body = {
        "model": model,
        "messages": [{"role": "user", "content": "say hi in one word"}],
        "max_tokens": 10,
    }
    chain_parts = [f"{provider}/key#{k.id}"]
    try:
        url = prov.base_url.rstrip("/") + "/chat/completions"
        prov.sanitize_messages(body)
        t0 = time.time()
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                url,
                headers={**prov.auth_headers(secret), "Content-Type": "application/json"},
                params=prov.auth_params(secret),
                json=body,
            )
        latency = int((time.time() - t0) * 1000)
        if resp.status_code == 200:
            data = resp.json()
            tokens = (data.get("usage") or {}).get("total_tokens", 0)
            return resp.status_code, latency, tokens, None, " > ".join(chain_parts)
        else:
            err_msg = f"HTTP {resp.status_code}"
            try:
                err_msg = resp.json().get("error", {}).get("message", err_msg)
            except Exception:
                pass
            return resp.status_code, latency, 0, err_msg, " > ".join(chain_parts)
    except Exception as exc:
        return 0, 0, 0, str(exc), " > ".join(chain_parts)


def _run_test_calls(ctx, provider, model, calls):
    """Run `calls` actual test calls to the given provider/model."""
    if provider.lower() not in ctx.providers:
        err_con.print(f"[red]Unknown provider:[/] {provider}")
        err_con.print(f"[dim]Run `synckey providers` for the list.[/]")
        return

    keys = ctx.db.list_keys(provider=provider.lower(), enabled_only=True)
    if not keys:
        err_con.print(f"[red]No enabled keys for[/] {provider}.")
        err_con.print(f"[dim]Run `synckey setup` first.[/]")
        return

    console.print(f"[cyan]Testing[/] {provider}/{model} {calls} call(s) with {len(keys)} key(s)\n")

    table = Table(title=f"Route test: {provider}/{model}")
    table.add_column("#", justify="right")
    table.add_column("key")
    table.add_column("provider", style="cyan")
    table.add_column("model")
    table.add_column("status", style="bold")
    table.add_column("ms", justify="right")
    table.add_column("tokens", justify="right")
    table.add_column("error / chain")

    import asyncio
    results = []
    for i in range(calls):
        k = keys[i % len(keys)]
        try:
            secret = ctx.box.open(k.secret)
        except RuntimeError:
            err_con.print(f"[red]Key #{k.id} is corrupt (secret.key may have changed).[/]")
            err_con.print(f"[dim]Re-add it: synckey setup[/]")
            continue
        status, latency, tokens, error, chain = asyncio.run(
            _call_model(ctx, provider.lower(), model, k, secret)
        )
        results.append((i + 1, k, provider, model, status, latency, tokens, error, chain))

    for i, k, prov, mod, status, latency, tokens, error, chain in results:
        status_str = f"[green]{status}[/]" if status == 200 else f"[red]{status}[/]"
        err_str = f"[red]{error}[/]" if error else chain
        table.add_row(
            str(i), f"#{k.id}", prov, mod,
            status_str, str(latency), str(tokens) if tokens else "—", err_str,
        )
    console.print(table)


@app.command()
def dash(
    interval: float = typer.Option(2.0, "--interval", "-i", min=0.2),
    url: str = typer.Option(None, "--url", help="Remote gateway origin, e.g. http://host:8787 (omit for local mode with no API key prompt)."),
):
    """Live dashboard. Reads local DB directly with zero API key prompt.

    Pass --url for a remote gateway (uses SYNCKEY_API_KEY).
    Keys: [1] overview  [2] keys  [3] events  [4] routes  [5] queue  [6] providers  [7] logs  [p] pause  [r] refresh  [q] quit.
    """
    import httpx
    from .dashboard import run

    if not url:
        ensure_home()
        run(None, interval, local=True)
        return

    key = os.getenv("SYNCKEY_API_KEY")
    if not key:
        if not sys.stdin.isatty():
            raise typer.BadParameter("Set SYNCKEY_API_KEY when using --url non-interactively.")
        key = _prompt_masked_keys("Remote unified API key")
    with httpx.Client(base_url=url, headers={"Authorization": f"Bearer {key}"},
                      timeout=2, trust_env=False) as client:
        run(client, interval, local=False)


@app.command()
def renew(
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt."),
):
    """Regenerate your unified API key (old key becomes invalid)."""
    ensure_home()
    ctx = Context()
    if ctx.unified_key_hash() and not yes and sys.stdin.isatty():
        if not typer.confirm(
            "Regenerate your unified API key? Your old key will stop working immediately.",
            default=False,
        ):
            console.print("[dim]Aborted — existing unified key kept.[/]")
            ctx.close()
            return
    unified = generate_unified_key()
    ctx.db.set_meta("unified_key_hash", sha256(unified))
    ctx.db.set_meta("unified_key_hint", mask_secret(unified))
    ctx.db.set_meta("created_at", str(time.time()))
    _ = ctx.box
    console.print(
        Panel.fit(
            f"Your new unified API key (old key is now invalid):\n\n  [bold cyan]{unified}[/]\n\n"
            f"Update your clients to use the new key.",
            title="Key regenerated",
            border_style="green",
        )
    )
    ctx.close()


@app.command()
def version():
    """Print the synckey version and check for updates."""
    console.print(f"synckey {__version__}")
    _print_update_notice(allow_network=True)


if __name__ == "__main__":
    app()
