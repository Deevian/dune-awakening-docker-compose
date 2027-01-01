// Economy page: the NPC market, Landsraad goals and the Landsraad bot (core/scripts/addons.sh).
// Both run by themselves from config/dune.toml; this shows what they are doing
// and offers the two "do it now" actions.
(function () {
  const when = (t) => (t ? new Date(t).toLocaleString() : "never");
  const fact = (label, value) => {  // <div><dt>label</dt><dd>value</dd></div>, as the other pages
    const div = document.createElement("div");
    const dt = document.createElement("dt"); dt.textContent = label;
    const dd = document.createElement("dd"); dd.textContent = value;
    div.append(dt, dd);
    return div;
  };
  const row = (cells) => {
    const tr = document.createElement("tr");
    for (const c of cells) { const td = document.createElement("td"); td.textContent = c ?? ""; tr.append(td); }
    return tr;
  };

  async function load() {
    $("eco-result").textContent = "";
    let d;
    try { d = await api("/api/addons"); } catch (e) { $("eco-result").textContent = e.message; return; }
    if (!d.running) { $("eco-market").replaceChildren(fact("Server", `${d.state} — shown once it is running`)); return; }
    if (d.error) { $("eco-result").textContent = d.error; return; }

    const m = d.market || {};
    const ex = (m.exchanges_configured || []).length ? m.exchanges_configured.join(", ")
      : (d.exchanges.length ? `all (${d.exchanges.join(", ")})` : "none yet — stocked when a player first opens an Exchange terminal");
    const p = d.plan || {};
    const paused = m.buyback && p.loaded_at && !p.caps_ok;
    $("eco-market").replaceChildren(
      fact("Market", m.enabled ? `on, restocked every ${m.restock_minutes} min (last ${when(m.last_restock)})` : "off"),
      fact("Buyback", !m.buyback ? "off" : paused
        ? `paused — Red-Blink has no verified vendor prices for game build ${p.game_build} yet, so it could pay more than vendors sell for`
        : `on, every ${m.buyback_minutes} min, pays up to ${p.buyback_percent}% of the bot's price (last ${when(m.last_buyback)})`),
      fact("Exchanges", ex),
      fact("Bot listings", String(d.bot_listings)),
      fact("Item plan", p.loaded_at
        ? `${p.items} items at ${p.multiplier}x prices — ${p.source}, checked ${when(p.loaded_at)} (Red-Blink data from ${when(p.generated_at)})`
        : "not loaded yet — fetched from Red-Blink once the server is up"),
      fact("New items", (p.new_items || []).length ? `${p.new_items.length} at the last check: ${p.new_items.slice(0, 8).join(", ")}${p.new_items.length > 8 ? ", …" : ""}` : "none at the last check"),
      fact("Not in the plan", (d.unknown_listed || []).length
        ? `players have listed ${d.unknown_listed.length} item type(s) the bot does not know yet (Red-Blink has not added them): ${d.unknown_listed.slice(0, 8).join(", ")}`
        : "nothing — every item players list is in the plan"));

    const l = d.landsraad || {};
    const range = l.goal_min == null ? "" : (l.goal_min === l.goal_max ? `${l.goal_min}` : `${l.goal_min}–${l.goal_max}`);
    const r = d.regent;
    $("eco-regent").replaceChildren(
      fact("Task goal", (l.task_goal ? `${l.task_goal} points per house` : "the game's own")
        + (range ? ` — open houses this term need ${range}` : "")
        + (l.game_goal && l.task_goal ? ` (game: ${l.game_goal})` : "")),
      fact("This term", l.term == null ? "no active term" : `${l.captured} captured, ${l.open_tasks} open, ends ${when(l.term_ends)}`),
      fact("Reveal watchdog", (l.reveal_watchdog ? "on" : "off") + (l.reveal_fixes ? ` — repaired ${l.reveal_fixes} term(s)` : "")),
      ...(r ? [
      fact("Bot", r.live ? "playing" : "paused"),
      fact("Plays for", r.side),
      fact("Strength", `${r.rate}% of a task per turn, a turn every ${r.minutes} min`),
      fact("Rules", `${r.only_with_players ? "only while players are online" : "also when nobody is online"}, `
        + `${r.win_terms ? "may win terms" : "never wins a term (players do)"}`),
      fact("Turns played", `${r.turns} (last ${when(r.last_turn)})`),
    ] : [fact("Bot", "not installed yet — it installs itself once the server is up")]));
    $("eco-preview").replaceChildren(...(d.preview.length ? d.preview.map((p) =>
      row([p.faction, p.mode, p.house || "–", p.reason, `${p.points} + ${p.add} / ${p.goal}`]))
      : [row(["", "", "", "No move this turn (no active board, or nothing eligible)", ""])]));
    $("eco-log").replaceChildren(...(d.log.length ? d.log.map((l) =>
      row([when(l.at), l.job, l.exchange ?? "", l.detail])) : [row(["", "Nothing yet", "", ""])]));
  }

  document.querySelectorAll("[data-eco]").forEach((b) => b.addEventListener("click", async () => {
    $("eco-result").textContent = "";
    try {
      await api("/api/command", { line: b.dataset.eco });
      $("eco-result").textContent = "Started — progress is in the Console tab (restock and buyback back up the database first).";
      setTimeout(load, 8000);
    } catch (e) { $("eco-result").textContent = e.message; }
  }));
  document.querySelectorAll("#tab-economy [data-goto]").forEach((a) => a.addEventListener("click", (ev) => {
    ev.preventDefault(); openTab(a.dataset.goto);
  }));
  $("eco-refresh").addEventListener("click", load);
  WORLD.economy = load;
})();
