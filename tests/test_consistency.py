"""The promises the guide makes for game channels, checked broadly instead of one reported name at a time."""
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app import artwork, eventguide, schedule
from app.db import DEFAULT_RULES, DEFAULT_SETTINGS
from app.dummy import parse_event
from tests.test_core import cats, env, provider, streams  # noqa: F401

ET_ZONE = ZoneInfo("America/New_York")
RULES = [{"id": i, "name": n, "pattern": p, "enabled": 1} for i, (n, p) in enumerate(DEFAULT_RULES)]
GAME = "No. 11 Iowa vs. No. 3 Notre Dame"


def _t(d, pad=True):
    s = d.strftime("%I:%M %p")
    return s if pad else s.lstrip("0")


FORMATS = {
    "1 Jan 04:30 PM": lambda d: f"NCAAF 01: {GAME} @ {d.day} {d:%b} {_t(d)} ET",
    "1 Jan 4:30 PM": lambda d: f"NCAAF 01: {GAME} @ {d.day} {d:%b} {_t(d, False)} ET",
    "Jan 1 4:30 PM": lambda d: f"NCAAF 01: {GAME} @ {d:%b} {d.day} {_t(d, False)} ET",
    "Jan 1, 04:30 PM": lambda d: f"NCAAF 01: {GAME} {d:%b} {d.day}, {_t(d)} ET",
    "1/1 4:30PM": lambda d: f"NCAAF 01: {GAME} {d.month}/{d.day} {_t(d, False).replace(' ', '')} ET",
    "2027-01-01 16:30": lambda d: f"NCAAF 01: {GAME} {d:%Y-%m-%d %H:%M}",
    "FRI 4:30pm": lambda d: f"NFL | 02 - {d.strftime('%a').upper()} {_t(d, False).replace(' ', '').lower()} {GAME}",
}


@pytest.mark.parametrize("fmt", FORMATS)
def test_every_time_of_day_is_read_exactly(fmt):
    now = datetime(2027, 1, 1, 13, 33, tzinfo=ET_ZONE)
    for day in range(-2, 4):
        for minutes in range(0, 24 * 60, 5):
            want = datetime(2027, 1, 1, tzinfo=ET_ZONE) + timedelta(days=day, minutes=minutes)
            name = FORMATS[fmt](want)
            got = parse_event(name, RULES, DEFAULT_SETTINGS, now)
            assert got and got.start == want, (name, got)
            assert artwork.split_teams(got.title) == ("Iowa", "Notre Dame"), (name, got.title)


NAMES = {     # Jan 1 2027, as the provider wrote them
    "NCAAF 01: College Football Playoff: No. 11 Iowa vs. No. 3 Notre Dame @ 1 Jan 11:00 AM ET": ("Iowa", 16),
    "NCAAF 02: SkyCast+: #8 BYU vs. #1 Georgia @ 1 Jan 04:10 PM ET": ("BYU", 21),
    "NCAAF 03: Field Pass with the Pat McAfee Show - #8 BYU vs. #1 Georgia @ 1 Jan 04:10 PM ET": ("BYU", 21),
    "NCAAF 04: #8 BYU vs. #1 Georgia (Quarterfinal #3) @ 1 Jan 04:10 PM ET": ("BYU", 21),
    "NCAAF 05: #5 Texas vs. #4 Wake Forest (Quarterfinal #4) @ 1 Jan 08:10 PM ET": ("Texas", 25),
    "NCAAF 06: SkyCast+: #5 Texas vs. #4 Wake Forest @ 1 Jan 08:10 PM ET": ("Texas", 25),
}
MIDNIGHT = datetime(2027, 1, 1, tzinfo=timezone.utc)


def _board(now):
    def side(where, loc, nick, rank):
        return {"homeAway": where, "curatedRank": {"current": rank},
                "team": {"displayName": f"{loc} {nick}", "shortDisplayName": loc, "location": loc, "name": nick}}
    out = []
    for hour, home, away in [(16, ("Notre Dame", "Fighting Irish", 3), ("Iowa", "Hawkeyes", 11)),
                             (21, ("Georgia", "Bulldogs", 1), ("BYU", "Cougars", 8)),
                             (25, ("Wake Forest", "Demon Deacons", 4), ("Texas", "Longhorns", 5))]:
        start = MIDNIGHT + timedelta(hours=hour)
        state = "pre" if now < start else "in" if now < start + timedelta(hours=4, minutes=30) else "post"
        out.append({"date": start.strftime("%Y-%m-%dT%H:%MZ"), "name": f"{away[0]} at {home[0]}",
                    "status": {"type": {"state": state, "completed": state == "post", "detail": state}},
                    "competitions": [{"neutralSite": True, "competitors": [side("home", *home), side("away", *away)]}]})
    return out


