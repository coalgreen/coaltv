"""Web app: UI pages, small JSON API, and the playlist/EPG output links."""
import asyncio
import base64
import logging
import re
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import artwork, config, connections, dummy, guidecheck, output, schedule, service, xtream_out
from .db import db, get_settings, init_db, log_event, set_setting
from .xtream import XtreamError, norm_base, test_login

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# httpx logs full request URLs, which include provider usernames and passwords.
logging.getLogger("httpx").setLevel(logging.WARNING)
HERE = Path(__file__).parent


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    tasks = service.start_background()
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="CoalTV", lifespan=lifespan, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")


# ----------------------------------------------------------- helpers ----

def local_time(ts: str | None) -> str:
    if not ts:
        return "never"
    try:
        dt = datetime.fromisoformat(ts)
        return dt.astimezone(ZoneInfo(config.DISPLAY_TZ)).strftime("%b %-d, %-I:%M %p")
    except Exception:
        return ts


def ago(ts: str | None) -> str:
    if not ts:
        return "never"
    try:
        delta = datetime.now(timezone.utc) - datetime.fromisoformat(ts)
    except ValueError:
        return ts
    mins = int(delta.total_seconds() // 60)
    if mins < 1:
        return "just now"
    if mins < 60:
        return f"{mins} min ago"
    if mins < 60 * 48:
        return f"{mins // 60} h ago"
    return f"{mins // 1440} days ago"


def is_recent(ts: str | None, days: int = 7) -> bool:
    try:
        return datetime.now(timezone.utc) - datetime.fromisoformat(ts) < timedelta(days=days)
    except (TypeError, ValueError):
        return False


templates.env.filters["local_time"] = local_time
templates.env.filters["ago"] = ago
templates.env.globals["is_recent"] = is_recent
templates.env.globals["version"] = config.VERSION


def render(request: Request, name: str, **ctx) -> HTMLResponse:
    return templates.TemplateResponse(request, name, ctx)


def art_base(request: Request, token: str) -> str:
    return f"{str(request.base_url).rstrip('/')}/out/{token}/art"


def output_urls(request: Request, token: str) -> dict:
    base = str(request.base_url).rstrip("/")
    return {
        "m3u": f"{base}/out/{token}/playlist.m3u",
        "epg": f"{base}/out/{token}/epg.xml",
        "epg_gz": f"{base}/out/{token}/epg.xml.gz",
        "xtream": {"server": base, "username": xtream_out.USERNAME_HINT, "password": token},
    }


XTREAM_FILES = ("/player_api.php", "/xmltv.php", "/get.php")


@app.middleware("http")
async def ui_auth(request: Request, call_next):
    path = request.url.path
    # Output links and the Xtream API have their own token, so they skip the UI password.
    if (not config.UI_PASSWORD or path.startswith(("/out/", "/health", "/static/", "/live/"))
            or path in XTREAM_FILES):
        return await call_next(request)
    header = request.headers.get("authorization", "")
    if header.lower().startswith("basic "):
        try:
            _, _, pw = base64.b64decode(header[6:]).decode().partition(":")
            if secrets.compare_digest(pw, config.UI_PASSWORD):
                return await call_next(request)
        except Exception:
            pass
    return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="CoalTV"'})


# --------------------------------------------------------- dashboard ----

@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    with db() as conn:
        settings = get_settings(conn)
        providers = conn.execute(
            """SELECT p.*,
                 (SELECT COUNT(*) FROM groups g WHERE g.provider_id=p.id AND g.present=1) AS groups_total,
                 (SELECT COUNT(*) FROM groups g WHERE g.provider_id=p.id AND g.present=1 AND g.enabled=1) AS groups_on,
                 (SELECT name FROM groups g WHERE g.provider_id=p.id AND g.category_id=p.anchor_category_id) AS anchor_name
               FROM providers p ORDER BY p.sort_order, p.id"""
        ).fetchall()
        events = conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT 25").fetchall()
        out_count = len(output.output_channels(conn))
    epg_hours = float(settings.get("epg_hours") or 12)
    guide = {p["id"]: service.guide_status(p, epg_hours) for p in providers}
    stale = [p for p in providers if p["enabled"] and guide[p["id"]]["level"] != "ok"]
    return render(
        request, "dashboard.html",
        providers=providers, events=events, urls=output_urls(request, settings["output_token"]),
        out_count=out_count, build=service.last_build, guide=guide, stale=stale,
    )


@app.post("/refresh-all")
async def refresh_all():
    """Without JavaScript. The page itself uses /api/refresh and stays where it is."""
    service.start_refresh()
    return RedirectResponse("/", status_code=303)


@app.post("/api/refresh")
async def api_refresh(request: Request):
    """Start a refresh of {"provider": id}, or of every enabled provider. Progress is at GET /api/refresh."""
    pid = (await request.json()).get("provider")
    busy = service.job.get("state") in ("refreshing", "building")
    return {"ok": True, "already_running": busy, "job": service.start_refresh(int(pid) if pid else None)}


@app.get("/api/refresh")
async def api_refresh_status():
    return service.job


@app.post("/rebuild")
async def rebuild():
    await asyncio.to_thread(service.rebuild_now)
    return RedirectResponse("/", status_code=303)


# --------------------------------------------------------- providers ----

PROVIDER_FIELDS = ("name", "label", "base_url", "username", "password", "stream_ext", "new_group_default", "chno_start")


@app.get("/providers/new", response_class=HTMLResponse)
async def provider_new(request: Request):
    with db() as conn:
        n = conn.execute("SELECT COUNT(*) FROM providers").fetchone()[0]
    blank = {"id": None, "name": "", "label": "", "base_url": "", "username": "", "password": "",
             "stream_ext": "ts", "new_group_default": "show", "enabled": 1, "chno_start": 1000 + 4000 * n,
             "max_connections": None}
    return render(request, "provider_form.html", p=blank, error=None)


def _provider_values(form) -> dict:
    vals = {k: (form.get(k) or "").strip() for k in PROVIDER_FIELDS}
    vals["base_url"] = norm_base(vals["base_url"])
    vals["stream_ext"] = vals["stream_ext"] if vals["stream_ext"] in ("ts", "m3u8") else "ts"
    vals["new_group_default"] = vals["new_group_default"] if vals["new_group_default"] in ("show", "hide") else "show"
    try:
        vals["chno_start"] = max(1, int(vals["chno_start"]))
    except ValueError:
        vals["chno_start"] = 1000
    vals["enabled"] = 1 if form.get("enabled") else 0
    try:
        vals["max_connections"] = max(1, int(form.get("max_connections") or ""))
    except ValueError:
        vals["max_connections"] = None   # blank: no limit set, no warnings
    return vals


@app.post("/providers")
async def provider_create(request: Request):
    form = await request.form()
    vals = _provider_values(form)
    if not (vals["name"] and vals["base_url"] and vals["username"] and vals["password"]):
        return render(request, "provider_form.html", p={**vals, "id": None}, error="Name, server, username and password are required.")
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO providers(name, label, base_url, username, password, stream_ext, new_group_default,"
            " chno_start, enabled, max_connections, sort_order, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,"
            " (SELECT COALESCE(MAX(sort_order),0)+1 FROM providers), datetime('now'))",
            (vals["name"], vals["label"], vals["base_url"], vals["username"], vals["password"],
             vals["stream_ext"], vals["new_group_default"], vals["chno_start"], vals["enabled"],
             vals["max_connections"]),
        )
        pid = cur.lastrowid
        log_event(conn, "provider", f"Added provider {vals['name']}", pid)
    asyncio.create_task(service.refresh_provider(pid))
    return RedirectResponse(f"/providers/{pid}/groups?importing=1", status_code=303)


@app.get("/providers/{pid}/edit", response_class=HTMLResponse)
async def provider_edit(request: Request, pid: int):
    with db() as conn:
        p = conn.execute("SELECT * FROM providers WHERE id=?", (pid,)).fetchone()
    if p is None:
        raise HTTPException(404)
    return render(request, "provider_form.html", p=p, error=None)


@app.post("/providers/{pid}")
async def provider_update(request: Request, pid: int):
    form = await request.form()
    vals = _provider_values(form)
    with db() as conn:
        p = conn.execute("SELECT * FROM providers WHERE id=?", (pid,)).fetchone()
        if p is None:
            raise HTTPException(404)
        if not vals["password"]:
            vals["password"] = p["password"]  # blank means "keep current"
        conn.execute(
            "UPDATE providers SET name=?, label=?, base_url=?, username=?, password=?, stream_ext=?,"
            " new_group_default=?, chno_start=?, enabled=?, max_connections=? WHERE id=?",
            (vals["name"], vals["label"], vals["base_url"], vals["username"], vals["password"],
             vals["stream_ext"], vals["new_group_default"], vals["chno_start"], vals["enabled"],
             vals["max_connections"], pid),
        )
    service.request_rebuild()
    return RedirectResponse("/", status_code=303)


@app.post("/providers/{pid}/delete")
async def provider_delete(pid: int):
    with db() as conn:
        p = conn.execute("SELECT name FROM providers WHERE id=?", (pid,)).fetchone()
        conn.execute("DELETE FROM providers WHERE id=?", (pid,))
        if p:
            log_event(conn, "provider", f"Deleted provider {p['name']}")
    (config.EPG_DIR / f"{pid}.xml").unlink(missing_ok=True)
    service.request_rebuild()
    return RedirectResponse("/", status_code=303)


@app.post("/providers/{pid}/refresh")
async def provider_refresh(pid: int):
    service.start_refresh(pid)
    return RedirectResponse("/", status_code=303)


@app.post("/api/providers/{pid}/download-guide")
async def provider_download_guide(pid: int):
    """Lineup and guide, now. Waits for it (guides can take a minute) so the page can say how it went."""
    try:
        result = await asyncio.wait_for(service.refresh_provider(pid, with_epg=True), timeout=240)
    except asyncio.TimeoutError:
        return {"ok": True, "pending": True, "message": "Still downloading; check back in a minute"}
    error = result.get("error") or result.get("epg_error")
    if error:
        return {"ok": False, "error": error}
    size = result.get("epg_bytes") or 0
    return {"ok": True, "message": f"Guide downloaded ({size / 1e6:.1f} MB); the guide is being rebuilt"}


@app.post("/api/providers/test")
async def provider_test(request: Request):
    data = await request.json()
    pid = data.get("id")
    if pid and not data.get("password"):
        with db() as conn:
            p = conn.execute("SELECT password FROM providers WHERE id=?", (pid,)).fetchone()
            data["password"] = p["password"] if p else ""
    try:
        info = await test_login(data)
    except XtreamError as exc:
        return JSONResponse({"ok": False, "error": str(exc)})
    return JSONResponse({"ok": True, **info})


# ------------------------------------------------------------ groups ----

@app.get("/providers/{pid}/groups", response_class=HTMLResponse)
async def groups_page(request: Request, pid: int):
    with db() as conn:
        p = conn.execute("SELECT * FROM providers WHERE id=?", (pid,)).fetchone()
        if p is None:
            raise HTTPException(404)
        groups = conn.execute(
            "SELECT * FROM groups WHERE provider_id=? ORDER BY present DESC, position", (pid,)
        ).fetchall()
    return render(request, "groups.html", p=p, groups=groups)


@app.post("/api/groups/{gid}/enabled")
async def group_enabled(request: Request, gid: int):
    data = await request.json()
    enabled = 1 if data.get("enabled") else 0
    with db() as conn:
        conn.execute("UPDATE groups SET enabled=?, decided_by='you' WHERE id=?", (enabled, gid))
    service.request_rebuild()
    return {"ok": True, "enabled": enabled}


@app.post("/api/providers/{pid}/anchor")
async def set_anchor(request: Request, pid: int):
    data = await request.json()
    cid = data.get("category_id") or None
    with db() as conn:
        conn.execute("UPDATE providers SET anchor_category_id=? WHERE id=?", (cid, pid))
        if cid:
            g = conn.execute("SELECT name FROM groups WHERE provider_id=? AND category_id=?", (pid, cid)).fetchone()
            log_event(conn, "anchor", f"Anchor set to '{g['name'] if g else cid}'", pid)
    return {"ok": True}


@app.post("/api/providers/{pid}/bulk")
async def groups_bulk(request: Request, pid: int):
    data = await request.json()
    action = data.get("action")
    with db() as conn:
        p = conn.execute("SELECT anchor_category_id FROM providers WHERE id=?", (pid,)).fetchone()
        anchor_pos = None
        if p and p["anchor_category_id"]:
            row = conn.execute(
                "SELECT position FROM groups WHERE provider_id=? AND category_id=? AND present=1",
                (pid, p["anchor_category_id"]),
            ).fetchone()
            anchor_pos = row["position"] if row else None
        ids = data.get("ids")
        if action in ("show", "hide") and isinstance(ids, list):
            val = 1 if action == "show" else 0
            conn.executemany(
                "UPDATE groups SET enabled=?, decided_by='you' WHERE id=? AND provider_id=?",
                [(val, int(i), pid) for i in ids],
            )
        elif action == "hide_below_anchor" and anchor_pos is not None:
            conn.execute(
                "UPDATE groups SET enabled=0, decided_by='you' WHERE provider_id=? AND present=1 AND position>?",
                (pid, anchor_pos),
            )
        else:
            raise HTTPException(400, "unknown action")
    service.request_rebuild()
    return {"ok": True}


@app.get("/api/groups/{gid}/channels")
async def group_channels(gid: int):
    with db() as conn:
        g = conn.execute("SELECT provider_id, category_id FROM groups WHERE id=?", (gid,)).fetchone()
        if g is None:
            raise HTTPException(404)
        rows = conn.execute(
            "SELECT id, name, chno, hidden, epg_channel_id, logo FROM channels"
            " WHERE provider_id=? AND category_id=? AND present=1 ORDER BY position",
            (g["provider_id"], g["category_id"]),
        ).fetchall()
    return [dict(r) for r in rows]


@app.get("/games", response_class=HTMLResponse)
async def games_page(request: Request):
    with db() as conn:
        token = get_settings(conn)["output_token"]
    now = datetime.now(timezone.utc)
    games = []
    for g in service.last_build.get("games") or []:
        start, end = datetime.fromisoformat(g["start"]), datetime.fromisoformat(g["end"])
        if g.get("off"):
            when = "done" if end <= now - timedelta(hours=12) else "upcoming"
        elif g["state"] == "in" or (g["state"] is None and start <= now < end):
            when = "live"
        elif g["final"] or g["state"] == "post" or end <= now:
            when = "done"
        else:
            when = "upcoming"
        games.append(dict(g, when=when, thumb=artwork.fill(g["thumb"], f"/out/{token}/art") if g["thumb"] else None))
    order = {"live": 0, "upcoming": 1, "done": 2}
    games.sort(key=lambda g: (order[g["when"]], g["start"] if g["when"] != "done" else "~" + g["start"]))
    games = [g for g in games if not (g["when"] == "done" and
                                      now - datetime.fromisoformat(g["end"]) > timedelta(hours=12))]
    counts = {k: sum(1 for g in games if g["when"] == k) for k in order}
    unmatched = sum(1 for g in games if g["title_from"] != "espn")
    return render(request, "games.html", games=games, counts=counts, unmatched=unmatched,
                  built_at=service.last_build.get("built_at"))


@app.post("/api/rebuild")
async def api_rebuild():
    await asyncio.to_thread(service.rebuild_now)
    return {"ok": True}


@app.get("/guide-check", response_class=HTMLResponse)
async def guide_check_page(request: Request):
    return render(request, "guide_check.html")


@app.get("/api/guide-check/search")
async def guide_check_search(q: str = ""):
    with db() as conn:
        return guidecheck.search(conn, q)


@app.get("/api/guide-check/{cid}")
async def guide_check(cid: int):
    def run():
        with db() as conn:
            return guidecheck.check(conn, cid)
    result = await asyncio.to_thread(run)
    if result is None:
        raise HTTPException(404)
    return result


@app.post("/api/channels/{cid}/hidden")
async def channel_hidden(request: Request, cid: int):
    data = await request.json()
    with db() as conn:
        conn.execute("UPDATE channels SET hidden=? WHERE id=?", (1 if data.get("hidden") else 0, cid))
    service.request_rebuild()
    return {"ok": True}


# -------------------------------------------------------- dummy EPG ----

DUMMY_SETTINGS = ("dummy_source_tz", "dummy_duration_min", "dummy_fallback_block_min",
                  "dummy_title_cleanup", "dummy_days", "epg_placeholder_titles",
                  "gamethumbs_url", "gamethumbs_leagues")


@app.get("/dummy", response_class=HTMLResponse)
async def dummy_page(request: Request):
    with db() as conn:
        settings = get_settings(conn)
        rules = conn.execute("SELECT * FROM dummy_rules ORDER BY position, id").fetchall()
        rows = output.output_channels(conn)
    no_epg = [r for r in rows if not r["epg_channel_id"]][:200]
    now = datetime.now(timezone.utc)
    preview = []
    fallback_on = settings.get("dummy_fallback", "1") == "1"
    cleanup = settings.get("dummy_title_cleanup") or ""
    built = {g["channel_id"]: g for g in service.last_build.get("games") or []}   # what the guide really says
    for r in no_epg:
        ev = dummy.parse_event(r["name"], rules, settings, now)
        g = built.get(r["id"]) if ev else None
        if g:
            title, start, source = g["title"], datetime.fromisoformat(g["start"]), g["timing_from"]
        else:
            title = ev.title if ev else (dummy.fallback_title(r["name"], cleanup) if fallback_on else None)
            start, source = (ev.start if ev else None), ("name" if ev else None)
        preview.append({
            "name": r["name"], "group": r["group_name"], "title": title,
            "when": dummy.fmt_local(start, config.DISPLAY_TZ) if start else None,
            "source": source, "guessed": bool(ev and not ev.dated and source == "name"),
            "rule": ev.rule if ev else None,
            "fallback": ev is None,
        })
    return render(request, "dummy.html", settings=settings, rules=rules, preview=preview,
                  display_tz=config.DISPLAY_TZ, total_no_epg=sum(1 for r in rows if not r["epg_channel_id"]))


@app.post("/dummy/settings")
async def dummy_settings(request: Request):
    form = await request.form()
    with db() as conn:
        for key in DUMMY_SETTINGS:
            if key in form:
                set_setting(conn, key, str(form.get(key)).strip())
        set_setting(conn, "dummy_fallback", "1" if form.get("dummy_fallback") else "0")
        set_setting(conn, "gamethumbs_logos", "1" if form.get("gamethumbs_logos") else "0")
        set_setting(conn, "espn_status", "1" if form.get("espn_status") else "0")
    service.request_rebuild()
    return RedirectResponse("/dummy", status_code=303)


def _check_regex(pattern: str) -> str | None:
    try:
        re.compile(pattern)
    except re.error as exc:
        return str(exc)
    return None


@app.post("/dummy/rules")
async def dummy_rule_add(name: str = Form(""), pattern: str = Form(...)):
    if _check_regex(pattern):
        raise HTTPException(400, f"Invalid pattern: {_check_regex(pattern)}")
    with db() as conn:
        conn.execute(
            "INSERT INTO dummy_rules(name, pattern, enabled, position)"
            " VALUES (?, ?, 1, (SELECT COALESCE(MAX(position),0)+1 FROM dummy_rules))",
            (name.strip(), pattern),
        )
    service.request_rebuild()
    return RedirectResponse("/dummy", status_code=303)


@app.post("/dummy/rules/{rid}")
async def dummy_rule_update(rid: int, name: str = Form(""), pattern: str = Form(...), enabled: str = Form("")):
    if _check_regex(pattern):
        raise HTTPException(400, f"Invalid pattern: {_check_regex(pattern)}")
    with db() as conn:
        conn.execute("UPDATE dummy_rules SET name=?, pattern=?, enabled=? WHERE id=?",
                     (name.strip(), pattern, 1 if enabled else 0, rid))
    service.request_rebuild()
    return RedirectResponse("/dummy", status_code=303)


@app.post("/dummy/rules/{rid}/delete")
async def dummy_rule_delete(rid: int):
    with db() as conn:
        conn.execute("DELETE FROM dummy_rules WHERE id=?", (rid,))
    service.request_rebuild()
    return RedirectResponse("/dummy", status_code=303)


@app.post("/dummy/rules/{rid}/move")
async def dummy_rule_move(rid: int, direction: str = Form(...)):
    with db() as conn:
        rules = [r["id"] for r in conn.execute("SELECT id FROM dummy_rules ORDER BY position, id")]
        if rid in rules:
            i = rules.index(rid)
            j = i - 1 if direction == "up" else i + 1
            if 0 <= j < len(rules):
                rules[i], rules[j] = rules[j], rules[i]
            conn.executemany("UPDATE dummy_rules SET position=? WHERE id=?", [(p, r) for p, r in enumerate(rules)])
    service.request_rebuild()
    return RedirectResponse("/dummy", status_code=303)


@app.get("/api/dummy/test")
async def dummy_test(name: str, pattern: str | None = None, group: str = ""):
    with db() as conn:
        settings = get_settings(conn)
        if pattern:
            err = _check_regex(pattern)
            if err:
                return {"ok": False, "error": err}
            rules = [{"id": 0, "name": "pattern being edited", "pattern": pattern, "enabled": 1}]
        else:
            rules = conn.execute("SELECT * FROM dummy_rules ORDER BY position, id").fetchall()
    ev = dummy.parse_event(name, rules, settings)
    if not ev:
        fallback = None
        if settings.get("dummy_fallback", "1") == "1":
            fallback = dummy.fallback_title(name, settings.get("dummy_title_cleanup") or "")
        return {"ok": True, "match": False, "fallback": fallback}
    result = {"ok": True, "match": True, "title": ev.title, "when": dummy.fmt_local(ev.start, config.DISPLAY_TZ),
              "rule": ev.rule}
    if not pattern and settings.get("espn_status", "1") == "1":
        # Which ESPN game this is, if any, and where it stands.
        leagues = artwork.parse_leagues(settings.get("gamethumbs_leagues") or artwork.DEFAULT_LEAGUES)
        teams = artwork.split_teams(ev.title)
        league = artwork.find_league(leagues, name, group)
        if teams and league in schedule.LEAGUES:
            game = await asyncio.to_thread(schedule.find_game, league, teams, ev.start)
            result["espn"] = ({"name": game.name, "start": dummy.fmt_local(game.start, config.DISPLAY_TZ),
                               "status": game.detail} if game else None)
            if game:
                result["espn_note"] = None
            else:
                day = ev.start.astimezone(schedule.EASTERN).strftime("%Y%m%d")
                answered = await asyncio.to_thread(schedule.scoreboard, league, day)
                result["espn_note"] = (f"No {league.upper()} game between these teams found on ESPN" if answered is not None
                                       else "ESPN isn't answering right now")
    base = (settings.get("gamethumbs_url") or "").strip()
    if base and not pattern:
        # What the artwork would be, and why not when there isn't any.
        art = await asyncio.to_thread(artwork.Artwork, settings, rules)
        teams = artwork.split_teams(ev.title)
        league = artwork.find_league(art.leagues, name, group)
        if not art.on:
            result["art_note"] = f"game-thumbs at {base} isn't answering, so no artwork right now"
        elif not teams:
            result["art_note"] = "No artwork: the title isn't two teams (\"A vs B\", \"A @ B\", \"A at B\")"
        elif not league:
            result["art_note"] = "No artwork: no league keyword in the name (the group name is checked too when building)"
        else:
            with db() as conn:
                token = get_settings(conn)["output_token"]
            # Served by CoalTV itself, like the apps get them.
            result["art"] = {"league": league, "teams": teams, **artwork.published(league, teams, f"/out/{token}/art")}
    return result


# ----------------------------------------------------------- settings ----

GENERAL_SETTINGS = ("refresh_hours", "epg_hours", "group_title_format", "epg_past_hours", "epg_future_days",
                    "conn_check_seconds", "alert_url")


@app.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    with db() as conn:
        settings = get_settings(conn)
    return render(request, "settings.html", settings=settings, urls=output_urls(request, settings["output_token"]),
                  display_tz=config.DISPLAY_TZ, ui_password=bool(config.UI_PASSWORD))


@app.post("/settings")
async def settings_save(request: Request):
    form = await request.form()
    with db() as conn:
        for key in GENERAL_SETTINGS:
            if key in form:
                set_setting(conn, key, str(form.get(key)).strip())
    service.request_rebuild()
    return RedirectResponse("/settings", status_code=303)


@app.post("/settings/token")
async def regenerate_token():
    with db() as conn:
        set_setting(conn, "output_token", secrets.token_urlsafe(16))
        log_event(conn, "settings", "Output link token changed - update the links and Xtream password in your apps")
    return RedirectResponse("/settings", status_code=303)


# ------------------------------------------------------------ outputs ----

def _check_token(token: str) -> None:
    with db() as conn:
        expected = get_settings(conn)["output_token"]
    if not secrets.compare_digest(token, expected):
        raise HTTPException(404)


async def _ensure_built() -> None:
    if not (config.OUT_DIR / output.PLAYLIST_BODY).exists() or not (config.OUT_DIR / output.EPG_FILE).exists():
        await asyncio.to_thread(service.rebuild_now)


@app.get("/out/{token}/playlist.m3u")
async def out_playlist(request: Request, token: str):
    _check_token(token)
    await _ensure_built()
    epg = output_urls(request, token)["epg"]
    return PlainTextResponse(output.playlist_text(epg, art_base(request, token)), media_type="audio/x-mpegurl")


@app.get("/out/{token}/epg.xml")
async def out_epg(request: Request, token: str):
    _check_token(token)
    await _ensure_built()
    path = await asyncio.to_thread(output.epg_file, art_base(request, token))
    return FileResponse(path, media_type="application/xml")


@app.get("/out/{token}/epg.xml.gz")
async def out_epg_gz(request: Request, token: str):
    _check_token(token)
    await _ensure_built()
    path = await asyncio.to_thread(output.epg_file, art_base(request, token), True)
    return FileResponse(path, media_type="application/gzip")


@app.get("/api/art/cache")
async def art_cache_stats():
    return await asyncio.to_thread(artwork.cache_stats)


@app.post("/api/art/cache/clear")
async def art_cache_clear(request: Request):
    mode = (await request.json()).get("mode", "")
    if mode not in artwork.CLEAR_MODES:
        return {"ok": False, "error": "Unknown option"}
    removed = await asyncio.to_thread(artwork.clear_cache, mode)
    with db() as conn:
        log_event(conn, "settings", f"Cleared {removed['count']} cached matchup pictures")
    return {"ok": True, "removed": removed, "stats": await asyncio.to_thread(artwork.cache_stats)}


@app.get("/out/{token}/art/{rest:path}")
async def out_art(token: str, rest: str):
    """Matchup pictures: fetched from game-thumbs once, then served from CoalTV's copy."""
    _check_token(token)
    parsed = artwork.parse_request(rest)
    if not parsed:
        raise HTTPException(404)
    with db() as conn:
        base = (get_settings(conn).get("gamethumbs_url") or "").strip()
    path = await asyncio.to_thread(artwork.fetch, base, *parsed)
    if not path:
        raise HTTPException(404)
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


# -------------------------------------------------------- connections ----

@app.get("/api/connections")
async def connections_status():
    return connections.snapshot()


@app.post("/api/connections/check")
async def connections_check():
    await connections.check_all()
    return connections.snapshot()


@app.post("/api/connections/test-alert")
async def connections_test_alert(request: Request):
    data = await request.json()
    url = (data.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "Enter an http:// or https:// address"}
    err = await connections.send_alert(url, "CoalTV test", "Connection warnings will show up here.")
    return {"ok": err is None, "error": err}


# ----------------------------------------------------- Xtream output ----
# CoalTV answers like an Xtream Codes server: any username, the output token as password.

XTREAM_EMPTY = ("get_vod_categories", "get_vod_streams", "get_series_categories", "get_series")
XTREAM_EMPTY_OBJ = ("get_vod_info", "get_series_info")


async def _xtream_params(request: Request) -> dict:
    params = dict(request.query_params)
    if request.method == "POST":
        try:
            form = await request.form()
            params.update({k: str(v) for k, v in form.items()})
        except Exception:
            pass
    return params


def _xtream_ok(username, password) -> bool:
    with db() as conn:
        return xtream_out.check_login(conn, username, password)


@app.api_route("/player_api.php", methods=["GET", "POST"])
async def xtream_api(request: Request):
    q = await _xtream_params(request)
    username, password, action = q.get("username"), q.get("password"), q.get("action")
    if not _xtream_ok(username, password):
        return JSONResponse({"user_info": {"auth": 0}})
    if not action:
        url = request.url
        port = url.port or (443 if url.scheme == "https" else 80)
        return xtream_out.account_info(username, password, url.hostname or "", port, url.scheme)
    if action in XTREAM_EMPTY:
        return []
    if action in XTREAM_EMPTY_OBJ:
        return {}
    if action == "get_live_streams":
        # Off the event loop: matchup logos may need a quick check that game-thumbs is up.
        def streams():
            with db() as conn:
                return xtream_out.live_streams(conn, q.get("category_id"), art_base(request, password))
        return await asyncio.to_thread(streams)
    with db() as conn:
        if action == "get_live_categories":
            return xtream_out.live_categories(conn)
        if action in ("get_short_epg", "get_simple_data_table"):
            tvg = xtream_out.channel_tvg_id(conn, q.get("stream_id"))
        else:
            return []
    await _ensure_built()
    try:
        limit = int(q.get("limit") or 0) or None
    except ValueError:
        limit = None
    return await asyncio.to_thread(xtream_out.short_epg, tvg, limit, action == "get_simple_data_table")


@app.get("/xmltv.php")
async def xtream_xmltv(request: Request, username: str = "", password: str = ""):
    if not _xtream_ok(username, password):
        raise HTTPException(401)
    await _ensure_built()
    path = await asyncio.to_thread(output.epg_file, art_base(request, password))
    return FileResponse(path, media_type="application/xml")


@app.get("/get.php")
async def xtream_get(request: Request, username: str = "", password: str = ""):
    if not _xtream_ok(username, password):
        raise HTTPException(401)
    await _ensure_built()
    epg = str(request.url_for("xtream_xmltv").include_query_params(username=username, password=password))
    return PlainTextResponse(output.playlist_text(epg, art_base(request, password)), media_type="audio/x-mpegurl")


@app.api_route("/live/{username}/{password}/{stream}", methods=["GET", "HEAD"])
async def xtream_live(request: Request, username: str, password: str, stream: str):
    if not _xtream_ok(username, password):
        raise HTTPException(401)
    sid, _, ext = stream.partition(".")
    try:
        cid = int(sid)
    except ValueError:
        raise HTTPException(404)
    with db() as conn:
        target = xtream_out.stream_target(conn, cid, ext or None)
    if not target:
        raise HTTPException(404)
    if request.method == "GET":
        connections.note_start(target["name"], target["label"], target["provider_name"])
        # Players hold the connection slot only once the stream plays, so check soon after.
        connections.check_soon(20)
    # Send the player straight to the provider; nothing is proxied.
    return RedirectResponse(target["url"], status_code=302)


@app.get("/health")
async def health():
    return {"ok": True, "version": config.VERSION}
