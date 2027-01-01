"""The provider moves a postponed game to another channel: the guide follows the names, whatever the channel."""
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from app import schedule
from tests.test_core import cats, env, provider, streams  # noqa: F401
from tests.test_postponed import KICK, OLD, TITLE, _ev

NEW = KICK + timedelta(hours=20)
OLD_NAME = "NCAAF 05: #5 Texas vs. #4 Wake Forest (Quarterfinal #4) @ 1 Jan 08:10 PM ET"
NEW_NAME = "#5 Texas vs. #4 Wake Forest (Quarterfinal #4) @ 2 Jan 04:10 PM ET"


def test_guide_follows_the_game_between_channels(env, tmp_path, monkeypatch):  # noqa: F811
    from app import config
    db, sync, output = env
    now = datetime(2027, 1, 1, 19, 0, tzinfo=timezone.utc)
    board = {"20270101": [OLD], "20270102": [_ev(NEW)]}
    monkeypatch.setattr(schedule, "scoreboard", lambda league, day: board.get(day, []))

    def build(rows):
        with db.db() as conn:
            sync.apply_lineup(conn, provider(conn), cats("USA | NCAAF"), streams(rows))
            output.build_epg(conn, now=now)
            output.build_playlist(conn)
            names = {output.tvg_id(r): r["name"] for r in output.output_channels(conn)}
        out = {}
        for p in ET.parse(config.OUT_DIR / output.EPG_FILE).getroot().iter("programme"):
            out.setdefault(names[p.get("channel")][:8], []).append(p.findtext("title"))
        return out

    g = build([(5, 1, OLD_NAME, ""), (7, 1, "NCAAF 07: NO EVENT", "")])
    assert g["NCAAF 05"][:2] == [f"Upcoming: {TITLE}", TITLE]
    # Moved to a channel that already exists; the old one is emptied
    g = build([(5, 1, "NCAAF 05: NO EVENT", ""), (7, 1, f"NCAAF 07: {NEW_NAME}", "")])
    assert g["NCAAF 07"][:2] == [f"Upcoming: {TITLE}", TITLE]
    assert not any("Texas" in t for t in g["NCAAF 05"])
    # Moved to a brand new channel; the old one is gone
    g = build([(7, 1, "NCAAF 07: NO EVENT", ""), (99, 1, f"NCAAF 09: {NEW_NAME}", "")])
    assert g["NCAAF 09"][:2] == [f"Upcoming: {TITLE}", TITLE] and "NCAAF 05" not in g
    # New channel added, old one left with its old name: both point at the real kickoff
    g = build([(5, 1, OLD_NAME, ""), (99, 1, f"NCAAF 09: {NEW_NAME}", "")])
    assert g["NCAAF 05"][:2] == g["NCAAF 09"][:2] == [f"Upcoming: {TITLE}", TITLE]


def test_ended_stays_until_the_channel_is_renamed(env, tmp_path, monkeypatch):  # noqa: F811
    """The provider leaves Thursday's finished game in the name for days, then puts the next one in."""
    from app import config
    from tests.test_eventguide import _at

    def game(date, away, home, done):
        def side(where, full):
            loc, nick = full.rsplit(" ", 1)
            return {"homeAway": where, "team": {"displayName": full, "location": loc, "name": nick}}
        return {"date": date, "name": f"{away} at {home}",
                "status": {"type": {"state": "post" if done else "pre", "completed": done,
                                    "detail": "Final/OT" if done else "Scheduled"}},
                "competitions": [{"competitors": [side("home", home), side("away", away)]}]}
    board = {"20261231": [game("2027-01-01T01:15Z", "Baltimore Ravens", "Cincinnati Bengals", True)],
             "20270103": [game("2027-01-03T18:00Z", "New Orleans Saints", "Atlanta Falcons", False)]}
    monkeypatch.setattr(schedule, "scoreboard", lambda league, day: board.get(day, []))
    db, sync, output = env

    def build(name, now):
        with db.db() as conn:
            sync.apply_lineup(conn, provider(conn), cats("NFL Game Pass"), streams([(1, 1, name, "")]))
            output.build_epg(conn, now=now)
        return ET.parse(config.OUT_DIR / output.EPG_FILE)
    old = "NFL Game Pass 01: Baltimore Ravens vs Cincinnati Bengals @ Dec 31 08:15 PM ET"
    for day, hour in [(1, 6), (1, 19), (2, 12), (3, 9)]:
        now = datetime(2027, 1, day, hour, tzinfo=timezone.utc)
        tree = build(old, now)
        ended = [p for p in tree.findall("programme") if p.findtext("title").startswith("Ended")]
        assert len(ended) == 1                                                # one long block, not many short ones
        for ahead in (0, 10, 30):
            assert _at(tree, "p1.1", now + timedelta(hours=ahead))[0] == "Ended: Baltimore Ravens at Cincinnati Bengals"
    now = datetime(2027, 1, 3, 9, tzinfo=timezone.utc)
    tree = build("NFL Game Pass 01: New Orleans Saints vs Atlanta Falcons @ Jan 3 01:00 PM ET", now)
    assert _at(tree, "p1.1", now)[0] == "Upcoming: New Orleans Saints at Atlanta Falcons"
    assert not [p for p in tree.findall("programme") if "Ravens" in p.findtext("title")]


def test_an_app_that_never_refreshes_still_sees_ended(env, tmp_path, monkeypatch):  # noqa: F811
    """One guide download before kickoff has to be right on its own, like a cable guide."""
    from app import config
    from tests.test_eventguide import _at
    monkeypatch.setattr(schedule, "scoreboard", lambda league, day: [_ev(KICK)] if day == "20270101" else [])
    db, sync, output = env
    morning = KICK - timedelta(hours=9)
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("USA | NCAAF"), streams([(5, 1, OLD_NAME, "")]))
        output.build_epg(conn, now=morning)
    tree = ET.parse(config.OUT_DIR / output.EPG_FILE)
    for hours, want in [(-9, f"Upcoming: {TITLE}"), (-1, f"Upcoming: {TITLE}"), (0, TITLE), (3, TITLE), (4.9, TITLE),
                        (5, f"Ended: {TITLE}"), (12, f"Ended: {TITLE}"), (24, f"Ended: {TITLE}")]:
        assert _at(tree, "p1.5", KICK + timedelta(hours=hours))[0] == want, hours
    assert len(tree.findall("programme")) == 3


def test_a_late_start_isnt_called_ended(env, tmp_path, monkeypatch):  # noqa: F811
    """Kickoff time has passed but ESPN still says it hasn't started (weather): never "Ended"."""
    from app import config
    from tests.test_eventguide import _at
    monkeypatch.setattr(schedule, "scoreboard", lambda league, day: [_ev(KICK)] if day == "20270101" else [])
    db, sync, output = env
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("USA | NCAAF"), streams([(5, 1, OLD_NAME, "")]))
        for hours in (1, 4, 6, 9):
            now = KICK + timedelta(hours=hours)
            output.build_epg(conn, now=now)
            tree = ET.parse(config.OUT_DIR / output.EPG_FILE)
            assert _at(tree, "p1.5", now)[0] == _at(tree, "p1.5", now + timedelta(hours=4))[0] == TITLE
