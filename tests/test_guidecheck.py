from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from tests.test_core import cats, env, provider, streams  # noqa: F401  (env is a fixture)

NOW = datetime(2026, 12, 31, 2, 0, tzinfo=timezone.utc)


def _setup(db, sync, output, tmp_path):
    fmt = "%Y%m%d%H%M%S +0000"
    t = lambda h: (NOW + timedelta(hours=h)).strftime(fmt)              # noqa: E731
    (tmp_path / "epg").mkdir(exist_ok=True)
    (tmp_path / "epg" / "1.xml").write_text(
        '<?xml version="1.0"?><tv>'
        f'<programme start="{t(-1)}" stop="{t(1)}" channel="espn"><title>SportsCenter</title></programme>'
        f'<programme start="{t(2)}" stop="{t(3)}" channel="espn"><title>NFL Live</title></programme>'
        f'<programme start="{t(-2)}" stop="{t(2)}" channel="gp"><title>NO EVENT</title></programme>'
        f'<programme start="{t(2)}" channel="gp"><title></title></programme>'
        "</tv>")
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("Sports", "NFL Game Pass"), streams([
            (20, 1, "ESPN", "espn"),
            (30, 2, "NFL Game Pass 03: Bears vs Packers @ 31 Dec 01:00 PM ET", "gp"),
            (40, 2, "NFL Game Pass 09", "")]))
        output.build_epg(conn, now=NOW)
        ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM channels")}
    return ids


def test_guide_check(env, tmp_path):  # noqa: F811
    db, sync, output = env
    ids = _setup(db, sync, output, tmp_path)
    from app import guidecheck
    with db.db() as conn:
        espn = guidecheck.check(conn, ids["ESPN"], now=NOW)
        gp = guidecheck.check(conn, ids["NFL Game Pass 03: Bears vs Packers @ 31 Dec 01:00 PM ET"], now=NOW)
        none = guidecheck.check(conn, ids["NFL Game Pass 09"], now=NOW)
        assert guidecheck.check(conn, 99999) is None
        found = guidecheck.search(conn, "game pass")

    assert espn["verdict"].startswith("The provider's guide is used")
    assert [p["title"] for p in espn["provider"]] == ["SportsCenter", "NFL Live"]
    sources = {p["title"]: p["source"] for p in espn["coaltv"]}
    assert sources["SportsCenter"] == "provider" and sources["NFL Live"] == "provider"
    assert "coaltv" in sources.values()                                    # the hole between them, filled

    flags = {p["title"]: p["flags"] for p in gp["provider"]}
    assert flags["NO EVENT"] == ["placeholder"] and flags[""] == ["blank title", "no end time"]
    assert gp["verdict"].startswith("Game channel") and "the channel name" in gp["verdict"]
    assert gp["event"]["title"] == "Bears vs Packers"
    assert all(p["source"] == "coaltv" for p in gp["coaltv"])
    assert gp["espn_note"]                                                 # ESPN stubbed out in tests

    assert none["provider_guide_id"] is None and "no guide" in none["verdict"]
    assert none["coaltv"] and none["coaltv"][0]["title"] == "NFL Game Pass 09"
    assert [c["name"] for c in found][:1] and all("Game Pass" in c["name"] for c in found)


def test_guide_check_pages(env, tmp_path):  # noqa: F811
    db, sync, output = env
    ids = _setup(db, sync, output, tmp_path)
    from app import main
    c = TestClient(main.app)
    assert c.get("/guide-check").status_code == 200
    assert len(c.get("/api/guide-check/search", params={"q": "ESPN"}).json()) == 1
    r = c.get(f"/api/guide-check/{ids['ESPN']}").json()
    assert r["name"] == "ESPN" and "verdict" in r
    assert c.get("/api/guide-check/99999").status_code == 404
