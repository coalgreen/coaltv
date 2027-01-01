"""Real game times and status from ESPN's public scoreboard.

The time in a channel name is often the broadcast or pregame start, and games run long (overtime, reviews,
halftime shows), so a fixed length guesses wrong. For a two-team game whose league CoalTV knows (the same
keyword table as the matchup pictures), this looks the game up on ESPN's scoreboard and returns its real
start and whether it's scheduled, in progress or final. The guide then:
  - starts the game at ESPN's start time,
  - keeps it running while ESPN says it's in progress (re-checked every few minutes),
  - shows "Ended" only once ESPN says it's final.

Anything that doesn't match, or ESPN not answering, falls back to the name's time and a per-league length.
"""
import logging
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx

from . import config

log = logging.getLogger("coaltv")

ESPN = "https://site.api.espn.com/apis/site/v2/sports"
# game-thumbs league code -> (ESPN sport/league path, ESPN "groups" filter or None)
LEAGUES = {
    "nfl": ("football/nfl", None),
    "ncaaf": ("football/college-football", "80"),          # 80 = all FBS games, not just featured ones
    "nba": ("basketball/nba", None),
    "wnba": ("basketball/wnba", None),
    "ncaam": ("basketball/mens-college-basketball", "50"),  # 50 = all Division I
    "ncaaw": ("basketball/womens-college-basketball", "50"),
    "nhl": ("hockey/nhl", None),
    "mlb": ("baseball/mlb", None),
    "mls": ("soccer/usa.1", None),
    "epl": ("soccer/eng.1", None),
    "laliga": ("soccer/esp.1", None),
    "bundesliga": ("soccer/ger.1", None),
    "seriea": ("soccer/ita.1", None),
    "ligue1": ("soccer/fra.1", None),
    "uefa": ("soccer/uefa.champions", None),
}
# Typical length, start to final whistle including breaks, in minutes. Used for games ESPN hasn't
# finished yet (or that don't match): generous on purpose, since cutting a game off is worse.
LENGTH = {
    "nfl": 210, "ncaaf": 240, "nba": 165, "wnba": 135, "ncaam": 140, "ncaaw": 135,
    "nhl": 170, "mlb": 195, "mls": 120, "epl": 120, "laliga": 120, "bundesliga": 120,
    "seriea": 120, "ligue1": 120, "uefa": 120,
}
STILL_ON = timedelta(hours=1)        # a live game's block runs at least this long past "now"
FALLBACK = timedelta(hours=6)        # length when ESPN can't confirm the game: long rather than cut off
EASTERN = ZoneInfo("America/New_York")   # ESPN's scoreboard days are US Eastern days


@dataclass
class Team:
    name: str            # "Miami Hurricanes"
    rank: int | None     # 7 (None when unranked; ESPN uses 99)
    record: str          # "12-2"


@dataclass
class Game:
    start: datetime
    state: str           # "pre", "in" or "post"
    completed: bool
    detail: str          # "Halftime", "2:12 - 4th Quarter", "Final"
    name: str            # ESPN's own name, "Oklahoma State Cowboys at Clemson Tigers"
    espn_id: str
    away: Team | None = None
    home: Team | None = None
    neutral: bool = False
    venue: str = ""      # "State Farm Stadium, Glendale, AZ"
    networks: str = ""   # "ESPN"
    headline: str = ""   # "CFP Quarterfinal - Fiesta Bowl"
    off: str = ""        # "Postponed" or "Canceled": listed, but not being played at this time


def _team(c: dict) -> Team:
    t = c.get("team") or {}
    rank = (c.get("curatedRank") or {}).get("current")
    records = c.get("records") or []
    overall = next((r.get("summary") for r in records if r.get("type") == "total"), None)
    return Team(name=t.get("displayName") or t.get("shortDisplayName") or "",
                rank=rank if isinstance(rank, int) and 0 < rank <= 25 else None,
                record=overall or (records[0].get("summary") if records else "") or "")


def _off(e: dict) -> str:
    """ESPN gives a postponed or canceled game the state "post", the same as a finished one."""
    status = (e.get("status") or {}).get("type") or {}
    words = f"{status.get('name') or ''} {status.get('detail') or ''} {status.get('description') or ''}".lower()
    if status.get("completed"):
        return ""
    if "postpone" in words:
        return "Postponed"
    if "cancel" in words:
        return "Canceled"
    return ""


