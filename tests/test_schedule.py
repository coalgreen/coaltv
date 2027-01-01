import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_core import cats, env, provider, streams  # noqa: F401  (env is a fixture)


def team(display, short, location, name, abbr):
    return {"team": {"displayName": display, "shortDisplayName": short, "location": location,
                     "name": name, "abbreviation": abbr}}


def espn_event(eid, start, home, away, state, detail, completed=False):
    return {"id": eid, "date": start, "name": f"{away['team']['displayName']} at {home['team']['displayName']}",
            "status": {"type": {"state": state, "completed": completed, "detail": detail}},
            "competitions": [{"competitors": [dict(home, homeAway="home"), dict(away, homeAway="away")]}]}


MIAMI = team("Miami Hurricanes", "Miami", "Miami", "Hurricanes", "MIA")
MIAMI_OH = team("Miami (OH) RedHawks", "Miami (OH)", "Miami (OH)", "RedHawks", "M-OH")
UTAH = team("Utah Utes", "Utah", "Utah", "Utes", "UTAH")
PSU = team("Penn State Nittany Lions", "Penn State", "Penn State", "Nittany Lions", "PSU")
UK = team("Kentucky Wildcats", "Kentucky", "Kentucky", "Wildcats", "UK")
OKST = team("Oklahoma State Cowboys", "Oklahoma St", "Oklahoma State", "Cowboys", "OKST")
CLEM = team("Clemson Tigers", "Clemson", "Clemson", "Tigers", "CLEM")

# Wed Dec 30: Penn State-Kentucky (final), Miami-Utah kicked off 7:30 PM ET (at halftime), a decoy Miami (OH) game
DEC30 = [
    espn_event("1", "2026-12-30T20:00Z", UK, PSU, "post", "Final", completed=True),
    espn_event("2", "2026-12-31T00:30Z", UTAH, MIAMI, "in", "Halftime"),
    espn_event("3", "2026-12-30T17:00Z", UTAH, MIAMI_OH, "post", "Final", completed=True),
    espn_event("4", "2026-12-30T22:30Z", CLEM, OKST, "in", "2:12 - 4th Quarter"),
]


@pytest.fixture()
def espn(monkeypatch):
    from app import schedule
    calls = []

    def fake(league, day):
        calls.append((league, day))
        return DEC30 if (league, day) == ("ncaaf", "20261230") else []
    monkeypatch.setattr(schedule, "scoreboard", fake)
    return calls


def test_matching(espn):
    from app.schedule import find_game
    around = datetime(2026, 12, 30, 23, 30, tzinfo=timezone.utc)          # "6:30 PM ET" from the name
    g = find_game("ncaaf", ("College Football Playoff: No. 7 Miami", "No. 2 Utah"), around)
    assert g.espn_id == "2" and g.state == "in" and g.detail == "Halftime"
    assert g.start == datetime(2026, 12, 31, 0, 30, tzinfo=timezone.utc)  # ESPN's kickoff, not the name's
    assert find_game("ncaaf", ("Penn State", "#24 Kentucky"), around).completed
    assert find_game("ncaaf", ("Oklahoma St", "Clemson"), around).espn_id == "4"
    assert find_game("ncaaf", ("OKST", "CLEM"), around).espn_id == "4"
    assert find_game("ncaaf", ("Miami (OH)", "Utah"), around).espn_id == "3"
    assert find_game("ncaaf", ("Texas", "Oregon"), around) is None
    assert find_game("cricket", ("A", "B"), around) is None


