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

# "Lions at Vikings", "Chiefs @ Bills", "Man Utd v Chelsea": the part of a name that is the event.
MATCHUP = re.compile(r"\s(?:vs?\.?|at|@)\s", re.IGNORECASE)
# Stream-quality words that say nothing about the event ("... 7PM ET HD").
QUALITY = re.compile(r"\b(?:f?hd|uhd|sd|[48]k|hevc|h\.?26[45]|\d{3,4}[pi]|\d{2}\s?fps|backup|raw)\b", re.IGNORECASE)
# Country prefixes on channel names: "US: ", "UK| ", "|AR| ", "[DE] ", "USA: ". Any two letters, or a known
# three-letter country code, so league names like "NFL |" or "PPV:" stay.
COUNTRY_PREFIX = re.compile(r"^\s*[\[(|]?\s*(?P<code>[A-Za-z]{2,3})\s*[\])|:]\s*")
COUNTRY3 = {"usa", "gbr", "can", "mex", "bra", "arg", "col", "esp", "por", "fra", "ger", "deu", "ita", "nld",
            "bel", "swe", "nor", "den", "pol", "tur", "rus", "ind", "pak", "aus", "ksa", "uae", "irl", "phi"}


def strip_country(name: str) -> str:
    m = COUNTRY_PREFIX.match(name or "")
    if m and (len(m.group("code")) == 2 or m.group("code").lower() in COUNTRY3):
        return name[m.end():]
    return name or ""


@dataclass
class Event:
    title: str
    start: datetime  # timezone-aware
    rule: str
    dated: bool = True   # False when the name has only a time: the day is a guess (today or tomorrow)


def _zone(name: str | None, fallback: str) -> ZoneInfo:
    key = TZ_ALIASES.get((name or "").upper(), None)
    try:
        return ZoneInfo(key or fallback)
    except Exception:
        return ZoneInfo("UTC")


_LEADING_TAGS = re.compile(r"^(?:\s*[\[(][^\])]{1,12}[\])])+\s*")   # "[4K] ", "(FHD) ", "[ENG][HD] "


def _clean_title(raw: str, cleanup: str) -> str:
    title = (raw or "").strip(STRIP_CHARS).strip()
    if cleanup:
        try:
            title = re.sub(cleanup, "", title, flags=re.IGNORECASE)
        except re.error:
            pass
    cleaned = _LEADING_TAGS.sub("", title.strip()).strip(STRIP_CHARS).strip()
    return cleaned or title.strip(STRIP_CHARS).strip()


def _after_time(rest: str, cleanup: str) -> str:
    """Text that follows the time, if it says anything about the event."""
    rest = _clean_title(rest, cleanup)
    meaningful = QUALITY.sub(" ", rest).strip(STRIP_CHARS + ")]").strip()
    return rest if re.search(r"[^\W\d_]{2,}", meaningful) else ""


# A weekday right before the time: "SAT 4:30pm", "Sunday, 1:00 PM", "Thu - 8:15pm".
_WEEKDAY_BEFORE = re.compile(r"\b(mon|tue|wed|thu|fri|sat|sun)(?:day|s|sday|nesday|rsday|r|urday)?\.?\s*[,\-]?\s*$",
                             re.IGNORECASE)
_WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
# A bare channel label left in front of a matchup: "NFL | 02", "NCAAF 03", "NBA-7".
_LABEL = re.compile(r"[A-Za-z]{2,8}\s*[|:\-]?\s*\d{1,3}")


def _weekday_date(prefix: str, now_local: datetime):
    """The date of the weekday written just before the time, nearest to today (2 days back to 4 ahead)."""
    m = _WEEKDAY_BEFORE.search(prefix[-16:])
    if not m:
        return None
    ahead = (_WEEKDAYS[m.group(1).lower()] - now_local.weekday()) % 7
    if ahead >= 5:
        ahead -= 7
    return (now_local + timedelta(days=ahead)).date()


def _combine(before: str, after: str) -> str:
    """Title from the text before and after the time. The side that reads like a matchup goes first:
    "NFL | 4k - SNF 8:20pm Lions at Vikings" -> "Lions at Vikings (NFL | 4k - SNF)"."""
    if not after:
        return before
    if not before:
        return after
    if MATCHUP.search(f" {after} ") and not MATCHUP.search(f" {before} "):
        return f"{after} ({before})"
    return f"{before} ({after})"


