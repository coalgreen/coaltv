import sqlite3
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from tests.test_core import cats, env, provider, streams  # noqa: F401  (env is a fixture)

NOW = datetime(2026, 12, 27, 1, 48, tzinfo=timezone.utc)   # Sat Dec 26, 6:48 PM in Phoenix
GAME = "NFL Game Pass 03: Washington Commanders vs. Minnesota Vikings @ 26 Dec 07:45 PM ET"


def _guide(tmp_path, entries):
    fmt = "%Y%m%d%H%M%S +0000"
    body = "".join(
        f'<programme start="{(NOW + timedelta(hours=a)).strftime(fmt)}" stop="{(NOW + timedelta(hours=b)).strftime(fmt)}"'
        f' channel="{ch}"><title>{title}</title></programme>'
        for ch, a, b, title in entries)
    (tmp_path / "epg").mkdir(exist_ok=True)
    (tmp_path / "epg" / "1.xml").write_text(f'<?xml version="1.0"?><tv>{body}</tv>')


def _titles(tmp_path, channel):
    tree = ET.parse(tmp_path / "out" / "epg.xml")
    return [p.findtext("title") for p in tree.findall("programme") if p.get("channel") == channel]


def test_placeholder_guide_replaced_when_name_has_event(env, tmp_path):  # noqa: F811
    db, sync, output = env
    _guide(tmp_path, [
        ("gp3", -2, 2, "No Event Today"), ("gp3", 2, 6, "No Event Today"),      # name has a game: replaced
        ("gp7", -2, 2, "NO EVENT"), ("gp7", 2, 4, "NO EVENT"),                  # no game in name: kept
        ("espn", -1, 1, "SportsCenter"), ("espn", 1, 3, "No Event"),            # real guide: kept as is
    ])
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("NFL Game Pass", "Sports"), streams([
            (3, 1, GAME, "gp3"), (7, 1, "NFL Game Pass 07", "gp7"), (20, 2, "ESPN", "espn")]))
        stats = output.build_epg(conn, now=NOW)

    game = _titles(tmp_path, "p1.3")
    assert "Washington Commanders vs. Minnesota Vikings" in game and "No Event Today" not in game
    assert any(t.startswith("Upcoming:") for t in game)
    gp7 = _titles(tmp_path, "p1.7")
    assert gp7[:2] == ["NO EVENT", "NO EVENT"] and set(gp7[2:]) == {"NFL Game Pass 07"}   # filled after it ends
    espn = _titles(tmp_path, "p1.20")
    assert espn[:2] == ["SportsCenter", "No Event"] and set(espn[2:]) == {"ESPN"}
    assert stats["placeholder_replaced"] == 1 and stats["with_guide"] == 2 and stats["gaps_filled"] == 2
    assert not (tmp_path / "out" / "epg.xml.programmes.tmp").exists()


def test_placeholder_list_is_a_setting(env, tmp_path):  # noqa: F811
    """The placeholder list decides which provider titles can't be a game's title on game channels."""
    db, sync, output = env
    _guide(tmp_path, [("gp3", -2, 2, "Game Off")])
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("NFL Game Pass"), streams([(3, 1, GAME, "gp3")]))
        output.build_epg(conn, now=NOW)
        assert "Game Off" in _titles(tmp_path, "p1.3")
        conn.execute("UPDATE settings SET value='Game Off' WHERE key='epg_placeholder_titles'")
        output.build_epg(conn, now=NOW)
    titles = _titles(tmp_path, "p1.3")
    assert "Washington Commanders vs. Minnesota Vikings" in titles and "Game Off" not in titles


def test_day_month_dates(env):  # noqa: F811
    from app.db import DEFAULT_RULES, DEFAULT_SETTINGS
    from app.dummy import parse_event
    rules = [{"id": i, "name": n, "pattern": p, "enabled": 1} for i, (n, p) in enumerate(DEFAULT_RULES)]
    ev = parse_event(GAME, rules, DEFAULT_SETTINGS, NOW)
    assert ev.title == "Washington Commanders vs. Minnesota Vikings"
    assert ev.start.isoformat() == "2026-12-26T19:45:00-05:00" and ev.rule == "Date as 26 Dec + time"
    ev = parse_event("NFL Game Pass 05: Chicago Bears vs. Green Bay Packers @ 28 Dec 01:00 PM ET",
                     rules, DEFAULT_SETTINGS, NOW)
    assert ev.start.isoformat() == "2026-12-28T13:00:00-05:00"
    ev = parse_event("EPL: Arsenal v Spurs Sat 3rd Jan 2027 12:30 UK", rules, DEFAULT_SETTINGS, NOW)
    assert ev.start.isoformat() == "2027-01-03T12:30:00+00:00"


