const $ = (s) => document.querySelector(s);
let S = null;
let formDirty = false;
let RANGE = "today";

async function api(path, opts = {}) {
  let r;
  // Retry network failures for ~5 s so a tap during a service restart still goes through.
  for (let attempt = 0; ; attempt++) {
    try {
      r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
      break;
    } catch (e) {
      if (attempt >= 4) throw new Error("Can't reach the server. Is Tibbeco running?");
      await new Promise((res) => setTimeout(res, 1200));
    }
  }
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}

const fmtT = (v) => (v == null ? "–" : `${Number(v).toFixed(1)}°`);
const hhmm = (iso) => new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const dayName = (iso) => new Date(iso).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
const dayShort = (iso) => new Date(iso).toLocaleDateString([], { weekday: "short", day: "numeric" });

async function load() {
  try {
    S = await api("/api/state");
  } catch (e) {
    $("#errors").innerHTML = `<div class="err">Can't reach the server: ${esc(e.message)}</div>`;
    return;
  }
  render();
}

function render() {
  const d = S.device || {};
  const set = Number(d.temperatureSet), deg = `${+set.toFixed(1)}°`;
  const state = !S.device ? "off" : !d.powerOn ? "off" : d.relayOn ? "heat" : "idle";
  $("#status").textContent = !S.device ? "Waiting for the thermostat"
    : !d.powerOn ? "Off · saving energy"
    : d.relayOn ? `Heating up to ${deg}`
    : set >= S.settings.comfort_temp ? `Warm at ${deg}` : "Eco · saving energy";
  document.documentElement.dataset.state = state;
  document.querySelector('meta[name="theme-color"]').content = getComputedStyle(document.documentElement).getPropertyValue("--hero-a").trim();
  const floor = d.temperatureFloorDecimals ?? d.temperatureFloor;
  $("#tFloor").textContent = floor == null ? "–" : `${Number(floor).toFixed(1)}°`;
  $("#tRoom").textContent = fmtT(d.temperatureRoomDecimals ?? d.temperatureRoom);
  $("#tSet").textContent = d.powerOn === false ? "Off" : fmtT(d.temperatureSet);

  const errs = Object.entries(S.errors || {}).map(([k, v]) => `<div class="err"><b>${k}</b>: ${esc(v)}</div>`);
  $("#errors").innerHTML = errs.join("");

  const ov = S.override;
  const mode = ov ? ov.mode : "auto";
  document.querySelectorAll("#modes button").forEach((b) => b.classList.toggle("on", b.dataset.mode === mode));
  const Mode = ov && ov.mode[0].toUpperCase() + ov.mode.slice(1);
  $("#ovInfo").textContent = ov
    ? ov.until ? `${Mode} ${untilStr(ov.until)} · then Schedule` : `${Mode} until you tap Schedule`
    : `Following the schedule · ${scheduleNow()}`;

  $("#tibberCard").hidden = !(S.price_source === "tibber" && !S.price_connected);
  const cur = S.currency || "";
  $("#unit").textContent = cur ? `${cur}/kWh` : "";
  document.querySelectorAll(".cur").forEach((e) => (e.textContent = cur || "price"));

  drawPriceNow();
  $("#version").textContent = `Tibbeco v${S.version} · deployed ${S.build}`;
  drawChart();
  drawSummary();
  if (!formDirty) fillForm();
  $("#log").innerHTML = S.log
    .map((l) => `<li><time>${dayName(l.t)} ${hhmm(l.t)}</time><span>${esc(l.msg)}</span></li>`)
    .join("");
}

// "20:00" today, "tomorrow 06:15", or the weekday further out.
function whenStr(iso) {
  const t = new Date(iso), now = new Date(S.now);
  const days = Math.round((new Date(t).setHours(0, 0, 0, 0) - new Date(now).setHours(0, 0, 0, 0)) / 864e5);
  return days === 0 ? hhmm(iso) : days === 1 ? `tomorrow ${hhmm(iso)}` : `${dayName(iso)} ${hhmm(iso)}`;
}