def test_timing():
    from app.schedule import Game, timing
    s = datetime(2026, 12, 31, 0, 30, tzinfo=timezone.utc)
    named = s - timedelta(hours=1)
    now = s + timedelta(hours=4, minutes=30)                                  # a long game, still on
    live = Game(s, "in", False, "4th Quarter", "", "2")
    start, end, final = timing(named, "ncaaf", live, {}, now)
    assert start == s and end == now + timedelta(hours=1) and not final
    done = Game(s, "post", True, "Final", "", "2")
    assert timing(named, "ncaaf", done, {}, s + timedelta(hours=2))[1:] == (s + timedelta(hours=2), True)
    start, end, final = timing(named, "ncaaf", None, {}, now)                 # no ESPN: name time + 6 h
    assert (start, end - start, final) == (named, timedelta(hours=6), False)
    assert timing(named, None, None, {"dummy_duration_min": "180"}, now)[1] - named == timedelta(hours=6)
    assert timing(named, None, None, {"dummy_duration_min": "480"}, now)[1] - named == timedelta(hours=8)
    # Matched but not started yet: the league's typical length (ESPN extends it once it's live).
    pre = Game(s, "pre", False, "Scheduled", "", "2")
    assert timing(named, "ncaaf", pre, {}, s - timedelta(hours=2))[1] - s == timedelta(hours=4)


def _at(tree, channel, when):
    for p in tree.findall("programme"):
        if p.get("channel") == channel:
            s = datetime.strptime(p.get("start"), "%Y%m%d%H%M%S %z")
            e = datetime.strptime(p.get("stop"), "%Y%m%d%H%M%S %z")
            if s <= when < e:
                return p.findtext("title")


def test_guide_follows_espn(env, tmp_path, espn):  # noqa: F811
    db, sync, output = env
    now = datetime(2026, 12, 31, 1, 40, tzinfo=timezone.utc)                # 6:40 PM Phoenix, halftime
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("NCAAF"), streams([
            (2, 1, "NCAAF 02: Penn State vs. #24 Kentucky @ 30 Dec 03:00 PM ET", ""),
            (3, 1, "NCAAF 03: College Football Playoff: No. 7 Miami vs. No. 2 Utah @ 30 Dec 06:30 PM ET", ""),
            (9, 1, "NCAAF 09: Texas vs Oregon @ 30 Dec 07:00 PM ET", "")]))
        stats = output.build_epg(conn, now=now)
    tree = ET.parse(tmp_path / "out" / "epg.xml")
    game3 = "Miami Hurricanes at Utah Utes"                                    # ESPN's title
    assert _at(tree, "p1.3", now) == game3                                   # halftime: still the game
    assert _at(tree, "p1.3", now + timedelta(minutes=55)) == game3           # kept on past now
    assert _at(tree, "p1.3", datetime(2026, 12, 31, 0, 0, tzinfo=timezone.utc)).startswith("Upcoming")  # ESPN kickoff 00:30Z
    assert _at(tree, "p1.2", now) == "Ended: Penn State Nittany Lions at Kentucky Wildcats"   # ESPN says final
    # Not on ESPN: name time (7 PM ET = 00:00Z) + 6 h, then still the game: nothing said it ended.
    assert _at(tree, "p1.9", datetime(2026, 12, 31, 5, 50, tzinfo=timezone.utc)) == "Texas vs Oregon"
    assert _at(tree, "p1.9", datetime(2026, 12, 31, 6, 10, tzinfo=timezone.utc)) == "Texas vs Oregon"
    titles9 = {p.findtext("title") for p in tree.findall("programme") if p.get("channel") == "p1.9"}
    assert not any(t.startswith("Ended") for t in titles9)
    assert stats["live_games"] == 1


def test_espn_off_or_down(env, tmp_path, monkeypatch):  # noqa: F811
    db, sync, output = env
    now = datetime(2026, 12, 31, 1, 40, tzinfo=timezone.utc)
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("NCAAF"), streams([
            (3, 1, "NCAAF 03: College Football Playoff: No. 7 Miami vs. No. 2 Utah @ 30 Dec 06:30 PM ET", "")]))
        output.build_epg(conn, now=now)                                         # scoreboard stubbed: None
    tree = ET.parse(tmp_path / "out" / "epg.xml")
    # Falls back to the name's 6:30 PM ET (23:30Z) and 4 hours: still on at 6:40 PM Phoenix.
    assert _at(tree, "p1.3", now) == "College Football Playoff: No. 7 Miami vs. No. 2 Utah"


