"""SQLite storage: providers, groups, channels, settings, dummy EPG rules, events."""
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS providers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    base_url TEXT NOT NULL,
    username TEXT NOT NULL,
    password TEXT NOT NULL,
    stream_ext TEXT NOT NULL DEFAULT 'ts',
    enabled INTEGER NOT NULL DEFAULT 1,
    sort_order INTEGER NOT NULL DEFAULT 0,
    anchor_category_id TEXT,
    new_group_default TEXT NOT NULL DEFAULT 'show',
    chno_start INTEGER NOT NULL DEFAULT 1000,
    last_refresh TEXT,
    last_epg_refresh TEXT,
    last_error TEXT,
    created_at TEXT,
    max_connections INTEGER,
    last_epg_error TEXT
);

CREATE TABLE IF NOT EXISTS groups (
    id INTEGER PRIMARY KEY,
    provider_id INTEGER NOT NULL REFERENCES providers(id) ON DELETE CASCADE,
    category_id TEXT NOT NULL,
    name TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    decided_by TEXT NOT NULL DEFAULT 'initial',
    present INTEGER NOT NULL DEFAULT 1,
    channel_count INTEGER NOT NULL DEFAULT 0,
    added_later INTEGER NOT NULL DEFAULT 0,
    first_seen TEXT,
    last_seen TEXT,
    UNIQUE(provider_id, category_id)
);

