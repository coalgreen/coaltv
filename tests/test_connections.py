import asyncio

import pytest
from fastapi.testclient import TestClient

from tests.test_core import env  # noqa: F401  (fixture)


def test_level():
    from app.connections import level
    assert level(0, 2) == "ok"
    assert level(1, 2) == "near"
    assert level(2, 2) == "full"
    assert level(3, 2) == "full"
    assert level(1, 1) == "full"
    assert level(0, 1) == "ok"
    assert level(1, None) == "unknown"
    assert level(None, 2) == "unknown"


@pytest.fixture()
def conns(env, monkeypatch):  # noqa: F811
    db, _, _ = env
    from app import connections
    connections.state.clear()
    connections._alerted.clear()
    with db.db() as conn:
        conn.execute("UPDATE providers SET max_connections=2 WHERE id=1")
        conn.execute("UPDATE settings SET value='http://hook.example/x' WHERE key='alert_url'")
    reported = {"active_cons": "0", "max_connections": "3"}
    sent = []

    async def fake_login(p):
        if reported.get("error"):
            raise connections.XtreamError(reported["error"])
        return dict(reported)

    async def fake_send(url, title, message):
        sent.append((url, title, message))

    monkeypatch.setattr(connections, "test_login", fake_login)
    monkeypatch.setattr(connections, "send_alert", fake_send)
    return db, connections, reported, sent


def test_warns_once_when_full_and_rearms(conns):
    db, connections, reported, sent = conns
    run = lambda: asyncio.run(connections.check_all())  # noqa: E731

    run()
    s = connections.state[1]
    assert (s["active"], s["max"], s["reported_max"], s["level"]) == (0, 2, 3, "ok")
    reported["active_cons"] = "1"
    run()
    assert connections.state[1]["level"] == "near" and not sent

    reported["active_cons"] = "2"
    run()
    assert len(sent) == 1 and "2 of 2 connections" in sent[0][2] and sent[0][0] == "http://hook.example/x"
    run()
    assert len(sent) == 1, "no repeat while it stays full"

    reported["error"] = "Could not reach provider"
    run()
    assert connections.state[1]["level"] == "unknown"
    reported.pop("error")
    run()
    assert len(sent) == 1, "a failed check in between doesn't re-arm the warning"

    reported["active_cons"] = "1"
    run()
    reported["active_cons"] = "2"
    run()
    assert len(sent) == 2, "warns again after dropping below the max"
    with db.db() as conn:
        msgs = [r["message"] for r in conn.execute("SELECT message FROM events WHERE kind='connections'")]
    assert len(msgs) == 2


def test_no_max_no_warning(conns):
    db, connections, reported, sent = conns
    with db.db() as conn:
        conn.execute("UPDATE providers SET max_connections=NULL")
    reported["active_cons"] = "5"
    asyncio.run(connections.check_all())
    assert connections.state[1]["level"] == "unknown" and not sent


def test_max_saved_from_form(env):  # noqa: F811
    db, _, _ = env
    from app import main
    c = TestClient(main.app, follow_redirects=False)
    base = {"name": "Prov A", "label": "A", "base_url": "http://a.example:8080", "username": "u",
            "stream_ext": "ts", "new_group_default": "show", "chno_start": "1000", "enabled": "1"}
    c.post("/providers/1", data={**base, "max_connections": "3"})
    with db.db() as conn:
        assert conn.execute("SELECT max_connections, password FROM providers").fetchone()[:] == (3, "p@ss")
    c.post("/providers/1", data={**base, "max_connections": ""})
    with db.db() as conn:
        assert conn.execute("SELECT max_connections FROM providers").fetchone()[0] is None
    status = c.get("/api/connections").json()
    assert status["check_seconds"] == 60 and "recent_starts" in status
