#!/bin/bash
# dune-entrypoint — what runs when the container starts.
#
#   1. (root) make /data belong to the game user (uid/gid 988)
#   2. copy this image's code into /data (scripts/, data/, runtime/)
#   3. first start only: SteamCMD, then the game server (Steam app, ~5 GB)
#   4. unpack Funcom's images (only the ones that changed) and patch loaders
#   5. run the supervisor (dunectl), which starts everything and the web panel
#
# Saves, config and backups (server/state/, config/, backups/) are never touched
# here. Game updates after the first install are the supervisor's job
# (AUTO_UPDATE / the `update` command), as before.
set -euo pipefail

DATA=${DUNE_BASE_DIR:-/data}
CODE=/opt/dune
RUN_AS=988
log() { printf '[entrypoint] %s\n' "$*"; }
die() { printf '[entrypoint] ERROR: %s\n' "$*" >&2; exit 1; }

# A command given to the container (docker run <image> bash, a test script)
# runs instead of the server, untouched, as most images do.
if [ "$#" -gt 0 ]; then
  exec "$@"
fi

if [ "$(id -u)" = 0 ]; then
  mkdir -p "$DATA"
  # Only what is not already ours: cheap on every later start.
  find "$DATA" -xdev \( ! -uid "$RUN_AS" -o ! -gid "$RUN_AS" \) -exec chown -h "$RUN_AS:$RUN_AS" {} + 2>/dev/null || true
  exec setpriv --reuid="$RUN_AS" --regid="$RUN_AS" --clear-groups --inh-caps=-all -- "$0"
fi
[ "$(id -u)" = "$RUN_AS" ] || die "run as root (it fixes /data ownership, then drops to uid $RUN_AS) or as uid $RUN_AS"
export HOME="$DATA"
cd "$DATA"

# ---- 2. this image's code ----------------------------------------------------
for d in scripts data; do
  rm -rf "$DATA/.$d.new"
  cp -a "$CODE/$d" "$DATA/.$d.new"
  rm -rf "$DATA/$d"
  mv "$DATA/.$d.new" "$DATA/$d"
done
# runtime/ also holds pids, rendered config and sockets: replace only the code.
mkdir -p "$DATA/runtime"
rm -rf "$DATA/runtime/dunectl" "$DATA/runtime/dunectl.py"
cp -a "$CODE/runtime/." "$DATA/runtime/"
mkdir -p "$DATA/server" "$DATA/config" "$DATA/backups"

# ---- 3. SteamCMD and the game (first start) ----------------------------------
case "${BRANCH:-live}" in
  ptc|PTC) APPID=3104830 ;;
  *)       APPID=4754530 ;;
esac
if [ ! -x "$DATA/steamcmd/steamcmd.sh" ]; then
  log "Downloading SteamCMD"
  mkdir -p "$DATA/steamcmd"
  curl -fsSL https://steamcdn-a.akamaihd.net/client/installer/steamcmd_linux.tar.gz | tar -xz -C "$DATA/steamcmd"
fi
if [ ! -d "$DATA/server/images" ]; then
  log "First start: downloading the game server (Steam app $APPID, ~5 GB). This takes a while."
  ok=0
  for attempt in 1 2 3; do
    # A fresh SteamCMD often fails its first app_update with "Missing configuration":
    # refresh the app info and retry; trust its "Success!" line, not its exit code.
    "$DATA/steamcmd/steamcmd.sh" +@sSteamCmdForcePlatformType linux +force_install_dir "$DATA/server" \
      +login anonymous +app_info_update 1 +app_update "$APPID" validate +quit 2>&1 \
      | tee "$DATA/steamcmd-install.log" || true
    if grep -qE "Success! App '$APPID' (fully installed|already up to date)" "$DATA/steamcmd-install.log" \
       && [ -d "$DATA/server/images" ]; then ok=1; break; fi
    [ "$attempt" -lt 3 ] && { log "SteamCMD attempt $attempt did not finish — retrying in 20 s"; sleep 20; }
  done
  [ "$ok" = 1 ] || die "the game download failed 3 times (see steamcmd-install.log); restart the container to try again"
fi

# ---- 4. unpack (idempotent: unchanged images are skipped) --------------------
ln -snfr "$DATA/server" "$DATA/depot"
bash "$DATA/scripts/install.sh" "$DATA"

# ---- 5. the supervisor ---------------------------------------------------------
exec python3 "$DATA/runtime/dunectl.py" run
