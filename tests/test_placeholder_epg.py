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
    assert _titles(tmp_path, "p1.7") == ["NO EVENT", "NO EVENT"]
    assert _titles(tmp_path, "p1.20") == ["SportsCenter", "No Event"]
    assert stats["placeholder_replaced"] == 1 and stats["with_guide"] == 2
    assert not (tmp_path / "out" / "epg.xml.programmes.tmp").exists()


def test_placeholder_list_is_a_setting(env, tmp_path):  # noqa: F811
    db, sync, output = env
    _guide(tmp_path, [("gp3", -2, 2, "Nothing Scheduled")])
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("NFL Game Pass"), streams([(3, 1, GAME, "gp3")]))
        output.build_epg(conn, now=NOW)
        assert _titles(tmp_path, "p1.3") == ["Nothing Scheduled"]
        conn.execute("UPDATE settings SET value='Nothing Scheduled' WHERE key='epg_placeholder_titles'")
        output.build_epg(conn, now=NOW)
    assert "Washington Commanders vs. Minnesota Vikings" in _titles(tmp_path, "p1.3")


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
