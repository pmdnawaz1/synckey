"""Live dashboard (local DB or remote HTTP) and escape-safe terminal input."""

from __future__ import annotations

import math
import os
import sys
import threading
import time
from contextlib import closing, contextmanager

import httpx
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import __version__
from .config import Settings, db_path as default_db_path, home
from .db import Database
from .logs import format_bytes, log_storage_stats, read_log_lines
from .management import queue_summary
from .policy import provider_stats
from .state import Health, KeyState, StateStore
from .updates import check_for_update, format_update_text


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
    """Read one logical key press without breaking on ANSI escape sequences.

    Returns lowercased single characters, ``"up"``/``"down"`` for arrow keys,
    ``"esc"`` for a bare Escape press, or ``None`` on timeout/unknown sequence.
    """
    if not sys.stdin.isatty():
        time.sleep(timeout)
        return None
    if os.name != "nt":
        import select

        fd = sys.stdin.fileno()
        if not select.select([fd], [], [], timeout)[0]:
            return None
        ch = os.read(fd, 1)
        if not ch:
            return None
        if ch == b"\x1b":
            # Distinguish bare ESC from multi-byte arrow / function sequences.
            if not select.select([fd], [], [], 0.03)[0]:
                return "esc"
            seq = bytearray()
            while len(seq) < 8 and select.select([fd], [], [], 0.01)[0]:
                nxt = os.read(fd, 1)
                if not nxt:
                    break
                seq.extend(nxt)
                if seq[-1:] in (b"A", b"B", b"C", b"D", b"~", b"H", b"F"):
                    break
            text = seq.decode(errors="ignore")
            if text in ("[A", "OA"):
                return "up"
            if text in ("[B", "OB"):
                return "down"
            return None
        return ch.decode(errors="ignore").lower()
    import msvcrt

    end = time.time() + timeout
    while time.time() < end:
        if msvcrt.kbhit():
            try:
                ch = msvcrt.getwch()
            except Exception:
                return None
            if ch in ("\x00", "\xe0"):
                ext = msvcrt.getwch()
                return {"H": "up", "P": "down"}.get(ext)
            if ch == "\x1b":
                return "esc"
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
    status["events"] = fetch("/v1/events?limit=12")["events"]
    return status


def local_snapshot(path=None) -> dict:
    """Read dashboard state directly from local SQLite (no API key prompt)."""
    target = path or default_db_path()
    home_dir = home()
    settings = Settings.load()
    if not target.exists():
        raise FileNotFoundError("Database not found — run `synckey setup` first.")

    with closing(Database(target, read_only=True)) as db:
        stats = db.key_stats()
        totals = db.usage_totals()
        recent = db.recent_usage(8)
        chains = db.recent_routing_chains(15)
        events = db.recent_events(12)
        raw_keys = db.list_keys()
        default = db.get_meta("global_default_model")
        index_raw = db.get_json("model_index", {}) or {}
        built_at = index_raw.get("built_at", 0.0) if isinstance(index_raw, dict) else 0.0
        age = (time.time() - built_at) if built_at else math.inf
        pstats = provider_stats(db)
        jobs = [
            dict(r)
            for r in db.conn.execute(
                "SELECT id,status,eta,model,attempts,batch,item FROM deferred "
                "ORDER BY status IN ('queued','running') DESC, created_at DESC LIMIT 30"
            )
        ]

    # Read key_state safely (read-only snapshot).
    mem_states: dict[int, KeyState] = {}
    with closing(StateStore(target)) as store:
        mem_states = store.all()

    keys = []
    disabled = []
    for k in raw_keys:
        row_stats = stats.get(k.id, {})
        if not k.enabled:
            disabled.append({
                "id": k.id,
                "provider": k.provider,
                "label": k.label,
                "hint": k.hint,
                "health": "DISABLED",
                "cooldown": 0.0,
                "rpm": 0,
                **row_stats,
            })
            continue
        st = mem_states.get(k.id, KeyState())
        health = Health.LIVE if st.is_available() else st.health
        keys.append({
            "id": k.id,
            "provider": k.provider,
            "label": k.label,
            "hint": k.hint,
            "health": health.name,
            "cooldown": st.cooldown_remaining(),
            "rpm": 0,
            **row_stats,
        })

    fields = ("ts", "provider", "model", "key_id", "status_code", "total_tokens", "latency_ms")
    log_info = log_storage_stats(home_dir, settings)
    return {
        "sampled_at": time.time(),
        "keys": keys,
        "disabled": disabled,
        "default": default,
        "jobs": jobs,
        "provider_stats": pstats,
        "strategy": settings.strategy,
        "index_age_seconds": int(age) if math.isfinite(age) else None,
        "model_refresh_errors": [],
        "settings_error": None,
        "recent": [{k: row[k] for k in fields} for row in recent],
        "chains": [dict(row) for row in chains],
        "usage": {
            "requests": totals["requests"] or 0,
            "total_tokens": totals["total_tokens"] or 0,
            "prompt_tokens": totals["prompt_tokens"] or 0,
            "completion_tokens": totals["completion_tokens"] or 0,
            "audio_seconds": round(totals["audio_seconds"] or 0.0, 6),
            "cost_usd": round(totals["cost_usd"] or 0.0, 6),
            "errors": totals["errors"] or 0,
        },
        "events": [
            {
                "ts": r["ts"],
                "type": r["type"],
                "key_id": r["key_id"],
                "provider": r["provider"],
                "model": r["model"],
                "fallback_to": r["fallback_to"],
                "tier_from": r["tier_from"],
                "tier_to": r["tier_to"],
                "message": r["message"],
            }
            for r in events
        ],
        "logs": read_log_lines(home_dir, limit=20),
        "log_meta": (
            f"{format_bytes(log_info.total_bytes)} / "
            f"{log_info.max_total_mb:.1f} MB max · {log_info.retention_days}d retention"
        ),
        "mode": "local",
    }


