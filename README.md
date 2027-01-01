# CoalTV

Merges your IPTV providers into **one playlist and one guide link**, hides the junk you don't want, and lets
new event groups through automatically.

- **Hide-only.** Everything shows unless you switch it off. New channels in a shown group just appear.
- **Anchor group.** Pick a group per provider. When the provider adds a *new* group **above** it (where they put
  the big events), it's shown automatically; new groups **below** it start hidden. Your own choices always win.
- **Xtream login too.** Apps like TiviMate can log in to CoalTV as an Xtream Codes account instead of using the
  links (live TV only).
- **Connection warnings.** Set each provider's max connections; the dashboard shows how many are in use right now
  and can send a phone notification (Home Assistant, ntfy or Discord) when one is full.
- **Game channels.** Channels with a game and time in the name ("NCAAF 03: Miami vs Utah @ 30 Dec 06:30 PM ET")
get a guide CoalTV builds around the game: "Upcoming", the game, then "Ended" until the
provider renames the channel. "Ended" is in the guide ahead of time, 1 hour after the game's usual length, so it shows
even in an app that hasn't refreshed; it moves later while ESPN says the game is live, and earlier once it's final.
For games ESPN doesn't have, the provider's guide entry gives the times if there is one ("Ended" 1 hour after its end);
otherwise the title stays up for 12 hours after the start, then the channel's plain name. CoalTV decides when; the sources decide what:
- *ESPN* (two-team games in a league from the league list: NFL, college football, NBA, NHL, MLB, big soccer
  leagues...): title with rankings ("No. 7 Miami Hurricanes vs. No. 2 Utah Utes"), details (round, venue, network,
  records) and real times. The game stays on while ESPN says it's in progress; the guide is rebuilt every 10
  minutes while a game is on.
  A postponed game moves to its new date once ESPN lists it (up to a week out); until then the guide says
  "Postponed: ...".
- *The provider's guide entry for the game*, when ESPN doesn't have it (UFC, boxing...): its title, description
  and times. Its description is also added under ESPN's details.
- *The channel name* when neither has it: the name's time plus 6 hours.
Feed tags in the name, like "(Special Feed)", stay on the title. Provider placeholders and "Signing Off" on these
channels are ignored. All other channels keep the provider's guide, with CoalTV filling only empty time.