CREATE TABLE IF NOT EXISTS channels (
    id INTEGER PRIMARY KEY,
    provider_id INTEGER NOT NULL REFERENCES providers(id) ON DELETE CASCADE,
    stream_id TEXT NOT NULL,
    category_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    logo TEXT NOT NULL DEFAULT '',
    epg_channel_id TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL DEFAULT 0,
    chno INTEGER,
    hidden INTEGER NOT NULL DEFAULT 0,
    present INTEGER NOT NULL DEFAULT 1,
    first_seen TEXT,
    last_seen TEXT,
    UNIQUE(provider_id, stream_id)
);
CREATE INDEX IF NOT EXISTS idx_channels_group ON channels(provider_id, category_id);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS dummy_rules (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    pattern TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    position INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    provider_id INTEGER,
    kind TEXT NOT NULL,
    message TEXT NOT NULL
);
"""

TZ_WORDS = r"ET|EST|EDT|CT|CST|CDT|MT|MST|MDT|PT|PST|PDT|UK|GMT|UTC|BST|CET|CEST"
AMPM = r"(?P<ampm>[ap]\.?m\.?)"

DEFAULT_LEAGUES = """\
NFL = nfl
NBA = nba
WNBA = wnba
NHL = nhl
MLB = mlb
MLS = mls
College Football, NCAAF, NCAA Football, CFB = ncaaf
College Basketball, NCAAB, NCAAM, NCAA Basketball = ncaam
NCAAW = ncaaw
Premier League, EPL = epl
La Liga, LaLiga = laliga
Bundesliga = bundesliga
Serie A = seriea
Ligue 1 = ligue1
Champions League, UCL = uefa"""


DEFAULT_RULES = [
    (
        "Date as 12/21 + time (7PM, 19:30)",
        r"(?P<title>.*?)[\s\-|:@(\[]*(?P<month>\d{1,2})[/.](?P<day>\d{1,2})(?:[/.](?P<year>\d{2,4}))?"
        r"[\s\-|@,]*(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*" + AMPM + r"?\s*(?P<tz>" + TZ_WORDS + r")?\b",
    ),
    (
        "Date as Dec 21 + time",
        r"(?P<title>.*?)[\s\-|:@(\[]*(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+)?"
        r"(?P<monthname>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?"
        r"(?:,?\s*(?P<year>\d{4}))?[\s\-|@,]*(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*" + AMPM + r"?\s*(?P<tz>" + TZ_WORDS + r")?\b",
    ),
    (
        "Date as 26 Dec + time",
        r"(?P<title>.*?)[\s\-|:@(\[]*(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+)?\b(?P<day>\d{1,2})(?:st|nd|rd|th)?\s+"
        r"(?P<monthname>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?:,?\s*(?P<year>\d{4}))?"
        r"[\s\-|@,]*(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*" + AMPM + r"?\s*(?P<tz>" + TZ_WORDS + r")?\b",
    ),
    (
        "ISO date 2026-12-21 19:30",
        r"(?P<title>.*?)[\s\-|:@(\[]*(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})[ T](?P<hour>\d{2}):(?P<minute>\d{2})"
        r"\s*(?P<tz>" + TZ_WORDS + r")?\b",
    ),
    (
        "Time only with AM/PM (today)",
        r"(?P<title>.*?)(?:^|[\s\-|@(\[]+)(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*" + AMPM + r"\s*(?P<tz>" + TZ_WORDS + r")?\b",
    ),
]

DEFAULT_SETTINGS = {
    "refresh_hours": "6",
    "epg_hours": "12",
    "group_title_format": "{label} | {group}",
    "dummy_source_tz": "America/New_York",
    "dummy_duration_min": "180",
    "dummy_fallback": "1",
    "dummy_fallback_block_min": "120",
    # Strips channel-number prefixes like "PPV 01: ", "NFL 05 | ", "EVENT 3 - ".
    "dummy_title_cleanup": r"^\s*(?:[A-Za-z][A-Za-z+ ]{1,20}?\s*\d{1,3}|LIVE|EVENT|PPV)\s*[:|\-]\s*",
    "dummy_days": "2",
    # Provider guide titles that mean "nothing on". When a channel's guide is only these and its name has an
    # event in it, the event from the name is used instead.
    # Matchup artwork from a game-thumbs server: its address (blank = off), whether event channels also get
    # the matchup as their logo, and which words in a channel or group name mean which league.
    "gamethumbs_url": "",
    # Look up two-team games on ESPN's scoreboard for their real start and live status.
    "espn_status": "1",
    "gamethumbs_logos": "1",
    "gamethumbs_leagues": DEFAULT_LEAGUES,
    "epg_placeholder_titles": "No Event, No Event Today, No Events, No Event Scheduled, No Program, No Programme, "
                              "No Programming, No Information, No Info, No EPG, To Be Announced, TBA, TBD",
    "epg_past_hours": "12",
    "epg_future_days": "7",
    # Connection watch: how often to ask providers how many connections are in use (0 = off),
    # and where to send a notification when one is full (blank = dashboard only).
    "conn_check_seconds": "60",
    "alert_url": "",
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return utcnow().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    config.ensure_dirs()
    with db() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        _migrate(conn)
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (key, value))
        conn.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES ('output_token', ?)",
            (secrets.token_urlsafe(16),),
        )
        if conn.execute("SELECT COUNT(*) FROM dummy_rules").fetchone()[0] == 0:
            for pos, (name, pattern) in enumerate(DEFAULT_RULES):
                conn.execute(
                    "INSERT INTO dummy_rules(name, pattern, enabled, position) VALUES (?, ?, 1, ?)",
                    (name, pattern, pos),
                )
            conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('rules_version', ?)",
                         (str(RULES_VERSION),))
        _add_new_rules(conn)


# Built-in rules added after the first release: (version, rule name, the rule it goes above).
RULES_VERSION = 2
NEW_RULES = [(2, "Date as 26 Dec + time", "Time only with AM/PM (today)")]


def _add_new_rules(conn: sqlite3.Connection) -> None:
    """Adds built-in rules that came out after this database was set up, once each, so a rule you
    deleted doesn't come back."""
    row = conn.execute("SELECT value FROM settings WHERE key='rules_version'").fetchone()
    have = int(row["value"]) if row else 1
    patterns = dict(DEFAULT_RULES)
    for version, name, above in NEW_RULES:
        if version <= have or conn.execute("SELECT 1 FROM dummy_rules WHERE name=?", (name,)).fetchone():
            continue
        anchor = conn.execute("SELECT position FROM dummy_rules WHERE name=?", (above,)).fetchone()
        if anchor:
            pos = anchor["position"]
            conn.execute("UPDATE dummy_rules SET position = position + 1 WHERE position >= ?", (pos,))
        else:
            pos = conn.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM dummy_rules").fetchone()[0]
        conn.execute("INSERT INTO dummy_rules(name, pattern, enabled, position) VALUES (?, ?, 1, ?)",
                     (name, patterns[name], pos))
    conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('rules_version', ?)", (str(RULES_VERSION),))


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns that older databases don't have yet."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(groups)")}
    if "added_later" not in cols:
        conn.execute("ALTER TABLE groups ADD COLUMN added_later INTEGER NOT NULL DEFAULT 0")
    pcols = {r["name"] for r in conn.execute("PRAGMA table_info(providers)")}
    if "max_connections" not in pcols:
        conn.execute("ALTER TABLE providers ADD COLUMN max_connections INTEGER")
    if "last_epg_error" not in pcols:
        conn.execute("ALTER TABLE providers ADD COLUMN last_epg_error TEXT")


def get_settings(conn: sqlite3.Connection) -> dict:
    values = dict(DEFAULT_SETTINGS)
    values.update({r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")})
    return values


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def log_event(conn: sqlite3.Connection, kind: str, message: str, provider_id=None) -> None:
    conn.execute(
        "INSERT INTO events(ts, provider_id, kind, message) VALUES (?, ?, ?, ?)",
        (now_iso(), provider_id, kind, message),
    )
    # Keep the log from growing forever.
    conn.execute("DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT 500)")
