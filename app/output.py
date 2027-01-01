"""Building the merged playlist (M3U) and guide (XMLTV) files."""
import dataclasses
import gzip
import hashlib
import os
import time
import re
import shutil
import sqlite3
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.sax.saxutils import escape as _escape, quoteattr as _quoteattr

# Characters XML 1.0 doesn't allow at all, even escaped (control characters, lone surrogates, U+FFFE/FFFF).
# One of them in a channel name, a provider's text or ESPN's would make the whole guide unreadable.
_NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def escape(text) -> str:
    return _escape(_NOT_XML.sub("", str(text or "")))


def quoteattr(text) -> str:
    return _quoteattr(_NOT_XML.sub("", str(text or "")))

from . import artwork, config, dummy, eventguide, schedule
from .db import get_settings
from .xtream import stream_url

PLAYLIST_BODY = "playlist_body.m3u"
EPG_FILE = "epg.xml"
EPG_GZ = "epg.xml.gz"

OUTPUT_SQL = """
SELECT c.id, c.provider_id, c.stream_id, c.name, c.logo, c.epg_channel_id, c.chno, c.first_seen,
       g.id AS group_id, g.name AS group_name, p.label, p.name AS provider_name,
       p.base_url, p.username, p.password, p.stream_ext
FROM channels c
JOIN providers p ON p.id = c.provider_id
JOIN groups g ON g.provider_id = c.provider_id AND g.category_id = c.category_id
WHERE p.enabled = 1 AND g.enabled = 1 AND g.present = 1 AND c.present = 1 AND c.hidden = 0
ORDER BY p.sort_order, p.id, g.position, c.position
"""


def tvg_id(row) -> str:
    return f"p{row['provider_id']}.{row['stream_id']}"


