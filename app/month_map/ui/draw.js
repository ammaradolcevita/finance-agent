
/* ---- month map, the picture (app/month_map/ui/draw.js) ----
   Takes the numbers from the tool and returns one SVG. Nothing else knows how it looks: another design = another version
   of this one function. Every day is a <g data-mm="day">, so a tap finds its day. */
function drawMonthMap(m, picked) {
  const n = m.last_day, cols = Math.ceil(n / 3), hw = 23.4, hh = 10.8, tall = 20.5, ox = 3 * hw + 6, oy = 40, H = oy + (cols + 3) * hh + 12;
  const day = {}; m.days.forEach(d => { day[d.day] = { plan: +d.plan, left: +d.left, hole: +d.hole, other: +d.other, income: (d.came_in || []).length > 0 }; });
  const top = Math.max(...m.days.map(d => +d.plan), 0.01), filled = new Set(m.fills.map(f => f.to_day)), planned = new Set(m.planned.map(p => p.day));
  const pt = (x, y, z) => [ox + (x - y) * hw, oy + (x + y) * hh - z], at = d => [(d - 1) % cols, Math.floor((d - 1) / cols)];
  const ink = name => [1, 2, 3].map(i => `var(--mm-${name}-${i})`), shape = (pts, fill, more = "") => `<path d="M${pts.map(p => p.map(v => v.toFixed(1)).join(",")).join("L")}Z" fill="${fill}" ${more}/>`;
  const block = (x, y, a, b, z0, z, c, more) => { const l = x + a, r = x + b, u = y + a, d = y + b;
    return shape([pt(l, d, z), pt(r, d, z), pt(r, d, z0), pt(l, d, z0)], c[1], more) + shape([pt(r, d, z), pt(r, u, z), pt(r, u, z0), pt(r, d, z0)], c[2], more) + shape([pt(l, u, z), pt(r, u, z), pt(r, d, z), pt(l, d, z)], c[0], more); };
  const ring = (x, y, a, b) => [pt(x + a, y + a, 0), pt(x + b, y + a, 0), pt(x + b, y + b, 0), pt(x + a, y + b, 0)];
  const edge = 'stroke="var(--mm-line)" stroke-width=".7" stroke-linejoin="round"';
  let tiles = "", over = "";
  const order = Array.from({ length: n }, (_, i) => i + 1).sort((a, b) => { const [x, y] = at(a), [u, v] = at(b); return x + y - u - v; });
  for (const d of order) {
    const [x, y] = at(d), v = day[d], past = d < m.today || m.finished, now = d === m.today && !m.finished;
    let g = block(x, y, .05, .95, -5, 0, ink(past ? "past" : "base"));
    if (!v) { tiles += `<g opacity=".4">${g}</g>`; continue; }                       // before the account was opened
    if (now) g += shape(ring(x, y, .05, .95), "none", 'stroke="var(--mm-now)" stroke-width="1.7" stroke-linejoin="round"');
    if (v.hole > 0) g += shape(ring(x, y, .17, .83), "var(--mm-hole)", 'stroke="var(--mm-hole-line)" stroke-width="1.4" stroke-dasharray="3 2"');
    else if (filled.has(d) && !v.left) g += shape(ring(x, y, .26, .74), "var(--mm-fill)", 'stroke="var(--mm-gold-1)" stroke-width="1"');
    const h = tall * Math.sqrt(v.plan / top), share = d <= m.today && v.plan ? Math.min(1, v.left / v.plan) : 0;
    if (d <= m.today) for (let i = 0; i < 4 && i / 4 < share - .01; i++) g += block(x, y, .16, .84, i / 4 * h, Math.min(share, (i + 1) / 4) * h, ink("gold"), edge);   // four coins = one day
    else g += block(x, y, .2, .8, 0, 2.4, ink(planned.has(d) ? "plan" : "next"));
    if (picked === d) g += shape(ring(x, y, .05, .95), "none", 'stroke="var(--accent)" stroke-width="2.2" stroke-linejoin="round"');
    tiles += `<g data-mm="${d}">${g}</g>`;
    if (v.other || v.income) { const [cx, cy] = pt(x + .5, y + .5, share * h + 11);
      over += `<circle cx="${cx}" cy="${cy}" r="7" fill="${v.income ? "var(--mm-in)" : "var(--muted)"}" stroke="var(--mm-on)" stroke-width="2"/><path d="M${cx - 3.2},${cy}h6.4${v.income ? `M${cx},${cy - 3.2}v6.4` : ""}" stroke="var(--mm-on)" stroke-width="1.9" stroke-linecap="round"/>`; }
  }
  const mid = (d, z) => { const [x, y] = at(d); return pt(x + .5, y + .5, z); };
  for (const f of m.fills) if (picked === f.from_day || picked === f.to_day) { const a = mid(f.from_day, 6), b = mid(f.to_day, 1), end = picked === f.from_day ? b : a;
    over += `<path d="M${a}Q${(a[0] + b[0]) / 2},${Math.min(a[1], b[1]) - 24} ${b}" fill="none" stroke="var(--mm-now)" stroke-width="1.5" stroke-dasharray="3 3"/><circle cx="${b[0]}" cy="${b[1]}" r="2.6" fill="var(--mm-now)"/>
      <text x="${end[0]}" y="${end[1] - 7}" text-anchor="middle" font-size="9.5" font-weight="600" fill="var(--mm-now)" stroke="var(--surface)" stroke-width="3" paint-order="stroke">${+f.amount < 1 ? "&lt;1" : Math.round(+f.amount)}</text>`; }
  return `<svg class="mm-pic" viewBox="0 0 340 ${H.toFixed(0)}" role="img" aria-label="Map of the month">${tiles}<g pointer-events="none">${over}</g></svg>`;
}
