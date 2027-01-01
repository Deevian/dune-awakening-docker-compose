# Dune: Awakening self-hosted server (Docker Compose)

Run a Dune: Awakening battlegroup in **one container** — no Windows, no
Hyper-V, no Kubernetes. Funcom's own server binaries run unmodified; a small Go
program stands in for the Kubernetes API their Director expects.

- **One `docker compose up`.** The image holds everything of ours; on first
  start it downloads the game (Steam app 4754530, ~5 GB) into `/data`.
- **Maps start when players travel there and stop when empty** — dungeons,
  hubs, Polar Sink *and* the Deep Desert. Only Hagga Basin and the Overmap run
  all the time (~11 GB idle).
- **Simulated economy for a small server**: an NPC market on every Exchange
  with buyback, and a Landsraad bot that plays both factions. On by default,
  hands-off (see below).
- **One config file**, `config/dune.toml`, edited from the web panel's
  Settings page; a typo is refused with its line number.
- **Restarts and game updates in place** (`restart`, `update`, or Auto
  Update at start), with an in-game countdown when players are on.
- **Health checks at every start** with the fix spelled out; **self-healing**
  restarts, **backups you can restore**, **Discord** status and alerts.
- **Web panel**: status, players, items, map, bases, guilds, the economy,
  schedule, backups, settings and a live console.

Forked from [ecdemic-afk/dune-awakening-ptero](https://github.com/ecdemic-afk/dune-awakening-ptero)
(a Pterodactyl egg), itself built on
[Sergentval/pelican-egg-dune-awakening](https://github.com/Sergentval/pelican-egg-dune-awakening)
and CubeCoders' AMP template. Upstream changes are tracked in
`.github/upstream.json` (a weekly workflow opens an issue for new ones).

---

## Requirements

- Linux with Docker and Docker Compose, x86-64 CPU **with AVX2**.
- RAM: ~11 GB with nobody playing (Hagga Basin + Overmap + services), ~5 GB
  more per extra map in use. Swap on an SSD helps absorb peaks.
- Disk: ~30 GB (game ~12 GB, unpacked images, database, backups).
- A **Self-Host Service Token** from [account.duneawakening.com](https://account.duneawakening.com/).

## Run it

```yaml
services:
  dune:
    image: ghcr.io/deevian/dune-awakening-docker-compose:latest
    restart: unless-stopped
    stop_grace_period: 120s      # game servers save on exit
    volumes:
      - ./dune:/data
    ports:
      - 7777-7806:7777-7806/udp  # map servers
      - 7807-7808:7807-7808/tcp  # game message broker (players connect here)
      - 7809:7809/tcp            # web panel — keep it on your LAN
    environment:
      DUNE_TOKEN: "<your self-host token>"
      SERVER_NAME: "My Dune Server"
      SERVER_PASSWORD: ""        # join password, empty = none
      PANEL_PASSWORD: "<10+ characters>"
      SERVER_PORT: "7777"
      EXTERNAL_IP: "auto"        # or your public IPv4
      REGION: "Europe"
      AUTO_UPDATE: "1"           # install game updates at every start
```

`docker compose up -d`, then follow `docker compose logs -f`: the first start
downloads and unpacks the game (20–60 min), later starts take a minute or two.
The console prints the ports to forward when it is ready; forward the UDP range
and the two TCP ports on your router (not the panel). Players find the server
in the in-game browser's **Experimental** tab (self-hosted servers are listed
there); there is no connect-by-IP. Players on your own network may need NAT
loopback (hairpin NAT) on the router.

The container starts as root only to make `/data` belong to uid/gid 988, then
runs as that user. Everything it keeps is in `/data`: `server/state/` (world,
database, game INIs), `config/dune.toml`, `backups/`, `logs/`, plus the game
files.

Other environment variables: `SIETCH_NAME`, `DISCORD_WEBHOOK`, `BRANCH`
(`live` or `ptc`), and map overrides `WARM_MAPS`, `MAX_RUNNING_MAPS`,
`IDLE_MAP_STOP`, `DEEP_DESERT_COPIES`, `ARRAKEEN_COPIES`, `HARKO_COPIES`
(leave them unset to use `config/dune.toml`).

### Updating

- **The game**: with `AUTO_UPDATE=1` every start installs what Steam has;
  otherwise type `update`. Players on a newer client are refused until then.
- **This server software**: `docker compose pull && docker compose up -d`.
  Images are tagged `latest`, the version (e.g. `1.0.0`) and the commit.

## Console commands

Type them on the panel's **Console** page (or `docker attach` with
`stdin_open: true`):

| Command | What it does |
|---|---|
| `status` | services, game servers, players online, pending actions |
| `doctor` | health check with fixes |
| `restart` / `restart in 15m <reason>` / `restart now` | restart, with a countdown when players are on |
| `update` / `update now` | install a game update, then restart |
| `cancel` | cancel a pending restart or update |
| `announce <message>` | banner to everyone in game |
| `backup` · `restore` · `restore <file> confirm` | database backups |
| `players` | list players |
| `config` · `ports` | check the config · ports to forward |
| `logs verbose` / `logs quiet` | all service output / warnings only |
| `addons status` · `addons restock` · `addons buyback` · `addons preview` | the simulated economy |
| `admin <op> …` | raw game operation (advanced) |

A change to `config/dune.toml` needs only `restart`; a change to the
environment needs `docker compose up -d`.

## Maps and memory

Each running map is a game server using ~5 GB of RAM. `[instances]` in
`config/dune.toml` (Settings → Maps & instances):

| Setting | Default | Meaning |
|---|---|---|
| `always_warm` | `["Survival_1", "Overmap"]` | maps that never stop |
| `max_concurrent` | `5` | most maps up at once (2 always on + 3 on demand; an empty one is stopped to make room) |
| `auto_stop` | `"10m"` | how long an empty on-demand map stays up |
| `offline_production` | `true` | a map that starts again catches its bases up: fuel burns, windtraps fill, crafting finishes |
| `deep_desert_dimensions` etc. | `0` | extra always-running copies players can pick |

Everything else — the Deep Desert, Polar Sink, hubs, dungeons, story maps —
starts when a player travels there. Bases there don't lose production: the
game's single-player offline catch-up, which dedicated servers leave out, is
brought back (see **Offline production** below). **Fallen Light**, a hub the game ships but
Funcom's self-hosted template leaves out, is added too (`fallen_light`, on by
default; untested by Funcom for self-hosting — turn it off if it misbehaves). A cold start takes a few minutes, and the
Director gives up on a travel request after 5, so the first traveller to a cold
map may have to try again. The **Map budget** health check says whether your
settings fit in memory.

