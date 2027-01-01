from datetime import datetime, timedelta, timezone

import pytest

from app.db import DEFAULT_RULES, DEFAULT_SETTINGS
from app.dummy import parse_event, programmes_for

RULES = [{"id": i, "name": n, "pattern": p, "enabled": 1} for i, (n, p) in enumerate(DEFAULT_RULES)]
NOW = datetime(2026, 12, 20, 22, 0, tzinfo=timezone.utc)  # 3 PM in Phoenix


@pytest.mark.parametrize("name,title,iso", [
    ("PPV 01: UFC 300 12/21 7PM ET", "UFC 300", "2026-12-22T00:00:00+00:00"),
    ("NFL 05: Chiefs @ Bills Dec 21 8:20 PM ET", "Chiefs @ Bills", "2026-12-22T01:20:00+00:00"),
    ("EVENT 3 - Lakers vs Celtics 2026-12-21 19:30", "Lakers vs Celtics", "2026-12-22T00:30:00+00:00"),
    ("8PM ET - WWE Raw", "WWE Raw", "2026-12-21T01:00:00+00:00"),
    ("NHL 01 | Rangers vs Devils | 12/22 7:00 PM", "Rangers vs Devils", "2026-12-23T00:00:00+00:00"),
    ("Fight Night 1/4 10pm ET", "Fight Night", "2027-01-05T03:00:00+00:00"),
    ("Premier League 12/26 7:30am UK", "Premier League", "2026-12-26T07:30:00+00:00"),
])
def test_parses(name, title, iso):
    ev = parse_event(name, RULES, DEFAULT_SETTINGS, NOW)
    assert ev is not None
    assert ev.title == title
    assert ev.start.astimezone(timezone.utc).isoformat() == iso


@pytest.mark.parametrize("name", ["ESPN HD", "US: FOX 5 NY", "ESPN 1/2 HD", "BBC One", "Sky Sports 1"])
def test_ignores_normal_channels(name):
    assert parse_event(name, RULES, DEFAULT_SETTINGS, NOW) is None


def test_bad_regex_is_skipped():
    rules = [{"id": 1, "name": "broken", "pattern": "(?P<hour", "enabled": 1}] + RULES
    assert parse_event("PPV 01: UFC 300 12/21 7PM ET", rules, DEFAULT_SETTINGS, NOW).title == "UFC 300"


def test_programme_blocks_cover_event():
    ev = parse_event("PPV 01: UFC 300 12/21 7PM ET", RULES, DEFAULT_SETTINGS, NOW)
    start, end = NOW - timedelta(hours=12), NOW + timedelta(days=2)
    blocks = programmes_for("PPV 01", ev, DEFAULT_SETTINGS, start, end, "America/Phoenix")
    titles = [b[2] for b in blocks]
    assert titles[:2] == ["Upcoming: UFC 300", "UFC 300"]
    assert titles[2] == "UFC 300" and set(titles[3:]) == {"No event scheduled"}
    assert blocks[2][1] - blocks[1][0] == timedelta(hours=12)      # not known to be over: 12 hours at most
    assert blocks[1][1] - blocks[1][0] == timedelta(minutes=180)


def test_fallback_blocks():
    start, end = NOW, NOW + timedelta(hours=6)
    blocks = programmes_for("BBC One", None, DEFAULT_SETTINGS, start, end, "America/Phoenix")
    assert len(blocks) == 3 and all(b[2] == "BBC One" for b in blocks)
    off = dict(DEFAULT_SETTINGS, dummy_fallback="0")
    assert programmes_for("BBC One", None, off, start, end, "America/Phoenix") == []


@pytest.mark.parametrize("name,title,iso", [
    # Event after the time, label before it: the matchup goes first.
    ("NFL | 4k - SNF 8:20pm Lions at Vikings", "Lions at Vikings (NFL | 4k - SNF)", "2026-12-21T01:20:00+00:00"),
    ("EPL 12/26 7:30am UK Man Utd v Chelsea", "Man Utd v Chelsea (EPL)", "2026-12-26T07:30:00+00:00"),
    # Event before the time, extra words after it.
    ("NFL 05: Chiefs @ Bills 12/21 8PM ET Week 16", "Chiefs @ Bills (Week 16)", "2026-12-22T01:00:00+00:00"),
    ("UFC 300 12/21 7PM ET Main Card", "UFC 300 (Main Card)", "2026-12-22T00:00:00+00:00"),
    # Quality tags after the time are ignored.
    ("PPV 01: UFC 300 12/21 7PM ET FHD", "UFC 300", "2026-12-22T00:00:00+00:00"),
    ("PPV 02: Boxing 12/21 9PM ET (4K)", "Boxing", "2026-12-22T02:00:00+00:00"),
    # Country prefixes come off, league names stay.
    ("US: Moto GP 01: Big Game 12/23 8PM ET", "Big Game", "2026-12-24T01:00:00+00:00"),
    ("USA | Lakers vs Celtics 12/21 7:30 PM ET", "Lakers vs Celtics", "2026-12-22T00:30:00+00:00"),
])
def test_title_around_the_time(name, title, iso):
    ev = parse_event(name, RULES, DEFAULT_SETTINGS, NOW)
    assert ev is not None
    assert ev.title == title
    assert ev.start.astimezone(timezone.utc).isoformat() == iso


