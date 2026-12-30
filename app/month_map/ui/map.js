
/* ---- month map, on Home of the everyday account (app/month_map/ui/map.js) ---- */
MODULES.push((() => {
  let data = null, asked = null, seen = null, picked = null, ask = { value: "", to: "", error: "", busy: false };
  const everyday = () => S.data && S.data.accounts.find(a => a.is_default_expense && a.unit === "EUR");
  const month = () => S.from && S.to && S.from.slice(0, 7) === S.to.slice(0, 7) ? S.from.slice(0, 7) : null;      // one month = its map
  const wanted = () => { const a = everyday(); return a && S.account === a.name ? month() : null; };
  const ready = () => { const w = wanted(); return w && data && data.available && (data.month.slice(0, 7) === w || (asked === w && closing(data))) ? data : null; };
  const closing = m => m.closing && m.closing.month === m.month ? m.closing : null;      // this map waits for "how much to savings"
  const filters = () => ready() && picked && data.month.slice(0, 7) === wanted();          // the list shows the same month as the map
  const iso_ = d => `${data.month.slice(0, 8)}${String(d).padStart(2, "0")}`, label = d => fmt(iso_(d), { day: "numeric", month: "short" }), num = v => parseFloat(v);
  async function fetchMap() {      // again whenever the app has fresh numbers; the old picture stays meanwhile
    const w = wanted(); if (!w || (seen === S.data && asked === w)) return;
    if (asked !== w) picked = null;
    const mine = S.data; seen = mine; asked = w;
    let got = null; try { got = await callTool("month_map", { month: w });
      /* last month first */ if (got.closing && w === S.data.today.slice(0, 7)) got = await callTool("month_map", { month: got.closing.month.slice(0, 7) }); } catch { /* no map is better than a broken Home */ }
    if (asked !== w || seen !== mine) return;      // a newer question is on its way
    data = got; if (!S.screen) render();
  }
  const paid = x => num(x.spent) + num(x.refunds || 0);      // the purchases alone; a refund is shown apart
  function about(m, d) {
    const x = m.days.find(v => v.day === d), plans = m.planned.filter(p => p.day === d).map(p => `${p.title} ${short(p.amount)}`).join(", ");
    if (!x) return label(d);
    if (d > m.today) return `${label(d)}: ${plans ? plans + " planned" : short(x.plan) + " for this day"}`;
    const out = (x.came_in || []).reduce((s, i) => s + num(i.amount), 0) - num(x.other);      // what went out without being daily spending
    return `${label(d)}: spent ${short(paid(x))} of ${short(x.plan)}` + (num(x.refunds || 0) > 0 ? ` · + ${short(x.refunds)} refund` : "") + (x.came_in || []).map(i => ` · + ${short(i.amount)} ${i.title}`).join("") + (out > 0.004 ? ` · ${MINUS} ${short(out)} rent, transfers` : "");
  }
  function shared(m, d) {          // one quiet line: the coins this day got and gave; the amounts per day stand at the arcs
    const part = (key, words) => { const l = m.fills.filter(f => f[key] === d), sum = l.reduce((s, f) => s + num(f.amount), 0);
      return l.length ? `${short(sum.toFixed(2))} ${words} ${l.length} ${l.length === 1 ? "day" : "days"}` : ""; };
    const text = [part("to_day", "came from"), part("from_day", "went to")].filter(Boolean).join(" · ");
    return text ? `<small>${esc(text)}</small>` : "";
  }
  function held(m, d) {            // the account at the start of the tapped day, above the day's line
    const x = m.days.find(v => v.day === d); if (!x || x.balance == null) return "";
    return `<div class="mm-bal"><b>${esc((num(x.balance) < 0 ? MINUS + " " : "") + short(x.balance))}</b><span>balance at the start of the day</span></div>`;
  }
  const cell = (a, b, c) => `<div><span>${a}</span><b>${esc(b)}</b><small>${esc(c)}</small></div>`;
  function cells(m) {
    if (num(m.harvested)) return cell("Started with", short(m.started_with), fmt(iso_(m.first_day), { day: "numeric", month: "long" })) + cell("Harvest", short(m.harvested), "moved to savings");
    if (m.finished) return cell("Started with", short(m.started_with), fmt(iso_(m.first_day), { day: "numeric", month: "long" })) + cell("Left at the end", short(m.left), num(m.hole) ? "with a hole of " + short(m.hole) : "not spent");
    const spent = paid(m.days.find(v => v.day === m.today));
    return cell("Today", short(m.today_left), spent > 0.004 ? "spent " + short(spent) : "nothing spent yet") + (num(m.hole) ? cell("Hole", short(m.hole), "to fill first") : cell("Buffer", short(m.buffer), "coins on the map"));
  }
  function question(m, c) {
    const to = c.savings.length > 1 ? `<select id="mm-to" aria-label="Savings account">${c.savings.map(n => `<option ${n === ask.to ? "selected" : ""}>${esc(n)}</option>`).join("")}</select>` : esc(c.savings[0]);
    return `<div class="mm-ask"><b>${esc(fmt(m.month, { month: "long" }))} is over</b><small>${esc(short(c.left))} was left on the account.</small>
      <label for="mm-save">How much to ${to}?</label>
      <div class="mm-row"><input id="mm-save" inputmode="decimal" autocomplete="off" placeholder="€" value="${esc(ask.value)}"><button class="btn primary" id="mm-done" ${ask.busy ? "disabled" : ""}>${ask.busy ? "Saving…" : "Done"}</button></div>
      ${ask.error ? `<div class="msg err">${esc(ask.error)}</div>` : ""}<small>0 is fine. Make the transfer itself in your bank.</small></div>`;
  }
  async function done() {
    const c = closing(data), amount = /^0+([.,]0{1,2})?$/.test(ask.value.trim()) ? "0" : cleanAmount(ask.value);
    ask.error = amount ? "" : "Enter an amount, or 0"; if (!amount || ask.busy) return render();
    ask.busy = true; render();
    try {
      await callTool("close_month", { month: c.month.slice(0, 7), to_savings: amount, account: ask.to || c.savings[0] });
      ask = { value: "", to: "", error: "", busy: false }; data = null; picked = null; toast("Saved"); refresh();
    } catch (e) { ask.busy = false; ask.error = e.message; render(); }
  }
  return {
    home() {
      fetchMap(); const m = ready(); if (!m) return "";
      const next = m.planned[0];
      return `<div class="card mm">${drawMonthMap(m, picked)}${picked ? held(m, picked) : ""}<div class="mm-tip" aria-live="polite">${esc(picked ? about(m, picked) : next ? `Next: ${label(next.day)} · ${next.title} ${short(next.amount)}` : "")}${picked ? shared(m, picked) : ""}</div>
        ${closing(m) ? question(m, closing(m)) : `<div class="mm-two">${cells(m)}</div>`}</div>`;
    },
    aboveList: () => filters() ? `<div class="chips" style="margin-top:12px"><button class="chip on" id="mm-clear">✕ ${esc(label(picked))}</button></div>` : "",
    empty: () => filters() ? `<div class="dayhead"><span>${esc(label(picked))}</span></div><div class="card" style="padding:16px;text-align:center;color:var(--muted)">${picked > data.today ? "Nothing yet" : "Nothing spent"}</div>` : "",
    list: (l) => filters() ? l.filter(t => t.day === iso_(picked)) : l,
    replacesPlan: () => !!ready(),            // the map answers "how much a day"; without the module the old line is back
    bind() {
      qa("[data-mm]").forEach(g => g.onclick = () => { const d = +g.dataset.mm; picked = picked === d ? null : d; if (filters() && S.data.has_more) { S.limit = 1000; load({ quiet: true }); } else render(); });
      const c = q("#mm-clear"); if (c) c.onclick = () => { picked = null; render(); };
      const i = q("#mm-save"), to = q("#mm-to"); if (i) { i.oninput = () => { ask.value = i.value; }; q("#mm-done").onclick = done; }
      if (to) to.onchange = () => { ask.to = to.value; };
    },
  };
})());
