import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import pytest

from tests.test_core import cats, env, provider, streams  # noqa: F401  (env is a fixture)

NOW = datetime(2026, 12, 27, 1, 48, tzinfo=timezone.utc)
GAME = "NFL Game Pass 03: Washington Commanders vs. Minnesota Vikings @ 26 Dec 07:45 PM ET"
BASE = "http://10.23.26.31:9199"
SERVED = "http://coaltv.lan:8282/out/TOKEN/art"   # what an app's request fills in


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


def test_artwork_in_guide_and_logos(built, env):  # noqa: F811
    build, _ = built
    tree, body = build()
    _, _, output = env
    # Built files hold a stand-in address; serving fills in CoalTV's own, as the app reached it.
    assert "coaltv-art.invalid" in body and BASE not in body
    m3u = output.playlist_text("http://x/epg.xml", SERVED)
    tree = ET.parse(output.epg_file(SERVED))
    thumb = f"{SERVED}/nfl/washington-commanders/minnesota-vikings/thumb.png"
    logo = f"{SERVED}/nfl/washington-commanders/minnesota-vikings/logo.png"
    assert _icons(tree, "p1.3") == {thumb}                       # every block of the game channel
    assert _icons(tree, "p1.4") == {None}                        # no game in the name: nothing
    assert _icons(tree, "p1.9") == {None}                        # no league keyword: nothing
    chan = {c.get("id"): c.find("icon").get("src") for c in tree.findall("channel")}
    assert chan["p1.3"] == logo and chan["p1.4"] == "http://prov/logo.png"
    assert f'tvg-logo="{logo}"' in m3u and m3u.count('tvg-logo="http://prov/logo.png"') == 2


def test_logo_swap_can_be_off(built):
    build, _ = built
    tree, m3u = build(logos="0")
    assert "coaltv-art.invalid" not in m3u and _icons(tree, "p1.3") != {None}


def test_nothing_changes_when_off_or_down(built):
    build, up = built
    for url, ok in (("", True), (BASE, False)):
        up["ok"] = ok
        tree, m3u = build(url=url)
        assert "coaltv-art" not in m3u and BASE not in m3u
        assert all(p.find("icon") is None for p in tree.findall("programme"))
        from app import config, output
        assert output.epg_file(SERVED) == config.OUT_DIR / output.EPG_FILE   # served as built


def test_xtream_icons(built, env):  # noqa: F811
    build, _ = built
    build()
    db, _, _ = env
    from app import xtream_out
    with db.db() as conn:
        icons = {s["name"]: s["stream_icon"] for s in xtream_out.live_streams(conn, art_base=SERVED)}
    assert icons[GAME] == f"{SERVED}/nfl/washington-commanders/minnesota-vikings/logo.png"
    assert icons["NFL Game Pass 04"] == "http://prov/logo.png"


def test_guide_copies_per_address_and_gzip(built, env):  # noqa: F811
    import gzip
    build, _ = built
    build()
    _, _, output = env
    a = output.epg_file("http://192.168.1.5:8282/out/T/art")
    b = output.epg_file("http://coaltv.tail1234.ts.net:8282/out/T/art", gz=True)
    assert "http://192.168.1.5:8282/out/T/art/nfl/" in a.read_text()
    assert b"coaltv.tail1234.ts.net:8282/out/T/art/nfl/" in gzip.decompress(b.read_bytes())
    assert output.epg_file("http://192.168.1.5:8282/out/T/art") == a          # reused until the next build
    build()
    assert not a.exists()                                                     # a new build drops old copies


def test_picture_route_fetches_once_and_caches(built, env, monkeypatch):  # noqa: F811
    import httpx
    from fastapi.testclient import TestClient
    build, _ = built
    build()
    db, _, _ = env
    from app import artwork, main
    png = b"\x89PNG\r\n\x1a\n" + b"fake"
    calls = []

    def fake_get(url, params=None, **kw):
        calls.append((url, params))
        return httpx.Response(200, content=png)

    monkeypatch.setattr(artwork.httpx, "get", fake_get)
    with db.db() as conn:
        token = db.get_settings(conn)["output_token"]
    c = TestClient(main.app)
    url = f"/out/{token}/art/nfl/washington-commanders/minnesota-vikings/thumb.png"
    r = c.get(url)
    assert r.status_code == 200 and r.content == png and r.headers["content-type"] == "image/png"
    assert calls == [(f"{BASE}/nfl/washington-commanders/minnesota-vikings/thumb", {"fallback": "true"})]
    assert c.get(url).content == png and len(calls) == 1                     # second time from the copy
    assert c.get(f"/out/{token}/art/ncaa/football/texas/ohio-state/logo.png").status_code == 200
    assert calls[-1][0] == f"{BASE}/ncaa/football/texas/ohio-state/logo"
    assert c.get(f"/out/wrong/art/nfl/a/b/thumb.png").status_code in (401, 403, 404)
    assert c.get(f"/out/{token}/art/nfl/a/b/raw.png").status_code == 404     # only thumb and logo
    assert c.get(f"/out/{token}/art/nfl/a/..%2F..%2Fx/thumb.png").status_code == 404

    def down(url, params=None, **kw):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(artwork.httpx, "get", down)
    assert c.get(url).status_code == 200                                      # cached copy still served
    assert c.get(f"/out/{token}/art/nfl/x/y/thumb.png").status_code == 404    # nothing cached: not found


def test_cache_stats_and_clearing(env, tmp_path):  # noqa: F811
    import os
    import time
    from fastapi.testclient import TestClient
    from app import artwork, main
    d = artwork.cache_dir()
    d.mkdir(parents=True, exist_ok=True)
    now = time.time()
    ages_h = {"a": 2, "b": 30, "c": 100, "d": 200}          # hours since saved
    for name, h in ages_h.items():
        f = d / f"{name}.png"
        f.write_bytes(b"x" * 1000)
        os.utime(f, (now - h * 3600, now - h * 3600))

    s = artwork.cache_stats(now)
    assert s["count"] == 4 and s["bytes"] == 4000
    assert [(b["label"], b["count"]) for b in s["buckets"]] == [
        ("Today", 1), ("1–3 days", 1), ("3–7 days", 1), ("7–14 days", 1)]

    assert artwork.clear_cache("older:168", now) == {"count": 1, "bytes": 1000}     # d
    assert artwork.clear_cache("newer:24", now)["count"] == 1                        # a
    assert sorted(f.name for f in d.glob("*.png")) == ["b.png", "c.png"]
    assert artwork.clear_cache("older:72", now)["count"] == 1                        # c

    c = TestClient(main.app)
    assert c.get("/api/art/cache").json()["count"] == 1
    r = c.post("/api/art/cache/clear", json={"mode": "all"}).json()
    assert r["ok"] and r["removed"]["count"] == 1 and r["stats"]["count"] == 0
    assert c.post("/api/art/cache/clear", json={"mode": "rm -rf"}).json()["ok"] is False
