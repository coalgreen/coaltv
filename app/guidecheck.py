"""Guide check: for one channel, what the provider's guide says next to what CoalTV sends, and why.

Reads the provider's raw guide (as last downloaded) and CoalTV's built guide; nothing is changed.
"""
import sqlite3
import threading
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from . import artwork, config, dummy, eventguide, output, schedule, xtream_out
from .db import get_settings
from .service import guide_status

BEFORE, AFTER = timedelta(hours=6), timedelta(hours=24)

# Provider guides can be large: keep the last read of each, keyed by file mtime, for the channels asked about.
_provider_cache: dict = {}
_lock = threading.Lock()


def search(conn: sqlite3.Connection, q: str, limit: int = 60) -> list[dict]:
    q = (q or "").strip()
    if not q:
        return []
    rows = conn.execute(
        "SELECT c.id, c.name, c.hidden, p.label, p.name AS provider_name, g.name AS group_name, g.enabled"
        " FROM channels c JOIN providers p ON p.id = c.provider_id"
        " LEFT JOIN groups g ON g.provider_id = c.provider_id AND g.category_id = c.category_id"
        " WHERE c.present = 1 AND c.name LIKE ? ORDER BY p.sort_order, p.id, c.name LIMIT ?",
        (f"%{q}%", limit)).fetchall()
    return [{"id": r["id"], "name": r["name"], "provider": r["label"] or r["provider_name"],
             "group": r["group_name"], "shown": bool(r["enabled"]) and not r["hidden"]} for r in rows]


def _provider_programmes(pid: int, epg_id: str) -> list[tuple]:
    """(start, stop, title, desc) of one channel in a provider's downloaded guide."""
    path = config.EPG_DIR / f"{pid}.xml"
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        return []
    key = (pid, epg_id.lower())
    with _lock:
        hit = _provider_cache.get(key)
        if hit and hit[0] == mtime:
            return hit[1]
    found = []
    with output._open_maybe_gzip(path) as fh:
        try:
            for _, el in ET.iterparse(fh):
                if el.tag == "programme":
                    if (el.get("channel") or "").lower() == key[1]:
                        found.append((output._parse_xmltv_time(el.get("start")),
                                      output._parse_xmltv_time(el.get("stop")),
                                      el.findtext("title") or "", el.findtext("desc") or ""))
                    el.clear()
                elif el.tag == "channel":
                    el.clear()
        except ET.ParseError:
            pass
    with _lock:
        if len(_provider_cache) > 50:
            _provider_cache.clear()
        _provider_cache[key] = (mtime, found)
    return found


def _iso(t: datetime | None) -> str | None:
    return t.astimezone(timezone.utc).isoformat() if t else None