def test_existing_install_gets_new_rule_once(env, tmp_path):  # noqa: F811
    db, _, _ = env
    # An install from before this rule existed: four rules, no rules_version.
    with db.db() as conn:
        conn.execute("DELETE FROM dummy_rules WHERE name='Date as 26 Dec + time'")
        conn.execute("DELETE FROM settings WHERE key='rules_version'")
        conn.execute("UPDATE dummy_rules SET position = rowid")
    db.init_db()
    with db.db() as conn:
        names = [r["name"] for r in conn.execute("SELECT name FROM dummy_rules ORDER BY position, id")]
    assert names.index("Date as 26 Dec + time") == names.index("Time only with AM/PM (today)") - 1
    # Deleting it afterwards sticks.
    with db.db() as conn:
        conn.execute("DELETE FROM dummy_rules WHERE name='Date as 26 Dec + time'")
    db.init_db()
    with db.db() as conn:
        assert not conn.execute("SELECT 1 FROM dummy_rules WHERE name='Date as 26 Dec + time'").fetchone()


def test_partial_provider_guide_is_filled(env, tmp_path):  # noqa: F811
    """RedZone: the provider's guide stopped last night, the name has today's time."""
    db, sync, output = env
    _guide(tmp_path, [("rz", -10, -6, "NFL RedZone Pregame"), ("gp12", -10, -6, "NO EVENT"),
                      ("late", 5, 9, "Tomorrow Show")])
    redzone = "NFL Game Pass 01: NFL RedZone @ Dec 27 01:00 PM ET"
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("NFL Game Pass"), streams([
            (1, 1, redzone, "rz"), (12, 1, "NFL Game Pass 12: NO EVENT", "gp12"), (40, 1, "Late Starter", "late")]))
        output.build_epg(conn, now=NOW)
    tree = ET.parse(tmp_path / "out" / "epg.xml")

    def at(channel, when):
        for p in tree.findall("programme"):
            if p.get("channel") == channel:
                s = datetime.strptime(p.get("start"), "%Y%m%d%H%M%S %z")
                e = datetime.strptime(p.get("stop"), "%Y%m%d%H%M%S %z")
                if s <= when < e:
                    return p.findtext("title")
    # Game channel: CoalTV builds it around the game; last night's provider entry isn't this game.
    assert at("p1.1", NOW - timedelta(hours=8)) == "Upcoming: NFL RedZone"
    assert at("p1.1", NOW + timedelta(hours=1)) == "Upcoming: NFL RedZone"           # filled from the name
    assert at("p1.12", NOW + timedelta(hours=1)) == "NO EVENT"                       # name-only filler
    assert at("p1.40", NOW + timedelta(hours=1)) == "Late Starter"                   # nothing on now: filled
    assert at("p1.40", NOW + timedelta(hours=6)) == "Tomorrow Show"
    for ch in ("p1.1", "p1.12", "p1.40"):                                            # no overlaps
        spans = sorted((p.get("start"), p.get("stop")) for p in tree.findall("programme") if p.get("channel") == ch)
        assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:])), ch


def test_bracket_tags_dropped_from_titles(env):  # noqa: F811
    from app.db import DEFAULT_RULES, DEFAULT_SETTINGS
    from app.dummy import parse_event
    rules = [{"id": i, "name": n, "pattern": p, "enabled": 1} for i, (n, p) in enumerate(DEFAULT_RULES)]
    ev = parse_event("NFL Game Pass 11: [4K] Jacksonville Jaguars vs Dallas Cowboys @ Dec 27 04:25 PM ET",
                     rules, DEFAULT_SETTINGS, NOW)
    assert ev.title == "Jacksonville Jaguars vs Dallas Cowboys"


def _at(tree, channel, when):
    for p in tree.findall("programme"):
        if p.get("channel") == channel:
            s = datetime.strptime(p.get("start"), "%Y%m%d%H%M%S %z")
            e = datetime.strptime(p.get("stop"), "%Y%m%d%H%M%S %z")
            if s <= when < e:
                return p.findtext("title")