function untilStr(iso) {
  const t = new Date(iso), midnight = t.getHours() === 0 && t.getMinutes() === 0;
  return midnight && whenStr(iso).startsWith("tomorrow") ? "until tomorrow" : `until ${whenStr(iso)}`;
}

function drawPriceNow() {
  const i = slotNow();
  $("#pNow").textContent = i < 0 ? "" : `Now ${S.slots[i].price.toFixed(2)}`;
}

const slotNow = () => {
  const now = new Date(S.now);
  return S.slots.findIndex((s) => new Date(s.start) <= now && now < new Date(s.end));
};

// "Eco until 19:30".
function scheduleNow() {
  const i = slotNow();
  if (i < 0) return "no price data, holding comfort";
  const cur = S.slots[i];
  let j = i;
  while (j + 1 < S.slots.length && S.slots[j + 1].heat === cur.heat) j++;
  const until = j + 1 < S.slots.length ? ` until ${whenStr(S.slots[j].end)}` : "";
  return `${cur.heat ? "Comfort" : "Eco"}${until}`;
}

function esc(s) {
  return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
}

const dayKey = (d) => `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;

function rangeDay(which) {
  const d = new Date(S.now);
  if (which === "tomorrow") d.setDate(d.getDate() + 1);
  return dayKey(d);
}

function drawChart() {
  const el = $("#chart");
  const hasTomorrow = S.slots.some((s) => dayKey(new Date(s.start)) === rangeDay("tomorrow"));
  const tb = document.querySelector('#range [data-range="tomorrow"]');
  tb.disabled = !hasTomorrow;
  tb.title = hasTomorrow ? "" : "Tomorrow's prices come out around 13:00";
  if (!hasTomorrow && RANGE === "tomorrow") RANGE = "today";
  document.querySelectorAll("#range button").forEach((b) => b.classList.toggle("on", b.dataset.range === RANGE));
  $("#chartTitle").textContent = RANGE === "today" ? "Today" : "Tomorrow";
  const key = rangeDay(RANGE);
  drawWindowCosts(key);
  const slots = S.slots.filter((s) => dayKey(new Date(s.start)) === key);
  if (!slots.length) {
    el.innerHTML = `<p class="muted small">No prices yet.</p>`;
    return;
  }
  const temps = (S.temps || []).filter((r) => (r.floor != null || r.room != null) && dayKey(new Date(r.t)) === key);
  const hasT = temps.length > 1;
  $("#tempLegend").hidden = !hasT;

  const H1 = 150, gapH = 26, H2 = hasT ? 120 : 0, padB = 24, padT = 8, axisW = 36;
  const H = padT + H1 + (hasT ? gapH + H2 : 0) + padB;
  const n = slots.length;
  const avail = el.clientWidth - axisW - 4;
  const bw = Math.max(2, avail / n);
  const W = bw * n + 4;
  const hourStep = bw * (60 * 60000) / (new Date(slots[0].end) - new Date(slots[0].start)) * 3 >= 30 ? 3 : 6;
  const t0 = new Date(slots[0].start).getTime();
  const slotMs = new Date(slots[0].end).getTime() - t0;
  const xAt = (iso) => ((new Date(iso).getTime() - t0) / slotMs) * bw;

  const prices = slots.map((s) => s.price);
  const limits = [
    { v: S.settings.cheap_price, cls: "cheap" },
    { v: S.settings.max_price, cls: "max" },
  ].filter((l) => l.v != null);
  const all = prices.concat(limits.map((l) => l.v));
  const lo = Math.min(0, ...all), hi = Math.max(...all) * 1.05 || 1;
  const y = (v) => padT + H1 * (1 - (v - lo) / (hi - lo));
  const now = new Date(S.now);
  const gap = bw >= 6 ? 2 : bw >= 4 ? 1 : 0.5;
  const ticks = niceTicks(lo, hi);

  let axis = `<svg class="yaxis" width="${axisW}" height="${H}" aria-hidden="true">`;
  // Price limits get their own axis label; drop regular ticks that would collide with one.
  for (const v of ticks)
    if (!limits.some((l) => Math.abs(y(l.v) - y(v)) < 12))
      axis += `<text x="${axisW - 4}" y="${y(v) + 3}" text-anchor="end">${v.toFixed(2)}</text>`;
  for (const l of limits)
    axis += `<text class="limit-tick ${l.cls}" x="${axisW - 4}" y="${y(l.v) + 4}" text-anchor="end">${l.v.toFixed(2)}</text>`;

  let svg = `<svg width="${W}" height="${H}" role="img" aria-label="Electricity price per slot; orange slots get comfort heat${hasT ? "; below, floor and room temperature" : ""}">`;
  svg += `<defs><pattern id="dotgrid" width="7" height="7" patternUnits="userSpaceOnUse"><rect x="1" y="1" width="1" height="1" class="dots"/></pattern></defs>`;
  svg += `<rect x="0" y="${padT}" width="${W}" height="${H1}" fill="url(#dotgrid)"/>`;
  if (hasT) svg += `<rect x="0" y="${padT + H1 + gapH}" width="${W}" height="${H2}" fill="url(#dotgrid)"/>`;
  for (const v of ticks) svg += `<line class="axis" x1="0" x2="${W}" y1="${y(v)}" y2="${y(v)}"/>`;
  slots.forEach((s, i) => {
    const x = i * bw;
    const top = y(Math.max(s.price, 0)), base = y(Math.min(s.price, 0));
    const past = new Date(s.end) <= now ? " past" : "";
    svg += `<rect class="${s.heat ? "heat" : "idle"}${past}" x="${x + gap / 2}" y="${top}" width="${bw - gap}" height="${Math.max(1, base - top)}" rx="${Math.min(2, bw / 3)}"/>`;
    const t = new Date(s.start);
    if (t.getMinutes() === 0 && t.getHours() % hourStep === 0) {
      const label = String(t.getHours()).padStart(2, "0");
      svg += `<line class="axis" x1="${x}" x2="${x}" y1="${H - padB}" y2="${H - padB + 4}"/>`;
      svg += `<text x="${x}" y="${H - 6}" text-anchor="${t.getHours() === 0 ? "start" : "middle"}">${label}</text>`;
    }
  });
  for (const l of limits) svg += `<line class="limit ${l.cls}" x1="0" x2="${W}" y1="${y(l.v)}" y2="${y(l.v)}"/>`;

  // Temperature panel: same time axis, its own °C scale.
  let ty = null;
  if (hasT) {
    const top2 = padT + H1 + gapH;
    const vals = temps.flatMap((r) => [r.floor, r.room, r.set]).filter((v) => v != null);
    // Fit the scale to the data with a little headroom, at least 1 °C tall.
    const vmin = Math.min(...vals), vmax = Math.max(...vals);
    const pad = Math.max(0.2, (vmax - vmin) * 0.1);
    let tlo = vmin - pad, thi = vmax + pad;
    if (thi - tlo < 1) { const mid = (tlo + thi) / 2; tlo = mid - 0.5; thi = mid + 0.5; }
    ty = (v) => top2 + H2 * (1 - (v - tlo) / (thi - tlo));
    const span = thi - tlo;
    const tstep = span > 10 ? 5 : span > 5 ? 2 : span > 2.5 ? 1 : span > 1.2 ? 0.5 : 0.2;
    for (let v = Math.ceil(tlo / tstep - 1e-9) * tstep; v <= thi + 1e-9; v += tstep) {
      svg += `<line class="axis" x1="0" x2="${W}" y1="${ty(v)}" y2="${ty(v)}"/>`;
      axis += `<text x="${axisW - 4}" y="${ty(v) + 3}" text-anchor="end">${+v.toFixed(1)}°</text>`;
    }
    const path = (key, step) => {
      // Split into runs at gaps, then draw each run as a smooth curve (or steps for the setpoint).
      const runs = [];
      let run = [], prevT = null;
      for (const r of temps) {
        const v = r[key];
        if (v == null || (prevT && new Date(r.t) - prevT > 20 * 60000)) {
          if (run.length) runs.push(run);
          run = [];
        }
        if (v != null) run.push([xAt(r.t), ty(v)]);
        prevT = new Date(r.t);
      }
      if (run.length) runs.push(run);
      return runs.map((pts) => (step ? stepPath(pts) : smoothPath(pts))).join("");
    };
    svg += `<path class="tline set" d="${path("set", true)}"/>`;
    // Bold stretches of the setpoint line where the thermostat's on-minutes counter went up.
    let heat = "";
    for (let i = 1; i < temps.length; i++) {
      const a = temps[i - 1], b = temps[i];
      if (a.on == null || b.on == null || a.set == null || !(b.on > a.on || b.on < a.on && b.on > 0)) continue;
      if (new Date(b.t) - new Date(a.t) > 20 * 60000) continue;
      heat += `M${xAt(a.t).toFixed(1)},${ty(a.set).toFixed(1)}H${xAt(b.t).toFixed(1)}`;
    }
    if (heat) svg += `<path class="tline set heating" d="${heat}"/>`;
    svg += `<path class="tline room" d="${path("room")}"/>`;
    svg += `<path class="tline floor" d="${path("floor")}"/>`;
    const last = temps[temps.length - 1];
    const ends = ["floor", "room"].filter((k) => last[k] != null).map((k) => ({ k, y: ty(last[k]), v: last[k] }));
    if (ends.length === 2 && Math.abs(ends[0].y - ends[1].y) < 16) {
      const mid = (ends[0].y + ends[1].y) / 2, up = ends[0].y <= ends[1].y ? 0 : 1;
      ends[up].ly = mid - 8;
      ends[1 - up].ly = mid + 8;
    }
    const lx = xAt(last.t);
    for (const e of ends) {
      svg += `<circle class="tdot ${e.k}" cx="${lx}" cy="${e.y}" r="3"/>`;
      const anchor = lx > W - 60 ? "end" : "start";
      svg += `<text class="tlabel" x="${anchor === "end" ? lx - 10 : lx + 10}" y="${(e.ly ?? e.y) + 5}" text-anchor="${anchor}">${e.v.toFixed(1)}°</text>`;
    }
  }
  axis += `</svg>`;

  const ni = slots.findIndex((s) => new Date(s.start) <= now && now < new Date(s.end));
  if (ni >= 0) {
    const nx = xAt(S.now);
    svg += `<line class="now" x1="${nx}" x2="${nx}" y1="${padT}" y2="${H - padB}"/>`;
  }
  svg += `<rect id="hl" class="hl" x="0" y="${padT}" width="${bw}" height="${H - padT - padB}" visibility="hidden"/>`;
  svg += `<rect class="hit" x="0" y="0" width="${bw * n}" height="${H}"/></svg>`;
  el.innerHTML = `${axis}<div class="scroll">${svg}</div>`;
  const scroller = el.querySelector(".scroll");

  const svgEl = scroller.querySelector("svg"), tip = $("#tip"), hl = el.querySelector("#hl");
  const show = (ev) => {
    const r = svgEl.getBoundingClientRect();
    const i = Math.floor((ev.clientX - r.left) / bw);
    if (i < 0 || i >= n) return hide();
    const s = slots[i];
    hl.setAttribute("x", i * bw);
    hl.setAttribute("visibility", "visible");
    let tl = "";
    if (hasT) {
      const mid = new Date(s.start).getTime() + slotMs / 2;
      const near = temps.reduce((a, b) => (Math.abs(new Date(b.t) - mid) < Math.abs(new Date(a.t) - mid) ? b : a));
      const m = (v) => `<span class="mono">${fmtT(v)}</span>`;
      if (Math.abs(new Date(near.t) - mid) < 15 * 60000)
        tl = `<br>Floor ${m(near.floor)} · Room ${m(near.room)}${near.set != null ? ` · Set ${m(near.set)}` : " · Off"}`;
    }
    const hm = heaterMinutes(s);
    if (hm) tl += `<br>Heater on ${Math.round(hm)} min · <span class="mono">${(hm / 60 * (S.device?.installedEffect || 0) / 1000 * s.price).toFixed(2)}</span> ${S.currency || ""}`;
    tip.hidden = false;
    tip.innerHTML = `${dayName(s.start)} <span class="mono">${hhmm(s.start)}–${hhmm(s.end)}</span><br><b class="mono">${s.price.toFixed(3)}</b> <b>${S.currency || ""}/kWh</b><br>${s.heat ? "Comfort" : "Eco"}${s.reason ? " · " + s.reason : ""}${tl}`;
    const card = el.parentElement.getBoundingClientRect();
    const left = Math.min(ev.clientX - card.left + 10, card.width - tip.offsetWidth - 8);
    tip.style.left = `${Math.max(8, left)}px`;
    tip.style.top = `${r.top - card.top + 4}px`;
  };
  const hide = () => {
    tip.hidden = true;
    hl.setAttribute("visibility", "hidden");
  };
  svgEl.addEventListener("pointermove", show);
  svgEl.addEventListener("pointerdown", show);
  svgEl.addEventListener("pointerleave", hide);
  svgEl.addEventListener("pointercancel", hide);

  if (ni >= 0) scroller.scrollLeft = el.dataset.scroll ? Number(el.dataset.scroll) : Math.max(0, ni * bw - 40);
  scroller.addEventListener("scroll", () => (el.dataset.scroll = scroller.scrollLeft));
}

function smoothPath(pts) {
  if (pts.length === 1) return `M${pts[0][0]},${pts[0][1]}h0.1`;
  let d = `M${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)}`;
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[i - 1] || pts[i], p1 = pts[i], p2 = pts[i + 1], p3 = pts[i + 2] || p2;
    const c1 = [p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6];
    const c2 = [p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6];
    d += `C${c1[0].toFixed(1)},${c1[1].toFixed(1)} ${c2[0].toFixed(1)},${c2[1].toFixed(1)} ${p2[0].toFixed(1)},${p2[1].toFixed(1)}`;
  }
  return d;
}

function stepPath(pts) {
  let d = `M${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)}`;
  for (const [x, y] of pts.slice(1)) d += `H${x.toFixed(1)}V${y.toFixed(1)}`;
  return d;
}

function niceTicks(lo, hi) {
  const step = [0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 5].find((s) => (hi - lo) / s <= 4) || 10;
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) out.push(Math.round(v * 1000) / 1000);
  return out;
}

function costSoFar() {
  // Energy from the thermostat's on-minutes counter; each new minute is priced at the slot it happened in.
  const d = S.device || {};
  if (d.todaysOnMinutes == null || !d.installedEffect) return null;
  const kw = d.installedEffect / 1000, now = new Date(S.now), today = dayKey(now);
  const priceAt = (t) => S.slots.find((s) => new Date(s.start) <= t && t < new Date(s.end))?.price;
  const sofar = S.slots.filter((s) => dayKey(new Date(s.start)) === today && new Date(s.start) <= now);
  const dayAvg = sofar.length ? sofar.reduce((a, s) => a + s.price, 0) / sofar.length : null;
  const temps = (S.temps || []).filter((r) => dayKey(new Date(r.t)) === today);
  // Readings from before the counter was recorded only set the baseline.
  let prevOn = temps.length && temps[0].on == null ? null : 0;
  let prevT = new Date(now).setHours(0, 0, 0, 0), tracked = 0, sum = 0;
  for (const r of temps) {
    const t = new Date(r.t).getTime();
    if (r.on != null) {
      if (prevOn != null) {
        const dm = r.on >= prevOn ? r.on - prevOn : r.on; // a drop means the counter reset
        const p = priceAt(new Date((prevT + t) / 2)) ?? dayAvg;
        if (dm > 0 && p != null) { tracked += dm; sum += dm * p; }
      }
      prevOn = r.on;
    }
    prevT = t;
  }
  const unseen = Math.max(0, d.todaysOnMinutes - tracked);
  if (unseen && dayAvg == null) return null;
  const cost = (sum + unseen * (dayAvg ?? 0)) / 60 * kw;
  const kwh = (d.todaysOnMinutes / 60) * kw;
  return { kwh, minutes: d.todaysOnMinutes, price: kwh ? cost / kwh : 0, cost, unseen };
}

// Heater-on minutes inside a price slot, from counter increases between readings.
function heaterMinutes(slot) {
  const a = new Date(slot.start).getTime(), b = new Date(slot.end).getTime();
  const rs = (S.temps || []).filter((r) => r.on != null);
  let m = 0;
  for (let i = 1; i < rs.length; i++) {
    const t0 = new Date(rs[i - 1].t).getTime(), t1 = new Date(rs[i].t).getTime();
    const dm = rs[i].on >= rs[i - 1].on ? rs[i].on - rs[i - 1].on : rs[i].on;
    if (dm <= 0 || t1 <= a || t0 >= b || t1 - t0 > 20 * 60000) continue;
    m += dm * (Math.min(b, t1) - Math.max(a, t0)) / (t1 - t0); // spread evenly over the gap
  }
  return m;
}

function drawSummary() {
  const cur = S.currency || "";
  const c = costSoFar();
  $("#costToday").textContent = c ? c.cost.toFixed(2) : "–";
  $("#costCur").textContent = cur;
  $("#costSub").textContent = c
    ? `${c.kwh.toFixed(2)} kWh · heater on ${fmtH(c.minutes / 60) || "0 min"} · ${c.price.toFixed(2)} ${cur}/kWh` +
      (c.unseen ? ` · ${Math.round(c.unseen)} min at day average` : "")
    : "No usage data from the thermostat yet.";
  const rows = S.summary.map((d) => {
    const est = d.est_cost != null ? `${d.est_cost.toFixed(2)}` : "–";
    const saved = d.est_cost_regular != null ? `${(d.est_cost_regular - d.est_cost).toFixed(2)}` : "–";
    const partial = d.complete ? "" : " <span class='muted'>(partial)</span>";
    return `<tr><td>${dayShort(d.day)}${partial}</td><td>${d.heat_hours} h</td><td>${d.avg_heat_price?.toFixed(2) ?? "–"}</td><td>${d.avg_price.toFixed(2)}</td><td>${est}</td><td>${saved}</td></tr>`;
  });
  const m = S.month;
  $("#savedMonth").innerHTML = m && m.days
    ? `Saved this month <span class="num">${m.saved.toFixed(2)}</span> ${cur} <span class="muted">· ${m.days} ${m.days === 1 ? "day" : "days"}</span>`
    : "";
  $("#summary").innerHTML =
    `<tr><th></th><th>Comfort</th><th>Heat price</th><th>Day avg</th><th>Planned</th><th>Saved</th></tr>` + rows.join("");
}

function fillForm() {
  const f = $("#settings"), s = S.settings;
  for (const k of ["comfort_temp", "eco_temp", "heat_hours", "block_hours", "cheap_price", "max_price", "warmup_minutes"])
    f[k].value = s[k] ?? "";
  const extraOn = s.heat_hours > 0 || s.cheap_price != null;
  $("#extraState").textContent = extraOn ? "On" : "Off";
  $("#windows").innerHTML = "";
  (s.comfort_windows || []).forEach((w) => addWindow(w));
  const sel = f.device_id;
  $("#devRow").hidden = S.devices.length < 2;
  sel.innerHTML = S.devices.map((d) => `<option value="${d.id}">${esc(d.name)}</option>`).join("");
  if (s.device_id) sel.value = s.device_id;
  updateSave();
}

function addWindow(w = { start: "06:00", end: "08:00" }) {
  const div = document.createElement("div");
  div.className = "win";
  div.innerHTML = `<input type="time" value="${w.start}" required> – <input type="time" value="${w.end}" required><button type="button" class="ghost" aria-label="Remove">✕</button>`;
  div.querySelector("button").onclick = () => {
    div.remove();
    updateSave();
  };
  $("#windows").append(div);
}

// Cost of each comfort time on the day shown in the chart.
function drawWindowCosts(key) {
  const cur = S.currency || "";
  const wins = S.settings.comfort_windows || [];
  const rows = wins.map((w, i) => {
    const c = ((S.window_costs || [])[i] || []).find((c) => dayKey(new Date(c.day + "T12:00")) === key);
    if (!c) return null;
    const val = c.cost != null ? `<span class="le">≤</span><b>${c.cost.toFixed(2)}</b> ${cur}` : c.hours ? `${c.avg_price.toFixed(2)} ${cur}/kWh` : `<b>0</b> ${cur}`;
    const skip = c.skipped_hours ? ` · <span class="skip">−${fmtH(c.skipped_hours)}</span>` : "";
    return { cost: c.cost, html: `<div><span>${w.start}–${w.end}<span class="muted"> · ${fmtH(c.hours) || "0 min"}${skip}</span></span><span>${val}</span></div>` };
  }).filter(Boolean);
  if (!rows.length) return ($("#winCosts").innerHTML = "");
  const total = rows.every((r) => r.cost != null) && rows.length > 1
    ? `<div class="total"><span>Comfort time cost</span><span><span class="le">≤</span><b>${rows.reduce((a, r) => a + r.cost, 0).toFixed(2)}</b> ${cur}</span></div>` : "";
  $("#winCosts").innerHTML = rows.map((r) => r.html).join("") + total;
}

const fmtH = (h) => [h >= 1 ? `${Math.floor(h)} h` : "", h % 1 ? `${Math.round((h % 1) * 60)} min` : ""].filter(Boolean).join(" ");

$("#addWin").onclick = () => {
  addWindow();
  updateSave();
};
function formBody() {
  const f = $("#settings");
  const num = (v) => (v === "" ? null : Number(v));
  return {
    auto: true,
    comfort_temp: num(f.comfort_temp.value),
    eco_temp: num(f.eco_temp.value),
    heat_hours: num(f.heat_hours.value),
    block_hours: num(f.block_hours.value),
    cheap_price: num(f.cheap_price.value),
    max_price: num(f.max_price.value),
    comfort_windows: [...document.querySelectorAll(".win")].map((w) => {
      const [a, b] = w.querySelectorAll("input");
      return { start: a.value, end: b.value };
    }),
    warmup_minutes: num(f.warmup_minutes.value) ?? 0,
    device_id: S.devices.length > 1 ? Number(f.device_id.value) : S.settings.device_id,
  };
}

// Save is only active when the form differs from the saved settings.
function updateSave() {
  if (!S) return;
  const body = formBody();
  formDirty = Object.keys(body).some((k) => JSON.stringify(body[k]) !== JSON.stringify(
    k === "comfort_windows" ? (S.settings[k] || []).map((w) => ({ start: w.start, end: w.end })) : S.settings[k] ?? null));
  $("#saveBtn").disabled = !formDirty;
}

$("#settings").addEventListener("input", updateSave);
$("#settings").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = formBody();
  try {
    await api("/api/settings", { method: "PUT", body: JSON.stringify(body) });
    formDirty = false;
    $("#saved").textContent = "Saved";
    setTimeout(() => ($("#saved").textContent = ""), 2000);
    await load();
  } catch (err) {
    $("#saved").textContent = "Error: " + err.message;
  }
});

document.querySelectorAll("#modes button").forEach((b) =>
  b.addEventListener("click", async () => {
    const mode = b.dataset.mode;
    try {
      if (mode === "auto") await api("/api/override", { method: "DELETE" });
      else {
        await api("/api/override", { method: "POST", body: JSON.stringify({ mode }) });
      }
    } catch (e) {
      $("#errors").innerHTML = `<div class="err">${esc(e.message)}</div>`;
      return;
    }
    setTimeout(load, 300);
  })
);

document.querySelectorAll("#range button").forEach((b) =>
  b.addEventListener("click", () => {
    RANGE = b.dataset.range;
    delete $("#chart").dataset.scroll;
    drawChart();
  })
);

$("#refresh").onclick = async () => {
  $("#refresh").textContent = "Refreshing…";
  await api("/api/refresh", { method: "POST" }).catch((e) => alert(e.message));
  $("#refresh").textContent = "Refresh now";
  load();
};

$("#cbSend").onclick = async () => {
  try {
    await api("/api/tibber/complete", { method: "POST", body: JSON.stringify({ url: $("#cbUrl").value }) });
    $("#cbUrl").value = "";
    setTimeout(load, 1500);
  } catch (e) {
    alert(e.message);
  }
};

window.addEventListener("resize", () => S && drawChart());
document.addEventListener("visibilitychange", () => !document.hidden && load());
setInterval(load, 30000);
load();
// Theme: Dark, Light, or System (follows the device), saved on this device.
const darkMq = matchMedia("(prefers-color-scheme: dark)");
function applyTheme() {
  const t = localStorage.getItem("theme") || "system";
  document.documentElement.dataset.theme = t === "dark" || (t === "system" && darkMq.matches) ? "dark" : "light";
  document.querySelectorAll("#theme button").forEach((b) => b.classList.toggle("on", b.dataset.theme === t));
  if (S) render();
}
document.querySelectorAll("#theme button").forEach((b) =>
  b.addEventListener("click", () => {
    localStorage.setItem("theme", b.dataset.theme);
    applyTheme();
  }));
darkMq.addEventListener("change", applyTheme);
applyTheme();

// Block pinch zoom: iOS Safari ignores user-scalable=no, so cancel its gesture and two-finger moves.
document.addEventListener("gesturestart", (e) => e.preventDefault());
document.addEventListener("touchmove", (e) => e.touches.length > 1 && e.preventDefault(), { passive: false });

// A tap on a label's text would "click" its first control (the stepper's − button): ignore those.
document.addEventListener("click", (e) => {
  if (e.target.closest("label") && !e.target.closest("input, button, select, .info")) e.preventDefault();
});

// (i) icons reveal their explainer text on tap.
document.addEventListener("click", (e) => {
  const b = e.target.closest(".info");
  if (!b) return;
  e.preventDefault();
  const t = document.getElementById(b.dataset.info);
  t.hidden = !t.hidden;
  b.classList.toggle("on", !t.hidden);
});
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});

// Replace native number spinners with large − / + buttons.
document.querySelectorAll('#settings input[type=number]').forEach((inp) => {
  const wrap = document.createElement("span");
  wrap.className = "stepper";
  inp.replaceWith(wrap);
  const mk = (txt, dir, label) => {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = txt;
    b.setAttribute("aria-label", label);
    b.onclick = () => {
      if (inp.value === "" && dir < 0) return;
      const inc = Number(inp.dataset.inc || inp.step || 1);
      const lo = inp.min === "" ? -Infinity : Number(inp.min), hi = inp.max === "" ? Infinity : Number(inp.max);
      // An empty price limit starts at the average price shown in the chart.
      const avg = S && S.slots.length ? S.slots.reduce((a, s) => a + s.price, 0) / S.slots.length : 0;
      const next = inp.value === "" ? Math.round(avg / inc) * inc : Math.round((Number(inp.value) + dir * inc) / inc) * inc;
      inp.value = String(+Math.min(hi, Math.max(lo, next)).toFixed(2));
      inp.dispatchEvent(new Event("input", { bubbles: true }));
    };
    return b;
  };
  wrap.append(mk("−", -1, "Decrease"), inp, mk("+", 1, "Increase"));
});
