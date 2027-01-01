#!/usr/bin/env python3
"""NPC market plan: Red-Blink's published data files -> the ptero_addons market tables.

Red-Blink's console (MIT, https://github.com/Red-Blink/dune-awakening-selfhost-docker)
extracts every tradeable item from the game and publishes it as data:
  runtime/data/market-seed-plan.json          items, grades, prices, categories,
                                              stacks, vendor prices per game build
  runtime/data/market-exchange-exclusions.json  items the game keeps off the Exchange
  runtime/data/augment-compatibility.json     augment stat-roll counts

`fetch` downloads those three files (data only, never code) into a cache,
keeping the last good copy and falling back to the copy bundled in the image.
`build` turns them into CSV files for the market SQL (core/data/addons/market),
applying Red-Blink's own rules — ported from console/api/src/addonSeedJob.js,
addonJobs.js, services/marketItemOverrides.js, exchangeCategoryMask.js and
marketContentPacks.js — so the market lists what theirs would. A parity test
against their JavaScript (tools/addons/parity.sh) keeps the port honest.

Usage:
  market_plan.py fetch <cache-dir> <bundled-dir>            -> prints the dir to use
  market_plan.py build <data-dir> <out-dir> --build REV --multiplier N --percent N
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import shutil
import sys
import urllib.request

RAW = "https://raw.githubusercontent.com/Red-Blink/dune-awakening-selfhost-docker/main/runtime/data/"
FILES = ("market-seed-plan.json", "market-exchange-exclusions.json", "augment-compatibility.json")
MAX_BYTES = 10 * 1024 * 1024
BLOOD_AND_ICE_BUILD = 2194562                     # installedGameBuild.js supportsBloodAndIce
CONTENT_PACK = "1.6.0"                            # marketContentPacks.js (on when the build supports it)
CONSOLE_ADDITIONS = ("ProcessedIce", "SolarisCoin")  # marketItemOverrides.js CONSOLE_EXCHANGE_ADDITION_IDS
AUGMENT = re.compile(r"^T\d+_Augment_", re.I)
AUGMENT_STAT_ROLL = 0.2
MISSING = object()


# ---------------------------------------------------------------- JS semantics
def js_number(v) -> float:
    """JavaScript Number(v) for JSON values (MISSING = undefined)."""
    if v is MISSING:
        return math.nan
    if v is None or v is False:
        return 0.0
    if v is True:
        return 1.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.strip()
        if s == "":
            return 0.0
        try:
            return float(s)
        except ValueError:
            return math.nan
    return math.nan


def js_trunc_or(v, default: int) -> int:
    """Math.trunc(Number(v) || default)."""
    n = js_number(v)
    if math.isnan(n) or n == 0:
        return default
    return int(n)


def clamp_integer(v, fallback: int, lo: int, hi: int) -> int:
    n = js_number(v)
    if math.isnan(n) or math.isinf(n) or n != int(n) or n < lo or n > hi:
        return fallback
    return int(n)


def nullish(v, alt):
    """JavaScript `v ?? alt` (MISSING and None are nullish)."""
    return alt if v is MISSING or v is None else v


def js_round(x: float) -> int:
    return math.floor(x + 0.5)


def round_price(value: float) -> int:
    n = value if (isinstance(value, (int, float)) and not math.isnan(value) and value) else 1
    n = max(1, n)
    step = 10000 if n >= 1000000 else 1000 if n >= 100000 else 100 if n >= 10000 else 10 if n >= 1000 else 1
    return max(1, js_round(n / step) * step)


def get(row: dict, key: str):
    return row[key] if key in row else MISSING


# ---------------------------------------------------------------- categories
def pack_mask(d1=0, d2=0, d3=0, d4=0) -> int:
    return ((d1 & 0xff) << 24) | ((d2 & 0xff) << 16) | ((d3 & 0xff) << 8) | (d4 & 0xff)


RANGED_FOLDER_BY_LEGACY_TYPE = {2: 0, 3: 5, 4: 7, 5: 3, 6: 4, 7: 2, 8: 1, 9: 6, 10: 8, 11: 9, 12: 10, 13: 11}


def normalize_category(mask: int, depth: int, kind: str, template_id: str) -> tuple[int, int]:
    """exchangeCategoryMask.js normalizeExchangeCategory."""
    mask = mask & 0xffffffff
    d1, d2, d3, d4 = (mask >> 24) & 0xff, (mask >> 16) & 0xff, (mask >> 8) & 0xff, mask & 0xff
    kind = (kind or "").lower()
    if d1 == 2:  # vehicles
        if re.match(r"^Treadwheel", (template_id or "").strip(), re.I):
            if kind == "equippable" and d2 == 5:
                return pack_mask(2, 0, d3, d4), depth
            if kind == "schematic" and d2 == 6 and d3 == 5:
                return pack_mask(2, 6, 0), depth
        return mask, depth
    if d1 != 1:
        return mask, depth
    if kind == "ammunition" or (depth == 2 and d2 == 14 and d3 == 0):
        return pack_mask(1, 2), 2
    if depth >= 3:
        return mask, depth
    if kind == "equippable" and depth == 2 and d3 == 0 and d2 in RANGED_FOLDER_BY_LEGACY_TYPE:
        return pack_mask(1, 1, RANGED_FOLDER_BY_LEGACY_TYPE[d2]), 3
    return mask, depth


def category_mask_for_build(template_id: str, kind: str, mask: int, blood_and_ice: bool) -> int:
    """marketContentPacks.js marketCategoryMaskForBuild."""
    if blood_and_ice or not AUGMENT.match(template_id):
        return mask
    if kind == "schematic" and mask == 0x04060000:
        return 0x04040000
    if kind == "equippable" and mask == 0x04050000:
        return 0x04030000
    return mask


# ---------------------------------------------------------------- data files
def exclusion_ids(data) -> list[str]:
    """Every id the Exchange never carries (parseExchangeExclusions + the built-in additions).
    Raises on a wrong shape, like theirs, so a damaged file never reads as a shorter list."""
    if not isinstance(data, dict):
        raise ValueError("market-exchange-exclusions.json is not an object")
    game = data.get("game")
    if not isinstance(game, list) or not game or any(not isinstance(i, str) or not i.strip() for i in game):
        raise ValueError('market-exchange-exclusions.json has no valid "game" list')
    game = [i.strip() for i in game]
    count = (data.get("provenance") or {}).get("gameCount")
    if len(set(game)) != len(game) or (count is not None and len(game) != count):
        raise ValueError("market-exchange-exclusions.json has an incomplete or duplicate game list")
    grants = data.get("gameGrantIds", [])
    additions = data.get("consoleAdditions", [])
    if not isinstance(grants, list) or not isinstance(additions, list) \
            or any(not isinstance(a, dict) or not str(a.get("id", "")).strip() for a in additions):
        raise ValueError("market-exchange-exclusions.json has a damaged list")
    return list(CONSOLE_ADDITIONS) + game + [str(g).strip() for g in grants] + [a["id"].strip() for a in additions]


def augment_roll_counts(data) -> dict[str, int]:
    """addonSeedJob.js augmentStatRollCounts."""
    out: dict[str, int] = {}
    augments = data.get("augments") if isinstance(data, dict) else None
    if not isinstance(augments, dict):
        return out
    for tid, entry in augments.items():
        entry = entry if isinstance(entry, dict) else {}
        explicit = js_number(nullish(get(entry, "rollCount"), get(entry, "statRollCount")))
        if not math.isnan(explicit) and not math.isinf(explicit) and explicit > 0:
            out[tid] = int(explicit)
            continue
        ge = entry.get("gradeEffects")
        counts = [len(v) for v in (ge.values() if isinstance(ge, dict) else []) if isinstance(v, list) and len(v) > 0]
        if counts:
            out[tid] = max(counts)
            continue
        summary = entry.get("effectSummary")
        if isinstance(summary, str) and summary.strip():
            out[tid] = max(1, len([p for p in summary.split(";") if p.strip()]))
    return out


def item_stats(dur_cur: int, dur_max: int, rolls: list[float] | None) -> str:
    stats: dict = {"FItemStackAndDurabilityStats": [[], {
        "CurrentDurability": dur_cur, "MaxDurability": dur_max, "DecayedMaxDurability": dur_max}]}
    if rolls:
        stats["FAugmentItemStats"] = [[], {"StatRolls": rolls, "AppliedEffectIndices": []}]
    return json.dumps(stats, separators=(",", ":"))


def vendor_caps(plan: dict, build: int | None) -> dict[tuple[str, int], int]:
    """marketItemOverrides.js readMarketVendorCaps: native Solari price - 1, only for verified builds."""
    pricing = plan.get("vendor_pricing")
    if not isinstance(pricing, dict) or not isinstance(pricing.get("world_image_build"), int) \
            or not isinstance(pricing.get("solari_prices"), list):
        return {}
    extra = (pricing.get("verified_builds") or {}).get(str(build), {}).get("additional_solari_prices") if build else None
    compatible = pricing.get("assumed_compatible_world_image_builds") or []
    if build != pricing["world_image_build"] and not isinstance(extra, list) and not (build and build in compatible):
        return {}
    prices = pricing["solari_prices"] + (extra if isinstance(extra, list) else [])
    out = {}
    for p in prices:
        if (isinstance(p, list) and len(p) == 3 and isinstance(p[0], str) and p[0]
                and isinstance(p[1], int) and 0 <= p[1] <= 5 and isinstance(p[2], int) and p[2] >= 1):
            out[(p[0], p[1])] = p[2] - 1
    return out


def excluded_ids(plan: dict, exclusions: list[str], blood_and_ice: bool) -> list[str]:
    """marketItemOverrides.js readExcludedTemplateIds, with the 1.6.0 pack on when the build has it."""
    out = list(exclusions) + [str(i) for i in (plan.get("unsafe_template_ids") or [])]
    if not blood_and_ice:
        out += [str(i) for i in (plan.get("unsafe_before_1_6") or [])]
    content = {}
    for row in plan.get("rows") or []:
        if isinstance(row, dict) and row.get("content"):
            content[str(nullish(get(row, "template_id"), row.get("templateId", ""))).strip()] = str(row["content"])
    for tid in (plan.get("vendor_pricing") or {}).get("polar_cap_scrip_or_ice_templates") or []:
        content[tid] = CONTENT_PACK
    enabled = {CONTENT_PACK} if blood_and_ice else set()
    out += [tid for tid, pack in content.items() if pack not in enabled]
    return out


def folded(ids) -> set[str]:
    return {str(i).strip().lower() for i in ids}


# ---------------------------------------------------------------- pricing
def is_augment_schematic(row: dict) -> bool:
    return row["kind"] == "schematic" or str(row["templateId"]).endswith("_Schematic")


def listed_unit_price(rows: list[dict], source: float, multiplier: int):
    """addonSeedJob.js createListedMarketUnitPrice (discounted augments, category multipliers 1)."""
    schem = {}
    for r in rows:
        if is_augment_schematic(r) and AUGMENT.match(r["templateId"]):
            schem[f"{r['templateId']}:{r['qualityLevel']}"] = r["price"]

    def price(r: dict) -> int:
        base = r["price"]
        if not is_augment_schematic(r) and AUGMENT.match(r["templateId"]):
            s = schem.get(f"{r['templateId']}_Schematic:{r['qualityLevel']}")
            base = s / 2 if s else r["price"] / 20
        return round_price((base / source) * multiplier)
    return price


def _validate(row: dict, index: int) -> tuple[str, float]:
    tid = str(nullish(get(row, "template_id"), "")).strip()
    if not tid or len(tid) > 200:
        raise ValueError(f"market seed plan row {index + 1} has an invalid template_id")
    price = js_number(get(row, "price"))
    if math.isnan(price) or math.isinf(price) or price <= 0:
        raise ValueError(f"market seed plan row {index + 1} has an invalid price")
    return tid, price


def seed_rows(plan: dict, rolls: dict[str, int], blood_and_ice: bool) -> list[dict]:
    """addonSeedJob.js loadMarketSeedPlan (+ validateAugmentSchematicGrades)."""
    rows = []
    for i, raw in enumerate(plan["rows"]):
        tid, price = _validate(raw, i)
        kind = str(raw.get("kind") or "equippable")[:40]
        mask = category_mask_for_build(tid, kind, js_trunc_or(get(raw, "category_mask"), 0), blood_and_ice)
        mask, depth = normalize_category(mask, clamp_integer(get(raw, "category_depth"), 1, 0, 4), kind, tid)
        dur_max = clamp_integer(nullish(get(raw, "durability_max"), nullish(get(raw, "durability_cur"), 100)), 100, 100, 200)
        dur_cur = min(clamp_integer(nullish(get(raw, "durability_cur"), dur_max), dur_max, 100, 200), dur_max)
        stat = [AUGMENT_STAT_ROLL] * rolls.get(tid, 1) if kind != "schematic" and AUGMENT.match(tid) else None
        rows.append({
            "templateId": tid, "stackSize": max(1, js_trunc_or(get(raw, "stack_size"), 1)), "price": price,
            "categoryMask": mask, "categoryDepth": depth, "qualityLevel": clamp_integer(get(raw, "quality_level"), 0, 0, 5),
            "kind": kind, "listings": max(1, js_trunc_or(get(raw, "listings"), 1)),
            "itemStats": item_stats(dur_cur, dur_max, stat), "enabled": raw.get("enabled") is not False,
        })
    items = {(r["templateId"], r["qualityLevel"]) for r in rows if r["kind"] == "equippable" and AUGMENT.match(r["templateId"])}
    for r in rows:
        if r["kind"] == "schematic" and AUGMENT.match(r["templateId"]) and r["templateId"].endswith("_Schematic"):
            if (r["templateId"][:-len("_Schematic")], r["qualityLevel"]) not in items:
                raise ValueError(f"unsupported augment schematic grade: {r['templateId']} quality {r['qualityLevel']}")
    return rows


def buy_rows(plan: dict) -> list[dict]:
    """addonJobs.js loadBuybackSeedPlan (the fields buyback uses)."""
    rows = []
    for i, raw in enumerate(plan["rows"]):
        tid, price = _validate(raw, i)
        rows.append({"templateId": tid, "price": price, "qualityLevel": clamp_integer(get(raw, "quality_level"), 0, 0, 5),
                     "kind": str(raw.get("kind") or "equippable")[:40], "enabled": raw.get("enabled") is not False})
    return rows


def build(data_dir: str, build_rev: int | None, multiplier: int, percent: int) -> dict:
    plan = json.load(open(os.path.join(data_dir, "market-seed-plan.json"), encoding="utf-8"))
    if not isinstance(plan, dict) or not isinstance(plan.get("rows"), list) or not plan["rows"]:
        raise ValueError("market seed plan has no rows")
    exclusions = exclusion_ids(json.load(open(os.path.join(data_dir, "market-exchange-exclusions.json"), encoding="utf-8")))
    rolls = augment_roll_counts(json.load(open(os.path.join(data_dir, "augment-compatibility.json"), encoding="utf-8")))
    bi = bool(build_rev and build_rev >= BLOOD_AND_ICE_BUILD)
    pm = js_number(get(plan, "price_multiplier"))
    source = max(1.0, pm if pm and not math.isnan(pm) else 1.0)  # Math.max(1, Number(plan.price_multiplier) || 1)
    excluded = excluded_ids(plan, exclusions, bi)

    # reseed: mergeMarketSeedPlanWithOverrides (no operator overrides), then the seed SQL's pricing
    unsafe = folded(excluded + list(CONSOLE_ADDITIONS))
    seed = [r for r in seed_rows(plan, rolls, bi) if r["templateId"].strip().lower() not in unsafe and r["enabled"]]
    price = listed_unit_price(seed, source, multiplier)
    market = [{"template_id": r["templateId"], "stack_size": r["stackSize"], "item_price": price(r),
               "category_mask": r["categoryMask"], "category_depth": r["categoryDepth"], "quality_level": r["qualityLevel"],
               "seed_kind": r["kind"], "listing_count": r["listings"], "item_stats": r["itemStats"]} for r in seed]

    # buyback: mergeBuybackSeedPlanWithOverrides (vendor-only Polar Cap schematics left out) + buybackPlanCeilings
    vendor_only = [str(t) for t in (plan.get("vendor_pricing") or {}).get("polar_cap_scrip_or_ice_templates") or []]
    bunsafe = folded(excluded + vendor_only + list(CONSOLE_ADDITIONS))
    brows, disabled = [], []
    for r in buy_rows(plan):
        if r["templateId"].strip().lower() in bunsafe:
            continue
        if not r["enabled"]:
            disabled.append((r["templateId"], r["qualityLevel"]))
            continue
        brows.append(r)
    bprice = listed_unit_price(brows, source, multiplier)
    best: dict[tuple[str, int], int] = {}
    for r in brows:
        k = (r["templateId"], r["qualityLevel"])
        best[k] = max(best.get(k, 0), bprice(r))
    caps = vendor_caps(plan, build_rev)
    return {
        "market": market,
        "buy": [{"template_id": t, "quality_level": q, "max_unit_price": max(1, (p * percent + 99) // 100)}
                for (t, q), p in sorted(best.items())],
        "disabled": sorted(set(disabled)),
        "vendor_caps": sorted((t, g, c) for (t, g), c in caps.items()),
        "meta": {"items": len({r["template_id"] for r in market}), "rows": len(market),
                 "listings": sum(r["listing_count"] for r in market), "generated_at": str(plan.get("generated_at") or ""),
                 "panel_version": str(plan.get("panel_version") or ""), "caps_ok": bool(caps), "blood_and_ice": bi,
                 "templates": sorted({r["template_id"] for r in market})},
    }


def write(result: dict, out: str) -> None:
    os.makedirs(out, exist_ok=True)

    def csv_out(name, header, rows):
        with open(os.path.join(out, name), "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            w.writerows(rows)
    cols = ["template_id", "stack_size", "item_price", "category_mask", "category_depth", "quality_level",
            "seed_kind", "listing_count", "item_stats"]
    csv_out("market_plan.csv", cols, ([r[c] for c in cols] for r in result["market"]))
    csv_out("buy_plan.csv", ["template_id", "quality_level", "max_unit_price"],
            ([r["template_id"], r["quality_level"], r["max_unit_price"]] for r in result["buy"]))
    csv_out("buy_disabled.csv", ["template_id", "grade"], result["disabled"])
    csv_out("vendor_caps.csv", ["template_id", "grade", "cap"], result["vendor_caps"])
    with open(os.path.join(out, "meta.json"), "w", encoding="utf-8") as fh:
        json.dump(result["meta"], fh)


# ---------------------------------------------------------------- fetch
def _download(name: str) -> bytes:
    req = urllib.request.Request(RAW + name, headers={"User-Agent": "dune-awakening-docker-compose (market plan)"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = resp.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError(f"{name} is larger than {MAX_BYTES} bytes")
    json.loads(body)  # must at least be JSON
    return body


def fetch(cache: str, bundled: str) -> tuple[str, str]:
    """Download the three files into <cache>/new, check they build, then make them <cache>/current.
    Returns (dir to use, how it was chosen). A failure keeps the last good copy, or the bundled one."""
    os.makedirs(cache, exist_ok=True)
    new, cur = os.path.join(cache, "new"), os.path.join(cache, "current")
    try:
        shutil.rmtree(new, ignore_errors=True)
        os.makedirs(new)
        for name in FILES:
            with open(os.path.join(new, name), "wb") as fh:
                fh.write(_download(name))
        build(new, None, 5, 60)  # the data must go through the whole pipeline before it is used
        shutil.rmtree(cur, ignore_errors=True)
        os.replace(new, cur)
        return cur, "downloaded from Red-Blink"
    except Exception as exc:  # network, GitHub, or data that does not build
        shutil.rmtree(new, ignore_errors=True)
        why = f"{type(exc).__name__}: {exc}"[:200]
        if all(os.path.exists(os.path.join(cur, n)) for n in FILES):
            return cur, f"last good copy (download failed — {why})"
        return bundled, f"copy bundled in the image (download failed — {why})"


def sha(data_dir: str) -> str:
    h = hashlib.sha256()
    for name in FILES:
        with open(os.path.join(data_dir, name), "rb") as fh:
            h.update(fh.read())
    return h.hexdigest()[:12]


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("cache")
    f.add_argument("bundled")
    b = sub.add_parser("build")
    b.add_argument("data")
    b.add_argument("out")
    b.add_argument("--build", default="")
    b.add_argument("--multiplier", type=int, default=5)
    b.add_argument("--percent", type=int, default=60)
    a = ap.parse_args(argv[1:])
    if a.cmd == "fetch":
        where, how = fetch(a.cache, a.bundled)
        print(f"{where}\t{how}\t{sha(where)}")
        return 0
    rev = int(a.build) if str(a.build).isdigit() else None
    result = build(a.data, rev, a.multiplier, a.percent)
    write(result, a.out)
    m = result["meta"]
    print(f"{m['items']} items, {m['rows']} rows, {m['listings']} listings, vendor caps {'ok' if m['caps_ok'] else 'MISSING'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
