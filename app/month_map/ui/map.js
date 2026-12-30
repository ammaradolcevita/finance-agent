
/* ---- month map, on Home of the everyday account (app/month_map/ui/map.js) ---- */
MODULES.push((() => {
  let data = null, asked = null, seen = null, picked = null;
  const everyday = () => S.data && S.data.accounts.find(a => a.is_default_expense && a.unit === "EUR");
  const month = () => S.from && S.to && S.from.slice(0, 7) === S.to.slice(0, 7) ? S.from.slice(0, 7) : null;      // one month = its map
  const wanted = () => { const a = everyday(); return a && S.account === a.name ? month() : null; };
  const ready = () => { const w = wanted(); return w && data && data.available && data.month.slice(0, 7) === w ? data : null; };
  const iso_ = d => `${data.month.slice(0, 8)}${String(d).padStart(2, "0")}`, label = d => fmt(iso_(d), { day: "numeric", month: "short" }), num = v => parseFloat(v);
  async function fetchMap() {      // again whenever the app has fresh numbers; the old picture stays meanwhile
    const w = wanted(); if (!w || (seen === S.data && asked === w)) return;
    if (asked !== w) picked = null;
    seen = S.data; asked = w;
    let got = null; try { got = await callTool("month_map", { month: w }); } catch { /* no map is better than a broken Home */ }
    if (asked !== w) return;
    data = got; if (!S.screen) render();
  }
  function about(m, d) {
    const x = m.days.find(v => v.day === d), plans = m.planned.filter(p => p.day === d).map(p => `${p.title} ${short(p.amount)}`).join(", ");
    if (!x) return label(d);
    if (d > m.today) return `${label(d)}: ${plans ? plans + " planned" : short(x.plan) + " for this day"}`;
    const by = m.fills.filter(f => f.to_day === d), to = m.fills.filter(f => f.from_day === d), list = (l, k) => l.map(f => `${short(f.amount)} ${k === "to_day" ? "to" : "from"} ${label(f[k])}`).join(", ");
    return `${label(d)}: spent ${short(x.spent)} of ${short(x.plan)}` + (num(x.other) ? ` · ${num(x.other) > 0 ? "+" : MINUS} ${short(x.other)}` : "") + (by.length ? ` · covered with ${list(by, "from_day")}` : "") + (to.length ? ` · gave ${list(to, "to_day")}` : "");
  }
  function held(m, d) {            // the account at the start of the tapped day, above the day's line
    const x = m.days.find(v => v.day === d); if (!x || x.balance == null) return "";
    return `<div class="mm-bal"><b>${esc((num(x.balance) < 0 ? MINUS + " " : "") + short(x.balance))}</b><span>balance at the start of the day</span></div>`;
  }
  const cell = (a, b, c) => `<div><span>${a}</span><b>${esc(b)}</b><small>${esc(c)}</small></div>`;
  function cells(m) {
    if (num(m.harvested)) return cell("Started with", short(m.started_with), fmt(iso_(m.first_day), { day: "numeric", month: "long" })) + cell("Harvest", short(m.harvested), "moved to savings");
    if (m.finished) return cell("Started with", short(m.started_with), fmt(iso_(m.first_day), { day: "numeric", month: "long" })) + cell("Left at the end", short(m.left), num(m.hole) ? "with a hole of " + short(m.hole) : "not spent");
    const spent = m.days.find(v => v.day === m.today).spent;
    return cell("Today", short(m.today_left), num(spent) > 0 ? "spent " + short(spent) : "nothing spent yet") + (num(m.hole) ? cell("Hole", short(m.hole), "to fill first") : cell("Buffer", short(m.buffer), "coins on the map"));
  }
  const savings = () => S.data.accounts.find(a => a.kind === "savings" && a.is_active !== false);
  const harvest = (m) => !m.finished && m.today === m.last_day && !num(m.harvested) && num(m.left) > 0 && savings();
  return {
    home() {
      fetchMap(); const m = ready(); if (!m) return "";
      const next = m.planned[0];
      return `<div class="card mm">${drawMonthMap(m, picked)}${picked ? held(m, picked) : ""}<div class="mm-tip" aria-live="polite">${esc(picked ? about(m, picked) : next ? `Next: ${label(next.day)} · ${next.title} ${short(next.amount)}` : "")}</div>
        <div class="mm-two">${cells(m)}</div>${harvest(m) ? `<div class="btns"><button class="btn primary" id="mm-harvest">Harvest ${esc(short(m.left))}</button></div>` : ""}</div>`;
    },
    aboveList: () => ready() && picked ? `<div class="chips" style="margin-top:12px"><button class="chip on" id="mm-clear">✕ ${esc(label(picked))}</button></div>` : "",
    empty: () => ready() && picked ? `<div class="dayhead"><span>${esc(label(picked))}</span></div><div class="card" style="padding:16px;text-align:center;color:var(--muted)">${picked > data.today ? "Nothing yet" : "Nothing spent"}</div>` : "",
    list: (l) => ready() && picked ? l.filter(t => t.day === iso_(picked)) : l,
    replacesPlan: () => !!ready(),            // the map answers "how much a day"; without the module the old line is back
    bind() {
      qa("[data-mm]").forEach(g => g.onclick = () => { const d = +g.dataset.mm; picked = picked === d ? null : d; if (picked && S.data.has_more) { S.limit = 1000; load({ quiet: true }); } else render(); });
      const c = q("#mm-clear"); if (c) c.onclick = () => { picked = null; render(); };
      const h = q("#mm-harvest"); if (h) h.onclick = () => { openForm(); Object.assign(S.screen.v, { type: "transfer", account: data.account, to_account: savings().name, amount: String(data.left).replace(".", ",") }); render(); };
    },
  };
})());
