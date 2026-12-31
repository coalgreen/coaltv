from fastapi.testclient import TestClient

from app import schedule
from tests.test_core import cats, env, provider, streams  # noqa: F401
from tests.test_guidecheck import NOW


def test_guide_check_with_espn_answering(env, tmp_path, monkeypatch):  # noqa: F811
    db, sync, output = env
    monkeypatch.setattr(schedule, "scoreboard", lambda league, day: [])
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("NFL Backup"), streams([
            (30, 1, "NFL | 04 - 1pm Saints at Falcons", ""),
            (31, 1, "NFL | 4k - TNF 8:15pm Ravens at Bengals", "")]))
        output.build_epg(conn, now=NOW)
        ids = [r["id"] for r in conn.execute("SELECT id FROM channels")]
    from app import main
    c = TestClient(main.app, raise_server_exceptions=True)
    for i in ids:
        r = c.get(f"/api/guide-check/{i}")
        assert r.status_code == 200, r.text


def test_illegal_characters_never_break_the_guide(env, tmp_path):  # noqa: F811
    """A control character in a channel name (or provider/ESPN text) used to make epg.xml unreadable."""
    import xml.etree.ElementTree as ET
    from app import config
    db, sync, output = env
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("NFL Backup"), streams([
            (30, 1, "NFL | 04 - 1pm Saints\x0b at Falcons\x19", ""),
            (31, 1, "Plain\x01 Channel", "")]))
        output.build_epg(conn, now=NOW)
        ids = [r["id"] for r in conn.execute("SELECT id FROM channels")]
    ET.parse(config.OUT_DIR / output.EPG_FILE)                              # well-formed
    from app import main
    c = TestClient(main.app)
    assert all(c.get(f"/api/guide-check/{i}").status_code == 200 for i in ids)


def test_a_broken_guide_file_still_loads_guide_check(env, tmp_path):  # noqa: F811
    from app import config, xtream_out
    db, sync, output = env
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("NFL Backup"), streams([(30, 1, "ESPN", "espn")]))
        output.build_epg(conn, now=NOW)
        cid = conn.execute("SELECT id FROM channels").fetchone()["id"]
    path = config.OUT_DIR / output.EPG_FILE
    path.write_text(path.read_text().replace("</tv>", "<programme \x01></tv>"))
    xtream_out._index["mtime"] = None
    from app import main
    assert TestClient(main.app).get(f"/api/guide-check/{cid}").status_code == 200


def test_dummy_page_shows_the_time_in_the_guide(env, tmp_path, monkeypatch):  # noqa: F811
    """'TNF 8:15pm Ravens at Bengals' on Wednesday: the name alone says Wed, ESPN's Thursday is what's shown."""
    from app import main, service
    db, sync, output = env
    from datetime import datetime, timedelta, timezone
    kick = (datetime.now(schedule.EASTERN) + timedelta(days=1)).replace(hour=20, minute=15, second=0, microsecond=0)
    tnf = {"id": "1", "date": kick.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "name": "Baltimore Ravens at Cincinnati Bengals",
           "status": {"type": {"state": "pre", "completed": False, "detail": "Scheduled"}},
           "competitions": [{"competitors": [
               {"homeAway": "home", "team": {"displayName": "Cincinnati Bengals", "name": "Bengals",
                                             "location": "Cincinnati", "abbreviation": "CIN"}},
               {"homeAway": "away", "team": {"displayName": "Baltimore Ravens", "name": "Ravens",
                                             "location": "Baltimore", "abbreviation": "BAL"}}]}]}
    monkeypatch.setattr(schedule, "scoreboard", lambda league, day: [tnf] if day == kick.strftime("%Y%m%d") else [])
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("NFL Backup"), streams([
            (31, 1, "NFL | 4k - TNF 8:15pm Ravens at Bengals", "")]))
        stats = output.build_epg(conn)
    monkeypatch.setattr(service, "last_build", stats if isinstance(stats, dict) else {})
    html = TestClient(main.app).get("/dummy").text
    assert "Baltimore Ravens at Cincinnati Bengals" in html and "· ESPN" in html
