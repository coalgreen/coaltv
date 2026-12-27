"""Matchup artwork from a game-thumbs server (github.com/sethwv/game-thumbs).

For a channel whose name has a two-team event ("NFL Game Pass 03: Commanders vs. Vikings @ 26 Dec 7:45 PM ET"),
CoalTV works out the league from keywords in the channel or group name and points the guide (and, if you
want, the channel logo) at game-thumbs' matchup images. game-thumbs matches team names loosely (name,
city or abbreviation); fallback=true makes an unknown team a grey league logo instead of a broken image.

Nothing changes unless an address is set, and nothing changes for a build where game-thumbs doesn't answer.
"""
import logging
import re
import time
from urllib.parse import quote

import httpx

from . import config, dummy
from .db import DEFAULT_LEAGUES

log = logging.getLogger("coaltv")

# "Lions at Vikings", "Chiefs @ Bills", "Man Utd v Chelsea", "Commanders vs. Vikings"
_SPLIT = re.compile(r"\s+(?:vs?\.?|at|@)\s+", re.IGNORECASE)
_TRAILING_PAREN = re.compile(r"\s*[(\[][^)\]]*[)\]]\s*$")   # "Vikings (NFL | 4k - SNF)", "Bills (10-4)"
_RANK = re.compile(r"^\s*(?:#\s*\d+|\(\d+\))\s+")           # "#5 Ohio State", "(5) Ohio State"


def parse_leagues(text: str) -> list[tuple[re.Pattern, str]]:
    """Lines of "keyword, keyword = league code". Earlier lines win."""
    out = []
    for line in (text or "").splitlines():
        if "=" not in line:
            continue
        words, _, code = line.rpartition("=")
        code = code.strip().strip("/")
        for w in words.split(","):
            w = w.strip()
            if w and code:
                out.append((re.compile(r"(?<![A-Za-z0-9])" + re.escape(w) + r"(?![A-Za-z0-9])", re.IGNORECASE), code))
    return out


def find_league(leagues, *texts: str) -> str | None:
    for text in texts:
        for pattern, code in leagues:
            if text and pattern.search(text):
                return code
    return None


def _clean_team(team: str) -> str:
    team = _TRAILING_PAREN.sub("", team)
    team = _RANK.sub("", team)
    return team.strip(" -|:,.")


def split_teams(title: str) -> tuple[str, str] | None:
    parts = _SPLIT.split(title or "", maxsplit=1)
    if len(parts) != 2:
        return None
    # A trailing "(NFL | 4k - SNF)" belongs to the whole title, so take it off before splitting the teams.
    a, b = _clean_team(parts[0]), _clean_team(parts[1])
    return (a, b) if a and b else None


def slug(team: str) -> str:
    return re.sub(r"[^a-z0-9+]+", "-", dummy._clean_title(team, "").lower()).strip("-")


def urls(base: str, league: str, teams: tuple[str, str]) -> dict:
    root = base.rstrip("/")
    path = "/".join(quote(p, safe="/") for p in (league, slug(teams[0]), slug(teams[1])))
    return {
        "thumb": f"{root}/{path}/thumb?fallback=true",
        "logo": f"{root}/{path}/logo?fallback=true",
    }


_health: dict = {"base": None, "ok": False, "at": 0.0}


def available(base: str) -> bool:
    """Whether game-thumbs answers, checked at most once a minute."""
    if not base:
        return False
    now = time.monotonic()
    if _health["base"] == base and now - _health["at"] < 60:
        return _health["ok"]
    ok = False
    try:
        r = httpx.get(base.rstrip("/") + "/health", timeout=4, headers={"User-Agent": config.USER_AGENT})
        ok = r.status_code < 500
    except httpx.HTTPError as exc:
        log.warning("game-thumbs at %s not reachable (%s); skipping matchup artwork", base, exc.__class__.__name__)
    _health.update(base=base, ok=ok, at=now)
    return ok


class Artwork:
    """One per build: settings read once, game-thumbs checked once."""

    def __init__(self, settings: dict, rules):
        self.base = (settings.get("gamethumbs_url") or "").strip()
        self.swap_logos = settings.get("gamethumbs_logos", "1") == "1"
        self.leagues = parse_leagues(settings.get("gamethumbs_leagues") or DEFAULT_LEAGUES)
        self.settings = settings
        self.rules = rules
        self.on = bool(self.base) and available(self.base)

    def for_event(self, title: str, *where: str) -> dict | None:
        if not self.on:
            return None
        teams = split_teams(title)
        league = find_league(self.leagues, *where) if teams else None
        if not teams or not league:
            return None
        return {"league": league, "teams": teams, **urls(self.base, league, teams)}

    def for_channel(self, name: str, group_name: str, event=None, now=None) -> dict | None:
        if not self.on:
            return None
        event = event or dummy.parse_event(name, self.rules, self.settings, now)
        return self.for_event(event.title, name, group_name) if event else None

    def logo(self, name: str, group_name: str, fallback: str | None, now=None) -> str | None:
        """The channel logo to publish: the matchup logo when there is one, else the provider's."""
        if not self.swap_logos:
            return fallback
        art = self.for_channel(name, group_name, now=now)
        return art["logo"] if art else fallback
