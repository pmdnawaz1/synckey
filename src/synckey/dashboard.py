"""Authenticated live dashboard and terminal input."""

import os
import sys
import time
from contextlib import contextmanager

import httpx
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import __version__
from .state import Health


@contextmanager
def keyboard():
    if os.name == "nt" or not sys.stdin.isatty():
        yield
        return
    import termios
    import tty

    fd = sys.stdin.fileno()
    previous = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, previous)


def _read_key(timeout: float) -> str | None:
    if not sys.stdin.isatty():
        time.sleep(timeout)
        return None
    if os.name != "nt":
        import select

        fd = sys.stdin.fileno()
        if select.select([fd], [], [], timeout)[0]:
            return os.read(fd, 1).decode(errors="ignore").lower()
        return None
    import msvcrt

    end = time.time() + timeout
    while time.time() < end:
        if msvcrt.kbhit():
            try:
                ch = msvcrt.getwch()
            except Exception:
                return None
            return ch.lower()
        time.sleep(0.05)
    return None


def snapshot(client):
    def fetch(path):
        response = client.get(path)
        response.raise_for_status()
        return response.json()

    status = fetch("/v1/status")
    status["usage"] = fetch("/v1/usage")
    status["events"] = fetch("/v1/events?limit=10")["events"]
    return status