### Offline production

Single-player runs a base forward when it loads, for the time nobody simulated
it: generators burn fuel, windtraps fill, crafting queues finish (decay does
not advance). The dedicated server has the same code but never runs it: it
returns early on dedicated servers, and the Postgres backend's "last fuel
update" save/load are empty stubs (single-player keeps that data in SQLite).

`core/native/offline_sim.so` is loaded into every map server (`LD_PRELOAD`)
and brings it back, without changing the game files:

- saving and loading that data go to a table, `ptero_addons.offline_sim`;
- the three dedicated-server checks (base loaded, fuel/water, crafting) are
  skipped, in memory;
- the game only saves that data when a base's power setup changes (fuel added,
  a building placed), so the library also stamps every base its map has loaded
  "simulated up to now" every 5 minutes and when the map server exits: a
  catch-up covers the time the map was really down (at most 5 minutes more if
  a map server is killed outright);
- a base with no saved data yet is not simulated until one of those stamps or
  saves gives it some.

At each boot `offline_sim_plan.py` finds every location it touches *by
meaning* in the installed build (and the library checks each byte again); if a
game update changes that code, the console says so and maps run stock until
this project is updated: production on stopped maps just doesn't catch up.
Map logs show `[offline-sim]` lines, e.g. `base 12345: catching up 3600 s`.
Experimental: keep a backup. `offline_production = false` turns it off.

With it on, Hagga Basin itself can run on demand (~5 GB less while nobody
plays): take `Survival_1` out of `always_warm` and restart. It then stops when
empty and starts when someone logs in (a cold start takes a few minutes; the
first login may time out - retry). Any map can be stopped from the Instances
page; one in `always_warm` is started again by the server.

## Web panel

`http://<server>:7809` (SERVER_PORT + 32), password `PANEL_PASSWORD`. Overview
(state, health, restart/update/backup, game build), Players, Items, Vehicles,
Kits & gifts, Map, Instances, Bases, Guilds, **Economy**, Settings, Schedule
(automatic restarts, backups, announcements), Backups, Commands and Console.
It has a password but no HTTPS: keep it on your LAN or VPN.

## When something goes wrong

- The console shows warnings and errors from every service; `logs verbose`
  shows everything; full logs are in `/data/logs/`. `doctor` re-runs the checks.
- After a crash the server restarts itself (3 times in 30 minutes, see
  `[advanced]`), then waits for you with the reason on screen and in Discord.
- "Out of memory" from director/text-router while RAM is free = the
  container's process limit (`pids_limit`); Docker's default has none.
- Players refused for a different version = a game update is out: `update`.
  If it finds nothing, Funcom has not published the server build yet.