def base_name(channel_name: str, cleanup: str = "") -> str:
    """The channel's own name without the event: "NFL Game Pass 01: Bengals vs. Colts @ 26 Dec 4:30 PM ET"
    -> "NFL Game Pass 01" (the part the title cleanup would remove), else "No event scheduled"."""
    name = strip_country(channel_name or "")
    if cleanup:
        try:
            m = re.match(cleanup, name, flags=re.IGNORECASE)
        except re.error:
            m = None
        if m and m.end():
            base = name[:m.end()].strip(STRIP_CHARS).strip()
            if base:
                return base
    return "No event scheduled"


def fallback_title(channel_name: str, cleanup: str = "") -> str:
    """Guide title for a channel with no guide data and no time in its name: the name without
    country prefixes like "US: " (and whatever the title cleanup removes)."""
    trimmed = strip_country(channel_name)
    return _clean_title(trimmed, cleanup) or _clean_title(channel_name, "") or channel_name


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


_MON = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b"
_DAYMON = rf"(?:\d{{1,2}}(?:st|nd|rd|th)?\s+{_MON}|{_MON}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?\b)(?:,?\s+\d{{4}}\b)?"
_CLOCK = r"\d{1,2}(?::\d{2}\s*(?:[ap]\.?m\b\.?)?|\s*[ap]\.?m\b\.?)(?:\s*[A-Z]{2,4}T?\b)?"
# Less common ways of writing a date, rewritten to the form the rules know.
_SPELLINGS = [
    (re.compile(rf"(?<!\d)(\d{{1,2}})[-./]({_MON})(?:[-./](\d{{4}}))?", re.I),                   # 1-Jan-2027 -> 1 Jan 2027
     lambda m: f"{m.group(1)} {m.group(2)}" + (f" {m.group(3)}" if m.group(3) else "")),
    (re.compile(rf"({_DAYMON})\s+at\s+(?=\d)", re.I), r"\1 "),                                     # 1 Jan at 11:00
    (re.compile(r"(?<![\d.])(\d{1,2}\.\d{1,2})\.(?=\s+\d{1,2}:)"), r"\1"),                        # 1.1. 11:00
    (re.compile(rf"(?<![\d:])({_CLOCK})[\s,|\-(]+({_DAYMON})\)?\s*$", re.I), r"\2 \1"),             # 11:00 AM ET (1 Jan)
]
_DATE_LEFTOVER = re.compile(rf"\s+@\s*(?:\d{{1,2}}\b|{_MON}|(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\b)[\w\s.,/\-]*$|\s+@\s*$", re.I)


def _plain_dates(name: str) -> str:
    for pattern, to in _SPELLINGS:
        name = pattern.sub(to, name)
    return name


def _drop_date_leftover(title: str) -> str:
    """"Iowa vs. Notre Dame @ 1" -> "Iowa vs. Notre Dame". Only after a full matchup, so "Lakers @ 76ers" is safe."""
    m = _DATE_LEFTOVER.search(title)
    return title[:m.start()].rstrip() if m and MATCHUP.search(f" {title[:m.start()]} ") else title


def _splits_a_number(m: re.Match) -> bool:
    """True if a date or time part is only some of the digits of a longer number. "1 Jan 11:00 AM" fits the
    "Jan 21 7PM" rule as day 1, hour 1:00 by cutting the 11 in half; that's never what the name means."""
    text = m.string
    for part in ("month", "day", "year", "hour", "minute"):
        if part not in m.re.groupindex or m.group(part) is None:
            continue
        a, b = m.span(part)
        if (a > 0 and text[a - 1].isdigit()) or (b < len(text) and text[b].isdigit()):
            return True
    return False