def run(client, interval):
    from .cli import fmt_cost, fmt_num, health_text

    data = {}
    failure = ""
    selected = 0
    pending = None
    message = ""

    def rows():
        if view == "keys":
            return data.get("keys", []) + data.get("disabled", [])
        if view == "queue":
            return data.get("jobs", [])
        return []

    def refresh():
        nonlocal data, failure
        try:
            data = snapshot(client)
            failure = ""
        except httpx.HTTPStatusError as exc:
            failure = f"HTTP {exc.response.status_code} · check gateway version and API key"
        except (httpx.HTTPError, ValueError, KeyError):
            failure = "Gateway unavailable · check synckey serve"

    interactive = sys.stdin.isatty()

    def _header(view: str, paused: bool) -> Panel:
        totals = data["usage"]
        health = [k["health"] for k in data["keys"]]
        n_live, n_cool, n_dead = (health.count(h.name) for h in Health)
        default = data["default"] or "(none)"
        state = "[yellow]PAUSED[/]" if paused else "[green]live[/]"
        age = data["index_age_seconds"]
        freshness = f"{age // 60}m" if age is not None else "pending"
        state += f" · models {freshness}"
        if data["settings_error"]:
            state += " · [red]settings error[/]"
        if data["model_refresh_errors"]:
            state += " · [yellow]model refresh failed[/]"
        if failure:
            state = f"[red]STALE · {failure}[/]"
        return Panel(
            f"[bold]{totals['requests'] or 0}[/] requests  "
            f"[cyan]{fmt_num(totals['total_tokens'])}[/] tokens  "
            f"[green]{fmt_cost(totals['cost_usd'])}[/] spent    "
            f"keys: [green]{n_live} live[/]  [yellow]{n_cool} cooling[/]  [red]{n_dead} dead[/]    "
            f"default: [cyan]{default}[/]",
            title=f"[bold]synckey {__version__}[/]  ·  view: [bold]{view}[/]  ·  {state}",
        )

    def _legend() -> Panel:
        if not interactive:
            return Panel("Ctrl+C to exit")
        hint = "1 overview  2 keys  3 events  4 routes  5 queue  6 providers  p pause  r refresh  q quit"
        action = {"keys": "j/k select · e enable · d disable",
                  "queue": "j/k select · c cancel · t retry"}.get(view, "")
        if pending:
            action = f"Confirm {pending[2]} {pending[1]}? y yes · n no"
        return Panel(Text(hint + "\n" + (message or action)))

    def _queue_panel():
        table = Table("Job", "Model", "Status", "ETA", "Attempts", expand=True, box=None)
        for i, job in enumerate(data.get("jobs", [])):
            eta = max(0, int((job["eta"] or 0) - time.time()))
            label = job["item"] or job["id"][:14]
            table.add_row(Text(label), Text(job["model"] or ""), job["status"],
                          f"{eta}s" if job["status"] == "queued" else "—", str(job["attempts"]),
                          style="reverse" if i == selected else None)
        return Panel(table, title="Deferred and batch jobs · most recent 30")

    def _providers_panel():
        table = Table("Provider", "Live", "Cooling", "Dead", "Requests", "Mean ms", "Errors",
                      expand=True, box=None)
        stats = data.get("provider_stats", {})
        for name in sorted(set(stats) | {k["provider"] for k in data["keys"]}):
            summary = stats.get(name, {})
            states = [k["health"] for k in data["keys"] if k["provider"] == name]
            table.add_row(Text(name), *(str(states.count(h.name)) for h in Health),
                          str(summary.get("requests", 0)), str(round(summary.get("latency") or 0)),
                          f"{summary.get('error_rate', 0):.1%}")
        return Panel(table, title="Provider health · last 1,000 attempts")

    def _keys_panel() -> Panel:
        t = Table(show_header=True, header_style="bold", expand=True, box=None)
        for col in ("#", "provider", "health", "rpm", "reqs", "cost"):
            t.add_column(col)
        for i, k in enumerate(data["keys"] + data.get("disabled", [])):
            ht = health_text(Health[k["health"]], k["cooldown"]) if "health" in k else Text("DISABLED")
            t.add_row(str(k["id"]), Text(k["provider"]), ht, str(k.get("rpm", 0)),
                      str(k.get("requests", 0)), fmt_cost(k.get("cost")),
                      style="reverse" if view == "keys" and i == selected else None)
        return Panel(t, title="Keys")

    def _events_panel() -> Panel:
        rows = data["events"]
        t = Table(show_header=True, header_style="bold", expand=True, box=None)
        for col in ("when", "type", "model", "note"):
            t.add_column(col)
        colors = {"rate_limited": "yellow", "key_dead": "red", "tier_fallback": "magenta"}
        for r in rows:
            ago = int(time.time() - r["ts"])
            etype = r["type"] or ""
            color = colors.get(etype, "")
            t.add_row(
                f"{ago}s",
                f"[{color}]{etype}[/]" if color else etype,
                r["model"] or "",
                (r["message"] or "")[:40],
            )
        return Panel(t, title="Events")

    def _requests_panel() -> Panel:
        t = Table(show_header=True, header_style="bold", expand=True, box=None)
        for col in ("when", "provider", "model", "status", "tokens", "ms"):
            t.add_column(col)
        for r in data["recent"]:
            ago = int(time.time() - r["ts"])
            status = r["status_code"] or 0
            color = "green" if status == 200 else "red"
            t.add_row(
                f"{ago}s", r["provider"], r["model"],
                f"[{color}]{status}[/]", fmt_num(r["total_tokens"]), str(r["latency_ms"] or 0),
            )
        return Panel(t, title="Recent requests")

    def _routing_panel() -> Panel:
        chains = data["chains"]
        if not chains:
            return Panel(
                "[dim]No routing chain data yet.\n"
                "Send requests through the gateway to see the routing path here.\n"
                "Or run: synckey test groq llama-3.3-70b-versatile 5[/]",
                title="Routing chain",
                border_style="cyan",
            )
        t = Table(show_header=True, header_style="bold", expand=True, box=None)
        for col in ("when", "model", "provider", "key", "chain"):
            t.add_column(col)
        for r in chains:
            ago = int(time.time() - r["ts"])
            chain_text = r["chain"] or ""
            t.add_row(
                f"{ago}s",
                r["model"] or "",
                r["provider"] or "",
                f"#{r['key_id']}" if r["key_id"] else "",
                chain_text[:80] + ("…" if len(chain_text) > 80 else ""),
            )
        return Panel(t, title="Routing chain (recent)")

    def _build(view: str, paused: bool) -> Layout:
        if not data:
            return Layout(Panel(f"{failure} · retrying · q to quit", title="synckey"))
        layout = Layout()
        layout.split_column(
            Layout(name="header", size=3),
            Layout(name="body"),
            Layout(name="legend", size=4),
        )
        layout["header"].update(_header(view, paused))
        layout["legend"].update(_legend())
        if view == "keys":
            layout["body"].split_column(
                Layout(_keys_panel(), name="keys", ratio=2),
                Layout(_requests_panel(), name="requests", ratio=1),
            )
        elif view == "queue":
            layout["body"].update(_queue_panel())
        elif view == "providers":
            layout["body"].update(_providers_panel())
        elif view == "events":
            layout["body"].update(_events_panel())
        elif view == "routing":
            layout["body"].update(_routing_panel())
        else:  # overview
            layout["body"].split_column(Layout(name="top"), Layout(name="bottom", size=9))
            layout["body"]["top"].split_row(
                Layout(_keys_panel(), name="keys", ratio=3),
                Layout(_events_panel(), name="events", ratio=2),
            )
            layout["body"]["bottom"].update(_requests_panel())
        return layout

    view = "overview"
    paused = False
    views = {"1": "overview", "2": "keys", "3": "events", "4": "routing", "5": "queue", "6": "providers"}
    refresh()
    last = time.monotonic()
    try:
        with keyboard(), Live(_build(view, paused), refresh_per_second=4, screen=True) as live:
            while True:
                now = time.monotonic()
                if not paused and not pending and now - last >= interval:
                    refresh()
                    live.update(_build(view, paused))
                    last = time.monotonic()
                ch = _read_key(0.2)
                if ch is None:
                    continue
                message = ""
                if ch in ("q", "\x1b"):  # q or ESC
                    break
                elif pending:
                    resource, identifier, action = pending
                    pending = None
                    if ch == "y":
                        try:
                            client.post(f"/v1/admin/{resource}/{identifier}/{action}").raise_for_status()
                            message = f"{action} succeeded"
                        except httpx.HTTPError:
                            message = "Action failed. Refresh and check the current state."
                        refresh()
                    live.update(_build(view, paused))
                elif rows() and ch in ("j", "k"):
                    selected = (selected + (1 if ch == "j" else -1)) % len(rows())
                    live.update(_build(view, paused))
                elif rows() and not failure and ch in ("e", "d", "c", "t"):
                    actions = {"e": "enable", "d": "disable"} if view == "keys" else {"c": "cancel", "t": "retry"}
                    if ch in actions and selected < len(rows()):
                        pending = ("keys" if view == "keys" else "jobs", rows()[selected]["id"], actions[ch])
                        live.update(_build(view, paused))
                elif ch == "p":
                    paused = not paused
                    live.update(_build(view, paused))
                elif ch == "r":
                    refresh()
                    live.update(_build(view, paused))
                    last = time.monotonic()
                elif ch in views:
                    selected = 0
                    view = views[ch]
                    live.update(_build(view, paused))
    except KeyboardInterrupt:
        pass
