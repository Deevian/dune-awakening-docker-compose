#!/bin/bash
# Compares core/scripts/market_plan.py with Red-Blink's JavaScript, row for row.
#   tools/addons/parity.sh <redblink-checkout> [build=2207598] [multiplier=5] [percent=60]
# Needs Node 22+ and Python 3.11+. Uses the checkout's runtime/data files.
set -euo pipefail
RB=$(cd "${1:?Red-Blink checkout}" && pwd); BUILD=${2:-2207598}; MULT=${3:-5}; PCT=${4:-60}
HERE=$(cd "$(dirname "$0")" && pwd); WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/root/runtime/generated/market-bot"
ln -s "$RB/runtime/data" "$WORK/root/runtime/data"
echo "DUNE_WORLD_IMAGE_TAG=${BUILD}-0-shipping" > "$WORK/root/runtime/generated/image-tags.env"
pack='[]'; [ "$BUILD" -ge 2194562 ] && pack='["1.6.0"]'
echo "{\"safetyBackups\":true,\"contentPacks\":$pack,\"vendorOnlyBuyback\":false}" > "$WORK/root/runtime/generated/market-bot/settings.json"
STUB="$(dirname "$RB")/node_modules/pg"
if [ ! -e "$STUB" ]; then
  mkdir -p "$STUB"; CLEAN_STUB=1
  printf '{"name":"pg","version":"0.0.0-stub","type":"module","main":"index.js"}\n' > "$STUB/package.json"
  printf 'class Pool {}\nclass Client {}\nexport default { Pool, Client, types: { setTypeParser() {} } };\nexport { Pool, Client };\n' > "$STUB/index.js"
fi
node "$HERE/parity.mjs" "$RB" "$WORK/root" "$MULT" "$PCT" > "$WORK/js.json"
[ "${CLEAN_STUB:-0}" = 1 ] && rm -rf "$(dirname "$RB")/node_modules"
python3 - "$HERE/../../core/scripts" "$RB/runtime/data" "$WORK/js.json" "$BUILD" "$MULT" "$PCT" <<'PY'
import json, sys
sys.path.insert(0, sys.argv[1]); import market_plan as mp
js = json.load(open(sys.argv[3]))
py = mp.build(sys.argv[2], int(sys.argv[4]), int(sys.argv[5]), int(sys.argv[6]))
cols = ["template_id","stack_size","item_price","category_mask","category_depth","quality_level","seed_kind","listing_count","item_stats"]
pairs = {
  "market": (sorted(map(tuple, js["market"])), sorted(tuple(r[c] for c in cols) for r in py["market"])),
  "buy": (sorted(map(tuple, js["buy"])), sorted((r["template_id"], r["quality_level"], r["max_unit_price"]) for r in py["buy"])),
  "disabled": (sorted(map(tuple, js["disabled"])), sorted(map(tuple, py["disabled"]))),
  "vendor caps": (sorted(map(tuple, js["caps"])), sorted(map(tuple, py["vendor_caps"]))),
}
bad = 0
for name, (a, b) in pairs.items():
    if a == b:
        print(f"ok   {name}: {len(a)} rows identical")
    else:
        bad += 1
        sa, sb = set(a), set(b)
        print(f"FAIL {name}: js {len(a)} rows, python {len(b)}; only in js: {sorted(sa-sb)[:3]} only in python: {sorted(sb-sa)[:3]}")
sys.exit(1 if bad else 0)
PY
