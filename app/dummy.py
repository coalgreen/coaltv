"""Dummy EPG: reads an event title and start time out of a channel name.

A rule is a regular expression with named groups. Recognised names:
  title, month, monthname, day, year, hour, minute, ampm, tz
Only hour is required; without a date the event is assumed to be today
(or tomorrow, if today's time has already long passed).
"""
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}

TZ_ALIASES = {
    "ET": "America/New_York", "EST": "America/New_York", "EDT": "America/New_York",
    "CT": "America/Chicago", "CST": "America/Chicago", "CDT": "America/Chicago",
    "MT": "America/Denver", "MST": "America/Denver", "MDT": "America/Denver",
    "PT": "America/Los_Angeles", "PST": "America/Los_Angeles", "PDT": "America/Los_Angeles",
    "UK": "Europe/London", "BST": "Europe/London", "GMT": "UTC", "UTC": "UTC",
    "CET": "Europe/Berlin", "CEST": "Europe/Berlin",
}

STRIP_CHARS = " -|:@([,."


@dataclass
class Event:
    title: str
    start: datetime  # timezone-aware
    rule: str


def _zone(name: str | None, fallback: str) -> ZoneInfo:
    key = TZ_ALIASES.get((name or "").upper(), None)
    try:
        return ZoneInfo(key or fallback)
    except Exception:
        return ZoneInfo("UTC")


def _clean_title(raw: str, cleanup: str) -> str:
    title = (raw or "").strip(STRIP_CHARS).strip()
    if cleanup:
        try:
            title = re.sub(cleanup, "", title, flags=re.IGNORECASE).strip(STRIP_CHARS).strip()
        except re.error:
            pass
    return title


def _hour24(hour: int, ampm: str | None) -> int | None:
    if ampm:
        if not 1 <= hour <= 12:
            return None
        pm = ampm.strip().lower().startswith("p")
        return (hour % 12) + (12 if pm else 0)
    return hour if 0 <= hour <= 23 else None


def _pick_year(month: int, day: int, now_local: datetime) -> int | None:
    """Pick the year that puts month/day closest to today."""
    best = None
    for year in (now_local.year - 1, now_local.year, now_local.year + 1):
        try:
            d = date(year, month, day)
        except ValueError:
            continue
        diff = abs((d - now_local.date()).days)
        if best is None or diff < best[0]:
            best = (diff, year)
    return best[1] if best else None


def parse_event(name: str, rules, settings: dict, now: datetime | None = None) -> Event | None:
    now = now or datetime.now(timezone.utc)
    source_tz = settings.get("dummy_source_tz") or "America/New_York"
    cleanup = settings.get("dummy_title_cleanup") or ""
    duration = timedelta(minutes=int(settings.get("dummy_duration_min") or 180))

    for rule in rules:
        if not rule["enabled"]:
            continue
        try:
            m = re.search(rule["pattern"], name, flags=re.IGNORECASE)
        except re.error:
            continue
        if not m:
            continue
        g = {k: v for k, v in m.groupdict().items() if v is not None}
        if "hour" not in g:
            continue
        hour = _hour24(int(g["hour"]), g.get("ampm"))
        minute = int(g.get("minute") or 0)
        if hour is None or not 0 <= minute <= 59:
            continue
        tz = _zone(g.get("tz"), source_tz)
        now_local = now.astimezone(tz)

        month = None
        if "month" in g:
            month = int(g["month"])
        elif "monthname" in g:
            month = MONTHS.get(g["monthname"][:3].lower())
        try:
            if month and "day" in g:
                day = int(g["day"])
                if "year" in g:
                    year = int(g["year"])
                    year = year + 2000 if year < 100 else year
                else:
                    year = _pick_year(month, day, now_local)
                    if year is None:
                        continue
                start = datetime(year, month, day, hour, minute, tzinfo=tz)
            else:
                start = datetime(now_local.year, now_local.month, now_local.day, hour, minute, tzinfo=tz)
                if start + duration < now:
                    start += timedelta(days=1)
        except ValueError:
            continue

        title = g.get("title", "")
        if not title.strip(STRIP_CHARS):
            # Title may follow the time instead (e.g. "8PM ET - Lakers vs Celtics").
            title = name[m.end():]
        title = _clean_title(title, cleanup) or _clean_title(name, cleanup) or name
        return Event(title=title, start=start, rule=rule["name"] or f"rule {rule['id']}")
    return None


def fmt_local(dt: datetime, display_tz: str) -> str:
    try:
        local = dt.astimezone(ZoneInfo(display_tz))
    except Exception:
        local = dt
    return local.strftime("%a %b %-d, %-I:%M %p %Z")


def programmes_for(channel_name: str, event: Event | None, settings: dict, window_start: datetime,
                   window_end: datetime, display_tz: str) -> list[tuple[datetime, datetime, str, str]]:
    """Returns (start, stop, title, description) blocks covering the window."""
    out = []
    if event is not None:
        duration = timedelta(minutes=int(settings.get("dummy_duration_min") or 180))
        start, end = event.start, event.start + duration
        when = fmt_local(start, display_tz)
        if start > window_start:
            out.append((window_start, min(start, window_end), f"Upcoming: {event.title}", f"Starts {when}"))
        if start < window_end and end > window_start:
            out.append((max(start, window_start), min(end, window_end), event.title, f"{channel_name} - {when}"))
        if end < window_end:
            out.append((max(end, window_start), window_end, f"Ended: {event.title}", f"Started {when}"))
        return out

    if settings.get("dummy_fallback", "1") != "1":
        return out
    block = timedelta(minutes=max(15, int(settings.get("dummy_fallback_block_min") or 120)))
    title = _clean_title(channel_name, "") or channel_name
    cursor = window_start.replace(minute=0, second=0, microsecond=0)
    while cursor < window_end:
        out.append((cursor, cursor + block, title, channel_name))
        cursor += block
    return out
