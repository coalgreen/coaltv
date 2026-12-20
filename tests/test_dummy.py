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
    assert titles == ["Upcoming: UFC 300", "UFC 300", "Ended: UFC 300"]
    assert blocks[1][1] - blocks[1][0] == timedelta(minutes=180)


def test_fallback_blocks():
    start, end = NOW, NOW + timedelta(hours=6)
    blocks = programmes_for("BBC One", None, DEFAULT_SETTINGS, start, end, "America/Phoenix")
    assert len(blocks) == 3 and all(b[2] == "BBC One" for b in blocks)
    off = dict(DEFAULT_SETTINGS, dummy_fallback="0")
    assert programmes_for("BBC One", None, off, start, end, "America/Phoenix") == []
