import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import pytest

from tests.test_core import cats, env, provider, streams  # noqa: F401  (env is a fixture)

NOW = datetime(2026, 12, 27, 1, 48, tzinfo=timezone.utc)
GAME = "NFL Game Pass 03: Washington Commanders vs. Minnesota Vikings @ 26 Dec 07:45 PM ET"
BASE = "http://10.23.26.31:9199"


def test_split_teams():
    from app.artwork import split_teams
    assert split_teams("Washington Commanders vs. Minnesota Vikings") == ("Washington Commanders", "Minnesota Vikings")
    assert split_teams("Lions at Vikings (NFL | 4k - SNF)") == ("Lions", "Vikings")
    assert split_teams("Chiefs @ Bills (Week 16)") == ("Chiefs", "Bills")
    assert split_teams("#5 Ohio State vs (12) Michigan") == ("Ohio State", "Michigan")
    assert split_teams("Man Utd v Chelsea") == ("Man Utd", "Chelsea")
    assert split_teams("UFC 300") is None
    assert split_teams("Boxing Night") is None


def test_leagues():
    from app.artwork import DEFAULT_LEAGUES, find_league, parse_leagues
    leagues = parse_leagues(DEFAULT_LEAGUES)
    assert find_league(leagues, "NFL Game Pass 03", "") == "nfl"
    assert find_league(leagues, "Game 4", "INF. | USA | NBA League Pass") == "nba"
    assert find_league(leagues, "WNBA 02: Fever vs Sky", "") == "wnba"
    assert find_league(leagues, "College Football 07: Texas vs Ohio State", "") == "ncaaf"
    assert find_league(leagues, "Sky Sports Premier League", "") == "epl"
    assert find_league(leagues, "NFLX Originals", "Movies") is None
    assert find_league(leagues, "Fever vs Sky", "") is None


def test_urls():
    from app.artwork import urls
    u = urls(BASE + "/", "nfl", ("Washington Commanders", "Minnesota Vikings"))
    assert u["thumb"] == f"{BASE}/nfl/washington-commanders/minnesota-vikings/thumb?fallback=true"
    assert u["logo"] == f"{BASE}/nfl/washington-commanders/minnesota-vikings/logo?fallback=true"
    assert urls(BASE, "ncaaf", ("Texas A&M", "St. John's"))["logo"].startswith(f"{BASE}/ncaaf/texas-a-m/st-john-s/")


@pytest.fixture()
def built(env, tmp_path, monkeypatch):  # noqa: F811
    db, sync, output = env
    from app import artwork
    up = {"ok": True}
    monkeypatch.setattr(artwork, "available", lambda base: bool(base) and up["ok"])

    def build(url=BASE, logos="1"):
        with db.db() as conn:
            conn.execute("UPDATE settings SET value=? WHERE key='gamethumbs_url'", (url,))
            conn.execute("UPDATE settings SET value=? WHERE key='gamethumbs_logos'", (logos,))
            sync.apply_lineup(conn, provider(conn), cats("INF. | NFL Game Pass", "Movies"), streams([
                (3, 1, GAME, ""), (4, 1, "NFL Game Pass 04", ""), (9, 2, "Fever vs Sky 7PM ET", "")]))
            conn.execute("UPDATE channels SET logo='http://prov/logo.png'")
            output.build_playlist(conn)
            output.build_epg(conn, now=NOW)
        tree = ET.parse(tmp_path / "out" / "epg.xml")
        m3u = (tmp_path / "out" / output.PLAYLIST_BODY).read_text()
        return tree, m3u

    return build, up


def _icons(tree, channel):
    return {p.find("icon").get("src") if p.find("icon") is not None else None
            for p in tree.findall("programme") if p.get("channel") == channel}


def test_artwork_in_guide_and_logos(built):
    build, _ = built
    tree, m3u = build()
    thumb = f"{BASE}/nfl/washington-commanders/minnesota-vikings/thumb?fallback=true"
    logo = f"{BASE}/nfl/washington-commanders/minnesota-vikings/logo?fallback=true"
    assert _icons(tree, "p1.3") == {thumb}                       # every block of the game channel
    assert _icons(tree, "p1.4") == {None}                        # no game in the name: nothing
    assert _icons(tree, "p1.9") == {None}                        # no league keyword: nothing
    chan = {c.get("id"): c.find("icon").get("src") for c in tree.findall("channel")}
    assert chan["p1.3"] == logo and chan["p1.4"] == "http://prov/logo.png"
    assert f'tvg-logo="{logo}"' in m3u and m3u.count('tvg-logo="http://prov/logo.png"') == 2


def test_logo_swap_can_be_off(built):
    build, _ = built
    tree, m3u = build(logos="0")
    assert "/logo?" not in m3u and _icons(tree, "p1.3") != {None}


def test_nothing_changes_when_off_or_down(built):
    build, up = built
    for url, ok in (("", True), (BASE, False)):
        up["ok"] = ok
        tree, m3u = build(url=url)
        assert "game-thumbs" not in m3u and BASE not in m3u
        assert all(p.find("icon") is None for p in tree.findall("programme"))


def test_xtream_icons(built, env):  # noqa: F811
    build, _ = built
    build()
    db, _, _ = env
    from app import xtream_out
    with db.db() as conn:
        icons = {s["name"]: s["stream_icon"] for s in xtream_out.live_streams(conn)}
    assert icons[GAME].endswith("/nfl/washington-commanders/minnesota-vikings/logo?fallback=true")
    assert icons["NFL Game Pass 04"] == "http://prov/logo.png"