@pytest.mark.parametrize("name,title", [
    ("US: Moto GP", "Moto GP"),
    ("US: Great American Adventures", "Great American Adventures"),
    ("|AR| BEIN 1", "BEIN 1"),
    ("UK| Sky Sports Main Event", "Sky Sports Main Event"),
    ("[DE] Sky Bundesliga", "Sky Bundesliga"),
    ("ESPN HD", "ESPN HD"),
    ("NFL RedZone", "NFL RedZone"),
    ("USA: Golf Channel", "Golf Channel"),
    ("NBA: League Pass 1", "NBA: League Pass 1"),
])
def test_fallback_title(name, title):
    from app.dummy import fallback_title
    assert fallback_title(name, DEFAULT_SETTINGS["dummy_title_cleanup"]) == title
    blocks = programmes_for(name, None, DEFAULT_SETTINGS, NOW, NOW + timedelta(hours=4), "America/Phoenix")
    assert blocks and all(b[2] == title and b[3] == name for b in blocks)


def test_after_the_game_plain_name():
    from app.dummy import base_name
    name = "NFL Game Pass 01: Cincinnati Bengals vs. Indianapolis Colts @ 26 Dec 04:30 PM ET"
    now = datetime(2026, 12, 27, 3, 0, tzinfo=timezone.utc)          # Sat 8 PM Phoenix, game over at 5:30
    ev = parse_event(name, RULES, DEFAULT_SETTINGS, now)
    start, end = now - timedelta(hours=12), now + timedelta(hours=48)
    blocks = programmes_for(name, ev, DEFAULT_SETTINGS, start, end, "America/Phoenix")
    titles = [b[2] for b in blocks]
    assert titles[:2] == ["Upcoming: Cincinnati Bengals vs. Indianapolis Colts",
                          "Cincinnati Bengals vs. Indianapolis Colts"]
    assert blocks[2][0] == blocks[1][1]                                  # no hole right after the game
    assert titles[2] == titles[1] and set(titles[3:]) == {"NFL Game Pass 01"}
    final = programmes_for(name, ev, DEFAULT_SETTINGS, start, end, "America/Phoenix", final=True)
    assert {b[2] for b in final[2:]} == {"Ended: Cincinnati Bengals vs. Indianapolis Colts"}     # until it's renamed
    assert blocks[-1][1] == end and all(a[1] == b[0] for a, b in zip(blocks, blocks[1:]))   # no gaps
    assert base_name("PPV 01: UFC 300 12/21 7PM ET", DEFAULT_SETTINGS["dummy_title_cleanup"]) == "PPV 01"
    assert base_name("US: NFL Game Pass 03: X vs Y", DEFAULT_SETTINGS["dummy_title_cleanup"]) == "NFL Game Pass 03"
    assert base_name("UFC 300 7PM ET", DEFAULT_SETTINGS["dummy_title_cleanup"]) == "No event scheduled"


@pytest.mark.parametrize("name,title,when", [
    # Wed Dec 30, 8:34 PM Phoenix (Wed 10:34 PM ET)
    ("NFL | 02 - SAT 4:30pm Commanders at Jaguars", "Commanders at Jaguars", "Sat Jan 2, 2:30 PM MST"),
    ("NFL | 05 - SUN 1:00pm Colts at Browns", "Colts at Browns", "Sun Jan 3, 11:00 AM MST"),
    ("NFL | 01 - Thursday 8:15pm Ravens at Bengals", "Ravens at Bengals", "Thu Dec 31, 6:15 PM MST"),
    ("NBA 04 - Wed 10:30pm Lakers at Suns", "Lakers at Suns", "Wed Dec 30, 8:30 PM MST"),      # today
    ("NFL | 09 - MON 8:15pm Bills at Patriots", "Bills at Patriots", "Mon Dec 28, 6:15 PM MST"),  # 2 days back
    ("Sun Belt Championship 7PM ET", "Sun Belt Championship", None),                      # not a weekday
])
def test_weekday_before_time(name, title, when):
    from app.dummy import fmt_local
    now = datetime(2026, 12, 31, 3, 34, tzinfo=timezone.utc)
    ev = parse_event(name, RULES, DEFAULT_SETTINGS, now)
    assert ev.title == title
    if when:
        assert fmt_local(ev.start, "America/Phoenix") == when
    else:
        assert ev.start.astimezone(timezone.utc).date().isoformat() in ("2026-12-31", "2027-01-01")
