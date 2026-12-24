// Kanary: renders docs/data/dashboard.json. No libraries: plain DOM + SVG.
(async function () {
  const STATUS = {
    calm:    { cls: "nominal", icon: "✓", label: "nominal" },
    watch:   { cls: "watch",   icon: "!", label: "watch" },
    alert:   { cls: "alert",   icon: "▲", label: "alert" },
    no_data: { cls: "no_data", icon: "–", label: "no signal" },
  };
  const CELL = 0.3;          // stress per lit cell; 10 cells = 3.0
  const $ = (sel) => document.querySelector(sel);
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const st = (k) => STATUS[k] || STATUS.no_data;
  const sig = (k) => { const s = st(k); return `<span class="sig ${s.cls}"><span aria-hidden="true">${s.icon}</span> ${s.label}</span>`; };
  const fmtZ = (z) => (z === null || z === undefined ? "––" : (z > 0 ? "+" : z < 0 ? "−" : "") + Math.abs(z).toFixed(2));
  const fmtVal = (v) => {
    const a = Math.abs(v), s = v < 0 ? "−" : "";
    return s + (a >= 1000 ? a.toLocaleString(undefined, { maximumFractionDigits: 0 }) : a >= 100 ? a.toFixed(1) : a.toFixed(2));
  };
  const fmtDate = (iso, freq) => {
    const d = new Date(iso + "T00:00:00");
    if (freq === "quarterly") return `Q${Math.floor(d.getMonth() / 3) + 1} ${d.getFullYear()}`;
    if (freq === "monthly") return d.toLocaleDateString(undefined, { month: "short", year: "numeric" });
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  };
  const cells = (stress, status, row) => {
    const lit = stress > 0 ? Math.min(10, Math.max(1, Math.round(stress / CELL))) : 0;
    const cls = st(status).cls;
    return Array.from({ length: 10 }, (_, i) =>
      `<span class="cell ${i < lit ? "on " + cls : ""}" style="--i:${i};--row:${row}"></span>`).join("");
  };

  let data;
  try {
    const r = await fetch("data/dashboard.json", { cache: "no-store" });
    data = await r.json();
  } catch (e) {
    $("#stages").innerHTML = `<p class="flag err">Couldn't load data/dashboard.json. Run the pipeline to create it.</p>`;
    return;
  }

  // Footer
  $("#t-cell").textContent = CELL;
  $("#t-watch").textContent = $("#t-watch2").textContent = data.thresholds.watch_at;
  $("#t-alert").textContent = data.thresholds.alert_at;
  $("#t-cw").textContent = data.thresholds.chain_watch_through;
  $("#t-ca").textContent = data.thresholds.chain_alert_through;
  $("#t-aa").textContent = data.thresholds.alert_if_stages_at_alert;
  $("#generated").textContent = `Last updated ${new Date(data.generated_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}.`;

  // Overall readout
  const o = data.overall;
  const chainLine = o.lit_through
    ? `Lit through stage ${o.lit_through} of ${o.stages_total}.`
    : `Stage 1 is calm, so the chain hasn't started.`;
  const alertLine = o.alerts ? ` ${o.alerts} ${o.alerts === 1 ? "stage" : "stages"} at alert.` : "";
  $("#overall").innerHTML = `
    <div class="num">${fmtZ(o.stress)}</div>
    <div class="side">${sig(o.status)}<span class="unw">unweighted ${fmtZ(o.stress_unweighted)}</span></div>
    <div class="cap">${chainLine}${alertLine} The number is weighted stress across all signals.</div>`;

  // The stack
  $("#stack").innerHTML = data.stages.map((s, i) => `
    <li><a href="#stage-${s.id}" aria-label="Stage ${i + 1}, ${esc(s.name)}: stress ${fmtZ(s.stress)}, ${st(s.status).label}">
      <span class="idx">${i + 1}</span>
      <span class="name">${esc(s.name)}</span>
      <span class="z">${fmtZ(s.stress)}</span>
      <span class="cells" aria-hidden="true">${cells(s.stress, s.status, i)}</span>
      <span class="meta">${sig(s.status)}</span>
      <span class="count">${s.scored} of ${s.signals.length} signals reporting</span>
    </a></li>`).join("");

  // Stage sections
  const byId = Object.fromEntries(data.signals.map((s) => [s.id, s]));
  $("#stages").innerHTML = data.stages.map((s, i) => `
    <section class="stage" id="stage-${s.id}">
      <div class="stage-head"><h2><span class="n">${i + 1}</span>${esc(s.name)}</h2>${sig(s.status)}</div>
      <p>${esc(s.description)}</p>
      <div class="cards">${s.signals.map((id) => card(byId[id])).join("")}</div>
    </section>`).join("");

  const drawAll = () => data.signals.forEach((s) => {
    const el = document.getElementById(`chart-${s.id}`);
    if (el) drawChart(el, s);
  });
  drawAll();
  let resizeTimer;
  window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(drawAll, 150); });

  function card(s) {
    const L = s.latest;
    const flags = [];
    if (s.fetch_error) flags.push(`<div class="flag err">Last update failed: ${esc(s.fetch_error)}${L ? " Showing the previous data." : ""}</div>`);
    if (s.awaiting) flags.push(`<div class="flag warn">Waiting for hand-entered data. ${esc(s.awaiting)}.</div>`);
    if (s.fetch_warning) flags.push(`<div class="flag warn">${esc(s.fetch_warning)}.</div>`);
    if (s.stale) flags.push(`<div class="flag warn">No new data for longer than expected.</div>`);
    if (s.note && !s.awaiting) flags.push(`<div class="flag">${esc(s.note)}.</div>`);

    const reading = L ? `
      <div class="reading">
        <span class="val">${fmtVal(L.value)}</span>
        <span class="z">stress ${fmtZ(L.stress)} · ${fmtDate(L.date, s.frequency)}</span>
      </div>` : "";

    const chart = s.history.length > 1
      ? `<svg class="chart" id="chart-${s.id}" role="img" aria-label="${esc(s.name)} over time"></svg>`
      : `<div class="empty">${s.manual ? "Add rows to the file in data/manual/ and the chart appears on the next update." : "The chart appears after the first successful update."}</div>`;

    const rows = s.history.slice(-12).reverse().map(([d, v, z]) =>
      `<tr><td>${fmtDate(d, s.frequency)}</td><td>${fmtVal(v)}</td><td>${fmtZ(z)}</td></tr>`).join("");
    const table = s.history.length ? `<details><summary>Show the last 12 readings</summary>
      <table><thead><tr><th>Date</th><th>Value</th><th>Stress</th></tr></thead><tbody>${rows}</tbody></table></details>` : "";

    const base = s.baseline ? `Normal: ${s.baseline.start.slice(0, 4)}–${s.baseline.end.slice(0, 4)}${s.baseline.provisional ? " (provisional)" : ""}` : "";
    const halved = s.effective_weight < s.weight;
    const weight = `<p class="weight"><span class="w">Weight ${s.weight.toFixed(1)}${halved ? `, counting ${s.effective_weight.toFixed(2)} while its normal period is provisional` : ""}.</span> ${esc(s.weight_reason)}</p>`;
    const status = L ? L.status : "no_data";

    return `<article class="card${status === "alert" ? " is-alert" : ""}">
      <div class="card-head"><h3>${esc(s.name)}</h3>${sig(status)}</div>
      ${reading}
      <div class="units">${esc(s.units)}</div>
      ${chart}
      ${flags.length ? `<div class="flags">${flags.join("")}</div>` : ""}
      <p class="why">${esc(s.why)}</p>
      ${weight}
      ${table}
      <div class="foot"><a href="${esc(s.source_url)}" target="_blank" rel="noopener">${esc(s.source_name)}</a><span>${base}</span></div>
    </article>`;
  }

  function drawChart(svg, s) {
    const W = Math.max(240, Math.round(svg.getBoundingClientRect().width)) || 320;
    const H = 160, m = { l: 34, r: 8, t: 10, b: 20 };
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    const pts = s.history.map(([d, v, z]) => ({ t: new Date(d + "T00:00:00").getTime(), v, z, d }));
    const t0 = pts[0].t, t1 = pts[pts.length - 1].t;
    let lo = Math.min(...pts.map((p) => p.v)), hi = Math.max(...pts.map((p) => p.v));
    const b = s.baseline;
    if (b && b.sd) { lo = Math.min(lo, b.mean - b.sd); hi = Math.max(hi, b.mean + b.sd); }
    const pad = (hi - lo) * 0.08 || 1; lo -= pad; hi += pad;
    const x = (t) => m.l + ((t - t0) / (t1 - t0 || 1)) * (W - m.l - m.r);
    const y = (v) => m.t + (1 - (v - lo) / (hi - lo)) * (H - m.t - m.b);
    const fid = `blur-${s.id}`;

    let g = `<defs><filter id="${fid}" x="-5%" y="-30%" width="110%" height="160%"><feGaussianBlur stdDeviation="3"/></filter></defs>`;
    niceTicks(lo, hi, 4).forEach((v) => {
      g += `<line class="${v === 0 ? "zero" : "grid"}" x1="${m.l}" x2="${W - m.r}" y1="${y(v)}" y2="${y(v)}"/>`;
      g += `<text x="${m.l - 6}" y="${y(v) + 3}" text-anchor="end">${fmtTick(v)}</text>`;
    });
    const years = [];
    for (let yr = new Date(t0).getFullYear() + 1; yr <= new Date(t1).getFullYear(); yr++) years.push(yr);
    const step = Math.ceil(years.length / (W < 360 ? 4 : 6)) || 1;
    years.forEach((yr, i) => {
      if (i % step) return;
      g += `<text x="${x(new Date(yr, 0, 1).getTime())}" y="${H - 5}" text-anchor="middle">${yr}</text>`;
    });
    if (b && b.sd) {
      const yt = y(b.mean + b.sd), yb = y(b.mean - b.sd);
      g += `<rect class="band" x="${m.l}" width="${W - m.l - m.r}" y="${yt}" height="${yb - yt}"/>`;
      g += `<line class="band-edge" x1="${m.l}" x2="${W - m.r}" y1="${yt}" y2="${yt}"/><line class="band-edge" x1="${m.l}" x2="${W - m.r}" y1="${yb}" y2="${yb}"/>`;
    }
    const path = pts.map((p, i) => `${i ? "L" : "M"}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join("");
    const last = pts[pts.length - 1];
    g += `<path class="glow" d="${path}" filter="url(#${fid})"/>`;
    g += `<path class="line" d="${path}"/>`;
    g += `<circle class="head" cx="${x(last.t)}" cy="${y(last.v)}" r="3.5"/>`;
    g += `<line class="cross" y1="${m.t}" y2="${H - m.b}" visibility="hidden"/>`;
    g += `<rect x="${m.l}" y="0" width="${W - m.l - m.r}" height="${H}" fill="transparent"/>`;
    svg.innerHTML = g;

    // Hover / touch-drag: crosshair + readout at the nearest point
    const tip = $("#tooltip"), cross = svg.querySelector(".cross");
    let dot = document.getElementById(`dot-${s.id}`);
    if (!dot) { dot = document.createElement("div"); dot.id = `dot-${s.id}`; dot.className = "hover-dot"; document.body.appendChild(dot); }
    const move = (ev) => {
      const r = svg.getBoundingClientRect();
      const tAt = t0 + (((ev.clientX - r.left) / r.width * W - m.l) / (W - m.l - m.r)) * (t1 - t0);
      let best = pts[0];
      for (const p of pts) if (Math.abs(p.t - tAt) < Math.abs(best.t - tAt)) best = p;
      const cx = x(best.t);
      cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); cross.setAttribute("visibility", "visible");
      const px = r.left + (cx / W) * r.width, py = r.top + (y(best.v) / H) * r.height;
      dot.style.left = px + "px"; dot.style.top = py + "px"; dot.style.display = "block";
      tip.innerHTML = `<div class="d">${fmtDate(best.d, s.frequency)}</div><div><strong>${fmtVal(best.v)}</strong> · stress ${fmtZ(best.z)}</div>`;
      tip.hidden = false;
      const tw = tip.offsetWidth;
      tip.style.left = Math.max(8, Math.min(window.innerWidth - tw - 8, px - tw / 2)) + "px";
      tip.style.top = Math.max(8, py - 58) + "px";
    };
    const leave = () => { tip.hidden = true; dot.style.display = "none"; cross.setAttribute("visibility", "hidden"); };
    svg.onpointermove = move;
    svg.onpointerdown = move;
    svg.onpointerleave = leave;
    svg.onpointercancel = leave;
  }

  function niceTicks(lo, hi, n) {
    const span = hi - lo, raw = span / n, mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const size = [1, 2, 2.5, 5, 10].map((k) => k * mag).find((v) => span / v <= n + 1);
    const out = [];
    for (let v = Math.ceil(lo / size) * size; v <= hi + 1e-9; v += size) out.push(+v.toFixed(10));
    return out;
  }
  function fmtTick(v) {
    const a = Math.abs(v), s = v < 0 ? "−" : "";
    return s + (a >= 1000 ? (a / 1000).toFixed(a >= 10000 ? 0 : 1) + "k" : a >= 10 ? a.toFixed(0) : +a.toFixed(2) + "");
  }
})();
