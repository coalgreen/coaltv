"""CoalTV as an Xtream Codes server (live TV only).

Apps log in with any username and the output token as the password. Categories are CoalTV's
shown groups (labeled like the M3U), stream ids are CoalTV's own channel ids (unique across
providers), and epg_channel_id matches the merged XMLTV. A stream request gets a redirect to the
provider's own link, so nothing is proxied.
"""
import base64
import secrets
import logging
import sqlite3
import threading
import xml.etree.ElementTree as ET
from bisect import bisect_right
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import artwork, config, output
from .db import get_settings
from .xtream import stream_url

log = logging.getLogger(__name__)

USERNAME_HINT = "coaltv"
MAX_CONNECTIONS = "10"  # CoalTV doesn't limit connections; the providers do.


def check_login(conn: sqlite3.Connection, username: str | None, password: str | None) -> bool:
    """Any username works; the password is the output token."""
    if not username or not password:
        return False
    return secrets.compare_digest(str(password), get_settings(conn)["output_token"])


def _epoch(ts: str | None) -> str:
    try:
        return str(int(datetime.fromisoformat(ts).timestamp())) if ts else "0"
    except ValueError:
        return "0"


def account_info(username: str, password: str, host: str, port: int, scheme: str) -> dict:
    now = datetime.now(ZoneInfo(config.DISPLAY_TZ))
    return {
        "user_info": {
            "username": username,
            "password": password,
            "message": "CoalTV",
            "auth": 1,
            "status": "Active",
            "exp_date": None,
            "is_trial": "0",
            "active_cons": "0",
            "created_at": "0",
            "max_connections": MAX_CONNECTIONS,
            "allowed_output_formats": ["m3u8", "ts"],
        },
        "server_info": {
            "url": host,
            "port": str(port if scheme == "http" else 80),
            "https_port": str(port if scheme == "https" else 443),
            "server_protocol": scheme,
            "rtmp_port": "0",
            "timezone": config.DISPLAY_TZ,
            "timestamp_now": int(now.timestamp()),
            "time_now": now.strftime("%Y-%m-%d %H:%M:%S"),
            "process": True,
        },
    }


def _rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    # Same channels and order as the M3U.
    return output.output_channels(conn)


def live_categories(conn: sqlite3.Connection) -> list[dict]:
    fmt = get_settings(conn).get("group_title_format") or "{label} | {group}"
    seen: dict[int, dict] = {}
    for r in _rows(conn):
        if r["group_id"] not in seen:
            seen[r["group_id"]] = {
                "category_id": str(r["group_id"]),
                "category_name": output.group_title(fmt, r["label"], r["group_name"]),
                "parent_id": 0,
            }
    return list(seen.values())


def live_streams(conn: sqlite3.Connection, category_id: str | None = None, art_base: str = "") -> list[dict]:
    rules = conn.execute("SELECT * FROM dummy_rules ORDER BY position, id").fetchall()
    art = artwork.Artwork(get_settings(conn), rules)
    out = []
    for r in _rows(conn):
        if category_id and str(r["group_id"]) != str(category_id):
            continue
        out.append({
            "num": r["chno"],
            "name": r["name"],
            "stream_type": "live",
            "stream_id": r["id"],
            "stream_icon": artwork.fill(art.logo(r["name"], r["group_name"], r["logo"]) or "", art_base),
            "epg_channel_id": output.tvg_id(r),
            "added": _epoch(r["first_seen"]),
            "custom_sid": "",
            "tv_archive": 0,
            "direct_source": "",
            "tv_archive_duration": 0,
            "category_id": str(r["group_id"]),
            "category_ids": [r["group_id"]],
            "thumbnail": "",
        })
    return out


