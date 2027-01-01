#!/bin/bash
# Regenerates core/data/addons/market/*.sql from a Red-Blink checkout.
#
#   tools/addons/gen-market.sh <redblink-checkout> [price-multiplier=5] [buyback-percent=60] [max-buys=500]
#
# Needs Node 22+. Red-Blink's console imports the `pg` driver at load time;
# nothing here connects to a database, so a stub is provided on NODE_PATH-less
# resolution via a temporary node_modules next to a scratch root.
set -euo pipefail
RB=$(cd "${1:?Red-Blink checkout}" && pwd)
MULT=${2:-5}; PCT=${3:-60}; MAX=${4:-500}
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=$(cd "$HERE/../../core/data/addons/market" && pwd)
WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT

# Scratch repo root: Red-Blink's data plus the build/settings files their
# loaders read. 2207598 = game 1.6.05 (the newest build their vendor prices are
# verified for); 1.6.0 content pack (Blood and Ice) on.
mkdir -p "$WORK/root/runtime/generated/market-bot"
ln -s "$RB/runtime/data" "$WORK/root/runtime/data"
echo 'DUNE_WORLD_IMAGE_TAG=2207598-0-shipping' > "$WORK/root/runtime/generated/image-tags.env"
echo '{"safetyBackups":true,"contentPacks":["1.6.0"],"vendorOnlyBuyback":false}' \
  > "$WORK/root/runtime/generated/market-bot/settings.json"

# Stub `pg` where Node's resolver finds it from inside the checkout's parent.
STUB="$(dirname "$RB")/node_modules/pg"
if [ ! -e "$STUB" ]; then
  mkdir -p "$STUB"; CLEAN_STUB=1
  printf '{"name":"pg","version":"0.0.0-stub","type":"module","main":"index.js"}\n' > "$STUB/package.json"
  printf 'class Pool {}\nclass Client {}\nexport default { Pool, Client, types: { setTypeParser() {} } };\nexport { Pool, Client };\n' > "$STUB/index.js"
fi
node "$HERE/gen-market.mjs" "$RB" "$WORK/root" "$OUT" "$MULT" "$PCT" "$MAX"
[ "${CLEAN_STUB:-0}" = 1 ] && rm -rf "$(dirname "$RB")/node_modules"
echo "Red-Blink commit: $(git -C "$RB" rev-parse --short HEAD 2>/dev/null || echo unknown)" | tee "$OUT/SOURCE"