def output_channels(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(OUTPUT_SQL).fetchall()


def _attr(value: str) -> str:
    return (value or "").replace('"', "'").replace("\n", " ").strip()


def group_title(fmt: str, label: str, group: str) -> str:
    if not label:
        return group
    try:
        return fmt.format(label=label, group=group)
    except (KeyError, IndexError, ValueError):
        return f"{label} | {group}"


def build_playlist(conn: sqlite3.Connection) -> int:
    settings = get_settings(conn)
    fmt = settings.get("group_title_format") or "{label} | {group}"
    rows = output_channels(conn)
    rules = conn.execute("SELECT * FROM dummy_rules ORDER BY position, id").fetchall()
    art = artwork.Artwork(settings, rules)
    lines = []
    for r in rows:
        gt = group_title(fmt, r["label"], r["group_name"])
        logo = art.logo(r["name"], r["group_name"], r["logo"])
        lines.append(
            f'#EXTINF:-1 tvg-id="{tvg_id(r)}" tvg-name="{_attr(r["name"])}" tvg-logo="{_attr(logo)}"'
            f' tvg-chno="{r["chno"]}" group-title="{_attr(gt)}",{r["name"]}'
        )
        lines.append(stream_url(r, r["stream_id"]))
    tmp = config.OUT_DIR / (PLAYLIST_BODY + ".tmp")
    tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    os.replace(tmp, config.OUT_DIR / PLAYLIST_BODY)
    return len(rows)


def playlist_text(epg_url: str, art_base: str | None = None) -> str:
    body_path = config.OUT_DIR / PLAYLIST_BODY
    body = body_path.read_text(encoding="utf-8") if body_path.exists() else ""
    if art_base:
        body = artwork.fill(body, art_base)
    return f'#EXTM3U url-tvg="{epg_url}" x-tvg-url="{epg_url}"\n' + body


ART_MARKER = "epg.art"      # present when the built guide has matchup pictures in it
VARIANTS = "variants"       # the guide with the picture address filled in, one per address apps use


def epg_file(art_base: str | None, gz: bool = False) -> Path:
    """The guide to serve: the built file, or (when it has matchup pictures) a copy with CoalTV's address in
    them, made once per build for each address apps reach CoalTV by (LAN, Tailscale, a hostname...)."""
    built = config.OUT_DIR / (EPG_GZ if gz else EPG_FILE)
    if not art_base or not (config.OUT_DIR / ART_MARKER).exists():
        return built
    key = hashlib.sha1(art_base.encode()).hexdigest()[:12]
    vdir = config.OUT_DIR / VARIANTS
    xml = vdir / f"{key}.xml"
    target = vdir / f"{key}.xml.gz" if gz else xml
    source_mtime = (config.OUT_DIR / EPG_FILE).stat().st_mtime
    if target.exists() and target.stat().st_mtime >= source_mtime:
        return target
    vdir.mkdir(parents=True, exist_ok=True)
    unique = f".{os.getpid()}.{time.monotonic_ns()}.tmp"
    if not (xml.exists() and xml.stat().st_mtime >= source_mtime):
        tmp = xml.with_name(xml.name + unique)
        with open(config.OUT_DIR / EPG_FILE, encoding="utf-8") as src, open(tmp, "w", encoding="utf-8") as dst:
            for line in src:
                dst.write(artwork.fill(line, art_base))
        os.replace(tmp, xml)
    if gz:
        tmp = target.with_name(target.name + unique)
        with open(xml, "rb") as src, gzip.open(tmp, "wb", compresslevel=6) as dst:
            shutil.copyfileobj(src, dst)
        os.replace(tmp, target)
    return target


# ---------------------------------------------------------------- EPG ----

def _xmltv_time(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S +0000")


def _parse_xmltv_time(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        if len(value) >= 20 and value[14] == " ":
            return datetime.strptime(value[:20], "%Y%m%d%H%M%S %z")
        return datetime.strptime(value[:14], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _open_maybe_gzip(path):
    with open(path, "rb") as fh:
        magic = fh.read(2)
    return gzip.open(path, "rb") if magic == b"\x1f\x8b" else open(path, "rb")


def placeholder_set(text: str) -> set[str]:
    return {_norm_title(t) for t in (text or "").split(",") if t.strip()}


def _norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def _copy_programmes(path, wanted: dict[str, list[str]], out, window_start, window_end, got: set[str],
                     placeholders: set[str] = frozenset(), real: set[str] | None = None,
                     spans: dict[str, list] | None = None) -> int:
    """Streams one provider's XMLTV, writing matching programmes re-pointed at our channel ids.

    Each line written is "<our channel id>\t<programme xml>", with start/stop rewritten in the standard
    format. Programmes without a usable time span are skipped. Channels get added to `got`, and to `real`
    when at least one programme has a title that isn't blank or a placeholder like "No Event".
    """
    if not wanted or not path.exists():
        return 0
    lowered = {k.lower(): v for k, v in wanted.items()}
    count = 0
    with _open_maybe_gzip(path) as fh:
        try:
            context = ET.iterparse(fh, events=("start", "end"))
            _, root = next(context)
            for event, elem in context:
                if event != "end":
                    continue
                if elem.tag == "programme":
                    ch = elem.get("channel") or ""
                    targets = wanted.get(ch) or lowered.get(ch.lower())
                    if targets:
                        start = _parse_xmltv_time(elem.get("start"))
                        stop = _parse_xmltv_time(elem.get("stop"))
                        # No end time, or an end before the start: nothing an app can draw.
                        if start and stop and stop > start and stop >= window_start and start <= window_end:
                            title = _norm_title(elem.findtext("title") or "")
                            is_real = bool(title) and title not in placeholders
                            elem.set("start", _xmltv_time(start))
                            elem.set("stop", _xmltv_time(stop))
                            for tid in targets:
                                elem.set("channel", tid)
                                xml = ET.tostring(elem, encoding="unicode").strip().replace("\n", " ")
                                out.write(f"{tid}\t{xml}\n")
                                got.add(tid)
                                if is_real and real is not None:
                                    real.add(tid)
                                if spans is not None:
                                    span = spans.setdefault(tid, [start, stop])
                                    span[0], span[1] = min(span[0], start), max(span[1], stop)
                                count += 1
                    root.clear()
                elif elem.tag == "channel":
                    root.clear()
        except ET.ParseError:
            # A truncated or broken guide still gives us whatever came before the error.
            pass
    return count


_START = re.compile(r'\sstart="([^"]+)"')
_STOP = re.compile(r'\sstop="([^"]+)"')


def _gaps(intervals, window_start, until, now, min_gap) -> list[tuple[datetime, datetime]]:
    """Stretches up to `until` that the provider's programmes leave empty. Before its first programme
    only counts when nothing is on now (a guide that starts in the future)."""
    gaps = []
    cursor = window_start
    for start, stop in sorted(i for i in intervals if i[0] and i[1]):
        if start >= until:
            break
        if start - cursor > min_gap and (cursor > window_start or start - now > min_gap):
            gaps.append((cursor, start))
        cursor = max(cursor, stop)
    if until - cursor > min_gap:
        gaps.append((cursor, until))
    return gaps


def build_epg(conn: sqlite3.Connection, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    settings = get_settings(conn)
    rows = output_channels(conn)
    rules = conn.execute("SELECT * FROM dummy_rules ORDER BY position, id").fetchall()

    hour = now.replace(minute=0, second=0, microsecond=0)
    window_start = hour - timedelta(hours=int(settings.get("epg_past_hours") or 12))
    window_end = now + timedelta(days=int(settings.get("epg_future_days") or 7))
    dummy_end = hour + timedelta(days=int(settings.get("dummy_days") or 2))

    wanted: dict[int, dict[str, list[str]]] = {}
    for r in rows:
        if r["epg_channel_id"]:
            wanted.setdefault(r["provider_id"], {}).setdefault(r["epg_channel_id"], []).append(tvg_id(r))

    tmp = config.OUT_DIR / (EPG_FILE + ".tmp")
    staged = config.OUT_DIR / (EPG_FILE + ".programmes.tmp")
    placeholders = placeholder_set(settings.get("epg_placeholder_titles", ""))
    art = artwork.Artwork(settings, rules)
    leagues = artwork.parse_leagues(settings.get("gamethumbs_leagues") or artwork.DEFAULT_LEAGUES)
    use_espn = settings.get("espn_status", "1") == "1"
    live_games = 0
    events: dict[str, dummy.Event | None] = {tvg_id(r): dummy.parse_event(r["name"], rules, settings, now)
                                             for r in rows}
    got: set[str] = set()
    has_real: set[str] = set()
    spans: dict[str, list] = {}       # first start / last stop of each channel's provider guide
    with open(staged, "w", encoding="utf-8") as stage:
        for pid, mapping in wanted.items():
            _copy_programmes(config.EPG_DIR / f"{pid}.xml", mapping, stage, window_start, window_end, got,
                             placeholders, has_real, spans)

    # Channels with a game and time in the name are built by CoalTV around the game (eventguide.py), using the
    # provider's entries only as a source for the title, description and times. Every other channel keeps the
    # provider's guide, with CoalTV filling only the empty time around it.
    keep: set[str] = {tvg_id(r) for r in rows if tvg_id(r) in got and events[tvg_id(r)] is None}
    replaced = sum(1 for r in rows if tvg_id(r) in got and events[tvg_id(r)] is not None)
    event_sources = {"espn": 0, "provider": 0, "name": 0}
    games: list[dict] = []            # every game channel and what was decided, for the Games page

    real = dummies = gap_filled = 0
    used_art = False
    with open(tmp, "w", encoding="utf-8") as out:
        out.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="coaltv">\n')
        for r in rows:
            out.write(f"<channel id={quoteattr(tvg_id(r))}><display-name>{escape(r['name'])}</display-name>")
            logo = art.logo(r["name"], r["group_name"], r["logo"], now=now)
            used_art = used_art or bool(logo and logo.startswith(artwork.ART_PLACEHOLDER))
            if logo:
                out.write(f"<icon src={quoteattr(logo)}/>")
            out.write("</channel>\n")
        intervals: dict[str, list[tuple[datetime, datetime]]] = {}
        provider_entries: dict[str, list[tuple]] = {}     # event channels: the provider's entries, as a source
        with open(staged, encoding="utf-8") as stage:
            for line in stage:
                tid, _, xml = line.partition("\t")
                if events.get(tid) is not None:
                    try:
                        el = ET.fromstring(xml)
                    except ET.ParseError:
                        continue
                    provider_entries.setdefault(tid, []).append(
                        (_parse_xmltv_time(el.get("start")), _parse_xmltv_time(el.get("stop")),
                         el.findtext("title") or "", el.findtext("desc") or ""))
                    continue
                if tid in keep:
                    out.write(xml)
                    real += 1
                    head = xml[:xml.find(">")]
                    s, e = _START.search(head), _STOP.search(head)
                    if s and e:
                        intervals.setdefault(tid, []).append(
                            (_parse_xmltv_time(s.group(1)), _parse_xmltv_time(e.group(1))))
        min_gap = timedelta(minutes=15)
        for r in rows:
            tid = tvg_id(r)
            if tid in keep:
                # The provider's guide often covers only part of the window (it stops after tonight, starts
                # tomorrow, or has holes): fill around and between its programmes so nothing shows blank.
                gaps = _gaps(intervals.get(tid, []), window_start, dummy_end, now, min_gap)
            else:
                gaps = [(window_start, dummy_end)]
            if not gaps:
                continue
            event = events.get(tid)
            pic = art.for_event(event.title, r["name"], r["group_name"]) if event else None
            icon = f"<icon src={quoteattr(pic['thumb'])}/>" if pic else ""
            used_art = used_art or bool(pic)
            end = None
            final = False
            off = ""
            until = None
            game = None
            then_ended = False
            desc = None
            if event:
                p = eventguide.plan(event, r["name"], r["group_name"], provider_entries.get(tid), settings, leagues,
                                    placeholders, now, use_espn, config.DISPLAY_TZ)
                event = dataclasses.replace(event, title=p.title, start=p.start)
                end, final, desc, until = p.end, p.final, p.desc, p.until
                event_sources[p.title_from] += 1
                game = p.game
                then_ended = p.timing_from != "name"         # ESPN or the provider says when it should be over
                off = game.off if game else ""
                games.append({
                    "channel_id": r["id"], "channel": r["name"], "group": r["group_name"], "provider": r["label"],
                    "title": p.title, "start": p.start.isoformat(), "end": p.end.isoformat(), "final": p.final,
                    "state": game.state if game else None, "detail": game.detail if game else "",
                    "title_from": p.title_from, "timing_from": p.timing_from, "league": p.league,
                    "espn_reason": p.espn_reason, "off": off,
                    "thumb": pic["thumb"] if pic else None,
                })
                if game and (game.state == "in" or (game.state == "pre" and p.start - now < timedelta(hours=1))):
                    live_games += 1
            blocks = dummy.programmes_for(r["name"], event, settings, window_start, dummy_end, config.DISPLAY_TZ,
                                          end=end, final=final, desc=desc, off=off, until=until, then_ended=then_ended)
            filled = 0
            for start, stop, title, desc in blocks:
                for gap_start, gap_end in gaps:
                    s, e = max(start, gap_start), min(stop, gap_end)
                    if e - s < timedelta(minutes=5):
                        continue
                    out.write(
                        f"<programme start={quoteattr(_xmltv_time(s))} stop={quoteattr(_xmltv_time(e))}"
                        f" channel={quoteattr(tid)}><title>{escape(title)}</title><desc>{escape(desc)}</desc>{icon}</programme>\n"
                    )
                    dummies += 1
                    filled += 1
            if tid in keep and filled:
                gap_filled += 1
        out.write("</tv>\n")
    os.replace(tmp, config.OUT_DIR / EPG_FILE)
    staged.unlink(missing_ok=True)

    gz_tmp = config.OUT_DIR / (EPG_GZ + ".tmp")
    with open(config.OUT_DIR / EPG_FILE, "rb") as src, gzip.open(gz_tmp, "wb", compresslevel=6) as dst:
        shutil.copyfileobj(src, dst)
    os.replace(gz_tmp, config.OUT_DIR / EPG_GZ)

    # Copies with the picture address filled in are made again on request from this build.
    shutil.rmtree(config.OUT_DIR / VARIANTS, ignore_errors=True)
    marker = config.OUT_DIR / ART_MARKER
    if used_art:
        marker.touch()
        artwork.prune_cache()
    else:
        marker.unlink(missing_ok=True)

    with_real = len(keep)
    return {
        "channels": len(rows),
        "with_guide": with_real,
        "dummy_channels": len(rows) - with_real,
        "placeholder_replaced": replaced,
        "event_titles": event_sources,
        "games": sorted(games, key=lambda g: g["start"]),
        "gaps_filled": gap_filled,
        "live_games": live_games,
        "programmes": real,
        "dummy_programmes": dummies,
    }