def check(conn: sqlite3.Connection, channel_id: int, now: datetime | None = None) -> dict | None:
    now = now or datetime.now(timezone.utc)
    r = conn.execute(
        "SELECT c.*, p.label, p.name AS provider_name, p.last_epg_refresh, p.last_epg_error,"
        " g.name AS group_name, g.enabled AS group_on"
        " FROM channels c JOIN providers p ON p.id = c.provider_id"
        " LEFT JOIN groups g ON g.provider_id = c.provider_id AND g.category_id = c.category_id"
        " WHERE c.id = ?", (channel_id,)).fetchone()
    if r is None:
        return None
    settings = get_settings(conn)
    rules = conn.execute("SELECT * FROM dummy_rules ORDER BY position, id").fetchall()
    placeholders = output.placeholder_set(settings.get("epg_placeholder_titles", ""))
    lo, hi = now - BEFORE, now + AFTER
    tid = output.tvg_id(r)

    # The provider's side, every entry in the window, flagged the way the guide build judges it.
    provider = []
    raw = []
    has_real = has_any = False
    if r["epg_channel_id"]:
        raw = _provider_programmes(r["provider_id"], r["epg_channel_id"])
        for start, stop, title, _desc in sorted(raw, key=lambda p: p[0] or now):
            if not start or (stop or start) < lo or start > hi:
                continue
            flags = []
            norm = output._norm_title(title)
            if not title.strip():
                flags.append("blank title")
            elif norm in placeholders:
                flags.append("placeholder")
            if not stop:
                flags.append("no end time")
            elif stop <= start:
                flags.append("ends before it starts")
            drawable = bool(stop and stop > start)
            has_any = has_any or drawable
            has_real = has_real or (drawable and title.strip() and norm not in placeholders)
            provider.append({"start": _iso(start), "stop": _iso(stop), "title": title, "flags": flags})
    provider_keys = {(p["start"], p["stop"]) for p in provider}

    # CoalTV's side, from the guide it serves right now.
    built = xtream_out._guide_index().get(tid, [])
    coaltv = []
    for start, stop, title, _desc in built:
        s = datetime.fromtimestamp(start, timezone.utc)
        e = datetime.fromtimestamp(stop, timezone.utc)
        if e < lo or s > hi:
            continue
        coaltv.append({"start": _iso(s), "stop": _iso(e), "title": title,
                       "source": "provider" if (_iso(s), _iso(e)) in provider_keys else "coaltv"})

    # The event in the name, and ESPN.
    event = dummy.parse_event(r["name"], rules, settings, now)
    ev = espn = None
    espn_note = None
    leagues = artwork.parse_leagues(settings.get("gamethumbs_leagues") or artwork.DEFAULT_LEAGUES)
    use_espn = settings.get("espn_status", "1") == "1"
    game_plan = None
    if event:
        ev = {"title": event.title, "start": _iso(event.start), "rule": event.rule, "dated": event.dated}
        teams = artwork.split_teams(event.title)
        league = artwork.find_league(leagues, r["name"], r["group_name"] or "")
        game_plan = eventguide.plan(event, r["name"], r["group_name"] or "", raw, settings, leagues, placeholders,
                                    now, use_espn, config.DISPLAY_TZ)
        if game_plan.game:
            g = game_plan.game
            espn = {"name": g.name, "start": _iso(g.start), "status": g.detail, "state": g.state}
        else:
            espn_note = "No ESPN match: " + game_plan.espn_reason
            if game_plan.espn_reason.startswith("no ") and " game between" in game_plan.espn_reason:
                that_day = (schedule.games_on(league, event.start) if event.dated else
                            schedule.games_on(league, now - timedelta(days=1), days=8)) or []
                ev["teams"] = list(teams)
                espn_games_that_day = that_day
                espn_note += (f" (looked for {teams[0]!r} and {teams[1]!r})")
                ev["espn_games_that_day"] = espn_games_that_day[:40]
        # Mark which provider entry was used as the game's source.
        used = game_plan.entry
        for p in provider:
            if used and p["start"] == _iso(used[0]) and p["title"] == used[2]:
                p["flags"].append("used for this game")

    # Where the guide comes from, in words (the same rules as the guide build).
    names = {"espn": "ESPN", "provider": "the provider's guide entry", "name": "the channel name"}
    if game_plan:
        verdict = (f"Game channel: CoalTV builds the guide around the game. Title from "
                   f"{names[game_plan.title_from]}; times from {names[game_plan.timing_from]}"
                   + ("" if game_plan.timing_from != "name" else " (plus up to 12 hours)")
                   + (f"; description from {' and '.join(names[d] for d in game_plan.desc_from)}"
                      if game_plan.desc_from else "")
                   + ". The provider's other entries on this channel (placeholders, \"Signing Off\") aren't used.")
    elif not r["epg_channel_id"]:
        verdict = "The provider gives this channel no guide, so CoalTV builds it from the channel name."
    elif not provider:
        verdict = ("The provider's guide has nothing for this channel in this time range, so CoalTV fills it in "
                   "from the channel name.")
    elif has_real:
        verdict = ("The provider's guide is used. CoalTV only fills the empty time before, between and after "
                   "its entries.")
    elif not has_any:
        verdict = ("The provider's entries can't be shown by apps (no end time), so CoalTV builds the guide "
                   "from the channel name.")
    elif event:
        verdict = ('The provider only has placeholder entries (like "No Event") and the name has a game, so '
                   "CoalTV uses the game from the name.")
    else:
        verdict = ("The provider only has placeholder entries and the name has no game, so the provider's "
                   "entries are used, with CoalTV filling any empty time.")

    shown = bool(r["group_on"]) and not r["hidden"] and r["present"]
    return {
        "id": r["id"], "name": r["name"], "provider_name": r["label"] or r["provider_name"], "group": r["group_name"],
        "shown": shown, "guide_id": tid, "provider_guide_id": r["epg_channel_id"] or None,
        "provider_guide_downloaded": r["last_epg_refresh"],
        "provider_id": r["provider_id"],
        "guide_status": guide_status(r, float(settings.get("epg_hours") or 12), now) if r["epg_channel_id"] else None,
        "provider": provider, "coaltv": coaltv, "event": ev, "espn": espn, "espn_note": espn_note,
        "verdict": verdict if shown else verdict + " (This channel is hidden, so it isn't in the guide.)",
        "now": _iso(now), "tz": config.DISPLAY_TZ,
    }
