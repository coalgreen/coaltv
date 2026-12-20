"""Watching connection use: asks each provider how many connections are in use, compares that to the
max you set for it, and warns (dashboard, activity log, optional notification) when one is full.

CoalTV can't count streams itself: M3U playback goes straight to the provider, and the Xtream login
only sees a channel start, never its end. The provider's own count covers every device.
"""
import asyncio
import collections
import logging
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from . import config
from .db import db, get_settings, log_event, now_iso
from .xtream import XtreamError, test_login

log = logging.getLogger("coaltv")

state: dict[int, dict] = {}                       # provider id -> latest check
_alerted: set[int] = set()                        # providers already warned about until they drop below max
recent_starts: collections.deque = collections.deque(maxlen=10)
_check_lock = asyncio.Lock()
_pending: set[asyncio.Task] = set()


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def level(active: int | None, limit: int | None) -> str:
    if active is None or not limit:
        return "unknown"
    if active >= limit:
        return "full"
    if limit > 1 and active == limit - 1:
        return "near"
    return "ok"


def note_start(name: str, label: str, provider_name: str) -> None:
    """Called when a channel is started through the Xtream login."""
    recent_starts.appendleft({"ts": now_iso(), "name": name, "label": label or provider_name})


async def check_all() -> dict[int, dict]:
    async with _check_lock:
        with db() as conn:
            providers = [dict(r) for r in conn.execute(
                "SELECT id, name, label, base_url, username, password, max_connections FROM providers"
                " WHERE enabled=1 ORDER BY sort_order, id")]
            alert_url = get_settings(conn).get("alert_url", "").strip()

        async def one(p):
            entry = {"id": p["id"], "name": p["name"], "label": p["label"], "max": p["max_connections"],
                     "active": None, "reported_max": None, "error": None, "checked_at": now_iso()}
            try:
                info = await test_login(p)
                entry["active"] = _int(info.get("active_cons"))
                entry["reported_max"] = _int(info.get("max_connections"))
            except XtreamError as exc:
                entry["error"] = str(exc)
            entry["level"] = level(entry["active"], entry["max"])
            return entry

        results = await asyncio.gather(*(one(p) for p in providers))
        alerts = []
        for entry in results:
            pid = entry["id"]
            if entry["level"] == "full" and pid not in _alerted:
                alerts.append(entry)
                _alerted.add(pid)
            elif entry["level"] in ("ok", "near"):
                _alerted.discard(pid)   # a failed check ("unknown") doesn't re-arm the warning
            state[pid] = entry
        for gone in set(state) - {p["id"] for p in providers}:
            state.pop(gone, None)
            _alerted.discard(gone)

    for entry in alerts:
        who = entry["label"] or entry["name"]
        msg = (f"{who}: {entry['active']} of {entry['max']} connections in use. "
               "Starting another stream on this provider will likely fail.")
        with db() as conn:
            log_event(conn, "connections", msg, entry["id"])
        if alert_url:
            await send_alert(alert_url, "CoalTV: connections full", msg)
    return state


async def send_alert(url: str, title: str, message: str) -> str | None:
    """Posts a notification. Returns an error message, or None when it went through.

    ntfy gets plain text with a Title header, Discord gets {"content"}, anything else (Home Assistant
    webhooks, Gotify-style or custom receivers) gets JSON with title/message/text.
    """
    host = (urlparse(url).hostname or "").lower()
    try:
        async with httpx.AsyncClient(timeout=10, headers={"User-Agent": f"CoalTV/{config.VERSION}"}) as client:
            if "ntfy" in host:
                r = await client.post(url, content=message.encode(), headers={"Title": title, "Tags": "tv"})
            elif host.endswith(("discord.com", "discordapp.com")):
                r = await client.post(url, json={"content": f"**{title}**\n{message}"})
            else:
                r = await client.post(url, json={"title": title, "message": message, "text": f"{title}: {message}"})
        if r.status_code >= 400:
            return f"Notification address answered HTTP {r.status_code}"
    except httpx.HTTPError as exc:
        return f"Could not send notification: {exc.__class__.__name__}"
    return None


def check_soon(delay: float) -> None:
    """Re-check after a channel starts (the provider counts it once the player connects)."""
    async def later():
        await asyncio.sleep(delay)
        try:
            await check_all()
        except Exception:
            log.exception("connection check failed")
    task = asyncio.create_task(later())
    _pending.add(task)
    task.add_done_callback(_pending.discard)


def snapshot() -> dict:
    with db() as conn:
        seconds = int(float(get_settings(conn).get("conn_check_seconds") or 0))
    return {
        "providers": list(state.values()),
        "recent_starts": list(recent_starts),
        "check_seconds": seconds,
        "now": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


async def watcher() -> None:
    await asyncio.sleep(15)
    while True:
        seconds = 60.0
        try:
            with db() as conn:
                seconds = float(get_settings(conn).get("conn_check_seconds") or 0)
            if seconds > 0:
                await check_all()
        except Exception:
            log.exception("connection check failed")
        await asyncio.sleep(max(seconds, 15) if seconds > 0 else 60)
