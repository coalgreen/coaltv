import pytest


@pytest.fixture(autouse=True)
def no_espn(monkeypatch):
    """Tests never reach ESPN; tests that need scoreboard data feed it in themselves."""
    from app import schedule
    schedule._cache.clear()
    monkeypatch.setattr(schedule, "scoreboard", lambda league, day: None)
