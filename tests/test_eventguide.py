import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_core import cats, env, provider, streams  # noqa: F401  (env is a fixture)

UTC = timezone.utc
NOW = datetime(2026, 12, 31, 3, 4, tzinfo=UTC)          # Wed 8:04 PM Phoenix, 3rd quarter


def competitor(side, display, short, rank, record):
    return {"homeAway": side, "curatedRank": {"current": rank},
            "records": [{"type": "total", "summary": record}, {"type": "home", "summary": "6-0"}],
            "team": {"displayName": display, "shortDisplayName": short, "location": short, "name": display.split()[-1],
                     "abbreviation": short[:4].upper()}}


FIESTA = {
    "id": "401", "date": "2026-12-31T00:30Z", "name": "Miami Hurricanes at Utah Utes",
    "status": {"type": {"state": "in", "completed": False, "detail": "5:34 - 3rd Quarter"}},
    "competitions": [{
        "neutralSite": True,
        "venue": {"fullName": "State Farm Stadium", "address": {"city": "Glendale", "state": "AZ"}},
        "broadcasts": [{"market": "national", "names": ["ESPN"]}],
        "notes": [{"type": "event", "headline": "CFP Quarterfinal - Fiesta Bowl"}],
        "competitors": [competitor("home", "Utah Utes", "Utah", 2, "12-1"),
                        competitor("away", "Miami Hurricanes", "Miami", 7, "11-2")]}]}


@pytest.fixture()
def espn(monkeypatch):
    from app import schedule
    monkeypatch.setattr(schedule, "scoreboard", lambda league, day: [FIESTA] if day == "20261230" else [])


def _guide(tmp_path, entries):
    fmt = "%Y%m%d%H%M%S +0000"
    body = "".join(
        f'<programme start="{s.strftime(fmt)}" stop="{e.strftime(fmt)}" channel="{ch}"><title>{t}</title>'
        + (f"<desc>{d}</desc>" if d else "") + "</programme>" for ch, s, e, t, d in entries)
    (tmp_path / "epg").mkdir(exist_ok=True)
    (tmp_path / "epg" / "1.xml").write_text(f'<?xml version="1.0"?><tv>{body}</tv>')


def _build(env, tmp_path, chans, now=NOW):  # noqa: F811
    db, sync, output = env
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("USA | NCAAF", "UFC", "Sports"), streams(chans))
        stats = output.build_epg(conn, now=now)
    return ET.parse(tmp_path / "out" / "epg.xml"), stats


def _at(tree, ch, when):
    for p in tree.findall("programme"):
        if p.get("channel") == ch:
            s = datetime.strptime(p.get("start"), "%Y%m%d%H%M%S %z")
            e = datetime.strptime(p.get("stop"), "%Y%m%d%H%M%S %z")
            if s <= when < e:
                return p.findtext("title"), p.findtext("desc")
    return None, None


CH3 = "NCAAF 03: College Football Playoff: No. 7 Miami vs. No. 2 Utah @ 30 Dec 06:30 PM ET"
CH4 = "NCAAF 04: Miami vs Utah (Special Feed) @ 30 Dec 06:30 PM ET"
H = lambda h, m=0: datetime(2026, 12, 30, 23, 30, tzinfo=UTC) + timedelta(hours=h, minutes=m)  # noqa: E731  from 4:30 PM


