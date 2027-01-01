#!/bin/bash
# Regenerates the market SQL templates (core/data/addons/market/*.sql) and the
# bundled fallback copy of Red-Blink's data files from a Red-Blink checkout.
#
#   tools/addons/gen-market.sh <redblink-checkout>
#
# Needs Node 22+. Only needed when Red-Blink changes their SQL builders or to
# refresh the bundled fallback data: at boot the server fetches the current
# data files itself (core/scripts/market_plan.py).
set -euo pipefail
RB=$(cd "${1:?Red-Blink checkout}" && pwd)
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=$(cd "$HERE/../../core/data/addons/market" && pwd)

# Red-Blink's console imports the `pg` driver at load time; nothing here
# connects to a database, so a stub is placed where Node's resolver finds it.
STUB="$(dirname "$RB")/node_modules/pg"
if [ ! -e "$STUB" ]; then
  mkdir -p "$STUB"; CLEAN_STUB=1
  printf '{"name":"pg","version":"0.0.0-stub","type":"module","main":"index.js"}\n' > "$STUB/package.json"
  printf 'class Pool {}\nclass Client {}\nexport default { Pool, Client, types: { setTypeParser() {} } };\nexport { Pool, Client };\n' > "$STUB/index.js"
fi
node "$HERE/gen-market.mjs" "$RB" "$OUT"
[ "${CLEAN_STUB:-0}" = 1 ] && rm -rf "$(dirname "$RB")/node_modules"

mkdir -p "$OUT/redblink"
for f in market-seed-plan.json market-exchange-exclusions.json augment-compatibility.json; do
  cp "$RB/runtime/data/$f" "$OUT/redblink/$f"
done
rev=$(git -C "$RB" rev-parse --short HEAD 2>/dev/null || echo unknown)
echo "Red-Blink commit: $rev" | tee "$OUT/SOURCE"