- `server/state/director_config.ini` is the Director's config: it follows each
  game update by itself unless you edited it (then the console says so and the
  game's version is next to it as `director_config.ini.game`).

## Simulated economy: NPC market and Landsraad bot

Single-player simulates the economy a small server lacks. This fork brings the
two big pieces to a self-hosted world. Both are **on by default, set themselves
up once the server is running, and need nothing after that**: the supervisor
applies `config/dune.toml` once a minute. Change them in the panel's
**Settings → NPC market / Landsraad bot**; the **World → Economy** page shows
what they are doing. The database is backed up before they first touch it.

**NPC market** (ported from [Red-Blink's console](https://github.com/Red-Blink/dune-awakening-selfhost-docker), MIT):
the in-game CHOAM broker lists every tradeable item (~3,650 item/grade rows,
about 7,400 listings, Blood and Ice included) on every Exchange and restocks
every hour. The item list and prices come from **Red-Blink's published data,
fetched at every boot**: items they add after a game update are listed
automatically, and the Economy page names them. Only their data files are
downloaded (never code); their pricing rules are ported to
`core/scripts/market_plan.py`, checked row for row against their JavaScript by
`tools/addons/parity.sh` and weekly in CI. If GitHub is unreachable the last
good copy is used, or the copy bundled in the image.

**Buyback** buys any player listing priced at or below `buyback_percent` (95%)
of the bot's own price for that item, at the player's asking price, paying the
seller through the Exchange as usual. It never pays more than a native vendor
sells the item for (so vendor goods cannot be resold at a profit), and it pauses
by itself when Red-Blink has no verified vendor prices for your game build.
An Exchange exists once a player has opened a terminal; it is stocked within a
minute of that. Turning the market off removes the bot's listings.

**Landsraad goals** (idea from [DASH](https://github.com/snapetech/DuneAwakeningSelfHost), MIT):
the game's 70,000 points per house are five players at the top personal reward
tier (14,000). `[landsraad] task_goal` (default 28,000: two players) is applied
to the running term within a minute and to every new term, never below a
house's own top tier; `0` puts the game's goals back. A house already past the
new goal is captured by the game's own trigger, as the next contribution would.
`reveal_watchdog` reveals day one with the game's own function if a term is
still showing no tasks 30 minutes in, a stall DASH once saw.

**Landsraad bot** ([Regent 0.8.1](https://github.com/coastal-ms/DST-DuneServerTool/pull/1050), Apache-2.0):
plays the Landsraad for both factions (or one). Every 15 minutes each side adds
up to 8% of a task's goal to up to three revealed tasks, preferring moves that
build or block lines of five; some turns are idle, some are bursts. It only
changes faction totals (no player earns anything from it), plays only while
someone is online, and wins terms like a real faction would (turn `win_terms`
off to leave the winning capture to players).

| Setting | Default |
|---|---|
| `[market] enabled`, `restock_minutes` | on, 60 |
| `[market] buyback`, `buyback_minutes` | on, 30 |
| `[market] buyback_percent` | 95 (1–100: most the bot pays, as % of its own price) |
| `[market] price_multiplier` | 5 (the level Red-Blink's prices are written for) |
| `[market] exchanges` | `[]` = every Exchange |
| `[landsraad] task_goal`, `reveal_watchdog` | 28000 (0 = the game's 70,000), on |
| `[landsraad_bot] enabled`, `side` | on, `"Both"` |
| `[landsraad_bot] rate`, `turn_minutes` | 8 (% per turn: 2, 4, 8, 12, 20), 15 |
| `[landsraad_bot] win_terms`, `only_with_players` | on, on |

Console: `addons status`, `addons restock`, `addons buyback` (both back up
first), `addons sync` (check Red-Blink now), `addons preview`. The market SQL
templates and the bundled fallback data are generated from a Red-Blink checkout
by `tools/addons/gen-market.sh`; the commit is in `core/data/addons/market/SOURCE`.

## Credits

The low-level layer that makes Funcom's servers run on Linux without Kubernetes
(`core/`) comes from
[Sergentval/pelican-egg-dune-awakening](https://github.com/Sergentval/pelican-egg-dune-awakening)
and [CubeCoders' AMPTemplates](https://github.com/CubeCoders/AMPTemplates), both
MIT. See [ATTRIBUTION.md](ATTRIBUTION.md). The game binaries are Funcom's,
downloaded from Steam at install time.

The market add-on is generated from
[Red-Blink/dune-awakening-selfhost-docker](https://github.com/Red-Blink/dune-awakening-selfhost-docker)
(MIT, © 2026 RedBlink). The Landsraad add-on is Regent by MDC54, from
[DST - Dune Server Tool](https://github.com/coastal-ms/DST-DuneServerTool) by
Coastal (Apache-2.0); its NOTICE is in `core/data/addons/regent/NOTICE`.