def stream_target(conn: sqlite3.Connection, channel_id: int, ext: str | None) -> dict | None:
    """The provider link a CoalTV stream id redirects to, with the channel and provider names."""
    r = conn.execute(
        "SELECT c.stream_id, c.name, p.name AS provider_name, p.label, p.base_url, p.username, p.password,"
        " p.stream_ext FROM channels c"
        " JOIN providers p ON p.id = c.provider_id WHERE c.id=? AND p.enabled=1 AND c.present=1",
        (channel_id,),
    ).fetchone()
    if r is None:
        return None
    r = dict(r)
    if ext in ("ts", "m3u8"):
        r["stream_ext"] = ext
    return {"url": stream_url(r, r["stream_id"]), "name": r["name"], "label": r["label"],
            "provider_name": r["provider_name"]}


def channel_tvg_id(conn: sqlite3.Connection, channel_id) -> str | None:
    try:
        cid = int(channel_id)
    except (TypeError, ValueError):
        return None
    r = conn.execute("SELECT provider_id, stream_id FROM channels WHERE id=?", (cid,)).fetchone()
    return output.tvg_id(r) if r else None


# ------------------------------------------------- per-channel guide ----
# get_short_epg / get_simple_data_table read the merged XMLTV that build_epg writes.
# It's indexed once per build (keyed on the file's mtime) and kept in memory.

_index_lock = threading.Lock()
_index: dict = {"mtime": None, "by_channel": {}}


def _guide_index() -> dict[str, list[tuple]]:
    path = config.OUT_DIR / output.EPG_FILE
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        return {}
    with _index_lock:
        if _index["mtime"] == mtime:
            return _index["by_channel"]
        by_channel: dict[str, list[tuple]] = {}
        try:
            _read_guide(path, by_channel)
        except (ET.ParseError, StopIteration) as exc:   # keep what was read before the bad spot
            log.warning("guide %s unreadable (%s): guide data for some channels is missing", path, exc)
        for progs in by_channel.values():
            progs.sort()
        _index.update(mtime=mtime, by_channel=by_channel)
        return by_channel


def _read_guide(path, by_channel: dict) -> None:
    context = ET.iterparse(path, events=("start", "end"))
    _, root = next(context)
    for event, elem in context:
        if event != "end" or elem.tag not in ("programme", "channel"):
            continue
        if elem.tag == "channel":
            root.clear()
            continue
        start = output._parse_xmltv_time(elem.get("start"))
        stop = output._parse_xmltv_time(elem.get("stop")) or start
        if start:
            by_channel.setdefault(elem.get("channel") or "", []).append(
                (int(start.timestamp()), int(stop.timestamp()),
                 elem.findtext("title") or "", elem.findtext("desc") or ""))
        root.clear()


def _b64(s: str) -> str:
    return base64.b64encode(s.encode("utf-8")).decode("ascii")


def short_epg(tvg: str | None, limit: int | None, everything: bool, now: datetime | None = None) -> dict:
    """Programmes for one channel: from the one on now onwards (or all of them for the table view)."""
    if not tvg:
        return {"epg_listings": []}
    progs = _guide_index().get(tvg, [])
    now_ts = int((now or datetime.now(timezone.utc)).timestamp())
    if not everything:
        # Start at the programme on now (the last one that started before now, if it hasn't ended).
        i = bisect_right(progs, (now_ts, float("inf")))
        if i and progs[i - 1][1] > now_ts:
            i -= 1
        progs = progs[i:]
        progs = progs[: limit or 4]
    tz = ZoneInfo(config.DISPLAY_TZ)
    fmt = "%Y-%m-%d %H:%M:%S"
    listings = []
    for n, (start, stop, title, desc) in enumerate(progs):
        listings.append({
            "id": str(n + 1),
            "epg_id": "1",
            "title": _b64(title),
            "lang": "",
            "start": datetime.fromtimestamp(start, tz).strftime(fmt),
            "end": datetime.fromtimestamp(stop, tz).strftime(fmt),
            "description": _b64(desc),
            "channel_id": tvg,
            "start_timestamp": str(start),
            "stop_timestamp": str(stop),
            "now_playing": 1 if start <= now_ts < stop else 0,
            "has_archive": 0,
        })
    return {"epg_listings": listings}