def test_espn_title_details_and_timing(env, tmp_path, espn):  # noqa: F811
    _guide(tmp_path, [
        ("n3", H(0), H(4), "No. 7 Miami vs. No. 2 Utah", "Caesars Superdome. On Fox."),
        ("n3", H(4), H(8), "Signing Off", ""),
        ("espn", H(-1), H(1), "SportsCenter", ""),
    ])
    tree, stats = _build(env, tmp_path, [(3, 1, CH3, "n3"), (4, 1, CH4, ""), (20, 3, "ESPN", "espn")])
    title, desc = _at(tree, "p1.3", NOW)
    assert title == "No. 7 Miami Hurricanes vs. No. 2 Utah Utes"           # ESPN, neutral site -> vs.
    assert desc.splitlines()[0] == ("CFP Quarterfinal - Fiesta Bowl · State Farm Stadium, Glendale, AZ · ESPN · "
                                    "Miami Hurricanes 11-2, Utah Utes 12-1")
    assert desc.splitlines()[1] == "Caesars Superdome. On Fox."             # provider's description too
    # Live past the provider's 8:30 "Signing Off": ESPN kickoff 5:30 + 4 h for college football
    assert _at(tree, "p1.3", H(4, 30))[0] == "No. 7 Miami Hurricanes vs. No. 2 Utah Utes"
    assert _at(tree, "p1.3", H(5, 30))[0] == "No. 7 Miami Hurricanes vs. No. 2 Utah Utes"   # not final yet, not "Signing Off"
    assert _at(tree, "p1.3", H(0, 30))[0].startswith("Upcoming: No. 7 Miami")   # before ESPN's kickoff
    titles = {p.findtext("title") for p in tree.findall("programme") if p.get("channel") == "p1.3"}
    assert "Signing Off" not in titles
    # Same game on a second channel: the feed tag from the name stays
    assert _at(tree, "p1.4", NOW)[0] == "No. 7 Miami Hurricanes vs. No. 2 Utah Utes (Special Feed)"
    # A 24/7 channel keeps the provider's guide
    assert _at(tree, "p1.20", H(0, 30))[0] == "SportsCenter"
    assert stats["event_titles"] == {"espn": 2, "provider": 0, "name": 0}


def test_final_shows_ended(env, tmp_path, monkeypatch):  # noqa: F811
    from app import schedule
    done = dict(FIESTA, status={"type": {"state": "post", "completed": True, "detail": "Final"}})
    monkeypatch.setattr(schedule, "scoreboard", lambda league, day: [done] if day == "20261230" else [])
    _guide(tmp_path, [])
    tree, _ = _build(env, tmp_path, [(3, 1, CH3, "")], now=H(4, 15))
    assert _at(tree, "p1.3", H(4, 20))[0] == "Ended: No. 7 Miami Hurricanes vs. No. 2 Utah Utes"


def test_event_espn_doesnt_have_uses_provider_entry(env, tmp_path):  # noqa: F811
    """UFC isn't looked up on ESPN: the provider's entry for the card gives title, description and times."""
    _guide(tmp_path, [
        ("ufc", H(-6), H(1, 30), "No Event Today", ""),
        ("ufc", H(1, 30), H(6, 30), "UFC 300: Pereira vs. Hill", "Main card from Las Vegas"),
        ("ufc", H(6, 30), H(10), "Signing Off", ""),
    ])
    name = "PPV 01: UFC 300 @ 30 Dec 08:00 PM ET"
    tree, stats = _build(env, tmp_path, [(9, 2, name, "ufc")])
    assert _at(tree, "p1.9", H(2))[0] == "UFC 300: Pereira vs. Hill"
    assert _at(tree, "p1.9", H(2))[1] == "Main card from Las Vegas"
    assert _at(tree, "p1.9", H(1))[0] == "Upcoming: UFC 300: Pereira vs. Hill"   # "No Event Today" ignored
    assert _at(tree, "p1.9", H(7))[0] == "UFC 300: Pereira vs. Hill"               # "Signing Off" ignored
    assert stats["event_titles"]["provider"] == 1


def test_nothing_but_the_name(env, tmp_path):  # noqa: F811
    _guide(tmp_path, [("x", H(-2), H(2), "Nothing Scheduled", "")])
    tree, stats = _build(env, tmp_path, [(9, 2, "PPV 02: Boxing Night @ 30 Dec 08:00 PM ET", "x")])
    assert _at(tree, "p1.9", H(2))[0] == "Boxing Night"
    assert _at(tree, "p1.9", H(7, 20))[0] == "Boxing Night"                        # name time + 6 h
    assert stats["event_titles"]["name"] == 1


