import importlib
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import pytest


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    from app import config
    importlib.reload(config)
    from app import db, output, sync
    importlib.reload(db)
    importlib.reload(output)
    importlib.reload(sync)
    db.init_db()
    with db.db() as conn:
        conn.execute(
            "INSERT INTO providers(id, name, label, base_url, username, password, chno_start)"
            " VALUES (1, 'Prov A', 'A', 'http://a.example:8080', 'u', 'p@ss', 1000)"
        )
    return db, sync, output


def cats(*names):
    return [{"category_id": str(i), "category_name": n} for i, n in enumerate(names, start=1)]


def streams(spec):
    out = []
    for sid, cid, name, epg in spec:
        out.append({"stream_id": sid, "category_id": str(cid), "name": name, "epg_channel_id": epg, "stream_icon": ""})
    return out


def provider(conn):
    return conn.execute("SELECT * FROM providers WHERE id=1").fetchone()


def groups(conn):
    return {g["name"]: g for g in conn.execute("SELECT * FROM groups")}


def test_first_import_shows_everything(env):
    db, sync, _ = env
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("PPV", "Sports", "Junk"), [])
        g = groups(conn)
    assert all(row["enabled"] == 1 for row in g.values())
    assert g["PPV"]["decided_by"] == "initial"


def test_new_groups_follow_anchor(env):
    db, sync, _ = env
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("PPV", "Sports", "Junk"), [])
        conn.execute("UPDATE providers SET anchor_category_id='2'")  # anchor = Sports
        conn.execute("UPDATE groups SET enabled=0, decided_by='you' WHERE name='Junk'")
    new_cats = [
        {"category_id": "50", "category_name": "NFL PLAYOFFS"},  # above anchor
        {"category_id": "1", "category_name": "PPV"},
        {"category_id": "2", "category_name": "Sports"},
        {"category_id": "3", "category_name": "Junk"},
        {"category_id": "51", "category_name": "MORE JUNK"},  # below anchor
    ]
    with db.db() as conn:
        res = sync.apply_lineup(conn, provider(conn), new_cats, [])
        g = groups(conn)
    assert g["NFL PLAYOFFS"]["enabled"] == 1 and g["NFL PLAYOFFS"]["decided_by"] == "above anchor"
    assert g["MORE JUNK"]["enabled"] == 0 and g["MORE JUNK"]["decided_by"] == "below anchor"
    assert g["Junk"]["enabled"] == 0  # user choice kept
    assert g["NFL PLAYOFFS"]["added_later"] == 1 and g["PPV"]["added_later"] == 0
    assert len(res["new_groups"]) == 2


def test_no_anchor_uses_default(env):
    db, sync, _ = env
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("PPV"), [])
        conn.execute("UPDATE providers SET new_group_default='hide'")
        sync.apply_lineup(conn, provider(conn), cats("PPV", "NEW THING"), [])
        g = groups(conn)
    assert g["NEW THING"]["enabled"] == 0


def test_removed_group_remembers_choice_and_renumber(env):
    db, sync, _ = env
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("PPV", "Junk"), [])
        conn.execute("UPDATE groups SET enabled=0 WHERE name='Junk'")
        sync.apply_lineup(conn, provider(conn), cats("PPV"), [])
        assert groups(conn)["Junk"]["present"] == 0
        # Junk returns with a different category id: matched by name, choice kept.
        sync.apply_lineup(conn, provider(conn), [{"category_id": "1", "category_name": "PPV"},
                                                 {"category_id": "77", "category_name": "Junk"}], [])
        g = groups(conn)
    assert g["Junk"]["present"] == 1 and g["Junk"]["enabled"] == 0 and g["Junk"]["category_id"] == "77"


def test_channel_numbers_are_stable(env):
    db, sync, _ = env
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("S"), streams([(1, 1, "One", ""), (2, 1, "Two", "")]))
        sync.apply_lineup(conn, provider(conn), cats("S"), streams([(3, 1, "Three", ""), (2, 1, "Two", ""), (1, 1, "One", "")]))
        nums = {r["name"]: r["chno"] for r in conn.execute("SELECT name, chno FROM channels")}
    assert nums == {"One": 1000, "Two": 1001, "Three": 1002}


def test_outputs(env, tmp_path):
    db, sync, output = env
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    soon = now + timedelta(days=1)
    fmt = "%Y%m%d%H%M%S +0000"
    (tmp_path / "epg").mkdir(exist_ok=True)
    (tmp_path / "epg" / "1.xml").write_text(
        '<?xml version="1.0"?><tv><channel id="ESPN.us"><display-name>ESPN</display-name></channel>'
        f'<programme start="{now.strftime(fmt)}" stop="{(now + timedelta(hours=1)).strftime(fmt)}" channel="ESPN.us"><title>SC &amp; more</title></programme>'
        '<programme start="20200101000000 +0000" stop="20200101010000 +0000" channel="ESPN.us"><title>Old</title></programme>'
        "</tv>"
    )
    with db.db() as conn:
        sync.apply_lineup(conn, provider(conn), cats("PPV", "Sports", "Junk"), streams([
            (10, 1, f"PPV 01: UFC 300 {soon.month}/{soon.day} 7PM ET", ""),
            (20, 2, 'ESPN "HD"', "ESPN.us"),
            (30, 3, "Junk TV", ""),
        ]))
        conn.execute("UPDATE groups SET enabled=0 WHERE name='Junk'")
        n = output.build_playlist(conn)
        stats = output.build_epg(conn, now=now)
    assert n == 2
    m3u = output.playlist_text("http://x/epg.xml")
    assert m3u.startswith('#EXTM3U url-tvg="http://x/epg.xml"')
    assert 'group-title="A | PPV"' in m3u
    assert "http://a.example:8080/live/u/p%40ss/20.ts" in m3u
    assert "Junk TV" not in m3u
    assert "tvg-name=\"ESPN 'HD'\"" in m3u

    tree = ET.parse(tmp_path / "out" / "epg.xml")
    progs = tree.findall("programme")
    espn = [p for p in progs if p.get("channel") == "p1.20"]
    assert espn[0].findtext("title") == "SC & more"
    # The provider's guide ends there; the rest is filled with the channel's name.
    assert len(espn) > 1 and {p.findtext("title") for p in espn[1:]} == {"ESPN 'HD'".replace("'", '"')}
    ppv_titles = {p.findtext("title") for p in progs if p.get("channel") == "p1.10"}
    assert any("UFC 300" in t for t in ppv_titles)
    assert stats["with_guide"] == 1 and stats["dummy_channels"] == 1
