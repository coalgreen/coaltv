"""The provider moves a postponed game to another channel: the guide follows the names, whatever the channel."""
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from app import schedule
from tests.test_core import cats, env, provider, streams  # noqa: F401
from tests.test_postponed import KICK, OLD, TITLE, _ev

NEW = KICK + timedelta(hours=20)
OLD_NAME = "NCAAF 05: #5 Texas vs. #4 Wake Forest (Quarterfinal #4) @ 1 Jan 08:10 PM ET"
NEW_NAME = "#5 Texas vs. #4 Wake Forest (Quarterfinal #4) @ 2 Jan 04:10 PM ET"


def test_guide_follows_the_game_between_channels(env, tmp_path, monkeypatch):  # noqa: F811
    from app import config
    db, sync, output = env
    now = datetime(2027, 1, 1, 19, 0, tzinfo=timezone.utc)
    board = {"20270101": [OLD], "20270102": [_ev(NEW)]}
    monkeypatch.setattr(schedule, "scoreboard", lambda league, day: board.get(day, []))

    def build(rows):
        with db.db() as conn:
            sync.apply_lineup(conn, provider(conn), cats("USA | NCAAF"), streams(rows))
            output.build_epg(conn, now=now)
            output.build_playlist(conn)
            names = {output.tvg_id(r): r["name"] for r in output.output_channels(conn)}
        out = {}
        for p in ET.parse(config.OUT_DIR / output.EPG_FILE).getroot().iter("programme"):
            out.setdefault(names[p.get("channel")][:8], []).append(p.findtext("title"))
        return out

    g = build([(5, 1, OLD_NAME, ""), (7, 1, "NCAAF 07: NO EVENT", "")])
    assert g["NCAAF 05"][:2] == [f"Upcoming: {TITLE}", TITLE]
    # Moved to a channel that already exists; the old one is emptied
    g = build([(5, 1, "NCAAF 05: NO EVENT", ""), (7, 1, f"NCAAF 07: {NEW_NAME}", "")])
    assert g["NCAAF 07"][:2] == [f"Upcoming: {TITLE}", TITLE]
    assert not any("Texas" in t for t in g["NCAAF 05"])
    # Moved to a brand new channel; the old one is gone
    g = build([(7, 1, "NCAAF 07: NO EVENT", ""), (99, 1, f"NCAAF 09: {NEW_NAME}", "")])
    assert g["NCAAF 09"][:2] == [f"Upcoming: {TITLE}", TITLE] and "NCAAF 05" not in g
    # New channel added, old one left with its old name: both point at the real kickoff
    g = build([(5, 1, OLD_NAME, ""), (99, 1, f"NCAAF 09: {NEW_NAME}", "")])
    assert g["NCAAF 05"][:2] == g["NCAAF 09"][:2] == [f"Upcoming: {TITLE}", TITLE]
