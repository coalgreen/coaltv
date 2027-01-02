"""Background work: refreshing providers on a schedule and rebuilding outputs."""
import asyncio
import logging
import threading
from datetime import datetime, timedelta, timezone

from . import config, connections, output
from .db import db, get_settings, log_event, now_iso
from .sync import apply_lineup
from .xtream import XtreamError, download_epg, fetch_live

log = logging.getLogger("coaltv")

_refresh_lock = asyncio.Lock()
_rebuild_event: asyncio.Event | None = None
last_build: dict = {}
_build_lock = threading.Lock()


def _parse(ts: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(ts) if ts else None
    except ValueError:
        return None


def _due(ts: str | None, hours: float) -> bool:
    last = _parse(ts)
    return last is None or datetime.now(timezone.utc) - last >= timedelta(hours=hours)


async def refresh_provider(pid: int, with_epg: bool = True, rebuild: bool = True, on_step=None) -> dict:
    """Fetch one provider's lineup (and optionally its guide) and apply it. `on_step("lineup"|"guide")` is told
    what's happening."""
    step = on_step or (lambda name: None)
    async with _refresh_lock:
        with db() as conn:
            provider = conn.execute("SELECT * FROM providers WHERE id=?", (pid,)).fetchone()
        if provider is None:
            return {"error": "provider not found"}
        result: dict = {}
        step("lineup")
        try:
            cats, streams = await fetch_live(provider)
            with db() as conn:
                result = apply_lineup(conn, provider, cats, streams)
        except XtreamError as exc:
            with db() as conn:
                conn.execute("UPDATE providers SET last_error=? WHERE id=?", (str(exc), pid))
                log_event(conn, "error", f"{provider['name']}: {exc}", pid)
            return {"error": str(exc)}

        if with_epg:
            step("guide")
            try:
                size = await download_epg(provider, config.EPG_DIR / f"{pid}.xml")
                result["epg_bytes"] = size
                with db() as conn:
                    conn.execute("UPDATE providers SET last_epg_refresh=?, last_epg_error=NULL WHERE id=?",
                                 (now_iso(), pid))
            except XtreamError as exc:
                result["epg_error"] = str(exc)
                with db() as conn:
                    conn.execute("UPDATE providers SET last_epg_error=? WHERE id=?", (str(exc), pid))
                    log_event(conn, "error", f"{provider['name']}: guide download failed: {exc}", pid)

    if rebuild:
        request_rebuild()
    return result


# The refresh someone asked for in the UI: what it's doing now, and how it went. Kept until the next one.
job: dict = {}
_job_task: asyncio.Task | None = None


def start_refresh(pid: int | None = None) -> dict:
    """Refresh one provider, or all enabled ones, then rebuild. One at a time: while one runs, `job` is that one."""
    global _job_task
    if job.get("state") in ("refreshing", "building"):
        return job
    with db() as conn:
        rows = conn.execute("SELECT id, name, label FROM providers WHERE " + ("id=?" if pid else "enabled=1")
                            + " ORDER BY sort_order, id", (pid,) if pid else ()).fetchall()
    job.clear()
    job.update(id=now_iso(), state="refreshing", all=pid is None, error=None, channels=None,
               providers=[{"id": r["id"], "name": r["name"], "step": "waiting", "error": None,
                           "new_groups": 0, "new_channels": 0, "removed_channels": 0} for r in rows])
    _job_task = asyncio.create_task(_run_refresh())
    return job


async def _run_refresh() -> None:
    try:
        for entry in job["providers"]:
            try:
                r = await refresh_provider(entry["id"], rebuild=False, on_step=lambda s, e=entry: e.update(step=s))
            except Exception as exc:  # one provider's trouble shouldn't stop the others
                log.exception("refresh failed")
                r = {"error": f"unexpected error: {exc}"}
            if r.get("error"):
                entry.update(step="failed", error=r["error"])
                continue
            new = r.get("new_groups") or 0
            entry.update(step="done", new_groups=new if isinstance(new, int) else len(new),
                         new_channels=r.get("new_channels") or 0, removed_channels=r.get("removed_channels") or 0)
            if r.get("epg_error"):
                entry["error"] = f"guide not downloaded: {r['epg_error']}"
        job["state"] = "building"
        job["channels"] = (await asyncio.to_thread(rebuild_now))["playlist_channels"]
    except Exception as exc:
        log.exception("rebuild after refresh failed")
        job["error"] = f"The guide couldn't be rebuilt: {exc}"
    finally:
        job["state"] = "done"


def guide_status(provider, epg_hours: float, now: datetime | None = None) -> dict:
    """How fresh CoalTV's copy of a provider's guide is.

    level: "ok", "old" (older than the download interval allows; event entries may be missing) or "failed"
    (the last download failed, or there has never been one)."""
    now = now or datetime.now(timezone.utc)
    p = dict(provider)
    error = p.get("last_epg_error")
    last = _parse(p.get("last_epg_refresh"))
    age_h = (now - last).total_seconds() / 3600 if last else None
    allowed = max(epg_hours * 1.5, epg_hours + 1)
    if error:
        level, text = "failed", f"The last guide download failed: {error}"
    elif last is None:
        level, text = "failed", "The guide hasn't been downloaded yet"
    elif age_h > allowed:
        level, text = "old", (f"The guide copy is {age_h:.0f} hours old (downloads are set to every "
                              f"{epg_hours:g} hours), so recent changes like tonight's games may be missing")
    else:
        level, text = "ok", ""
    return {"level": level, "text": text, "age_hours": round(age_h, 1) if age_h is not None else None,
            "downloaded": p.get("last_epg_refresh")}


def rebuild_now() -> dict:
    with _build_lock:       # two builds at once would write over each other's files
        with db() as conn:
            n = output.build_playlist(conn)
            stats = output.build_epg(conn)
        stats["playlist_channels"] = n
        stats["built_at"] = now_iso()
        last_build.clear()
        last_build.update(stats)
        return stats


def request_rebuild() -> None:
    """Ask the background worker to rebuild outputs soon (changes are batched)."""
    if _rebuild_event is not None:
        _rebuild_event.set()


async def _rebuild_worker() -> None:
    assert _rebuild_event is not None
    while True:
        await _rebuild_event.wait()
        await asyncio.sleep(3)  # batch rapid clicks in the UI
        _rebuild_event.clear()
        try:
            await asyncio.to_thread(rebuild_now)
        except Exception:  # keep the worker alive no matter what
            log.exception("rebuild failed")


async def _scheduler() -> None:
    await asyncio.sleep(10)
    while True:
        try:
            with db() as conn:
                settings = get_settings(conn)
                providers = conn.execute(
                    "SELECT id, last_refresh, last_epg_refresh FROM providers WHERE enabled=1 ORDER BY sort_order, id"
                ).fetchall()
            ph = float(settings.get("refresh_hours") or 6)
            eh = float(settings.get("epg_hours") or 12)
            for p in providers:
                lineup_due = _due(p["last_refresh"], ph)
                epg_due = _due(p["last_epg_refresh"], eh)
                if lineup_due or epg_due:
                    await refresh_provider(p["id"], with_epg=epg_due)
            # The guide is time-based (dummy "Upcoming" blocks, rolling window),
            # so rebuild it at least hourly even when nothing else changed; every 10 minutes while a
            # game ESPN knows about is on (or about to start), so it doesn't end in the guide too early.
            every = 1 / 6 if last_build.get("live_games") else 1
            if _due(last_build.get("built_at"), every):
                request_rebuild()
        except Exception:
            log.exception("scheduled refresh failed")
        await asyncio.sleep(60)


def start_background() -> list[asyncio.Task]:
    global _rebuild_event
    _rebuild_event = asyncio.Event()
    tasks = [asyncio.create_task(_rebuild_worker()), asyncio.create_task(_scheduler()),
             asyncio.create_task(connections.watcher())]
    # Build outputs once at startup so the links work immediately.
    _rebuild_event.set()
    return tasks
