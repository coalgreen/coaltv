"""Building the merged playlist (M3U) and guide (XMLTV) files."""
import gzip
import os
import shutil
import sqlite3
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape, quoteattr

from . import config, dummy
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
    lines = []
    for r in rows:
        gt = group_title(fmt, r["label"], r["group_name"])
        lines.append(
            f'#EXTINF:-1 tvg-id="{tvg_id(r)}" tvg-name="{_attr(r["name"])}" tvg-logo="{_attr(r["logo"])}"'
            f' tvg-chno="{r["chno"]}" group-title="{_attr(gt)}",{r["name"]}'
        )
        lines.append(stream_url(r, r["stream_id"]))
    tmp = config.OUT_DIR / (PLAYLIST_BODY + ".tmp")
    tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    os.replace(tmp, config.OUT_DIR / PLAYLIST_BODY)
    return len(rows)


def playlist_text(epg_url: str) -> str:
    body_path = config.OUT_DIR / PLAYLIST_BODY
    body = body_path.read_text(encoding="utf-8") if body_path.exists() else ""
    return f'#EXTM3U url-tvg="{epg_url}" x-tvg-url="{epg_url}"\n' + body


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


def _copy_programmes(path, wanted: dict[str, list[str]], out, window_start, window_end, got: set[str]) -> int:
    """Streams one provider's XMLTV, writing matching programmes re-pointed at our channel ids."""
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
                        stop = _parse_xmltv_time(elem.get("stop")) or start
                        if start and stop and stop >= window_start and start <= window_end:
                            for tid in targets:
                                elem.set("channel", tid)
                                out.write(ET.tostring(elem, encoding="unicode").strip() + "\n")
                                got.add(tid)
                                count += 1
                    root.clear()
                elif elem.tag == "channel":
                    root.clear()
        except ET.ParseError:
            # A truncated or broken guide still gives us whatever came before the error.
            pass
    return count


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
    got: set[str] = set()
    real = dummies = 0
    with open(tmp, "w", encoding="utf-8") as out:
        out.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="coaltv">\n')
        for r in rows:
            out.write(f"<channel id={quoteattr(tvg_id(r))}><display-name>{escape(r['name'])}</display-name>")
            if r["logo"]:
                out.write(f"<icon src={quoteattr(r['logo'])}/>")
            out.write("</channel>\n")
        for pid, mapping in wanted.items():
            real += _copy_programmes(config.EPG_DIR / f"{pid}.xml", mapping, out, window_start, window_end, got)
        for r in rows:
            tid = tvg_id(r)
            if tid in got:
                continue
            event = dummy.parse_event(r["name"], rules, settings, now)
            for start, stop, title, desc in dummy.programmes_for(
                r["name"], event, settings, window_start, dummy_end, config.DISPLAY_TZ
            ):
                out.write(
                    f"<programme start={quoteattr(_xmltv_time(start))} stop={quoteattr(_xmltv_time(stop))}"
                    f" channel={quoteattr(tid)}><title>{escape(title)}</title><desc>{escape(desc)}</desc></programme>\n"
                )
                dummies += 1
        out.write("</tv>\n")
    os.replace(tmp, config.OUT_DIR / EPG_FILE)

    gz_tmp = config.OUT_DIR / (EPG_GZ + ".tmp")
    with open(config.OUT_DIR / EPG_FILE, "rb") as src, gzip.open(gz_tmp, "wb", compresslevel=6) as dst:
        shutil.copyfileobj(src, dst)
    os.replace(gz_tmp, config.OUT_DIR / EPG_GZ)

    with_real = len(got)
    return {
        "channels": len(rows),
        "with_guide": with_real,
        "dummy_channels": len(rows) - with_real,
        "programmes": real,
        "dummy_programmes": dummies,
    }