def test_scoreboard_fetch_and_cache(monkeypatch):
    import httpx
    from app import schedule
    calls = []

    def fake_get(url, params=None, **kw):
        calls.append((url, params))
        return httpx.Response(200, json={"events": DEC30}, request=httpx.Request("GET", url))
    monkeypatch.setattr(schedule.httpx, "get", fake_get)
    events = schedule._fetch_scoreboard("ncaaf", "20261230")
    assert len(events) == 4
    assert calls[0][0].endswith("/football/college-football/scoreboard")
    assert calls[0][1] == {"dates": "20261230", "limit": "500", "groups": "80"}
    schedule._fetch_scoreboard("ncaaf", "20261230")
    assert len(calls) == 1                                       # cached (5 min: games are live)

    def down(url, params=None, **kw):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(schedule.httpx, "get", down)
    schedule._cache.clear()
    assert schedule._fetch_scoreboard("nfl", "20261230") is None
    assert schedule._fetch_scoreboard("unknown", "20261230") is None


def test_shorthand_team_names():
    from app.schedule import _matches

    def c(disp, short, loc, name, abbr):
        return {"team": {"displayName": disp, "shortDisplayName": short, "location": loc, "name": name,
                         "abbreviation": abbr}}
    LAC = c("Los Angeles Chargers", "Chargers", "Los Angeles", "Chargers", "LAC")
    NYJ = c("New York Jets", "Jets", "New York", "Jets", "NYJ")
    TB = c("Tampa Bay Buccaneers", "Buccaneers", "Tampa Bay", "Buccaneers", "TB")
    SF = c("San Francisco 49ers", "49ers", "San Francisco", "49ers", "SF")
    PHI = c("Philadelphia 76ers", "76ers", "Philadelphia", "76ers", "PHI")
    LT = c("Louisiana Tech Bulldogs", "Louisiana Tech", "Louisiana Tech", "Bulldogs", "LT")
    AUB = c("Auburn Tigers", "Auburn", "Auburn", "Tigers", "AUB")
    for want, team, league in [("LA Chargers", LAC, "nfl"), ("NY Jets", NYJ, "nfl"), ("Tampa Bay Bucs", TB, "nfl"),
                               ("TB Buccaneers", TB, "nfl"), ("Niners", SF, "nfl"), ("SF 49ers", SF, "nfl"),
                               ("Sixers", PHI, "nba"), ("Philly 76ers", PHI, "nba"), ("Louisiana Tech", LT, "ncaaf")]:
        assert _matches(want, team, league), want
    assert not _matches("LSU Tigers", AUB, "ncaaf")          # college nicknames aren't unique
    assert not _matches("LA Rams", LAC, "nfl")


def test_no_match_reasons(monkeypatch):
    from datetime import datetime, timezone
    from app import artwork, eventguide, schedule
    from app.db import DEFAULT_LEAGUES, DEFAULT_RULES, DEFAULT_SETTINGS
    from app.dummy import parse_event
    rules = [{"id": i, "name": n, "pattern": p, "enabled": 1} for i, (n, p) in enumerate(DEFAULT_RULES)]
    leagues = artwork.parse_leagues(DEFAULT_LEAGUES)
    now = datetime(2026, 12, 31, 3, 0, tzinfo=timezone.utc)

    def reason(name, group=""):
        ev = parse_event(name, rules, DEFAULT_SETTINGS, now)
        return eventguide.plan(ev, name, group, [], DEFAULT_SETTINGS, leagues, set(), now, True, "UTC").espn_reason
    monkeypatch.setattr(schedule, "scoreboard", lambda league, day: None)
    assert reason("NFL Game Pass 01: NY Jets vs Miami Dolphins @ Jan 03 01:00 PM ET") == "ESPN didn't answer"
    monkeypatch.setattr(schedule, "scoreboard", lambda league, day: [])
    assert reason("NFL Game Pass 01: NY Jets vs Miami Dolphins @ Jan 03 01:00 PM ET") == \
        "no NFL game between these teams on ESPN"
    assert reason("NFL Game Pass 01: NFL RedZone @ Jan 03 01:00 PM ET") == "not a two-team game"
    assert reason("Game 7: Jets vs Dolphins @ Jan 03 01:00 PM ET") == "no league in the name"
