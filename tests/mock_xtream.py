"""A tiny fake Xtream Codes provider for local testing.

Run:  uvicorn tests.mock_xtream:app --port 9901
State can be changed at runtime with POST /_mock/add_group?name=...&position=0 and
POST /_mock/active?n=2 (connections in use). POST/GET /_mock/hook records notifications.
"""
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, Query, Request, Response

app = FastAPI()

STATE = {
    "user": "demo",
    "pass": "secret",
    "categories": [
        {"category_id": "10", "category_name": "PPV EVENTS", "parent_id": 0},
        {"category_id": "11", "category_name": "USA SPORTS", "parent_id": 0},
        {"category_id": "12", "category_name": "USA NEWS", "parent_id": 0},
        {"category_id": "13", "category_name": "ARABIC", "parent_id": 0},
        {"category_id": "14", "category_name": "ADULT JUNK", "parent_id": 0},
    ],
    "streams": [
        {"num": 1, "name": "PPV 01: UFC 300 12/21 7PM ET", "stream_id": 501, "stream_icon": "", "epg_channel_id": "", "category_id": "10"},
        {"num": 2, "name": "PPV 02: Boxing Night Dec 22 9:00 PM ET", "stream_id": 502, "stream_icon": "", "epg_channel_id": None, "category_id": "10"},
        {"num": 3, "name": "ESPN \"HD\"", "stream_id": 601, "stream_icon": "http://logo/espn.png", "epg_channel_id": "ESPN.us", "category_id": "11"},
        {"num": 4, "name": "FOX Sports 1", "stream_id": 602, "stream_icon": "", "epg_channel_id": "FS1.us", "category_id": "11"},
        {"num": 5, "name": "CNN", "stream_id": 701, "stream_icon": "", "epg_channel_id": "CNN.us", "category_id": "12"},
        {"num": 6, "name": "MBC 1", "stream_id": 801, "stream_icon": "", "epg_channel_id": "", "category_id": "13"},
        {"num": 7, "name": "Junk 1", "stream_id": 901, "stream_icon": "", "epg_channel_id": "", "category_id": "14"},
    ],
}


def _auth(username, password):
    return username == STATE["user"] and password == STATE["pass"]


@app.get("/player_api.php")
def player_api(username: str = "", password: str = "", action: str | None = None):
    if not _auth(username, password):
        return {"user_info": {"auth": 0}}
    if action is None:
        return {"user_info": {"auth": 1, "status": "Active", "exp_date": "1893456000", "max_connections": "2", "active_cons": str(STATE.get("active", 0))}}
    if action == "get_live_categories":
        return STATE["categories"]
    if action == "get_live_streams":
        return STATE["streams"]
    return []


@app.get("/xmltv.php")
def xmltv(username: str = "", password: str = ""):
    if not _auth(username, password):
        return Response(status_code=401)
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    fmt = "%Y%m%d%H%M%S +0000"
    progs = []
    for ch, title in (("ESPN.us", "SportsCenter"), ("FS1.us", "Speak"), ("CNN.us", "News & Stuff <live>")):
        for i in range(-2, 6):
            s = now + timedelta(hours=i)
            progs.append(
                f'<programme start="{s.strftime(fmt)}" stop="{(s + timedelta(hours=1)).strftime(fmt)}" channel="{ch}">'
                f"<title>{title.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')} {i}</title></programme>"
            )
    # Very old programme that should be dropped by the window filter.
    progs.append('<programme start="20200101000000 +0000" stop="20200101010000 +0000" channel="ESPN.us"><title>Old</title></programme>')
    body = '<?xml version="1.0" encoding="UTF-8"?><tv><channel id="ESPN.us"><display-name>ESPN</display-name></channel>' + "".join(progs) + "</tv>"
    return Response(body, media_type="application/xml")


@app.post("/_mock/add_group")
def add_group(name: str, position: int = Query(0), cid: str = Query("99")):
    STATE["categories"].insert(position, {"category_id": cid, "category_name": name, "parent_id": 0})
    STATE["streams"].append({"num": 99, "name": f"{name} 01: Big Game 12/23 8PM ET", "stream_id": 9900 + len(STATE["streams"]),
                             "stream_icon": "", "epg_channel_id": "", "category_id": cid})
    return {"ok": True}


@app.post("/_mock/active")
def set_active(n: int = Query(0)):
    STATE["active"] = n
    return {"ok": True}


HOOKS: list = []


@app.post("/_mock/hook")
async def hook(request: Request):
    HOOKS.append({"headers": dict(request.headers), "body": (await request.body()).decode()})
    return {"ok": True}


@app.get("/_mock/hook")
def hooks():
    return HOOKS


# A stand-in game-thumbs server: /health and /{league}/{team1}/{team2}/{thumb|logo} return a placeholder PNG.
@app.get("/health")
def gt_health():
    return {"status": "ok"}


@app.get("/{league}/{team1}/{team2}/{kind}")
def gt_image(league: str, team1: str, team2: str, kind: str):
    import struct
    import zlib
    w, h = (160, 120) if kind == "thumb" else (80, 80)
    row = b"\x00" + bytes((40, 70, 140)) * (w // 2) + bytes((120, 30, 40)) * (w - w // 2)
    raw = row * h

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return Response(png, media_type="image/png")
