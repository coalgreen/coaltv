"""A postponed game isn't over: it moves to its new date, or says Postponed until there is one."""
from datetime import datetime, timedelta, timezone

import pytest

from app import artwork, dummy, eventguide, schedule
from app.db import DEFAULT_LEAGUES, DEFAULT_SETTINGS
from tests.test_consistency import RULES

UTC = timezone.utc
NAME = "NCAAF 05: #5 Texas vs. #4 Wake Forest (Quarterfinal #4) @ 1 Jan 08:10 PM ET"
KICK = datetime(2027, 1, 2, 1, 0, tzinfo=UTC)
TITLE = "No. 5 Texas Longhorns vs. No. 4 Wake Forest Demon Deacons"


def _ev(start, state="pre", name="STATUS_SCHEDULED", completed=False):
    def side(where, loc, nick, rank):
        return {"homeAway": where, "curatedRank": {"current": rank},
                "team": {"displayName": f"{loc} {nick}", "shortDisplayName": loc, "location": loc, "name": nick}}
    return {"date": start.strftime("%Y-%m-%dT%H:%MZ"), "name": "Texas at Wake Forest",
            "status": {"type": {"state": state, "name": name, "completed": completed, "detail": name[7:].title()}},
            "competitions": [{"neutralSite": True, "competitors": [
                side("home", "Wake Forest", "Demon Deacons", 4), side("away", "Texas", "Longhorns", 5)]}]}


def _on(monkeypatch, events, now, at):
    board = {}
    for e in events:
        day = datetime.fromisoformat(e["date"].replace("Z", "+00:00")).astimezone(schedule.EASTERN)
        board.setdefault(day.strftime("%Y%m%d"), []).append(e)
    monkeypatch.setattr(schedule, "scoreboard", lambda league, day: board.get(day, []))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now
    monkeypatch.setattr(schedule, "datetime", Clock)
    e = dummy.parse_event(NAME, RULES, DEFAULT_SETTINGS, now)
    p = eventguide.plan(e, NAME, "NCAAF", [], DEFAULT_SETTINGS, artwork.parse_leagues(DEFAULT_LEAGUES), set(), now,
                        True, "UTC")
    blocks = dummy.programmes_for(NAME, dummy.Event(p.title, p.start, "x"), DEFAULT_SETTINGS, now - timedelta(hours=12),
                                  now + timedelta(days=5), "UTC", end=p.end, final=p.final, desc=p.desc,
                                  off=p.game.off if p.game else "", until=p.until, then_ended=p.game is not None)
    assert all(a[1] == b[0] for a, b in zip(blocks, blocks[1:]))
    for word in ("Ended", "Postponed", "Canceled", "Upcoming"):
        assert sum(t.startswith(word) for _, _, t, _ in blocks) <= 1           # one long block each
    return next(t for s, e, t, _ in blocks if s <= at < e)


OLD = _ev(KICK, "post", "STATUS_POSTPONED")


@pytest.mark.parametrize("days", [1, 3, 6])
@pytest.mark.parametrize("keeps_old_listing", [True, False])
def test_moves_to_the_new_date(monkeypatch, days, keeps_old_listing):
    new = KICK + timedelta(days=days, hours=-4)
    events = ([OLD] if keeps_old_listing else []) + [_ev(new)]
    for now in (KICK - timedelta(hours=6), KICK + timedelta(hours=2), new - timedelta(hours=2)):
        assert _on(monkeypatch, events, now, now) == f"Upcoming: {TITLE}"
        assert _on(monkeypatch, events, now, min(new + timedelta(hours=1), now + timedelta(days=4))).endswith(TITLE)
    live = events[:-1] + [_ev(new, "in", "STATUS_IN_PROGRESS")]
    at = new + timedelta(hours=1)
    assert _on(monkeypatch, live, at, at) == TITLE
    done = events[:-1] + [_ev(new, "post", "STATUS_FINAL", True)]
    at = new + timedelta(hours=5)
    assert _on(monkeypatch, done, at, at) == f"Ended: {TITLE}"


@pytest.mark.parametrize("status,word", [("STATUS_POSTPONED", "Postponed"), ("STATUS_CANCELED", "Canceled")])
def test_no_new_date_says_so_and_never_ended(monkeypatch, status, word):
    for hours in (-6, 2, 8, 30):
        now = KICK + timedelta(hours=hours)
        assert _on(monkeypatch, [_ev(KICK, "post", status)], now, now) == f"{word}: {TITLE}"


def test_finished_game_isnt_swapped_for_the_next_meeting(monkeypatch):
    now = KICK + timedelta(hours=5)
    events = [_ev(KICK, "post", "STATUS_FINAL", True), _ev(KICK + timedelta(days=4))]
    assert _on(monkeypatch, events, now, now) == f"Ended: {TITLE}"
