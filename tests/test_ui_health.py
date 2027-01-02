import asyncio
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from tests.test_core import cats, env, provider, streams  # noqa: F401  (env is a fixture)
from tests.test_eventguide import FIESTA, _guide

UTC = timezone.utc


def test_guide_status_levels():
    from app.service import guide_status
    now = datetime(2026, 12, 31, 3, 0, tzinfo=UTC)
    iso = lambda h: (now - timedelta(hours=h)).isoformat()                       # noqa: E731
    assert guide_status({"last_epg_refresh": iso(2)}, 3, now)["level"] == "ok"
    old = guide_status({"last_epg_refresh": iso(9)}, 3, now)
    assert old["level"] == "old" and "9 hours old" in old["text"] and old["age_hours"] == 9.0
    assert guide_status({"last_epg_refresh": iso(9)}, 12, now)["level"] == "ok"
    failed = guide_status({"last_epg_refresh": iso(1), "last_epg_error": "certificate verify failed"}, 3, now)
    assert failed["level"] == "failed" and "certificate" in failed["text"]
    assert guide_status({"last_epg_refresh": None}, 3, now)["level"] == "failed"


def test_guide_download_errors_are_kept_and_cleared(env, monkeypatch):  # noqa: F811
    db, _, _ = env
    from app import service
    from app.xtream import XtreamError

    async def lineup(p):
        return [], []
    monkeypatch.setattr(service, "fetch_live", lineup)
    monkeypatch.setattr(service, "apply_lineup", lambda conn, p, c, s: {})

    async def broken(p, path):
        raise XtreamError("Could not reach provider: certificate verify failed")
    monkeypatch.setattr(service, "download_epg", broken)
    assert "epg_error" in asyncio.run(service.refresh_provider(1))
    with db.db() as conn:
        assert "certificate" in conn.execute("SELECT last_epg_error FROM providers").fetchone()[0]

    async def works(p, path):
        return 1234
    monkeypatch.setattr(service, "download_epg", works)
    asyncio.run(service.refresh_provider(1))
    with db.db() as conn:
        row = conn.execute("SELECT last_epg_error, last_epg_refresh FROM providers").fetchone()
    assert row[0] is None and row[1]


def test_download_button_and_dashboard_banner(env, monkeypatch):  # noqa: F811
    db, _, _ = env
    from app import main, service
    old = (datetime.now(UTC) - timedelta(hours=9)).isoformat()
    with db.db() as conn:
        conn.execute("UPDATE providers SET last_epg_refresh=?", (old,))
        conn.execute("UPDATE settings SET value='3' WHERE key='epg_hours'")
    c = TestClient(main.app)
    page = c.get("/").text
    assert "9 hours old" in page and 'data-guide="1"' in page

    async def fake(pid, with_epg=True):
        return {"epg_bytes": 2_500_000}
    monkeypatch.setattr(service, "refresh_provider", fake)
    r = c.post("/api/providers/1/download-guide").json()
    assert r["ok"] and "2.5 MB" in r["message"]

    async def failing(pid, with_epg=True):
        return {"epg_error": "Could not reach provider"}
    monkeypatch.setattr(service, "refresh_provider", failing)
    assert c.post("/api/providers/1/download-guide").json() == {"ok": False, "error": "Could not reach provider"}


def test_games_page(env, tmp_path, monkeypatch):  # noqa: F811
    db, sync, output = env
    from app import main, schedule, service
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    live = dict(FIESTA, date=(now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%MZ"))
    monkeypatch.setattr(schedule, "scoreboard", lambda league, day: [live])
    et = lambda d: d.astimezone(schedule.EASTERN)                                 # noqa: E731
    k, u, f = et(now - timedelta(hours=2)), et(now + timedelta(hours=3)), et(now - timedelta(hours=9))
    _guide(tmp_path, [])
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("USA | NCAAF", "UFC"), streams([
            (3, 1, f"NCAAF 03: Miami vs Utah @ {k.day} {k:%b} {k:%I:%M %p} ET", ""),
            (5, 2, f"PPV 01: UFC 301 @ {u.day} {u:%b} {u:%I:%M %p} ET", ""),
            (6, 2, f"PPV 02: Boxing Night @ {f.day} {f:%b} {f:%I:%M %p} ET", "")]))
    service.rebuild_now()
    games = {g["channel"][:7]: g for g in service.last_build["games"]}
    assert games["NCAAF 0"]["state"] == "in" and games["NCAAF 0"]["title_from"] == "espn"
    page = TestClient(main.app).get("/games").text
    assert page.index("No. 7 Miami Hurricanes") < page.index("UFC 301") < page.index("Boxing Night")
    assert 'data-when="live"' in page and 'data-when="upcoming"' in page and 'data-when="done"' in page
    assert "5:34 - 3rd Quarter" in page and "not found on ESPN" not in page.split("UFC 301")[0]
    assert "not a two-team game" in page                                         # UFC 301: one name, no teams


def test_every_static_file_is_versioned():
    """Without ?v= a browser can pair an updated page with its old saved stylesheet or script."""
    import re
    from pathlib import Path
    for page in (Path(__file__).parent.parent / "app" / "templates").glob("*.html"):
        for ref in re.findall(r'(?:src|href)="(/static/[^"]+)"', page.read_text()):
            assert "?v={{ version" in ref, f"{page.name}: {ref}"
