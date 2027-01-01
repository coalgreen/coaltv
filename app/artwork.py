"""Matchup artwork from a game-thumbs server (github.com/sethwv/game-thumbs).

For a channel whose name has a two-team event ("NFL Game Pass 03: Commanders vs. Vikings @ 26 Dec 7:45 PM ET"),
CoalTV works out the league from keywords in the channel or group name and points the guide (and, if you
want, the channel logo) at game-thumbs' matchup images. game-thumbs matches team names loosely (name,
city or abbreviation); fallback=true makes an unknown team a grey league logo instead of a broken image.

Nothing changes unless an address is set, and nothing changes for a build where game-thumbs doesn't answer.

Apps and browsers never talk to game-thumbs: the built files point at ART_PLACEHOLDER, which is swapped for
CoalTV's own address (as the app reached it, with the output token) when a file is served, and CoalTV fetches
each picture from game-thumbs once and keeps a copy.
"""
import hashlib
import logging
import os
import re
import time
from pathlib import Path
from urllib.parse import quote

import httpx

from . import config, dummy
from .db import DEFAULT_LEAGUES

log = logging.getLogger("coaltv")

# "Lions at Vikings", "Chiefs @ Bills", "Man Utd v Chelsea", "Commanders vs. Vikings"
_SPLIT = re.compile(r"\s+(?:vs?\.?|at|@)\s+", re.IGNORECASE)
_TRAILING_PAREN = re.compile(r"\s*[(\[][^)\]]*[)\]]\s*$")   # "Vikings (NFL | 4k - SNF)", "Bills (10-4)"
_RANK = re.compile(r"^\s*(?:#\s*\d+|\(\d+\)|no\.?\s*\d+)\s+", re.IGNORECASE)   # "#5 Ohio State", "(5) ...", "No. 7 Miami"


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
    team = team.rsplit(":", 1)[-1]          # "College Football Playoff: No. 7 Miami" -> "No. 7 Miami"
    team = _TRAILING_PAREN.sub("", team)
    team = _RANK.sub("", team)
    return team.strip(" -|:,.")


_DASH = re.compile(r"\s+[-\u2013\u2014]\s+")


def split_teams(title: str) -> tuple[str, str] | None:
    parts = _SPLIT.split(title or "", maxsplit=1)
    if len(parts) != 2:
        return None
    # A trailing "(NFL | 4k - SNF)" belongs to the whole title, so take it off before splitting the teams.
    # So does a show name set off by a dash: "Field Pass with the Pat McAfee Show - #8 BYU vs. #1 Georgia".
    a = _clean_team(_DASH.split(parts[0])[-1]) or _clean_team(parts[0])
    b = _clean_team(_DASH.split(_TRAILING_PAREN.sub("", parts[1]).split(" @")[0])[0]) or _clean_team(parts[1])
    return (a, b) if a and b else None


def slug(team: str) -> str:
    return re.sub(r"[^a-z0-9+]+", "-", dummy._clean_title(team, "").lower()).strip("-")


# Stands in for "<CoalTV address>/out/<token>/art" in built files. A valid URL, so a file served without the
# swap still parses; it just points nowhere.
ART_PLACEHOLDER = "http://coaltv-art.invalid"
KINDS = ("thumb", "logo")
_SEGMENT = re.compile(r"^[a-z0-9+\-]+$")
CACHE_DAYS = 14


def art_path(league: str, teams: tuple[str, str]) -> str:
    return "/".join(quote(p, safe="/") for p in (league, slug(teams[0]), slug(teams[1])))


def urls(base: str, league: str, teams: tuple[str, str]) -> dict:
    """game-thumbs' own addresses (what CoalTV fetches)."""
    root = base.rstrip("/")
    path = art_path(league, teams)
    return {
        "thumb": f"{root}/{path}/thumb?fallback=true",
        "logo": f"{root}/{path}/logo?fallback=true",
    }


def published(league: str, teams: tuple[str, str], prefix: str = ART_PLACEHOLDER) -> dict:
    """The addresses that go into the guide, playlist and Xtream list."""
    path = art_path(league, teams)
    return {"thumb": f"{prefix}/{path}/thumb.png", "logo": f"{prefix}/{path}/logo.png"}


def fill(text: str, art_base: str) -> str:
    return text.replace(ART_PLACEHOLDER, art_base.rstrip("/")) if text else text


