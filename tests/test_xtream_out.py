import base64
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from tests.test_core import cats, env, provider, streams  # noqa: F401  (env is a fixture)


@pytest.fixture()
def client(env, tmp_path):  # noqa: F811
    db, sync, output = env
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    real = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    fmt = "%Y%m%d%H%M%S +0000"
    (tmp_path / "epg").mkdir(exist_ok=True)
    (tmp_path / "epg" / "1.xml").write_text(
        '<?xml version="1.0"?><tv>'
        f'<programme start="{(real - timedelta(hours=1)).strftime(fmt)}" stop="{(real + timedelta(minutes=30)).strftime(fmt)}"'
        ' channel="ESPN.us"><title>On now</title><desc>Live</desc></programme>'
        f'<programme start="{(real + timedelta(minutes=30)).strftime(fmt)}" stop="{(real + timedelta(hours=2)).strftime(fmt)}"'
        ' channel="ESPN.us"><title>Next up</title></programme>'
        "</tv>"
    )
    with db.db() as conn:
        conn.execute(
            "INSERT INTO providers(id, name, label, base_url, username, password, chno_start)"
            " VALUES (2, 'Prov B', 'B', 'http://b.example', 'bu', 'bp', 5000)"
        )
        sync.apply_lineup(conn, provider(conn), cats("PPV", "Sports", "Junk"), streams([
            (10, 1, "PPV 01: UFC 300 12/21 7PM ET", ""),
            (20, 2, "ESPN", "ESPN.us"),
            (30, 3, "Junk TV", ""),
        ]))
        b = conn.execute("SELECT * FROM providers WHERE id=2").fetchone()
        # Provider B reuses stream id 20: CoalTV's ids must still be unique.
        sync.apply_lineup(conn, b, cats("Sports"), streams([(20, 1, "TSN", "")]))
        conn.execute("UPDATE groups SET enabled=0 WHERE name='Junk'")
        token = db.get_settings(conn)["output_token"]
        output.build_playlist(conn)
        output.build_epg(conn, now=now)
    from app import main, xtream_out
    xtream_out._index.update(mtime=None, by_channel={})
    return TestClient(main.app, follow_redirects=False), token


def test_login(client):
    c, token = client
    bad = c.get("/player_api.php", params={"username": "x", "password": "nope"}).json()
    assert bad["user_info"]["auth"] == 0
    ok = c.get("/player_api.php", params={"username": "tv", "password": token}).json()
    assert ok["user_info"]["auth"] == 1 and ok["user_info"]["status"] == "Active"
    assert ok["server_info"]["url"] == "testserver"
    # Some apps POST the login as a form.
    assert c.post("/player_api.php", data={"username": "tv", "password": token}).json()["user_info"]["auth"] == 1


def test_categories_and_streams(client):
    c, token = client
    q = {"username": "tv", "password": token}
    cats_ = c.get("/player_api.php", params={**q, "action": "get_live_categories"}).json()
    assert [x["category_name"] for x in cats_] == ["A | PPV", "A | Sports", "B | Sports"]
    live = c.get("/player_api.php", params={**q, "action": "get_live_streams"}).json()
    assert [s["name"] for s in live] == ["PPV 01: UFC 300 12/21 7PM ET", "ESPN", "TSN"]
    assert len({s["stream_id"] for s in live}) == 3
    espn = live[1]
    assert espn["epg_channel_id"] == "p1.20" and espn["num"] == 1001 and espn["stream_type"] == "live"
    only = c.get("/player_api.php", params={**q, "action": "get_live_streams",
                                            "category_id": cats_[2]["category_id"]}).json()
    assert [s["name"] for s in only] == ["TSN"]
    assert c.get("/player_api.php", params={**q, "action": "get_vod_streams"}).json() == []
    assert c.get("/player_api.php", params={**q, "action": "get_series"}).json() == []


def test_stream_redirects_to_provider(client):
    c, token = client
    live = c.get("/player_api.php", params={"username": "tv", "password": token, "action": "get_live_streams"}).json()
    espn, tsn = live[1]["stream_id"], live[2]["stream_id"]
    r = c.get(f"/live/tv/{token}/{espn}.ts")
    assert r.status_code == 302 and r.headers["location"] == "http://a.example:8080/live/u/p%40ss/20.ts"
    assert c.get(f"/live/tv/{token}/{tsn}.m3u8").headers["location"] == "http://b.example/live/bu/bp/20.m3u8"
    assert c.get(f"/live/tv/wrong/{espn}.ts").status_code == 401
    assert c.get(f"/live/tv/{token}/99999.ts").status_code == 404


def test_short_epg(client):
    c, token = client
    live = c.get("/player_api.php", params={"username": "tv", "password": token, "action": "get_live_streams"}).json()
    q = {"username": "tv", "password": token, "stream_id": live[1]["stream_id"]}
    short = c.get("/player_api.php", params={**q, "action": "get_short_epg"}).json()["epg_listings"]
    titles = [base64.b64decode(p["title"]).decode() for p in short]
    assert titles[:2] == ["On now", "Next up"]      # then the filler after the provider's guide ends
    assert short[0]["now_playing"] == 1 and base64.b64decode(short[0]["description"]).decode() == "Live"
    one = c.get("/player_api.php", params={**q, "action": "get_short_epg", "limit": 1}).json()["epg_listings"]
    assert len(one) == 1
    # Channels without guide data get the dummy guide, same as the XMLTV.
    q["stream_id"] = live[0]["stream_id"]
    assert c.get("/player_api.php", params={**q, "action": "get_simple_data_table"}).json()["epg_listings"]


def test_xmltv_and_get_php(client):
    c, token = client
    assert c.get("/xmltv.php", params={"username": "tv", "password": "nope"}).status_code == 401
    xml = c.get("/xmltv.php", params={"username": "tv", "password": token})
    assert xml.status_code == 200 and 'channel id="p1.20"' in xml.text
    m3u = c.get("/get.php", params={"username": "tv", "password": token, "type": "m3u_plus"}).text
    assert m3u.startswith("#EXTM3U") and "/xmltv.php?username=tv&amp;password=" not in m3u
    assert f"xmltv.php?username=tv&password={token}" in m3u