def parse_event(name: str, rules, settings: dict, now: datetime | None = None) -> Event | None:
    now = now or datetime.now(timezone.utc)
    name = _plain_dates(name)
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
        if not m or _splits_a_number(m):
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
        dated = True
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
                on = _weekday_date(name[:m.start("hour")], now_local)
                if on:
                    start = datetime(on.year, on.month, on.day, hour, minute, tzinfo=tz)
                else:
                    dated = False
                    start = datetime(now_local.year, now_local.month, now_local.day, hour, minute, tzinfo=tz)
                    if start + duration < now:
                        start += timedelta(days=1)
        except ValueError:
            continue

        # The event can be before the time ("UFC 300 7PM ET"), after it ("8PM ET - WWE Raw"), or both
        # ("SNF 8:20pm Lions at Vikings").
        before = _clean_title(_WEEKDAY_BEFORE.sub("", strip_country(g.get("title", ""))), cleanup)
        after = _after_time(name[m.end():], cleanup)
        if after and _LABEL.fullmatch(before) and MATCHUP.search(f" {after} "):
            before = ""      # "NFL | 02 - SAT 4:30pm Commanders at Jaguars": the label isn't part of the game
        title = _drop_date_leftover(_combine(before, after) or _clean_title(name, cleanup) or name)
        return Event(title=title, start=start, rule=rule["name"] or f"rule {rule['id']}", dated=dated)
    return None


def fmt_local(dt: datetime, display_tz: str) -> str:
    try:
        local = dt.astimezone(ZoneInfo(display_tz))
    except Exception:
        local = dt
    return local.strftime("%a %b %-d, %-I:%M %p %Z")


UNCONFIRMED = timedelta(hours=12)     # how long after its start a game nobody can confirm stays in the guide


def programmes_for(channel_name: str, event: Event | None, settings: dict, window_start: datetime,
                   window_end: datetime, display_tz: str, end: datetime | None = None,
                   final: bool = False, desc: str | None = None, off: str = "",
                   until: datetime | None = None) -> list[tuple[datetime, datetime, str, str]]:
    """Returns (start, stop, title, description) blocks covering the window.

    `end` is when the event ends (default: its start plus the dummy length). "Ended: <event>" is shown only
    when `final` says it's known to be over (ESPN), followed by the channel's plain name. Otherwise
    the event's own title stays up after its expected end, in case it's still on, but only to `until`
    (default: UNCONFIRMED after its start)."""
    out = []
    if event is not None:
        duration = timedelta(minutes=int(settings.get("dummy_duration_min") or 180))
        start = event.start
        end = end or event.start + duration
        when = fmt_local(start, display_tz)
        if off:
            # Postponed or canceled with no new date yet: say so, with no "Upcoming" or "Ended".
            block = timedelta(minutes=max(15, int(settings.get("dummy_fallback_block_min") or 120)))
            cursor = window_start
            while cursor < window_end:
                out.append((cursor, min(cursor + block, window_end), f"{off}: {event.title}",
                            f"Was set for {when}" + (f"\n{desc}" if desc else "")))
                cursor += block
            return out
        if start > window_start:
            out.append((window_start, min(start, window_end), f"Upcoming: {event.title}",
                        f"Starts {when}" + (f"\n{desc}" if desc else "")))
        if start < window_end and end > window_start:
            out.append((max(start, window_start), min(end, window_end), event.title,
                        desc or f"{channel_name} - {when}"))
        if end < window_end:
            cursor = max(end, window_start)
            if final:
                # Known to be over: "Ended" for a few hours (event channels get reused for the next game).
                ended_until = min(end + timedelta(hours=float(settings.get("dummy_ended_hours") or 3)), window_end)
                if ended_until > window_start:
                    out.append((max(end, window_start), ended_until, f"Ended: {event.title}", f"Started {when}"))
                cursor = max(ended_until, window_start)
            else:
                # Not known to be over: it may be running long, or the time in the name may be off.
                until = min(max(until or start + UNCONFIRMED, end), window_end)
                if until > cursor:
                    out.append((cursor, until, event.title, f"Started {when}" + (f"\n{desc}" if desc else "")))
                    cursor = until
            # Then the channel's plain name ("NCAAF 03") until its next game is in the name.
            block = timedelta(minutes=max(15, int(settings.get("dummy_fallback_block_min") or 120)))
            filler = base_name(channel_name, settings.get("dummy_title_cleanup") or "")
            text = "Nothing listed for this channel yet"
            while cursor < window_end:
                out.append((cursor, min(cursor + block, window_end), filler, text))
                cursor += block
        return out

    if settings.get("dummy_fallback", "1") != "1":
        return out
    block = timedelta(minutes=max(15, int(settings.get("dummy_fallback_block_min") or 120)))
    title = fallback_title(channel_name, settings.get("dummy_title_cleanup") or "")
    cursor = window_start.replace(minute=0, second=0, microsecond=0)
    while cursor < window_end:
        out.append((cursor, cursor + block, title, channel_name))
        cursor += block
    return out
