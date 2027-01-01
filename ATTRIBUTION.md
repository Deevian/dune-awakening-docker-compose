# Attribution

The supervisor (`runtime/`), image (`docker/`), tools, configuration, health
checks, backups/restore flow and Discord alerts were written for
ecdemic-afk/dune-awakening-ptero (a Pterodactyl egg, MIT); this fork turned it
into a Docker Compose image. All of it is built on a reused low-level core.

## `core/` — reused, MIT
Everything under `core/` is taken from
[Sergentval/pelican-egg-dune-awakening](https://github.com/Sergentval/pelican-egg-dune-awakening)
(MIT), which itself builds on
[CubeCoders/AMPTemplates](https://github.com/CubeCoders/AMPTemplates) (MIT,
© CubeCoders Limited), including fixes made for this project (current game
schema: Solaris enum, deleted-character rows, journey `character_id`,
map-down gate by partition, battlepass offline gate, guild edited-by, base
guard on `actors.state`, ports from the primary allocation):

- `core/mock-k8s/` — open-source Kubernetes API stand-in the Funcom Director talks to.
- `core/scripts/install.sh` — extracts Funcom's OCI images and patches binary loaders.
- `core/scripts/prestart.sh`, `start-*.sh`, `migrate-db.sh`, `lib.sh`, … — service launchers.
- `core/scripts/admin-publish.sh` and helpers — game operations (RabbitMQ commands, DB reads/writes).
- `core/data/admin/` — item, vehicle, skill and settings catalogues.

The upstream license and attribution are kept verbatim in
`core/LICENSE.upstream` and `core/ATTRIBUTION.upstream.md`.

Synced with upstream up to e1c2bad (2026-11-07), plus these later upstream
commits ported in 0.25.1:

- f1698ec — `core/scripts/ensure_instancing_modes.py` (+ its test) and the
  prestart loop that sets `PolarCap_1=ClassicalInstancing` in the Director's
  built-in `director_config.ini`.
- c55b543 (by Devority) — initdb exit status checked; a data dir without
  `PG_VERSION` is wiped instead of crash-looping.

## Landsraad goals and reveal watchdog
`core/data/addons/landsraad/` was written for this project after two scripts of
[snapetech/DuneAwakeningSelfHost](https://github.com/snapetech/DuneAwakeningSelfHost)
(DASH, MIT, © 2026 Snap E Tech): `tune-landsraad-goals.sh` (idea: smaller task
goals; this version adjusts the running term instead of replacing the game's
`landsraad_insert_tasks`) and `landsraad-reveal-watchdog.sh` (the day-one
reveal repair, ported).

## `docker/Dockerfile`
Adapted from the same upstream image definition (MIT).

## Funcom
Dune: Awakening and its server binaries belong to Funcom. They are downloaded
from Steam at install time and are not part of this repository.

## Map images and calibration

`runtime/dunectl/web/maps/*.webp` and the map bounds in `runtime/dunectl/world.py`
come from the old panel in
[Sergentval/pelican-egg-dune-awakening](https://github.com/Sergentval/pelican-egg-dune-awakening),
which took them from [Icehunter/dune-admin](https://github.com/Icehunter/dune-admin)
(MIT). The Deep Desert image matches the public tile published by th.gl.

## Deep Desert layouts

`core/data/admin/wickmaps.json` (12 Deep Desert POI layouts) and the icons in
`runtime/dunectl/web/maps/icons/` come from the old panel, which ported them from
[coastal-ms/DST-DuneServerTool](https://github.com/coastal-ms/DST-DuneServerTool)
(Apache-2.0, © 2026 Coastal). Layout data is community-collected and may drift.

## Item pictures

Item and vehicle pictures are not shipped: the panel looks them up on
[awakening.wiki](https://awakening.wiki/) (its public API) and caches them in
`server/state/item-images/`. The pictures are the game's own icons, © Funcom.

## Add-ons

- `core/data/addons/market/*.sql`, `core/data/addons/market/redblink/*.json`,
  `core/scripts/market_plan.py` (a Python port of their pricing rules) and
  `tools/addons/`: generated from, ported from, or copied from
  Red-Blink/dune-awakening-selfhost-docker
  (https://github.com/Red-Blink/dune-awakening-selfhost-docker), MIT License,
  Copyright (c) 2026 RedBlink. License: `core/data/addons/market/LICENSE`.
- `core/data/addons/regent/*.sql`: Regent 0.8.1 by MDC54, from
  coastal-ms/DST-DuneServerTool PR #1050
  (https://github.com/coastal-ms/DST-DuneServerTool/pull/1050), part of
  DST - Dune Server Tool, Copyright 2026 Coastal, Apache License 2.0.
  License and NOTICE: `core/data/addons/regent/LICENSE`, `NOTICE`.
  Unmodified apart from a header comment.

