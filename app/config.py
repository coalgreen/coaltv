"""Runtime configuration, read from environment variables."""
import os
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
DB_PATH = DATA_DIR / "coaltv.db"
EPG_DIR = DATA_DIR / "epg"
OUT_DIR = DATA_DIR / "out"

# Optional password for the web UI (HTTP basic auth, any username).
# The playlist/EPG output links are protected by their own token instead.
UI_PASSWORD = os.environ.get("UI_PASSWORD", "")

# Timezone used to show times in the UI and in dummy EPG text.
DISPLAY_TZ = os.environ.get("TZ", "America/Phoenix")

# User-Agent sent to providers. Many IPTV panels reject generic HTTP clients.
USER_AGENT = os.environ.get("COALTV_USER_AGENT", "VLC/3.0.20 LibVLC/3.0.20")

VERSION = os.environ.get("COALTV_VERSION", "dev")


def ensure_dirs() -> None:
    for d in (DATA_DIR, EPG_DIR, OUT_DIR):
        d.mkdir(parents=True, exist_ok=True)