def test_feed_tag():
    from app.eventguide import feed_tag
    assert feed_tag("Bengals vs. Colts (Special Feed)") == "(Special Feed)"
    assert feed_tag("Bengals vs Colts (Spanish)") == "(Spanish)"
    assert feed_tag("Lions at Vikings (NFL | 4k - SNF)") == ""
    assert feed_tag("Chiefs @ Bills (Week 16)") == ""


def test_guide_check_explains_game_channels(env, tmp_path, espn):  # noqa: F811
    from app import guidecheck
    _guide(tmp_path, [("n3", H(0), H(4), "No. 7 Miami vs. No. 2 Utah", "Caesars Superdome. On Fox."),
                      ("n3", H(4), H(8), "Signing Off", "")])
    _build(env, tmp_path, [(3, 1, CH3, "n3")])
    db, _, _ = env
    with db.db() as conn:
        d = guidecheck.check(conn, conn.execute("SELECT id FROM channels").fetchone()[0], now=NOW)
    assert d["verdict"].startswith("Game channel") and "Title from ESPN; times from ESPN" in d["verdict"]
    assert "description from ESPN and the provider's guide entry" in d["verdict"]
    flags = {p["title"]: p["flags"] for p in d["provider"]}
    assert "used for this game" in flags["No. 7 Miami vs. No. 2 Utah"]
    assert "used for this game" not in flags["Signing Off"]
    assert d["espn"]["status"] == "5:34 - 3rd Quarter"


def test_nfl_backup_channel_with_weekday(monkeypatch):
    """'NFL | 02 - SAT 4:30pm Commanders at Jaguars' on Wed night: Saturday's ESPN game."""
    from app import artwork, eventguide, schedule
    from app.db import DEFAULT_LEAGUES, DEFAULT_RULES, DEFAULT_SETTINGS
    from app.dummy import parse_event
    jax = {"id": "401873150", "date": "2027-01-02T21:30Z", "name": "Washington Commanders at Jacksonville Jaguars",
           "status": {"type": {"state": "pre", "completed": False, "detail": "Sat, January 2nd at 4:30 PM EST"}},
           "competitions": [{"neutralSite": False, "venue": {"fullName": "EverBank Stadium",
                                                             "address": {"city": "Jacksonville", "state": "FL"}},
                             "broadcasts": [{"names": ["NFL Net"]}],
                             "competitors": [competitor("home", "Jacksonville Jaguars", "Jaguars", 99, "12-4"),
                                             competitor("away", "Washington Commanders", "Commanders", 99, "6-10")]}]}
    monkeypatch.setattr(schedule, "scoreboard", lambda league, day: [jax] if (league, day) == ("nfl", "20270102") else [])
    rules = [{"id": i, "name": n, "pattern": p, "enabled": 1} for i, (n, p) in enumerate(DEFAULT_RULES)]
    now = datetime(2026, 12, 31, 3, 34, tzinfo=UTC)
    name = "NFL | 02 - SAT 4:30pm Commanders at Jaguars"
    ev = parse_event(name, rules, DEFAULT_SETTINGS, now)
    p = eventguide.plan(ev, name, "USA | NFL Backup", [], DEFAULT_SETTINGS, artwork.parse_leagues(DEFAULT_LEAGUES),
                        set(), now, True, "America/Phoenix")
    assert p.game and p.title == "Washington Commanders at Jacksonville Jaguars"
    assert p.start == datetime(2027, 1, 2, 21, 30, tzinfo=UTC) and p.timing_from == "espn"
    assert p.desc.startswith("EverBank Stadium, Jacksonville, FL · NFL Net")