**Matchup artwork.** Point CoalTV at a [game-thumbs](https://github.com/sethwv/game-thumbs) server and games in
  channel names get matchup pictures in the guide and, optionally, as the channel logo.
- **Both providers in one link**, each labeled (`A | Sports`, `B | Sports`), with stable channel numbers.
- **Direct stream links.** Apps play straight from the provider; nothing is proxied or re-streamed.
- **Dummy guide** for channels without guide data. Reads the event and time out of names like
  `PPV 01: UFC 300 12/21 7PM ET` and shows *Upcoming → the event → Ended*. Rules are editable, with a tester.

Works with Xtream Codes providers.

## Run it (Dockhand / Docker Compose)

```yaml
services:
  coaltv:
    image: ghcr.io/coalgreen/coaltv:latest
    container_name: coaltv
    restart: unless-stopped
    ports:
      - "8282:8282"
    environment:
      - TZ=America/Phoenix
      - UI_PASSWORD=        # optional: password for the web UI
    volumes:
      - ./data:/data
```

Open `http://<host>:8282`, add your providers, then copy the **Playlist** and **Guide** links from the dashboard
into your IPTV app. Or choose *Xtream Codes* in the app and enter the dashboard's **Server**, **Username** and
**Password** (any username works; the password is the same token as in the links).

> If the GitHub repo is private, its image is private too. Either make the package public
> (GitHub → your profile → Packages → coaltv → Package settings → Change visibility; the image contains
> no secrets), or give Dockhand a GitHub token with `read:packages` for `ghcr.io`.

### Environment variables

| Variable | Default | What it does |
|---|---|---|
| `TZ` | `America/Phoenix` | Timezone for times shown in the UI and dummy guide |
| `UI_PASSWORD` | *(empty)* | Password for the web UI (basic auth, any username). Output links use their own token. |
| `PUID` / `PGID` | `1000` | Owner of the files in `/data` |
| `COALTV_USER_AGENT` | `VLC/3.0.20 LibVLC/3.0.20` | User-Agent sent to providers |

## Using it

1. **Add a provider**: server URL, username, password, and a short label (e.g. `A`). *Test login* checks the account.
2. **Groups page**: switch off what you don't want. Click a group name to hide single channels.
   The filter understands country codes (`us` matches "US | Sports" and "USA News", not "Music"), commas for OR,
   and `-word` to exclude; the country chips fill it in for you. Type `hide usa` or `show sports` and press Enter
   to switch everything the filter shows. Shift-click checkboxes to select a range.
3. **Set the anchor**: click *Set anchor* on the group that marks the end of "the good stuff". The dashed line
   shows the split.
4. **Dummy EPG page**: type a channel name into the tester to see how it's read. The table at the bottom shows how
   every channel without a guide is being handled.

Lineups refresh every 6 hours and guides every 12 (change it in Settings). The dashboard's *Recent activity*
shows new groups and what was decided for them.

**Xtream login.** Categories are your shown groups (named like the playlist), channel numbers match, and the guide
is the same merged XMLTV. When the app plays a channel, CoalTV answers with a redirect to the provider's own stream
link, so the video still comes straight from the provider. CoalTV must be reachable from the app to start a channel.
Movies, series and catch-up are not served.

**Connection warnings.** On the provider page, enter your plan's *Max connections*. *Check with provider* shows
what the provider reports, so you can confirm it. CoalTV then asks each provider every minute how many connections
are in use (the provider's own count, so it covers every device). The dashboard shows it live and the tab title
starts with ⚠ when a provider is full. Add a *Notification address* in Settings to also get a notification on your
phone: a Home Assistant webhook (CoalTV posts JSON with `title` and `message`), an ntfy topic URL, or a Discord
webhook. You're notified once each time a provider fills up.

**Matchup artwork.** On the Dummy EPG page, enter your game-thumbs address. For a channel whose name has a two-team
game ("NFL Game Pass 03: Commanders vs. Vikings @ 26 Dec 07:45 PM ET"), CoalTV finds the league from keywords in the
channel or group name (editable list, e.g. `NFL = nfl`) and links the guide entries to game-thumbs' matchup thumbnail;
with the logo option on, the channel's logo becomes the matchup logo while the game is in its name. Unknown teams
show game-thumbs' grey league logo. Apps get the pictures from CoalTV itself (under the output link's address),
so they only need to reach CoalTV, and pages opened over https don't block them; CoalTV fetches each picture from
game-thumbs once and keeps a copy in `data/art` for two weeks. Channels without a game, or without a league keyword, keep their normal logo,
and if game-thumbs doesn't answer when the guide is built, nothing changes. The name tester shows the pictures.

**Games page.** Every channel with a game in its name, grouped live / upcoming / finished, with ESPN's live status,
where its title and times came from (ESPN, the provider's guide, or the name only) and a "Not on ESPN" filter.

**Stale guide warnings.** The dashboard and Guide check warn when a provider's guide copy is older than the download
interval allows or its last download failed, with a *Download guide now* button.

**Guide check.** The Guide check page (also a "check guide" link on each channel in a group's channel list) shows,
for one channel, the provider's guide next to exactly what CoalTV sends, from 6 hours ago to 24 hours ahead. Each
CoalTV entry is marked as coming from the provider or made by CoalTV; provider entries with blank titles, no end
time or placeholder titles are flagged; and a one-line verdict says which rule decided. Game channels also show
the game read from the name and its ESPN match.

**Keep the output links private.** They contain your provider logins (inside the stream URLs). If one leaks,
use *Generate new links* in Settings.

## Updating

Every push to `main` runs the tests and publishes `ghcr.io/coalgreen/coaltv:latest` (plus a `sha-…` tag).
Tag a release (`git tag v0.2.0 && git push --tags`) to also get a `:v0.2.0` image you can pin. In Dockhand, pull and
redeploy the stack.

## Developing

```bash
git clone git@github.com:coalgreen/coaltv.git && cd coaltv
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt pytest
pytest -q
node --test tests/js/*.test.js   # groups-page filter language

# Try it against the fake provider in tests/:
uvicorn tests.mock_xtream:app --port 9901 &
DATA_DIR=./data uvicorn app.main:app --reload --port 8282
# then add a provider with server 127.0.0.1:9901, user demo, password secret
```

Code map:

| File | Does |
|---|---|
| `app/xtream.py` | Talks to Xtream providers (login test, lineup, guide download) |
| `app/sync.py` | Applies a lineup: group rules, anchor logic, stable channel numbers |
| `app/output.py` | Builds the merged M3U and XMLTV files |
| `app/xtream_out.py` | Answers as an Xtream Codes server (live TV) |
| `app/guidecheck.py` | The Guide check page: provider's guide vs what CoalTV sends |
| `app/schedule.py` | Real start times, live status and details from ESPN's scoreboard |
| `app/eventguide.py` | Builds game channels' guide from ESPN, the provider's entry or the name |
| `app/artwork.py` | Matchup pictures from game-thumbs for games in channel names |
| `app/connections.py` | Checks connections in use per provider and sends warnings |
| `app/dummy.py` | Reads events out of channel names; makes dummy guide blocks |
| `app/service.py` | Scheduled refreshes and batched rebuilds |
| `app/main.py` | Web UI routes, small JSON API, output links |
| `app/db.py` | SQLite schema, default settings and dummy rules |