def cache_dir() -> Path:
    return config.DATA_DIR / "art"


def parse_request(rest: str) -> tuple[str, str, str, str] | None:
    """"nfl/a-team/b-team/thumb.png" (the league may have a slash, e.g. "ncaa/football")."""
    parts = rest.strip("/").split("/")
    if len(parts) < 4 or not parts[-1].endswith(".png"):
        return None
    kind = parts[-1][:-4]
    league, t1, t2 = "/".join(parts[:-3]), parts[-3], parts[-2]
    if kind not in KINDS or not all(_SEGMENT.match(p) for p in (*league.split("/"), t1, t2)):
        return None
    return league, t1, t2, kind


def fetch(base: str, league: str, t1: str, t2: str, kind: str) -> Path | None:
    """The picture from the cache, or fetched from game-thumbs and cached. None if neither works."""
    key = hashlib.sha1(f"{league}/{t1}/{t2}/{kind}".encode()).hexdigest()[:20]
    path = cache_dir() / f"{key}.png"
    if path.exists() and time.time() - path.stat().st_mtime < CACHE_DAYS * 86400:
        return path
    if not base:
        return path if path.exists() else None
    url = f"{base.rstrip('/')}/{league}/{t1}/{t2}/{kind}"
    try:
        r = httpx.get(url, params={"fallback": "true"}, timeout=20, headers={"User-Agent": config.USER_AGENT})
        if r.status_code == 200 and r.content[:8] == b"\x89PNG\r\n\x1a\n":
            cache_dir().mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".{os.getpid()}.{time.monotonic_ns()}.tmp")
            tmp.write_bytes(r.content)
            os.replace(tmp, path)
            return path
        log.warning("game-thumbs answered HTTP %s for %s", r.status_code, url)
    except httpx.HTTPError as exc:
        log.warning("game-thumbs fetch failed for %s (%s)", url, exc.__class__.__name__)
    return path if path.exists() else None   # an old copy beats nothing


AGE_BUCKETS = [("Today", 0, 24), ("1–3 days", 24, 72), ("3–7 days", 72, 168), ("7–14 days", 168, None)]
CLEAR_MODES = {
    "all": (None, None),
    "older:24": (24, None),
    "older:72": (72, None),
    "older:168": (168, None),
    "newer:24": (None, 24),
}


def _cached_files() -> list[tuple[Path, float, int]]:
    if not cache_dir().exists():
        return []
    out = []
    for f in cache_dir().glob("*.png"):
        try:
            st = f.stat()
        except OSError:
            continue
        out.append((f, st.st_mtime, st.st_size))
    return out


def cache_stats(now: float | None = None) -> dict:
    """Size of the picture cache, overall and by when each picture was saved."""
    now = now or time.time()
    files = _cached_files()
    buckets = []
    for label, lo, hi in AGE_BUCKETS:
        sel = [(m, s) for _, m, s in files
               if (now - m) / 3600 >= lo and (hi is None or (now - m) / 3600 < hi)]
        buckets.append({"label": label, "count": len(sel), "bytes": sum(s for _, s in sel)})
    return {
        "count": len(files),
        "bytes": sum(s for *_, s in files),
        "oldest": min((m for _, m, _ in files), default=None),
        "newest": max((m for _, m, _ in files), default=None),
        "buckets": buckets,
        "keep_days": CACHE_DAYS,
    }


def clear_cache(mode: str, now: float | None = None) -> dict:
    """Deletes cached pictures: all, those saved more than N hours ago, or those saved in the last N hours."""
    if mode not in CLEAR_MODES:
        raise ValueError(mode)
    older, newer = CLEAR_MODES[mode]
    now = now or time.time()
    count = size = 0
    for f, mtime, fsize in _cached_files():
        age_h = (now - mtime) / 3600
        if (older is not None and age_h < older) or (newer is not None and age_h >= newer):
            continue
        try:
            f.unlink()
            count += 1
            size += fsize
        except OSError:
            pass
    return {"count": count, "bytes": size}


def prune_cache() -> None:
    cutoff = time.time() - CACHE_DAYS * 86400
    for f in cache_dir().glob("*") if cache_dir().exists() else []:
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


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
        return {"league": league, "teams": teams, **published(league, teams)}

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