@pytest.mark.parametrize("espn", [True, False])
def test_new_years_day_guide_hour_by_hour(env, tmp_path, monkeypatch, espn):  # noqa: F811
    """Whatever the hour, and with ESPN up or down: no gaps, and a game is never replaced by 'NCAAF 01'
    unless ESPN said it's over."""
    from app import config
    from app.output import _parse_xmltv_time, tvg_id, output_channels
    db, sync, output = env
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("USA | NCAAF"),
                          streams([(i, 1, n, "") for i, n in enumerate(NAMES, 10)]))
        rows = {tvg_id(r): r["name"] for r in output_channels(conn)}
        assert set(rows.values()) == set(NAMES)
        for hour in range(6, 32):
            now = MIDNIGHT + timedelta(hours=hour, minutes=33)
            monkeypatch.setattr(schedule, "scoreboard",
                                lambda lg, day, now=now: (_board(now) if day == "20270101" else []) if espn else None)
            output.build_epg(conn, now=now)
            shows = {}
            for p in ET.parse(config.OUT_DIR / output.EPG_FILE).getroot().iter("programme"):
                shows.setdefault(p.get("channel"), []).append(
                    (_parse_xmltv_time(p.get("start")), _parse_xmltv_time(p.get("stop")), p.findtext("title")))
            for tid, name in rows.items():
                team, kick = NAMES[name]
                start = MIDNIGHT + timedelta(hours=kick)
                blocks = sorted(shows[tid])
                assert all(a[1] == b[0] for a, b in zip(blocks, blocks[1:])), (name, now, blocks)
                on = [t for s, e, t in blocks if s <= now < e]
                assert len(on) == 1, (name, now, on)
                over = espn and now >= start + timedelta(hours=4, minutes=30)
                if not espn and now >= start + timedelta(hours=12, minutes=10):
                    assert on == [name[:8]], (name, now, on)             # nobody can confirm it: cleared
                    continue
                if now < start:
                    assert on[0].startswith("Upcoming: ") and team in on[0], (name, now, on)
                elif over:
                    assert on[0].startswith("Ended: ") and team in on[0], (name, now, on)
                else:
                    assert team in on[0] and ":" not in on[0].split("vs")[0].replace("Playoff:", "").replace("SkyCast+:", ""), (name, now, on)
                if not over:          # one block for the game, past its usual length; then over: never all night
                    game = [(s, e) for s, e, t in blocks if team in t and not t.startswith(("Upcoming", "Ended"))]
                    assert len(game) == 1 and game[0][1] >= start + timedelta(hours=5), (name, now, blocks)
                    assert game[0][1] <= start + timedelta(hours=7 if espn else 12, minutes=10), (name, now, game)
                    after = {t for s, _, t in blocks if s >= game[0][1]}
                    assert all(t.startswith("Ended: ") for t in after) if espn else after <= {name[:8]}, (name, now, after)


def test_alternate_broadcasts_keep_their_name():
    tag = eventguide.feed_tag
    assert tag("SkyCast+: #8 BYU vs. #1 Georgia") == "(SkyCast+)"
    assert tag("Field Pass with the Pat McAfee Show - #8 BYU vs. #1 Georgia") == "(Field Pass with the Pat McAfee Show)"
    assert tag("College Football Playoff: No. 11 Iowa vs. No. 3 Notre Dame") == ""
    assert tag("#8 BYU vs. #1 Georgia (Quarterfinal #3)") == ""


@pytest.mark.parametrize("when", [
    "@ 1 Jan 11:00 AM ET", "@ 1 January 11:00 AM ET", "@ 1st Jan 11:00 AM ET", "@ Fri 1 Jan 11:00 AM ET",
    "@ 1 Jan 2027 11:00 AM ET", "@ 1-Jan 11:00 AM ET", "@ 1-Jan-2027 11:00 AM ET", "@ 1 Jan - 11:00 AM ET",
    "@ 1 Jan at 11:00 AM ET", "(1 Jan 11:00 AM ET)", "| 1 Jan | 11:00 AM ET", "@ 11:00 AM ET 1 Jan",
    "@ 11:00 AM ET (1 Jan)", "@ Jan 1 at 11:00 AM ET", "@ 1/1 11:00 AM ET", "@ 1.1. 11:00 AM ET",
    "@ 01/01/2027 11:00 AM ET", "@ 1 Jan 11AM ET", "@ 1 Jan 11:00"])
def test_date_spellings_leave_nothing_on_the_team(when):
    now = datetime(2026, 12, 31, 18, 0, tzinfo=timezone.utc)                # the day before
    e = parse_event(f"NCAAF 01: College Football Playoff: {GAME} {when}", RULES, DEFAULT_SETTINGS, now)
    assert e.start == datetime(2027, 1, 1, 16, tzinfo=timezone.utc)
    assert artwork.split_teams(e.title) == ("Iowa", "Notre Dame")
    assert e.title == f"College Football Playoff: {GAME}"


def test_junk_after_an_at_sign_never_reaches_a_team_name():
    assert artwork.split_teams("Iowa vs. Notre Dame @ 1") == ("Iowa", "Notre Dame")
    assert artwork.split_teams("Lakers @ 76ers") == ("Lakers", "76ers")
    assert artwork.split_teams("Cowboys @ 49ers @ 3 Jan") == ("Cowboys", "49ers")
    now = datetime(2026, 12, 31, 18, 0, tzinfo=timezone.utc)
    for name, title in [("NBA 01: Lakers @ 76ers @ 1 Jan 12:30 PM ET", "Lakers @ 76ers"),
                        ("NFL 02: Cowboys @ 49ers 1/3 4:25 PM ET", "Cowboys @ 49ers"),
                        ("NBA 03: Lakers @ 76ers 7PM ET", "Lakers @ 76ers")]:
        assert parse_event(name, RULES, DEFAULT_SETTINGS, now).title == title