def _game_from(e: dict, start: datetime) -> Game:
    comp = (e.get("competitions") or [{}])[0]
    comps = comp.get("competitors") or []
    home = next((c for c in comps if c.get("homeAway") == "home"), comps[0] if comps else {})
    away = next((c for c in comps if c.get("homeAway") == "away"), comps[1] if len(comps) > 1 else {})
    status = (e.get("status") or {}).get("type") or {}
    venue = comp.get("venue") or {}
    addr = venue.get("address") or {}
    where = ", ".join(x for x in (venue.get("fullName"), addr.get("city"), addr.get("state")) if x)
    networks = ", ".join(dict.fromkeys(n for b in comp.get("broadcasts") or [] for n in b.get("names") or []))
    headline = next((n.get("headline") for n in comp.get("notes") or [] if n.get("headline")), "")
    return Game(start=start, state=status.get("state") or "pre", completed=bool(status.get("completed")),
                detail=status.get("detail") or status.get("description") or "", name=e.get("name") or "",
                espn_id=str(e.get("id") or ""), away=_team(away), home=_team(home),
                neutral=bool(comp.get("neutralSite")), venue=where,
                networks=networks or comp.get("broadcast") or "", headline=headline, off=_off(e))


def title(game: Game) -> str:
    """"No. 7 Miami Hurricanes vs. No. 2 Utah Utes" (vs. at neutral sites, at otherwise; away team first)."""
    def name(t: Team) -> str:
        return f"No. {t.rank} {t.name}" if t.rank else t.name
    if not game.away or not game.home or not game.away.name or not game.home.name:
        return game.name
    return f"{name(game.away)} {'vs.' if game.neutral else 'at'} {name(game.home)}"


def description(game: Game) -> str:
    """"CFP Quarterfinal - Fiesta Bowl · State Farm Stadium, Glendale, AZ · ESPN · Miami Hurricanes 12-2, ..."""
    records = ", ".join(f"{t.name} {t.record}" for t in (game.away, game.home) if t and t.record)
    return " · ".join(x for x in (game.headline, game.venue, game.networks, records) if x)


# ------------------------------------------------------------------ fetching ----

_cache: dict[tuple[str, str], tuple[float, list]] = {}
_lock = threading.Lock()


def _ttl(events: list) -> float:
    """Re-check often while anything is live or about to start, rarely otherwise."""
    now = datetime.now(timezone.utc)
    for e in events:
        state = ((e.get("status") or {}).get("type") or {}).get("state")
        start = _parse_date(e.get("date"))
        if state == "in" or (state == "pre" and start and start - now < timedelta(hours=1)):
            return 5 * 60
    return 60 * 60


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def scoreboard(league: str, day: str) -> list | None:
    """ESPN's events for one league on one US-Eastern day (YYYYMMDD). None if ESPN didn't answer."""
    if league not in LEAGUES:
        return None
    key = (league, day)
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
    path, groups = LEAGUES[league]
    params = {"dates": day, "limit": "500"}
    if groups:
        params["groups"] = groups
    try:
        r = httpx.get(f"{ESPN}/{path}/scoreboard", params=params, timeout=8,
                      headers={"User-Agent": config.USER_AGENT})
        r.raise_for_status()
        events = r.json().get("events") or []
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("ESPN scoreboard %s %s unavailable (%s)", league, day, exc.__class__.__name__)
        with _lock:   # don't hammer it: try again in a few minutes, keep any older copy meanwhile
            if hit:
                _cache[key] = (time.monotonic() + 300, hit[1])
                return hit[1]
            _cache[key] = (time.monotonic() + 300, None)
        return None
    with _lock:
        _cache[key] = (time.monotonic() + _ttl(events), events)
    return events


_fetch_scoreboard = scoreboard   # the real fetch, for tests that stub `scoreboard`


# ------------------------------------------------------------------ matching ----

