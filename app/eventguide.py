"""The guide for event channels: channels whose name has a game and a time.

CoalTV decides *when*, the sources add *what*:
  title        ESPN (when it matches the game) > the provider's guide entry for the game > the channel name
  description  ESPN's details (round, venue, network, records) + the provider's description, if any
  timing       ESPN (real kickoff, live, final) > the provider's entry for the game > the name's time + 6 h
Around the game: "Upcoming" before, "Ended" only after ESPN's final, then the channel's plain name. Provider
placeholders ("No Event"), "Signing Off" and other days' games on these channels are ignored.

Feed tags in the channel name ("(Special Feed)", "(Spanish)") are kept on the title so two channels carrying
the same game can be told apart.
"""
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import artwork, dummy, output, schedule

# Titles that never name a game, on top of the placeholder list in the settings.
NOT_A_GAME = {"signing off", "sign off", "off air", "offline", "closed", "coming soon", "stand by", "standby",
              "break", "no programme", "no program", "nothing scheduled", "to be announced", "tba", "tbd"}
_NOT_A_GAME_START = ("no event", "nothing ", "no game", "no live", "off air")
_FEED = re.compile(r"\(([^()]*\b(?:feed|spanish|espanol|español|alt|alternate|cast|radio|megacast|watch party)\b"
                   r"[^()]*)\)\s*$", re.IGNORECASE)
# The same, written in front of the matchup: "SkyCast+: #8 BYU vs. ...", "Field Pass with the Pat McAfee Show - #8 ..."
_FEED_BEFORE = re.compile(r"^(.*(?:\bfeed\b|\bspanish\b|\bespa[nñ]ol\b|\balt\b|\balternate\b|cast\b|\bradio\b|\bshow\b"
                          r"|\bfield pass\b|\bwatch party\b).*?)(?::|\s+[-\u2013\u2014])\s+(?=.*(?:\bvs?\b|\bat\b|@))", re.IGNORECASE)
PAD = timedelta(hours=2)
OVERRUN = timedelta(hours=1)      # room past an ESPN game's expected end before the guide says "Ended"


@dataclass
class Plan:
    title: str
    desc: str
    start: datetime
    end: datetime
    final: bool
    game: "schedule.Game | None" = None
    title_from: str = "name"        # "espn", "provider" or "name"
    timing_from: str = "name"
    desc_from: list = field(default_factory=list)
    league: str | None = None
    match_title: str = ""           # the title as read from the name (for pictures)
    entry: tuple | None = None      # the provider's guide entry for this game, if one was found
    until: datetime | None = None   # not final: how long past its expected end the title stays up
    espn_reason: str = ""           # why there's no ESPN match, in words


def feed_tag(title: str) -> str:
    m = _FEED.search(title or "")
    if m:
        return f"({m.group(1).strip()})"
    m = _FEED_BEFORE.match(title or "")
    return f"({m.group(1).strip()})" if m else ""


def _with_tag(title: str, tag: str) -> str:
    return f"{title} {tag}" if tag and tag.lower() not in title.lower() else title


def _is_game_title(title: str, placeholders: set[str]) -> bool:
    norm = output._norm_title(title)
    return (bool(norm) and norm not in placeholders and norm not in NOT_A_GAME
            and not norm.startswith(_NOT_A_GAME_START))


def provider_match(entries, ref_start: datetime, length: timedelta, placeholders: set[str]):
    """The provider's guide entry that's this game: a real title, around the game's time, covering most of it."""
    lo, hi = ref_start - PAD, ref_start + length + PAD
    best = None
    for start, stop, title, desc in entries:
        if not (start and stop and stop > start) or not _is_game_title(title, placeholders):
            continue
        if stop <= lo or start >= hi:
            continue
        cover = (min(stop, ref_start + length) - max(start, ref_start)).total_seconds()
        key = (cover, -abs((start - ref_start).total_seconds()))
        if best is None or key > best[0]:
            best = (key, (start, stop, title, desc))
    if best is None:
        return None
    start, stop, title, desc = best[1]
    # Some guides repeat one event in hourly slots: take the whole run.
    for s, e, t, _ in sorted((x for x in entries if x[0] and x[1]), key=lambda x: x[0]):
        if (t or "").strip().casefold() == title.strip().casefold() and start < s <= stop < e:
            stop = e
    return start, stop, title, desc


def plan(event: dummy.Event, channel_name: str, group_name: str, provider_entries, settings: dict, leagues,
         placeholders: set[str], now: datetime, use_espn: bool, display_tz: str) -> Plan:
    teams = artwork.split_teams(event.title)
    league = artwork.find_league(leagues, channel_name, group_name or "")
    game = (schedule.find_game(league, teams, event.start, getattr(event, "dated", True))
            if (use_espn and teams and league) else None)
    if game:
        reason = ""
    elif not use_espn:
        reason = "ESPN lookup is off"
    elif not teams:
        reason = "not a two-team game"
    elif not league:
        reason = "no league in the name"
    elif league not in schedule.LEAGUES:
        reason = f"ESPN lookup not available for {league.upper()}"
    elif schedule.games_on(league, event.start) is None and getattr(event, "dated", True):
        reason = "ESPN didn't answer"
    else:
        reason = (f"no {league.upper()} game between these teams on ESPN"
                  + ("" if getattr(event, "dated", True) else " in the coming week"))
    tag = feed_tag(event.title)

    ref_start = game.start if game else event.start
    length = schedule.game_length(league, settings) if game else schedule.fallback_length(settings)
    entry = provider_match(provider_entries or [], ref_start, length, placeholders)

    # When
    if game:
        start, end, final = schedule.timing(event.start, league, game, settings, now)
        timing_from = "espn"
    elif entry:
        start, end, final = entry[0], entry[1], False
        timing_from = "provider"
    else:
        start, end, final = schedule.timing(event.start, league, None, settings, now)
        timing_from = "name"

    if game:
        until = end + OVERRUN
    elif entry:
        # The provider's end time, but not sooner than such a game usually takes: some guides list short slots.
        until = max(end, start + timedelta(minutes=schedule.LENGTH.get(league, 180))) + OVERRUN
    else:
        until = start + dummy.UNCONFIRMED

    # What
    if game:
        title, title_from = _with_tag(schedule.title(game), tag), "espn"
    elif entry:
        title, title_from = _with_tag(entry[2].strip(), tag), "provider"
    else:
        title, title_from = event.title, "name"
    parts, desc_from = [], []
    if game and schedule.description(game):
        parts.append(schedule.description(game))
        desc_from.append("espn")
    if entry and (entry[3] or "").strip():
        parts.append(entry[3].strip())
        desc_from.append("provider")
    desc = "\n".join(parts) or f"{channel_name} - {dummy.fmt_local(start, display_tz)}"

    return Plan(title=title, desc=desc, start=start, end=end, final=final, game=game, title_from=title_from,
                timing_from=timing_from, desc_from=desc_from, league=league, match_title=event.title, entry=entry,
                until=until, espn_reason=reason)
