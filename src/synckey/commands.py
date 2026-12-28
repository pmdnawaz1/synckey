"""Operational CLI commands. No application secrets are persisted in plaintext."""

import math
import sqlite3
from contextlib import closing

import typer

from .config import Settings, generate_unified_key
from .context import Context, merged_providers
from .db import sha256
from .policy import ordered, provider_price
from .tiers import TIER_NAMES

clients = typer.Typer(help="Issue or revoke application credentials.")


@clients.command("create")
def create(name: str, daily: float = None, monthly: float = None, batch: bool = False):
    """Print a new client key once. Limits are in USD per UTC day/month."""
    if not name.strip() or any(v is not None and not 0 < v < math.inf for v in (daily, monthly)):
        raise typer.BadParameter("Provide a name and positive finite USD limits.")
    secret = generate_unified_key()
    with closing(Context()) as ctx:
        if not ctx.unified_key_hash():
            raise typer.BadParameter("Run synckey setup first.")
        try:
            with ctx.db.conn:
                ctx.db.conn.execute("INSERT INTO clients(name,digest,batch,daily,monthly) VALUES(?,?,?,?,?)",
                                    (name, sha256(secret), batch, daily, monthly))
        except sqlite3.IntegrityError:
            raise typer.BadParameter("Client name already used.") from None
    typer.echo(secret)


@clients.command("list")
def list_clients():
    """Show client permissions and limits without disclosing credentials."""
    with closing(Context()) as ctx:
        for row in ctx.db.conn.execute("SELECT id,name,enabled,batch,daily,monthly FROM clients ORDER BY id"):
            typer.echo(f"#{row['id']} {row['name']} enabled={bool(row['enabled'])} "
                       f"batch={bool(row['batch'])} daily={row['daily']} monthly={row['monthly']}")


@clients.command("revoke")
def revoke(name: str):
    """Revoke a client key immediately."""
    with closing(Context()) as ctx, ctx.db.conn:
        if not ctx.db.conn.execute("UPDATE clients SET enabled=0 WHERE name=? AND enabled=1", (name,)).rowcount:
            raise typer.BadParameter("Active client not found.")
        typer.echo("Revoked")


def validate():
    """Check TOML and routing settings without starting the gateway."""
    try:
        settings = Settings.load()
        merged_providers(settings)
    except (ValueError, TypeError, AttributeError, OSError) as exc:
        typer.echo(f"Invalid configuration: {exc}", err=True)
        raise typer.Exit(1)
    typer.echo("Configuration valid")


def doctor(url: str = None):
    """Check local configuration, secrets, database and the running gateway."""
    import httpx
    validate()
    with closing(Context()) as ctx:
        keys = ctx.db.list_keys(enabled_only=True)
        bad = []
        for key in keys:
            try:
                ctx.box.open(key.secret)
            except RuntimeError:
                bad.append(key.id)
        integrity = ctx.db.conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        host = ctx.settings.host
        if host in ("", "::", "0.0.0.0"):
            host = "127.0.0.1"
        origin = url or f"http://{host}:{ctx.settings.port}"
        try:
            response = httpx.get(origin.rstrip("/")+"/healthz", timeout=2, trust_env=False)
            online = response.is_success and response.json().get("status") == "ok"
        except (httpx.HTTPError, ValueError, AttributeError):
            online = False
        hint = ctx.db.get_meta("unified_key_hint") or "(hint not recorded yet)"
        typer.echo(f"Database healthy={integrity} initialized={bool(ctx.unified_key_hash())} key_hint={hint}")
        typer.echo(f"Enabled keys={len(keys)} unreadable IDs={bad} gateway reachable={online}")
        if bad or not (keys and integrity and ctx.unified_key_hash() and online):
            raise typer.Exit(1)


def explain(model: str):
    """Preview routing from stored settings without dispatching or consuming quota."""
    from .operations import can_spend
    with closing(Context()) as ctx:
        route = ctx.router.resolve_full(model, None, None)
        if not route or not route.providers:
            typer.echo("No matching provider. Run synckey models --refresh.")
            raise typer.Exit(1)
        providers = ordered(ctx, route.bare_model, route.providers)
        if not ctx.settings.cross_provider_fallback:
            providers = providers[:1]
        typer.echo(f"{route.bare_model} via {route.how}, tier={TIER_NAMES.get(route.tier, 'unknown')}, "
                   f"strategy={ctx.settings.strategy}")
        for provider in providers:
            candidates = ctx.pool.candidates(provider, advance=False)
            ready = sum(c.ready for c in candidates)
            typer.echo(f"{provider} ready={ready}/{len(candidates)} budget_ok={can_spend(ctx, provider)} "
                       f"USD per million={provider_price(route.bare_model, provider)}")
        typer.echo("Preview only. Live reservations and request size can change the selected key.")