def test_time_only_names_find_the_game_later_in_the_week(monkeypatch):
    """'NFL | 04 - 1pm Saints at Falcons' on Wed night: Sunday Jan 3, not "tomorrow at 1pm"."""
    from app import artwork, eventguide, schedule
    from app.db import DEFAULT_LEAGUES, DEFAULT_RULES, DEFAULT_SETTINGS
    from app.dummy import parse_event

    def game(eid, date, home, away):
        return {"id": eid, "date": date, "name": f"{away[0]} at {home[0]}",
                "status": {"type": {"state": "pre", "completed": False, "detail": "Scheduled"}},
                "competitions": [{"competitors": [competitor("home", *home, 99, "8-8"),
                                                  competitor("away", *away, 99, "8-8")]}]}
    week = {"20270103": [game("1", "2027-01-03T18:00Z", ("Atlanta Falcons", "Falcons"), ("New Orleans Saints", "Saints")),
                         game("2", "2027-01-03T21:05Z", ("Arizona Cardinals", "Cardinals"), ("Las Vegas Raiders", "Raiders"))],
            # the same two teams met earlier in the season at another time: not this one
            "20261229": [game("9", "2026-12-29T01:15Z", ("Atlanta Falcons", "Falcons"), ("New Orleans Saints", "Saints"))]}
    asked = []

    def board(league, day):
        asked.append(day)
        return week.get(day, [])
    monkeypatch.setattr(schedule, "scoreboard", board)
    rules = [{"id": i, "name": n, "pattern": p, "enabled": 1} for i, (n, p) in enumerate(DEFAULT_RULES)]
    leagues = artwork.parse_leagues(DEFAULT_LEAGUES)
    now = datetime(2026, 12, 31, 3, 41, tzinfo=UTC)                         # Wed Dec 30, 8:41 PM Phoenix

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now
    monkeypatch.setattr(schedule, "datetime", Clock)

    for name, kickoff in [("NFL | 04 - 1pm Saints at Falcons", datetime(2027, 1, 3, 18, 0, tzinfo=UTC)),
                          ("NFL | 12 - 4:05pm Raiders at Cardinals", datetime(2027, 1, 3, 21, 5, tzinfo=UTC))]:
        ev = parse_event(name, rules, DEFAULT_SETTINGS, now)
        assert ev.dated is False
        p = eventguide.plan(ev, name, "USA | NFL Backup", [], DEFAULT_SETTINGS, leagues, set(), now, True, "UTC")
        assert p.game is not None and p.start == kickoff and p.timing_from == "espn", name
    assert "20270105" in asked and "20270107" not in asked                   # yesterday through 6 days ahead
    ev = parse_event("NFL | 30 - 1pm Bears at Lions", rules, DEFAULT_SETTINGS, now)
    p = eventguide.plan(ev, "NFL | 30 - 1pm Bears at Lions", "", [], DEFAULT_SETTINGS, leagues, set(), now, True, "UTC")
    assert p.espn_reason == "no NFL game between these teams on ESPN in the coming week"


@pytest.mark.parametrize("slots,over_after", [
    ([(0, 5)], 6),                                   # one entry, 5 hours: its end + 1 hour
    ([(0, 1), (1, 2), (2, 3), (3, 4), (4, 5)], 6),   # the same event repeated in hourly slots
    ([(0, 1)], 4),                                   # a slot too short to be true: the usual 3 hours + 1
])
def test_provider_end_time_is_used_when_espn_has_no_game(slots, over_after):
    from app import artwork, dummy, eventguide
    from app.db import DEFAULT_LEAGUES, DEFAULT_RULES, DEFAULT_SETTINGS
    start = datetime(2027, 1, 2, 3, 0, tzinfo=UTC)
    name = "PPV 01: UFC 325 @ 1 Jan 10:00 PM ET"
    now = start - timedelta(hours=6)
    rules = [{"id": i, "name": n, "pattern": p, "enabled": 1} for i, (n, p) in enumerate(DEFAULT_RULES)]
    entries = [(start + timedelta(hours=a), start + timedelta(hours=b), "UFC 325: Main Card", "") for a, b in slots]
    entries.append((start + timedelta(hours=6), start + timedelta(hours=30), "Signing Off", ""))
    ev = dummy.parse_event(name, rules, DEFAULT_SETTINGS, now)
    p = eventguide.plan(ev, name, "PPV", entries, DEFAULT_SETTINGS, artwork.parse_leagues(DEFAULT_LEAGUES),
                        {"signing off"}, now, True, "UTC")
    assert p.timing_from == "provider" and p.start == start
    assert p.until == start + timedelta(hours=over_after)