def _local_action(resource: str, identifier, action: str, path=None) -> str:
    target = path or default_db_path()
    with closing(Database(target)) as db:
        if resource == "keys":
            kid = int(identifier)
            if action == "enable":
                if not db.set_key_enabled(kid, True):
                    raise ValueError(f"Key #{kid} not found")
                with closing(StateStore(target)) as store:
                    store.set_live(kid)
                return f"enabled key #{kid}"
            if action == "disable":
                if not db.set_key_enabled(kid, False):
                    raise ValueError(f"Key #{kid} not found")
                return f"disabled key #{kid}"
        elif resource == "jobs":
            with db.conn:
                if action == "cancel":
                    res = db.conn.execute(
                        "UPDATE deferred SET status='error', status_code=409, error='Cancelled', "
                        "completed_at=? WHERE id=? AND status='queued'",
                        (time.time(), str(identifier)),
                    )
                elif action == "retry":
                    res = db.conn.execute(
                        "UPDATE deferred SET status='queued', failures=0, completed_at=NULL, "
                        "status_code=NULL, error=NULL, created_at=?, eta=NULL WHERE id=? AND status='error'",
                        (time.time(), str(identifier)),
                    )
                else:
                    raise ValueError("Unknown action")
                if not res.rowcount:
                    raise ValueError("Job is not in the required state")
                return f"{action} succeeded"
    raise ValueError("Action unavailable")