def test_undrawable_provider_entries_dont_count(env, tmp_path):  # noqa: F811
    """NCAAF 02/03 on Dec 30: provider entries with no title or no end time leave the name's game in charge."""
    db, sync, output = env
    fmt = "%Y%m%d%H%M%S +0000"
    now = datetime(2026, 12, 31, 1, 40, tzinfo=timezone.utc)                 # Wed Dec 30, 6:40 PM Phoenix
    t = lambda h: (now + timedelta(hours=h)).strftime(fmt)                   # noqa: E731
    (tmp_path / "epg").mkdir(exist_ok=True)
    (tmp_path / "epg" / "1.xml").write_text(
        '<?xml version="1.0"?><tv>'
        # 02: provider entries with an empty title over the game and after it
        f'<programme start="{t(-6)}" stop="{t(0.33)}" channel="n2"><title></title></programme>'
        # 03: provider entry with no stop, and one with a time format apps choke on
        f'<programme start="{t(-2)}" channel="n3"><title>College Football</title></programme>'
        f'<programme start="{t(-2)[:14]}" stop="{t(1)[:14]}" channel="n3"><title>  </title></programme>'
        # 05: a real provider programme on at the game's start: kept
        f'<programme start="{t(-3)}" stop="{t(1)}" channel="n5"><title>Bowl Game: Texas at Oregon</title></programme>'
        "</tv>")
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("NCAAF"), streams([
            (2, 1, "NCAAF 02: Penn State vs. #24 Kentucky @ 30 Dec 03:00 PM ET", "n2"),
            (3, 1, "NCAAF 03: College Football Playoff: No. 7 Miami vs. No. 2 Utah @ 30 Dec 06:30 PM ET", "n3"),
            (5, 1, "NCAAF 05: Texas vs Oregon @ 30 Dec 07:00 PM ET", "n5")]))
        output.build_epg(conn, now=now)
    tree = ET.parse(tmp_path / "out" / "epg.xml")
    # No ESPN here: the name's 1:00 PM (Phoenix) plus the 6-hour fallback; after that it isn't known to be over, so it stays.
    assert _at(tree, "p1.2", now) == "Penn State vs. #24 Kentucky"
    assert _at(tree, "p1.2", now + timedelta(minutes=30)) == "Penn State vs. #24 Kentucky"
    assert _at(tree, "p1.3", now) == "College Football Playoff: No. 7 Miami vs. No. 2 Utah"
    assert _at(tree, "p1.5", now) == "Bowl Game: Texas at Oregon"                           # provider's own
    assert _at(tree, "p1.5", now + timedelta(hours=3)) is not None                          # and filled after
    for p in tree.findall("programme"):                                                     # every entry drawable
        s = datetime.strptime(p.get("start"), "%Y%m%d%H%M%S %z")
        e = datetime.strptime(p.get("stop"), "%Y%m%d%H%M%S %z")
        assert e > s and (p.findtext("title") or "").strip()


def test_provider_game_entry_near_named_time_is_kept_and_holes_filled(env, tmp_path):  # noqa: F811
    """Miami vs Utah: the name says 6:30 PM ET, the provider's own entry starts at kickoff an hour later."""
    db, sync, output = env
    fmt = "%Y%m%d%H%M%S +0000"
    now = datetime(2026, 12, 31, 2, 20, tzinfo=timezone.utc)                 # Wed 7:20 PM Phoenix
    named = datetime(2026, 12, 30, 23, 30, tzinfo=timezone.utc)              # 6:30 PM ET = 4:30 PM Phoenix
    t = lambda d, h: (d + timedelta(hours=h)).strftime(fmt)                  # noqa: E731
    (tmp_path / "epg").mkdir(exist_ok=True)
    (tmp_path / "epg" / "1.xml").write_text(
        '<?xml version="1.0"?><tv>'
        # attributes in an unusual order, game entry an hour after the named time, a hole before it
        f'<programme channel="n3" stop="{t(named, -1)}" start="{t(named, -4)}"><title>College Football Pregame</title></programme>'
        f'<programme channel="n3" stop="{t(named, 4.5)}" start="{t(named, 1)}"><title>Utah vs. Miami</title></programme>'
        "</tv>")
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("NCAAF"), streams([
            (3, 1, "NCAAF 03: College Football Playoff: No. 7 Miami vs. No. 2 Utah @ 30 Dec 06:30 PM ET", "n3")]))
        stats = output.build_epg(conn, now=now)
    tree = ET.parse(tmp_path / "out" / "epg.xml")
    # No ESPN here: the provider's game entry gives the title and the times; the rest is CoalTV's.
    assert _at(tree, "p1.3", now) == "Utah vs. Miami"
    assert _at(tree, "p1.3", named - timedelta(hours=2)) == "Upcoming: Utah vs. Miami"
    assert _at(tree, "p1.3", named + timedelta(minutes=30)) == "Upcoming: Utah vs. Miami"   # provider's kickoff
    assert _at(tree, "p1.3", named + timedelta(hours=5.9)) == "Utah vs. Miami"   # kickoff + usual 4 h + 1 h
    assert _at(tree, "p1.3", named + timedelta(hours=6.5)) == "Ended: Utah vs. Miami"
    assert stats["event_titles"]["provider"] == 1
    spans = sorted((p.get("start"), p.get("stop")) for p in tree.findall("programme") if p.get("channel") == "p1.3")
    assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:]))                           # no overlaps
