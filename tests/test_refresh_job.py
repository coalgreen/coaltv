"""Refresh from the UI: starts, reports progress, says when it's finished and how it went."""
import time

from fastapi.testclient import TestClient

from tests.test_core import cats, env, provider, streams  # noqa: F401


def _wait(client, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        job = client.get("/api/refresh").json()
        if job.get("state") == "done":
            return job
        time.sleep(0.02)
    raise AssertionError(job)


def _setup(env, monkeypatch, fail=(), epg_fail=()):  # noqa: F811
    import asyncio
    from app import main, service
    from app.xtream import XtreamError
    db, sync, output = env
    with db.db() as conn:
        provider(conn)
        conn.execute("INSERT INTO providers(name,label,base_url,username,password,stream_ext,new_group_default,chno_start,"
                     "enabled,sort_order,created_at) SELECT 'Second','S2',base_url,username,password,stream_ext,"
                     "new_group_default,5000,1,2,created_at FROM providers LIMIT 1")
        names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM providers ORDER BY id")}
    steps = []

    async def fetch(p):
        await asyncio.sleep(0.05)
        steps.append((p["name"], service.job["providers"][0]["step"]))
        if p["name"] in fail:
            raise XtreamError("connection refused")
        return cats("Sports", "News"), streams([(1, 1, "ESPN", ""), (2, 2, "CNN", "")])

    async def epg(p, path):
        if p["name"] in epg_fail:
            raise XtreamError("timed out")
        return 10
    monkeypatch.setattr(service, "fetch_live", fetch)
    monkeypatch.setattr(service, "download_epg", epg)
    service.job.clear()
    return main, service, names, steps


def test_refresh_all_reports_progress_and_result(env, monkeypatch):  # noqa: F811
    main, service, names, steps = _setup(env, monkeypatch)
    with TestClient(main.app) as c:
        r = c.post("/api/refresh", json={"provider": None}).json()
        assert r["ok"] and not r["already_running"] and r["job"]["state"] == "refreshing" and r["job"]["all"]
        assert c.post("/api/refresh", json={}).json()["already_running"]          # a second click doesn't start another
        job = _wait(c)
        assert [p["step"] for p in job["providers"]] == ["done", "done"] and job["error"] is None
        assert job["channels"] == 4 and len(steps) == 2                           # built before it says finished
        assert steps[0][1] == "lineup"
        assert service.last_build["playlist_channels"] == 4


def test_one_provider_failing_is_reported_and_the_other_still_refreshes(env, monkeypatch):  # noqa: F811
    first = "Second"
    main, service, names, _ = _setup(env, monkeypatch, fail=(first,))
    with TestClient(main.app) as c:
        c.post("/api/refresh", json={})
        by = {p["name"]: p for p in _wait(c)["providers"]}
        assert by[first]["step"] == "failed" and "connection refused" in by[first]["error"]
        assert [p["step"] for n, p in by.items() if n != first] == ["done"]


def test_single_provider_and_guide_failure(env, monkeypatch):  # noqa: F811
    main, service, names, _ = _setup(env, monkeypatch, epg_fail=("Second",))
    pid = next(i for i, n in names.items() if n == "Second")
    with TestClient(main.app) as c:
        c.post("/api/refresh", json={"provider": pid})
        job = _wait(c)
        assert [p["name"] for p in job["providers"]] == ["Second"] and not job["all"]
        assert job["providers"][0]["step"] == "done" and "guide not downloaded: timed out" in job["providers"][0]["error"]
        # without JavaScript the button still works, and lands back on the dashboard
        r = c.post(f"/providers/{pid}/refresh", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/"
        _wait(c)


def test_pages_mark_what_to_update_in_place(env, monkeypatch):  # noqa: F811
    main, service, names, _ = _setup(env, monkeypatch)
    with TestClient(main.app) as c:
        c.post("/api/refresh", json={})
        _wait(c)
        for url, keys in (("/", ("build", "providers", "events")), (f"/providers/{min(names)}/groups", ("groups", "lineup", "shown")),
                          ("/games", ("tabs", "games", "built"))):
            html = c.get(url).text
            assert all(html.count(f'data-fresh="{k}"') == 1 for k in keys), url
            assert 'data-refresh=""' in html