_RANKING = re.compile(r"(?:\bno\.?\s*\d+\b|#\s*\d+|\(\s*\d+\s*\))", re.IGNORECASE)   # "No. 7", "#24", "(5)"
_WORD_FIXES = {"st": "state", "&": "and"}
# Shorthand IPTV names use for pro teams' cities and nicknames ("LA Chargers", "NY Jets", "Tampa Bay Bucs").
# Tried in addition to the name as written, so "LA Tech" still matches Louisiana Tech the normal way.
_CITY = {"la": ["los", "angeles"], "ny": ["new", "york"], "kc": ["kansas", "city"], "tb": ["tampa", "bay"],
         "sf": ["san", "francisco"], "gb": ["green", "bay"], "ne": ["new", "england"], "lv": ["las", "vegas"],
         "jax": ["jacksonville"], "wsh": ["washington"], "nola": ["new", "orleans"], "phx": ["phoenix"],
         "okc": ["oklahoma", "city"], "sa": ["san", "antonio"], "gs": ["golden", "state"], "nj": ["new", "jersey"],
         "stl": ["st", "louis"], "sd": ["san", "diego"], "dc": ["washington"], "ari": ["arizona"]}
_NICK = {"bucs": "buccaneers", "niners": "49ers", "pats": "patriots", "jags": "jaguars", "sixers": "76ers",
         "cavs": "cavaliers", "mavs": "mavericks", "wolves": "timberwolves", "dbacks": "diamondbacks",
         "d-backs": "diamondbacks", "nats": "nationals", "yanks": "yankees", "habs": "canadiens"}
PRO = {"nfl", "nba", "wnba", "nhl", "mlb", "mls"}    # leagues where a nickname alone is unique


def _words(text: str) -> list[str]:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    text = text.rsplit(":", 1)[-1]           # "College Football Playoff: No. 7 Miami" -> " No. 7 Miami"
    text = _RANKING.sub(" ", text)
    text = text.replace("&", " & ")
    words = re.findall(r"[a-z0-9&]+", text)
    return [_WORD_FIXES.get(w, w) for w in words]


def _team_names(competitor: dict) -> list[list[str]]:
    t = competitor.get("team") or {}
    names = [t.get("displayName"), t.get("shortDisplayName"), t.get("location"), t.get("name"),
             t.get("abbreviation"), f"{t.get('location', '')} {t.get('name', '')}"]
    return [_words(n) for n in names if n]


def _expanded(words: list[str]) -> list[str]:
    out = []
    for i, w in enumerate(words):
        if i == 0 and w in _CITY:
            out.extend(_CITY[w])
        else:
            out.append(_NICK.get(w, w))
    return out


def _matches(team: str, competitor: dict, league: str | None = None) -> bool:
    """'Miami' matches 'Miami Hurricanes'; 'Oklahoma St' matches 'Oklahoma State'; 'CLEM' matches CLEM;
    'LA Chargers', 'NY Jets', 'Tampa Bay Bucs' match too; in pro leagues so does the nickname alone."""
    written = _words(team)
    if not written:
        return False
    names = [n for n in _team_names(competitor) if n]
    for want in (written, _expanded(written)):
        for name in names:
            if want == name:
                return True
            # every word of the channel's team name appears, in order, at the start of one of ESPN's names
            if len(want) <= len(name) and name[:len(want)] == want:
                return True
    if league in PRO:
        nick = _words((competitor.get("team") or {}).get("name") or "")
        want = _expanded(written)
        if nick and len(want) >= len(nick) and want[-len(nick):] == nick:
            return True
    return False


def games_on(league: str, around: datetime, days: int = 1) -> list[str] | None:
    """ESPN's games for the league on that (Eastern) day, or that many days from it, as names; None if ESPN
    didn't answer."""
    if league not in LEAGUES:
        return None
    names, answered = [], False
    for offset in range(days):
        day = (around.astimezone(EASTERN) + timedelta(days=offset)).strftime("%Y%m%d")
        events = scoreboard(league, day)
        if events is None:
            continue
        answered = True
        names += [e.get("name") or e.get("shortName") or "" for e in events]
    return names if answered else None


def find_game(league: str, teams: tuple[str, str], around: datetime, dated: bool = True) -> Game | None:
    """The ESPN game between these teams nearest the time in the name (same Eastern day, or one either side).

    With dated=False the name had only a time ("1pm Saints at Falcons"), so the day is a guess: the whole
    coming week is searched (yesterday through 6 days ahead), preferring a game at the name's time of day,
    then the soonest."""
    if league not in LEAGUES:
        return None
    if not dated:
        return _find_undated(league, teams, around)
    game = _find_dated(league, teams, around)
    if game and not game.off:
        return game
    # Postponed, or no longer on ESPN's schedule around that day: look for its new date in the coming week.
    # Not for names over a week old; by then the teams' next meeting isn't the game in the name.
    if around > datetime.now(timezone.utc) - timedelta(days=7):
        moved = _find_undated(league, teams, around)
        if moved and not moved.off and moved.start > around - timedelta(hours=36):
            return moved
    return game


