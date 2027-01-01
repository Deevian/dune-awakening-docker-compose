// Economy page: the NPC market and the Landsraad bot (core/scripts/addons.sh).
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
    $("eco-market").replaceChildren(
      fact("Market", m.enabled ? `on, restocked every ${m.restock_minutes} min (last ${when(m.last_restock)})` : "off"),
      fact("Buyback", m.buyback ? `on, every ${m.buyback_minutes} min (last ${when(m.last_buyback)})` : "off"),
      fact("Exchanges", ex),
      fact("Bot listings", String(d.bot_listings)));

    const r = d.regent;
    $("eco-regent").replaceChildren(...(r ? [
      fact("State", r.live ? "playing" : "paused"),
      fact("Plays for", r.side),
      fact("Strength", `${r.rate}% of a task per turn, a turn every ${r.minutes} min`),
      fact("Rules", `${r.only_with_players ? "only while players are online" : "also when nobody is online"}, `
        + `${r.win_terms ? "may win terms" : "never wins a term (players do)"}`),
      fact("Turns played", `${r.turns} (last ${when(r.last_turn)})`),
    ] : [fact("State", "not installed yet — it installs itself once the server is up")]));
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
      $("eco-result").textContent = "Started (after a database backup) — progress is in the Console tab.";
      setTimeout(load, 8000);
    } catch (e) { $("eco-result").textContent = e.message; }
  }));
  document.querySelectorAll("#tab-economy [data-goto]").forEach((a) => a.addEventListener("click", (ev) => {
    ev.preventDefault(); openTab(a.dataset.goto);
  }));
  $("eco-refresh").addEventListener("click", load);
  WORLD.economy = load;
})();