def run(client, interval: float, *, local: bool = False):
    from .cli import fmt_cost, fmt_num, health_text

    state_lock = threading.Lock()
    shared: dict = {"data": {}, "failure": "", "refreshing": False, "dirty": False, "update": None}
    selected = 0
    pending = None
    message = ""
    view = "overview"
    paused = False
    views = {
        "1": "overview",
        "2": "keys",
        "3": "events",
        "4": "routing",
        "5": "queue",
        "6": "providers",
        "7": "logs",
    }

    def fetch_once():
        try:
            if local:
                new_data = local_snapshot()
            else:
                new_data = snapshot(client)
                try:
                    new_data["logs"] = read_log_lines(home(), limit=20)
                except Exception:
                    new_data["logs"] = []
                new_data["mode"] = "remote"
            err_msg = ""
        except FileNotFoundError as exc:
            new_data = None
            err_msg = str(exc)
        except httpx.HTTPStatusError as exc:
            new_data = None
            err_msg = f"HTTP {exc.response.status_code} · check gateway version and API key"
        except (httpx.HTTPError, ValueError, KeyError):
            new_data = None
            err_msg = "Gateway unavailable · check synckey serve"
        except Exception as exc:
            new_data = None
            err_msg = f"Read error: {type(exc).__name__}"

        with state_lock:
            if new_data is not None:
                shared["data"] = new_data
            shared["failure"] = err_msg
            shared["refreshing"] = False
            shared["dirty"] = True

    def trigger_refresh(blocking: bool = False):
        if blocking:
            fetch_once()
            return
        with state_lock:
            if shared["refreshing"]:
                return
            shared["refreshing"] = True
        threading.Thread(target=fetch_once, name="synckey-dash-poll", daemon=True).start()

    def load_update():
        info = check_for_update(allow_network=True)
        if info:
            with state_lock:
                shared["update"] = info
                shared["dirty"] = True

    # Instant cached update check; refresh in background if stale.
    cached_upd = check_for_update(allow_network=False)
    if cached_upd:
        shared["update"] = cached_upd
    else:
        threading.Thread(target=load_update, name="synckey-upd", daemon=True).start()

    def current_data():
        with state_lock:
            return shared["data"], shared["failure"], shared["update"]

    def rows(data):
        if view == "keys":
            return data.get("keys", []) + data.get("disabled", [])
        if view == "queue":
            return data.get("jobs", [])
        return []

    interactive = sys.stdin.isatty()

    def _header(data, failure, upd, view: str, paused: bool) -> Panel:
        totals = data["usage"]
        health = [k["health"] for k in data["keys"]]
        n_live, n_cool, n_dead = (health.count(h.name) for h in Health)
        n_off = len(data.get("disabled", []))
        default = data["default"] or "(none)"
        mode_tag = "local" if data.get("mode") == "local" else "remote"
        state = "[yellow]PAUSED[/]" if paused else f"[green]live[/] ({mode_tag})"
        age = data["index_age_seconds"]
        freshness = f"{age // 60}m" if age is not None else "pending"
        state += f" · models {freshness}"
        if data.get("settings_error"):
            state += " · [red]settings error[/]"
        if data.get("model_refresh_errors"):
            state += " · [yellow]model refresh failed[/]"
        if failure:
            state = f"[red]STALE · {failure}[/]"
        cost = fmt_cost(totals.get("cost_usd") or 0.0)
        off_str = f"  [dim]{n_off} off[/]" if n_off else ""
        upd_str = f"\n[yellow]{format_update_text(upd)}[/]" if upd else ""
        return Panel(
            f"[bold]{totals['requests'] or 0}[/] reqs  "
            f"[cyan]{fmt_num(totals['total_tokens'])}[/] tok  "
            f"[green]{cost}[/] spent   "
            f"keys: [green]{n_live} live[/]  [yellow]{n_cool} cooling[/]  [red]{n_dead} dead[/]{off_str}   "
            f"default: [cyan]{default}[/]{upd_str}",
            title=f"[bold]synckey {__version__}[/]  ·  view: [bold]{view}[/]  ·  {state}",
        )

    def _legend(upd) -> Panel:
        if not interactive:
            return Panel("Ctrl+C to exit")
        hint = "1 overview  2 keys  3 events  4 routes  5 queue  6 providers  7 logs  p pause  r refresh  q quit"
        action = {
            "keys": "↑/↓ or j/k select · e enable · d disable",
            "queue": "↑/↓ or j/k select · c cancel · t retry",
        }.get(view, "")
        if pending:
            action = f"Confirm {pending[2]} {pending[1]}? y yes · n no"
        elif upd and not action and not message:
            action = format_update_text(upd)
        return Panel(Text(hint + ("\n" + (message or action) if (message or action) else "")))

    def _queue_panel(data):
        table = Table("Job", "Model", "Status", "ETA", "Attempts", expand=True, box=None)
        for i, job in enumerate(data.get("jobs", [])):
            eta = max(0, int((job["eta"] or 0) - time.time()))
            label = job["item"] or job["id"][:14]
            table.add_row(
                Text(label),
                Text(job["model"] or ""),
                job["status"],
                f"{eta}s" if job["status"] == "queued" else "—",
                str(job["attempts"]),
                style="reverse" if i == selected else None,
            )
        return Panel(table, title="Deferred and batch jobs · most recent 30")

    def _providers_panel(data):
        table = Table("Provider", "Live", "Cooling", "Dead", "Disabled", "Requests", "Mean ms", "Errors",
                      expand=True, box=None)
        stats = data.get("provider_stats", {})
        disabled_list = data.get("disabled", [])
        all_names = sorted(set(stats) | {k["provider"] for k in data["keys"] + disabled_list})
        for name in all_names:
            summary = stats.get(name, {})
            states = [k["health"] for k in data["keys"] if k["provider"] == name]
            n_off = sum(1 for k in disabled_list if k["provider"] == name)
            table.add_row(
                Text(name),
                *(str(states.count(h.name)) for h in Health),
                str(n_off),
                str(summary.get("requests", 0)),
                str(round(summary.get("latency") or 0)),
                f"{summary.get('error_rate', 0):.1%}",
            )
        return Panel(table, title="Provider health · last 1,000 attempts")

    def _keys_panel(data) -> Panel:
        all_keys = data["keys"] + data.get("disabled", [])
        show_label = any(k.get("label") for k in all_keys)
        t = Table(show_header=True, header_style="bold", expand=True, box=None)
        cols = ("#", "provider", "label", "health", "rpm", "reqs", "errs", "429", "tok", "ms", "cost") if show_label else (
            "#", "provider", "health", "rpm", "reqs", "errs", "429", "tok", "ms", "cost"
        )
        for col in cols:
            t.add_column(col)
        for i, k in enumerate(all_keys):
            if k.get("health") == "DISABLED":
                ht = Text("DISABLED", style="dim")
            else:
                ht = health_text(Health[k["health"]], k.get("cooldown", 0.0))
            avg_ms = f"{k['avg_latency']:.0f}" if k.get("avg_latency") else "—"
            row = [str(k["id"]), Text(k["provider"])]
            if show_label:
                row.append(Text(k.get("label") or ""))
            row.extend([
                ht,
                str(k.get("rpm", 0)),
                str(k.get("requests", 0)),
                str(k.get("errors", 0)),
                str(k.get("rate_limits", 0)),
                fmt_num(k.get("tokens", 0)),
                avg_ms,
                fmt_cost(k.get("cost")),
            ])
            t.add_row(
                *row,
                style="reverse" if view == "keys" and i == selected else None,
            )
        return Panel(t, title="Keys (analytics)")

    def _events_panel(data) -> Panel:
        rows_ = data["events"]
        t = Table(show_header=True, header_style="bold", expand=True, box=None)
        for col in ("when", "type", "model", "note"):
            t.add_column(col)
        colors = {"rate_limited": "yellow", "key_dead": "red", "tier_fallback": "magenta"}
        for r in rows_:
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

    def _requests_panel(data) -> Panel:
        t = Table(show_header=True, header_style="bold", expand=True, box=None)
        for col in ("when", "key", "provider", "model", "status", "tokens", "ms"):
            t.add_column(col)
        for r in data["recent"]:
            ago = int(time.time() - r["ts"])
            status = r["status_code"] or 0
            color = "green" if status == 200 else "red"
            kid = f"#{r['key_id']}" if r.get("key_id") is not None else "—"
            t.add_row(
                f"{ago}s", kid, r["provider"], r["model"],
                f"[{color}]{status}[/]", fmt_num(r["total_tokens"]), str(r["latency_ms"] or 0),
            )
        return Panel(t, title="Recent requests")

    def _routing_panel(data) -> Panel:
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

    def _logs_panel(data) -> Panel:
        lines = data.get("logs") or []
        meta = data.get("log_meta") or ""
        title = f"Gateway logs  ·  {meta}" if meta else "Gateway logs"
        if not lines:
            return Panel(
                "[dim]No gateway logs yet. Start `synckey serve` and send requests.\n"
                "Tip: `synckey logs -f` streams live logs.[/]",
                title=title,
            )
        txt = Text()
        for idx, line in enumerate(lines[-18:]):
            if idx:
                txt.append("\n")
            style = "red" if " E " in line[:26] or " C " in line[:26] else (
                "yellow" if " W " in line[:26] else ""
            )
            txt.append(line, style=style)
        return Panel(txt, title=title)

    def _build() -> Layout:
        data, failure, upd = current_data()
        if not data:
            upd_line = f"\n{format_update_text(upd)}" if upd else ""
            return Layout(Panel(f"{failure or 'Loading...'} · retrying · q to quit{upd_line}", title=f"synckey {__version__}"))
        layout = Layout()
        layout.split_column(
            Layout(name="header", size=4 if upd else 3),
            Layout(name="body"),
            Layout(name="legend", size=4),
        )
        layout["header"].update(_header(data, failure, upd, view, paused))
        layout["legend"].update(_legend(upd))
        if view == "keys":
            layout["body"].split_column(
                Layout(_keys_panel(data), name="keys", ratio=2),
                Layout(_requests_panel(data), name="requests", ratio=1),
            )
        elif view == "queue":
            layout["body"].update(_queue_panel(data))
        elif view == "providers":
            layout["body"].update(_providers_panel(data))
        elif view == "events":
            layout["body"].update(_events_panel(data))
        elif view == "routing":
            layout["body"].update(_routing_panel(data))
        elif view == "logs":
            layout["body"].update(_logs_panel(data))
        else:  # overview
            layout["body"].split_column(Layout(name="top"), Layout(name="bottom", size=10))
            layout["body"]["top"].split_row(
                Layout(_keys_panel(data), name="keys", ratio=3),
                Layout(_events_panel(data), name="events", ratio=2),
            )
            layout["body"]["bottom"].update(_requests_panel(data))
        return layout

    # Local SQLite read is fast (<5ms); remote HTTP poll runs in background.
    trigger_refresh(blocking=local)
    last = time.monotonic()
    try:
        with keyboard(), Live(_build(), refresh_per_second=4, screen=True) as live:
            while True:
                now = time.monotonic()
                if not paused and not pending and now - last >= interval:
                    trigger_refresh(blocking=False)
                    last = now
                with state_lock:
                    dirty = shared["dirty"]
                    shared["dirty"] = False
                if dirty:
                    live.update(_build())

                ch = _read_key(0.15)
                if ch is None:
                    continue
                message = ""
                data, failure, _ = current_data()
                cur_rows = rows(data)
                if ch in ("q", "esc"):
                    break
                elif pending:
                    resource, identifier, action = pending
                    pending = None
                    if ch == "y":
                        try:
                            if local:
                                message = _local_action(resource, identifier, action)
                            else:
                                client.post(f"/v1/admin/{resource}/{identifier}/{action}").raise_for_status()
                                message = f"{action} succeeded"
                        except (httpx.HTTPError, ValueError) as exc:
                            message = f"Action failed: {exc}" if local else "Action failed. Refresh and check state."
                        trigger_refresh(blocking=local)
                    live.update(_build())
                elif cur_rows and ch in ("j", "down", "k", "up"):
                    delta = 1 if ch in ("j", "down") else -1
                    selected = (selected + delta) % len(cur_rows)
                    live.update(_build())
                elif cur_rows and not failure and ch in ("e", "d", "c", "t"):
                    actions = {"e": "enable", "d": "disable"} if view == "keys" else {"c": "cancel", "t": "retry"}
                    if ch in actions and selected < len(cur_rows):
                        pending = ("keys" if view == "keys" else "jobs", cur_rows[selected]["id"], actions[ch])
                        live.update(_build())
                elif ch == "p":
                    paused = not paused
                    live.update(_build())
                elif ch == "r":
                    trigger_refresh(blocking=local)
                    last = time.monotonic()
                    live.update(_build())
                elif ch in views:
                    selected = 0
                    view = views[ch]
                    live.update(_build())
    except KeyboardInterrupt:
        pass