def _find_dated(league: str, teams: tuple[str, str], around: datetime) -> Game | None:
    best = None
    day0 = around.astimezone(EASTERN).date()
    for offset in (0, -1, 1):
        events = scoreboard(league, (day0 + timedelta(days=offset)).strftime("%Y%m%d"))
        for e in events or []:
            comps = ((e.get("competitions") or [{}])[0].get("competitors")) or []
            if len(comps) != 2:
                continue
            a, b = teams
            if not ((_matches(a, comps[0], league) and _matches(b, comps[1], league)) or
                    (_matches(a, comps[1], league) and _matches(b, comps[0], league))):
                continue
            start = _parse_date(e.get("date"))
            if not start:
                continue
            distance = abs(start - around)
            if distance > timedelta(hours=36):
                continue
            key = (bool(_off(e)), distance)          # a game that's on beats a postponed listing of it
            if best is None or key < best[0]:
                best = (key, _game_from(e, start))
        if best and not best[1].off and best[0][1] < timedelta(hours=12):
            break   # found it on the expected day; skip the neighbours
    return best[1] if best else None


def _pairs(e: dict, teams: tuple[str, str], league: str) -> bool:
    comps = ((e.get("competitions") or [{}])[0].get("competitors")) or []
    if len(comps) != 2:
        return False
    a, b = teams
    return ((_matches(a, comps[0], league) and _matches(b, comps[1], league)) or
            (_matches(a, comps[1], league) and _matches(b, comps[0], league)))


def _find_undated(league: str, teams: tuple[str, str], around: datetime) -> Game | None:
    today = datetime.now(timezone.utc).astimezone(EASTERN).date()
    want = around.astimezone(EASTERN)
    want_minutes = want.hour * 60 + want.minute
    best = None
    for offset in range(-1, 7):
        day = today + timedelta(days=offset)
        for e in scoreboard(league, day.strftime("%Y%m%d")) or []:
            start = _parse_date(e.get("date"))
            if not start or not _pairs(e, teams, league):
                continue
            local = start.astimezone(EASTERN)
            off_clock = abs(local.hour * 60 + local.minute - want_minutes) > 20
            key = (bool(_off(e)), off_clock, abs(offset) if offset >= 0 else 1.5)   # right time first, then soonest
            if best is None or key < best[0]:
                best = (key, _game_from(e, start))
    return best[1] if best else None


# ------------------------------------------------------------------ timing ----

def fallback_length(settings: dict) -> timedelta:
    """For events ESPN can't confirm: 6 hours, or the Dummy EPG page's event length if that's longer."""
    return max(FALLBACK, timedelta(minutes=int(settings.get("dummy_duration_min") or 0)))


def game_length(league: str | None, settings: dict) -> timedelta:
    """Expected length of a game ESPN knows about (it keeps a live game going past this anyway)."""
    if league in LENGTH:
        return timedelta(minutes=LENGTH[league])
    return fallback_length(settings)


def timing(event_start: datetime, league: str | None, game: Game | None, settings: dict,
           now: datetime) -> tuple[datetime, datetime, bool]:
    """(start, end, final) for the guide. `final` means ESPN says it's over, so "Ended" can be shown."""
    if game is None:
        # No ESPN match (or ESPN down, or not a league it covers): the name's time and a long block.
        return event_start, event_start + max(fallback_length(settings), game_length(league, settings)), False
    length = game_length(league, settings)
    start = game.start
    if game.off:
        return start, start + length, False
    if game.completed or game.state == "post":
        # Over. When it ended exactly isn't in the scoreboard: if we're still inside the expected length,
        # it ended about now; otherwise it ran its expected length.
        end = min(start + length, now) if now > start else start + length
        return start, max(end, start + timedelta(minutes=60)), True
    if game.state == "in":
        return start, max(start + length, now + STILL_ON), False
    if start < now < start + timedelta(hours=12):
        # Should have started, but ESPN says it hasn't (a delay): leave room for the whole game from now.
        return start, now + length, False
    return start, start + length, False
