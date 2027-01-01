// Parity check: Red-Blink's own JavaScript vs core/scripts/market_plan.py, on the
// same data files, build, price multiplier and buyback percent. Prints the JS
// side as JSON; parity.sh compares it with the Python side.
const [RB, ROOT, MULT, PCT] = process.argv.slice(2);
const seed = await import(`${RB}/console/api/src/addonSeedJob.js`);
const jobs = await import(`${RB}/console/api/src/addonJobs.js`);
const ov = await import(`${RB}/console/api/src/services/marketItemOverrides.js`);
const config = { repoRoot: ROOT, mockMode: true };
const schedule = { priceMultiplier: Number(MULT), augmentPricing: "discounted",
  augmentMultiplier: 1, rankedArmorMultiplier: 1, rankedWeaponMultiplier: 1, buybackPercent: Number(PCT) };
const plan = ov.mergeMarketSeedPlanWithOverrides(seed.loadMarketSeedPlan(config), { overrides: {}, newItems: {} }, ov.readExcludedTemplateIds(config));
const price = seed.createListedMarketUnitPrice(plan, schedule);
const market = plan.rows.map((r) => [r.templateId, r.stackSize, price(r), r.categoryMask, r.categoryDepth, r.qualityLevel, r.kind, seed.seedRowListingCount(r, schedule), r.itemStats]);
const bplan = ov.mergeBuybackSeedPlanWithOverrides(jobs.loadBuybackSeedPlan(config), { overrides: {}, newItems: {} },
  [...ov.readExcludedTemplateIds(config), ...ov.readVendorOnlyTemplateIds(ROOT)]);
const buy = jobs.buybackPlanCeilings(bplan, schedule).map((c) => [c.templateId, c.qualityLevel, c.maxUnitPrice]);
const caps = [...ov.readMarketVendorCaps(ROOT)].map(([k, v]) => { const [t, g] = k.split("\u0000"); return [t, Number(g), v]; });
console.log(JSON.stringify({ market, buy, disabled: bplan.disabledGrades, caps }));
