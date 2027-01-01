#!/bin/bash
# Dune: Awakening — Pterodactyl install / reinstall.
#
# Runs in the install container (root, server files at /mnt/server, which is
# /home/container at runtime). Safe to re-run: saves live in server/state/ and
# config/, which this script never deletes, and the database is copied to
# backups/ first.
#
#   1. tools        2. safety backup      3. game files (SteamCMD)
#   4. this project (scripts, runtime, Kubernetes stand-in)
#   5. update tools for in-place updates   6. unpack the game's images
set -euo pipefail

REPO="${SOURCE_REPO:-Deevian/dune-awakening-ptero}"
REF="${SOURCE_REF:-main}"
case "${BRANCH:-live}" in
    ptc|PTC) APPID=3104830 ;;
    *)       APPID=4754530 ;;
esac
S=/mnt/server
step() { echo; echo "==> $*"; }

step "Installing tools"
export DEBIAN_FRONTEND=noninteractive
dpkg --add-architecture i386
apt-get update -q
apt-get install -y -q --no-install-recommends \
    ca-certificates curl tar gzip jq file lib32gcc-s1 libcurl4:i386 patchelf \
    iproute2 gawk python3
mkdir -p "$S/steamcmd" "$S/server" "$S/backups" "$S/config"

if [ -f "$S/server/state/pg/data/PG_VERSION" ]; then
    step "Backing up the game database (saves are never deleted by a reinstall)"
    ts=$(date -u +%Y%m%d-%H%M%S)
    tar -czf "$S/backups/pre-reinstall-$ts.tar.gz" -C "$S/server/state" pg/data
    ls -1t "$S"/backups/pre-reinstall-*.tar.gz | tail -n +4 | xargs -r rm -f
fi

step "Downloading the game server (Steam app $APPID, ~5 GB)"
curl -fsSL https://steamcdn-a.akamaihd.net/client/installer/steamcmd_linux.tar.gz | tar -xz -C "$S/steamcmd"
cd "$S/steamcmd"
# A fresh SteamCMD often fails its first app_update with "Missing
# configuration" (app info not loaded yet in that session). Refresh the app
# info and retry; success is SteamCMD's own "Success!" line, not a folder
# that a previous partial download may have left behind.
steam_ok=0
for attempt in 1 2 3; do
    HOME="$S" ./steamcmd.sh +@sSteamCmdForcePlatformType linux +force_install_dir "$S/server" \
        +login anonymous +app_info_update 1 +app_update "$APPID" validate +quit \
        2>&1 | tee "$S/steamcmd-install.log" || true
    if grep -qE "Success! App '$APPID' (fully installed|already up to date)" "$S/steamcmd-install.log"; then
        steam_ok=1; break
    fi
    if [ "$attempt" -lt 3 ]; then
        echo "SteamCMD attempt $attempt did not finish — retrying in 20 seconds..."; sleep 20
    fi
done
if [ "$steam_ok" != 1 ] || [ ! -d "$S/server/images" ]; then
    echo "ERROR: the game download failed after 3 attempts (see SteamCMD's output above," >&2
    echo "       also saved to steamcmd-install.log). Run Reinstall to try again." >&2
    exit 1
fi

step "Downloading $REPO@$REF"
SRC=$(mktemp -d)
curl -fsSL "https://codeload.github.com/$REPO/tar.gz/$REF" | tar -xz -C "$SRC"
SRC=$(echo "$SRC"/*)
[ -d "$SRC/core/scripts" ] && [ -d "$SRC/runtime" ] || {
    echo "ERROR: $REPO@$REF does not look like this project — check Source Repository / Source Version" >&2; exit 1; }
rm -rf "$S/scripts" "$S/data" "$S/runtime" "$S/mock-k8s"
cp -r "$SRC/core/scripts" "$S/scripts"
cp -r "$SRC/core/data" "$S/data"
cp -r "$SRC/runtime" "$S/runtime"
cp -r "$SRC/core/mock-k8s" "$S/mock-k8s"
[ -f "$S/.pteroignore" ] || cp "$SRC/egg/pteroignore" "$S/.pteroignore"
chmod +x "$S"/scripts/*.sh "$S"/runtime/dunectl.py

step "Building the Kubernetes stand-in (mock-k8s)"
# Go from go.dev, checksum-verified (Sergentval/pelican-egg-dune-awakening fbf1b8a).
# Default: the newest stable release go.dev lists. mock-k8s embeds Go's standard
# library (net/http, crypto/tls), so an unsupported toolchain ships its unfixed
# CVEs; the old pin, 1.22.7, was out of support. Go's compatibility promise keeps
# the go 1.22 module building on later releases. Set GO_VERSION (e.g. 1.25.4) to pin.
GO_DL="$S/.gobuild/dl"   # off /tmp: Wings' install tmpfs is small
mkdir -p "$GO_DL"
curl -fsSL 'https://go.dev/dl/?mode=json&include=all' -o "$GO_DL/index.json"
if [ -z "${GO_VERSION:-}" ]; then
    GO_VERSION=$(jq -r '.[] | select(.stable) | .version' "$GO_DL/index.json" | sed 's/^go//' | sort -V | tail -n 1)
fi
GO_VERSION="${GO_VERSION#go}"
[[ "$GO_VERSION" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?$ ]] || { echo "ERROR: GO_VERSION must look like 1.25.4; got '$GO_VERSION'" >&2; exit 1; }
GO_FILE="go${GO_VERSION}.linux-amd64.tar.gz"
GO_SHA256=$(jq -r --arg f "$GO_FILE" '[.[].files[] | select(.filename == $f) | .sha256] | first // empty' "$GO_DL/index.json")
[[ "$GO_SHA256" =~ ^[0-9a-f]{64}$ ]] || { echo "ERROR: go.dev lists no checksum for $GO_FILE (unknown GO_VERSION?)" >&2; exit 1; }
echo "Go $GO_VERSION (sha256 ${GO_SHA256:0:12}...)"
curl -fsSL "https://go.dev/dl/$GO_FILE" -o "$GO_DL/$GO_FILE"
echo "$GO_SHA256  $GO_DL/$GO_FILE" | sha256sum -c --quiet - || { echo "ERROR: $GO_FILE does not match go.dev's sha256 — refusing to build with it" >&2; exit 1; }
rm -rf /usr/local/go
tar -xzf "$GO_DL/$GO_FILE" -C /usr/local
rm -f "$GO_DL/$GO_FILE"
# Build scratch on the server disk: Wings' /tmp is a small tmpfs.
export PATH=/usr/local/go/bin:$PATH GOPATH="$S/.gobuild/path" GOCACHE="$S/.gobuild/cache" GOTMPDIR="$S/.gobuild/tmp"
mkdir -p "$GOPATH" "$GOCACHE" "$GOTMPDIR"
(cd "$S/mock-k8s" && CGO_ENABLED=0 go build -trimpath -ldflags='-s -w' -o "$S/scripts/mock-k8s-go" ./cmd/mock-k8s)
rm -rf "$S/.gobuild" /usr/local/go "$SRC"

step "Bundling the tools for in-place game updates"
rm -rf "$S/tools" && mkdir -p "$S/tools/bin" "$S/tools/lib32"
cp -L /usr/bin/patchelf "$S/tools/bin/patchelf"
[ -e /usr/lib32/ld-linux.so.2 ] && cp -rL /usr/lib32/. "$S/tools/lib32/"

step "Unpacking the game's images (several minutes, little output)"
cd "$S"
ln -snfr server depot
bash scripts/install.sh "$S"

step "Install complete — press Start."
