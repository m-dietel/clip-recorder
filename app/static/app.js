/* Clip-Recorder – Oberfläche */
"use strict";

const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
const TZ = "Europe/Berlin";
let S = null;                 // letzter Serverzustand
const pendingDl = new Set();  // Clip-IDs, die nach Fertigstellung geladen werden sollen
try { JSON.parse(sessionStorage.getItem("pendingDl") || "[]").forEach((id) => pendingDl.add(id)); } catch (e) {}
const savePending = () => { try { sessionStorage.setItem("pendingDl", JSON.stringify([...pendingDl])); } catch (e) {} };

// ------------------------------------------------------------------ Hilfen
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const partsFmt = new Intl.DateTimeFormat("de-DE", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
function parts(epoch) {
  const o = {};
  partsFmt.formatToParts(new Date(epoch * 1000)).forEach((p) => { o[p.type] = p.value; });
  return o;
}
const fmtClock = (e) => { if (e == null) return "--:--:--"; const p = parts(e); return `${p.hour}:${p.minute}:${p.second}`; };
const fmtDate = (e) => { const p = parts(e); return `${p.day}.${p.month}.${p.year}`; };
const fmtDateTime = (e) => { const p = parts(e); return `${p.day}.${p.month}. ${p.hour}:${p.minute}`; };
function fmtDur(s) {
  if (s == null || isNaN(s)) return "–";
  s = Math.max(0, s);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  const ss = sec.toFixed(1).padStart(4, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss.split(".")[0].padStart(2, "0")}` : `${m}:${ss}`;
}
function fmtSize(b) {
  if (!b) return "0 MB";
  return b > 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.round(b / 1e6)} MB`;
}
const timeVal = (e) => fmtClock(e);  // für <input type=time step=1>

// Berliner Ortszeit (Datum + "HH:MM[:SS]") -> Epoch
function berlinEpoch(y, mo, d, timeStr) {
  const [h, mi, s = "0"] = timeStr.split(":");
  const guess = Date.UTC(y, mo - 1, d, +h, +mi, parseFloat(s)) / 1000;
  const offset = (g) => { const p = parts(g); return Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second) / 1000 - Math.floor(g); };
  let e = guess - offset(guess);
  e = guess - offset(e);
  return e;
}
// Sendezeit-Eingabe -> Roh-Epoch passend zur Aufnahme (Datum wird automatisch gewählt)
function inputToRaw(rec, timeStr) {
  if (!timeStr) return null;
  const delay = rec.delay_s || 0;
  const base = (rec.first_ts ?? rec.created_at) - delay;
  const p = parts(base);
  const cands = [-1, 0, 1].map((dd) => {
    const dt = new Date(Date.UTC(+p.year, +p.month - 1, +p.day + dd));
    return berlinEpoch(dt.getUTCFullYear(), dt.getUTCMonth() + 1, dt.getUTCDate(), timeStr) + delay;
  });
  const lo = (rec.first_ts ?? rec.created_at) - 120, hi = (rec.last_ts ?? S.now) + 120;
  return cands.find((c) => c >= lo && c <= hi) ?? cands[1];
}

async function api(method, url, body) {
  const res = await fetch(url, { method, headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined });
  let data = null;
  try { data = await res.json(); } catch (e) {}
  if (!res.ok) {
    let msg = data && data.detail;
    if (Array.isArray(msg)) msg = msg.map((d) => d.msg).join(", ");
    throw new Error(msg || `Fehler ${res.status}`);
  }
  return data;
}
function toast(msg, err = false) {
  const el = document.createElement("div");
  el.className = "toast" + (err ? " err" : "");
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), err ? 6000 : 3000);
}
const guard = (fn) => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message, true); } };
const recById = (id) => S && S.recordings.find((r) => r.id === id);
const keepDays = () => S.settings.keep_recordings_days;
const clipDays = () => S.settings.keep_clips_days;

function download(clipId) {
  const a = document.createElement("a");
  a.href = `/api/clips/${clipId}/download`;
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

// ------------------------------------------------------------------ Tabs
$$("#tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
function showTab(name) {
  $$("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tab").forEach((t) => t.classList.toggle("active", t.id === `tab-${name}`));
  try { localStorage.setItem("tab", name); } catch (e) {}
}
try { const t = localStorage.getItem("tab"); if (t) showTab(t); } catch (e) {}

// ------------------------------------------------------------------ Zustand & Rendering
async function refresh() {
  try {
    S = await api("GET", "/api/state");
    render();
  } catch (e) { /* still, nächster Versuch */ }
}
setInterval(refresh, 2000);

function fillSelect(sel, items, keep = true) {
  const prev = sel.value;
  const html = items.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join("");
  if (sel.dataset.html !== html) {
    sel.innerHTML = html;
    sel.dataset.html = html;
    if (keep && items.some(([v]) => v === prev)) sel.value = prev;
  }
}

function render() {
  const running = S.recordings.filter((r) => r.status === "recording");
  $("#rec-indicator").hidden = !running.length;

  // Speicher
  const d = S.disk, pct = (d.used / d.total) * 100, freeGb = d.free / 1e9;
  $("#disk-fill").style.width = `${pct.toFixed(1)}%`;
  $("#disk-fill").className = freeGb < S.settings.min_free_gb * 2 ? "crit" : freeGb < S.settings.warn_free_gb ? "warn" : "";
  $("#disk-text").textContent = `${freeGb.toFixed(1)} GB frei`;
  const warn = $("#disk-warn");
  warn.hidden = freeGb >= S.settings.warn_free_gb;
  warn.textContent = `Speicher wird knapp: nur noch ${freeGb.toFixed(1)} GB frei. Unter ${S.settings.min_free_gb} GB werden Aufnahmen automatisch gestoppt.`;
  const recBytes = S.recordings.reduce((a, r) => a + (r.size || 0), 0);
  const clipBytes = S.clips.reduce((a, c) => a + (c.size || 0), 0);
  $("#st-disk").textContent = `Datenträger: ${fmtSize(d.used)} von ${fmtSize(d.total)} belegt · Aufnahmen: ${fmtSize(recBytes)} · Clips: ${fmtSize(clipBytes)}`;

  // Senderauswahl
  const chItems = S.channels.map((c) => [String(c.id), c.name]);
  fillSelect($("#nr-channel"), [...chItems, ["custom", "Eigene URL …"]]);
  fillSelect($("#sc-channel"), chItems);
  updateCustomUrl();

  // Aufnahmen
  $("#rec-running").innerHTML = running.length ? running.map(renderRunning).join("") :
    `<div class="empty">Keine laufende Aufnahme.</div>`;
  const done = S.recordings.filter((r) => r.status !== "recording");
  $("#rec-done").innerHTML = done.length ? done.map(renderDone).join("") :
    `<div class="empty">Noch keine Aufnahmen.</div>`;

  // Auswahllisten für Aufnahmen
  const recItems = S.recordings.filter((r) => r.first_ts).map((r) =>
    [r.id, `${r.status === "recording" ? "● " : ""}${r.channel}${r.title ? " – " + r.title : ""} · ${fmtDateTime(r.first_ts - r.delay_s)}`]);
  fillSelect($("#tc-rec"), recItems);
  const edSel = $("#ed-rec");
  fillSelect(edSel, [["", "– Aufnahme wählen –"], ...recItems]);
  Editor.onState();

  // Clips
  $("#clip-list").innerHTML = S.clips.length ? S.clips.map(renderClip).join("") :
    `<div class="empty">Noch keine Clips.</div>`;
  for (const c of S.clips) {
    if (pendingDl.has(c.id) && (c.status === "done" || c.status === "error")) {
      pendingDl.delete(c.id); savePending();
      if (c.status === "done") { download(c.id); toast(`Clip fertig: ${c.filename}`); }
      else toast(`Clip fehlgeschlagen: ${c.error}`, true);
    }
  }

  // Zeitpläne
  $("#sc-list").innerHTML = S.schedules.length ? S.schedules.map(renderSchedule).join("") :
    `<div class="empty">Keine Zeitpläne.</div>`;

  // Einstellungen (nur befüllen, wenn nicht gerade bearbeitet)
  renderChannels();
  const st = S.settings;
  for (const [id, key] of [["#st-rec", "keep_recordings_days"], ["#st-clip", "keep_clips_days"],
    ["#st-warn", "warn_free_gb"], ["#st-min", "min_free_gb"]]) {
    const el = $(id);
    if (document.activeElement !== el && !el.dataset.dirty) el.value = st[key];
  }
}

function renderRunning(r) {
  const dur = r.last_ts && r.first_ts ? r.last_ts - r.first_ts : 0;
  const stopInfo = r.planned_end ? ` · stoppt ${fmtClock(r.planned_end)}` : "";
  const state = r.connecting ? `<span class="dot conn" title="Verbinde …"></span>` : `<span class="dot"></span>`;
  return `<div class="item">${state}
    <div class="main"><div class="t">${esc(r.channel)}${r.title ? " – " + esc(r.title) : ""}</div>
      <div class="s">seit ${fmtClock(r.created_at)} · ${fmtDur(dur)} · ${fmtSize(r.size)}${stopInfo}</div>
      ${r.note ? `<div class="note">${esc(r.note)}</div>` : ""}
      ${r.connecting && !r.note ? `<div class="note">Verbinde mit dem Stream …</div>` : ""}</div>
    <div class="acts">
      <button class="btn small" data-act="quick" data-id="${r.id}" data-sec="30">Letzte 30 s</button>
      <button class="btn small" data-act="quick" data-id="${r.id}" data-sec="60">60 s</button>
      <button class="btn small" data-act="quick" data-id="${r.id}" data-sec="120">2 min</button>
      <button class="btn small" data-act="edit" data-id="${r.id}">Editor</button>
      <button class="btn small danger" data-act="stop" data-id="${r.id}">■ Stopp</button>
    </div></div>`;
}
function renderDone(r) {
  const dur = r.last_ts && r.first_ts ? r.last_ts - r.first_ts : 0;
  const del = r.ended_at ? ` · wird gelöscht am ${fmtDate(r.ended_at + keepDays() * 86400)}` : "";
  return `<div class="item">
    <div class="main"><div class="t">${esc(r.channel)}${r.title ? " – " + esc(r.title) : ""}</div>
      <div class="s">${r.first_ts ? fmtDateTime(r.first_ts - r.delay_s) : fmtDateTime(r.created_at)} · ${fmtDur(dur)} · ${fmtSize(r.size)}${del}</div>
      ${r.note ? `<div class="note">${esc(r.note)}</div>` : ""}</div>
    <div class="acts">
      ${r.first_ts ? `<button class="btn small" data-act="edit" data-id="${r.id}">Editor</button>` : ""}
      <button class="btn small danger" data-act="delrec" data-id="${r.id}">Löschen</button>
    </div></div>`;
}
function renderClip(c) {
  const rec = recById(c.recording_id);
  const delay = rec ? rec.delay_s : 0;
  const badge = { queued: `<span class="badge">wartet</span>`, running: `<span class="badge run">wird erstellt …</span>`,
    done: `<span class="badge ok">fertig</span>`, error: `<span class="badge err">Fehler</span>` }[c.status];
  const name = c.filename || `${rec ? rec.channel : "Clip"}${c.title ? " – " + c.title : ""}`;
  return `<div class="item">
    <div class="main"><div class="t">${esc(name)}</div>
      <div class="s">${fmtClock(c.start_ts - delay)}–${fmtClock(c.end_ts - delay)} · ${fmtDur(c.end_ts - c.start_ts)}
        · ${c.mode === "precise" ? "framegenau" : "schnell"}${c.size ? " · " + fmtSize(c.size) : ""}
        · löscht ${fmtDate(c.created_at + clipDays() * 86400)} ${badge}</div>
      ${c.error ? `<div class="note">${esc(c.error)}</div>` : ""}</div>
    <div class="acts">
      ${c.status === "done" ? `<a class="btn small" href="/api/clips/${c.id}/view" target="_blank" rel="noopener">Ansehen</a>
        <button class="btn small primary" data-act="dl" data-id="${c.id}">⬇ Download</button>` : ""}
      <button class="btn small danger" data-act="delclip" data-id="${c.id}">Löschen</button>
    </div></div>`;
}
const WD = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"];
function renderSchedule(s) {
  const ch = S.channels.find((c) => c.id === s.channel_id);
  const when = s.kind === "once" ? `${s.date.split("-").reverse().join(".")}` :
    (s.weekdays || "").split(",").filter(Boolean).map((d) => WD[+d]).join(", ");
  const next = s.next_run ? `nächste: ${fmtDateTime(s.next_run)}` : (s.kind === "once" ? "abgelaufen" : "–");
  return `<div class="item">
    <div class="main"><div class="t">${esc(ch ? ch.name : "?")}${s.title ? " – " + esc(s.title) : ""}</div>
      <div class="s">${when} · ${s.start_time}–${s.end_time} · ${s.enabled ? next : "pausiert"}</div></div>
    <div class="acts">
      <label class="check" style="padding:0"><input type="checkbox" data-act="schedtoggle" data-id="${s.id}" ${s.enabled ? "checked" : ""}> aktiv</label>
      <button class="btn small" data-act="schededit" data-id="${s.id}">Bearbeiten</button>
      <button class="btn small danger" data-act="scheddel" data-id="${s.id}">Löschen</button>
    </div></div>`;
}
function renderChannels() {
  const list = $("#ch-list");
  if (list.contains(document.activeElement)) return;  // nicht beim Tippen überschreiben
  const html = S.channels.map((c) => `<div class="item ch-row" data-ch="${c.id}">
      <input value="${esc(c.name)}" data-f="name" aria-label="Name">
      <input value="${esc(c.url)}" data-f="url" aria-label="URL">
      <input type="number" step="0.1" value="${c.delay_s}" data-f="delay_s" aria-label="Verzögerung" title="Verzögerung (s)">
      <div class="acts"><button class="btn small" data-act="chsave" data-id="${c.id}">Speichern</button>
      <button class="btn small danger" data-act="chdel" data-id="${c.id}">✕</button></div></div>`).join("");
  if (list.dataset.html !== html) { list.innerHTML = html; list.dataset.html = html; }
}

// ------------------------------------------------------------------ Aktionen (Listen)
document.addEventListener("click", guard(async (ev) => {
  const b = ev.target.closest("[data-act]");
  if (!b || b.type === "checkbox") return;
  const id = b.dataset.id;
  switch (b.dataset.act) {
    case "stop":
      b.disabled = true;
      await api("POST", `/api/recordings/${id}/stop`); toast("Aufnahme gestoppt"); break;
    case "quick": {
      const r = await api("POST", `/api/recordings/${id}/quickclip`, { seconds: +b.dataset.sec, mode: "fast" });
      pendingDl.add(r.id); savePending(); toast(`Clip der letzten ${b.dataset.sec} s wird erstellt …`); break;
    }
    case "edit": showTab("edit"); Editor.load(id); break;
    case "delrec":
      if (!confirm("Aufnahme endgültig löschen? Bereits erstellte Clips bleiben erhalten.")) return;
      await api("DELETE", `/api/recordings/${id}`); break;
    case "dl": download(id); break;
    case "delclip":
      if (!confirm("Clip löschen?")) return;
      await api("DELETE", `/api/clips/${id}`); break;
    case "scheddel":
      if (!confirm("Zeitplan löschen?")) return;
      await api("DELETE", `/api/schedules/${id}`); break;
    case "schededit": Sched.edit(+id); break;
    case "chsave": {
      const row = b.closest("[data-ch]");
      const v = (f) => row.querySelector(`[data-f=${f}]`).value;
      await api("PUT", `/api/channels/${id}`, { name: v("name"), url: v("url"), delay_s: parseFloat(v("delay_s")) || 0 });
      $("#ch-list").dataset.html = ""; toast("Sender gespeichert"); break;
    }
    case "chdel":
      if (!confirm("Sender löschen? Zugehörige Zeitpläne werden ebenfalls gelöscht.")) return;
      await api("DELETE", `/api/channels/${id}`); break;
    default: return;
  }
  refresh();
}));
document.addEventListener("change", guard(async (ev) => {
  const b = ev.target;
  if (b.dataset.act !== "schedtoggle") return;
  const s = S.schedules.find((x) => x.id === +b.dataset.id);
  await api("PUT", `/api/schedules/${s.id}`, { ...s, enabled: b.checked });
  refresh();
}));

// ------------------------------------------------------------------ Neue Aufnahme
function updateCustomUrl() {
  const custom = $("#nr-channel").value === "custom";
  $("#nr-url-wrap").hidden = !custom;
  $("#nr-name-wrap").hidden = !custom;
}
$("#nr-channel").addEventListener("change", updateCustomUrl);
$("#nr-start").addEventListener("click", guard(async () => {
  const ch = $("#nr-channel").value;
  const body = { title: $("#nr-title").value };
  if (ch === "custom") { body.url = $("#nr-url").value.trim(); body.name = $("#nr-name").value.trim(); }
  else body.channel_id = +ch;
  const stop = $("#nr-stop").value;
  if (stop) {
    const p = parts(Date.now() / 1000);
    let e = berlinEpoch(+p.year, +p.month, +p.day, stop);
    if (e <= Date.now() / 1000) e += 86400;
    body.stop_at = e;
  }
  await api("POST", "/api/recordings", body);
  $("#nr-title").value = ""; $("#nr-stop").value = "";
  toast("Aufnahme gestartet");
  refresh();
}));

// ------------------------------------------------------------------ Clip nach Uhrzeit
$("#tc-rec").addEventListener("change", () => {
  const r = recById($("#tc-rec").value);
  if (r && r.first_ts) { $("#tc-from").value = timeVal(r.first_ts - r.delay_s); $("#tc-to").value = timeVal(r.last_ts - r.delay_s); }
});
$("#tc-create").addEventListener("click", guard(async () => {
  const r = recById($("#tc-rec").value);
  if (!r) throw new Error("Bitte eine Aufnahme wählen");
  const a = inputToRaw(r, $("#tc-from").value);
  let b = inputToRaw(r, $("#tc-to").value);
  if (a == null || b == null) throw new Error("Bitte Von und Bis angeben");
  if (b <= a) b += 86400;
  const res = await api("POST", "/api/clips", { recording_id: r.id, start_ts: a, end_ts: b,
    mode: $("#tc-mode").value, title: $("#tc-title").value });
  if ($("#tc-autodl").checked) { pendingDl.add(res.id); savePending(); }
  toast("Clip wird erstellt …");
  refresh();
}));

// ------------------------------------------------------------------ Zeitplan
const Sched = {
  editing: null,
  init() {
    $("#sc-wd-wrap").innerHTML = WD.map((d, i) => `<label><input type="checkbox" value="${i}"> ${d}</label>`).join("");
    $("#sc-kind").addEventListener("change", () => this.kind());
    $("#sc-save").addEventListener("click", guard(() => this.save()));
    $("#sc-cancel").addEventListener("click", () => this.reset());
    this.reset();
  },
  kind() {
    const weekly = $("#sc-kind").value === "weekly";
    $("#sc-wd-wrap").hidden = !weekly;
    $("#sc-date-wrap").hidden = weekly;
  },
  reset() {
    this.editing = null;
    $("#sc-head").textContent = "Geplante Aufnahme anlegen";
    $("#sc-cancel").hidden = true;
    $("#sc-title").value = ""; $("#sc-kind").value = "once";
    const p = parts(Date.now() / 1000);
    $("#sc-date").value = `${p.year}-${p.month}-${p.day}`;
    $("#sc-start").value = ""; $("#sc-end").value = "";
    $$("#sc-wd-wrap input").forEach((c) => { c.checked = false; });
    this.kind();
  },
  edit(id) {
    const s = S.schedules.find((x) => x.id === id);
    if (!s) return;
    this.editing = id;
    $("#sc-head").textContent = "Zeitplan bearbeiten";
    $("#sc-cancel").hidden = false;
    $("#sc-channel").value = String(s.channel_id);
    $("#sc-title").value = s.title; $("#sc-kind").value = s.kind;
    if (s.date) $("#sc-date").value = s.date;
    $("#sc-start").value = s.start_time; $("#sc-end").value = s.end_time;
    const wds = (s.weekdays || "").split(",");
    $$("#sc-wd-wrap input").forEach((c) => { c.checked = wds.includes(c.value); });
    this.kind();
    $("#tab-sched").scrollIntoView({ behavior: "smooth" });
  },
  async save() {
    const body = {
      channel_id: +$("#sc-channel").value, title: $("#sc-title").value, kind: $("#sc-kind").value,
      date: $("#sc-date").value || null,
      weekdays: $$("#sc-wd-wrap input:checked").map((c) => c.value).join(",") || null,
      start_time: $("#sc-start").value, end_time: $("#sc-end").value, enabled: true,
    };
    if (!body.start_time || !body.end_time) throw new Error("Start und Ende angeben");
    if (this.editing) {
      const old = S.schedules.find((x) => x.id === this.editing);
      await api("PUT", `/api/schedules/${this.editing}`, { ...body, enabled: !!old.enabled });
    } else await api("POST", "/api/schedules", body);
    toast("Zeitplan gespeichert");
    this.reset();
    refresh();
  },
};
Sched.init();

// ------------------------------------------------------------------ Einstellungen
$("#ch-add").addEventListener("click", guard(async () => {
  await api("POST", "/api/channels", { name: $("#ch-name").value, url: $("#ch-url").value,
    delay_s: parseFloat($("#ch-delay").value) || 0 });
  $("#ch-name").value = ""; $("#ch-url").value = ""; $("#ch-delay").value = "0";
  toast("Sender hinzugefügt"); refresh();
}));
$$("#tab-settings .grid input[id^=st-]").forEach((el) => el.addEventListener("input", () => { el.dataset.dirty = "1"; }));
$("#st-save").addEventListener("click", guard(async () => {
  await api("PUT", "/api/settings", {
    keep_recordings_days: +$("#st-rec").value, keep_clips_days: +$("#st-clip").value,
    warn_free_gb: +$("#st-warn").value, min_free_gb: +$("#st-min").value,
  });
  $$("#tab-settings input[id^=st-]").forEach((el) => delete el.dataset.dirty);
  toast("Einstellungen gespeichert"); refresh();
}));

// ------------------------------------------------------------------ Editor
const Editor = {
  video: $("#video"), hls: null, recId: null, inTs: null, outTs: null, previewEnd: null, seeking: false,

  init() {
    const v = this.video;
    $("#ed-rec").addEventListener("change", () => this.load($("#ed-rec").value));
    $("#ed-play").addEventListener("click", () => this.toggle());
    $$("[data-skip]").forEach((b) => b.addEventListener("click", () => this.skip(parseFloat(b.dataset.skip))));
    $("#ed-set-in").addEventListener("click", () => this.setIn());
    $("#ed-set-out").addEventListener("click", () => this.setOut());
    $("#ed-go-in").addEventListener("click", () => this.inTs != null && this.seekEpoch(this.inTs));
    $("#ed-go-out").addEventListener("click", () => this.outTs != null && this.seekEpoch(this.outTs));
    $("#ed-preview").addEventListener("click", () => this.preview());
    $("#ed-live").addEventListener("click", () => this.goLive());
    $("#ed-export").addEventListener("click", guard(() => this.exportClip()));
    $("#cal-apply").addEventListener("click", guard(() => this.calibrate()));
    $("#ed-in").addEventListener("change", () => { this.inTs = inputToRaw(this.rec(), $("#ed-in").value); this.ui(); });
    $("#ed-out").addEventListener("change", () => { this.outTs = inputToRaw(this.rec(), $("#ed-out").value); this.ui(); });

    const seek = $("#ed-seek");
    seek.addEventListener("input", () => { this.seeking = true; v.currentTime = parseFloat(seek.value); this.ui(); });
    seek.addEventListener("change", () => { this.seeking = false; });
    v.addEventListener("timeupdate", () => {
      if (this.previewEnd != null && this.epoch() >= this.previewEnd) { v.pause(); this.previewEnd = null; }
      this.ui();
    });
    v.addEventListener("play", () => { $("#ed-play").textContent = "❚❚"; });
    v.addEventListener("pause", () => { $("#ed-play").textContent = "▶"; });
    setInterval(() => this.ui(), 500);

    document.addEventListener("keydown", (e) => {
      if (!$("#tab-edit").classList.contains("active") || !this.recId) return;
      if (e.target.closest("input, select, textarea") && e.target.type !== "range") return;
      const k = e.key.toLowerCase();
      const map = {
        " ": () => this.toggle(), i: () => this.setIn(), o: () => this.setOut(), p: () => this.preview(),
        arrowleft: () => this.skip(e.shiftKey ? -10 : -1), arrowright: () => this.skip(e.shiftKey ? 10 : 1),
        j: () => this.skip(-10), l: () => this.skip(10), k: () => this.toggle(),
        ",": () => this.skip(-0.04), ".": () => this.skip(0.04),
      };
      if (map[k]) { e.preventDefault(); map[k](); }
    });
  },
  rec() { return recById(this.recId); },
  delay() { const r = this.rec(); return r ? r.delay_s || 0 : 0; },

  load(id) {
    if (!id) return;
    const r = recById(id);
    if (!r) return;
    $("#ed-rec").value = id;
    if (this.recId === id) return;
    this.recId = id; this.inTs = this.outTs = this.previewEnd = null;
    $("#ed-in").value = ""; $("#ed-out").value = "";
    $("#ed-empty").hidden = true;
    const src = `/media/${id}/index.m3u8`;
    const v = this.video;
    if (this.hls) { this.hls.destroy(); this.hls = null; }
    if (window.Hls && Hls.isSupported()) {
      this.hls = new Hls({ liveDurationInfinity: false, backBufferLength: 120, maxBufferLength: 30,
        startPosition: r.status === "recording" ? -1 : 0 });
      this.hls.loadSource(src);
      this.hls.attachMedia(v);
      this.hls.on(Hls.Events.ERROR, (_, d) => {
        if (d.fatal && d.type === Hls.ErrorTypes.NETWORK_ERROR) setTimeout(() => this.hls && this.hls.startLoad(), 2000);
        else if (d.fatal && d.type === Hls.ErrorTypes.MEDIA_ERROR) this.hls.recoverMediaError();
      });
    } else {
      v.src = src;  // Safari nativ
    }
    v.play().catch(() => {});
    this.ui();
  },
  onState() {
    const r = this.rec();
    if (this.recId && !r) {  // gelöscht
      if (this.hls) this.hls.destroy();
      this.hls = null; this.recId = null; this.video.removeAttribute("src"); $("#ed-empty").hidden = false;
    }
    $("#cal-current").textContent = this.delay().toFixed(1);
  },

  // Abbildung Player-Zeit <-> echte Uhrzeit (über #EXT-X-PROGRAM-DATE-TIME)
  frags() {
    if (!this.hls || !this.hls.levels || !this.hls.levels.length) return null;
    const lv = this.hls.levels[Math.max(0, this.hls.currentLevel)];
    return lv && lv.details ? lv.details.fragments : null;
  },
  toEpoch(t) {
    const fs = this.frags();
    if (fs && fs.length) {
      let f = fs.find((x) => t >= x.start && t < x.start + x.duration);
      if (!f) f = t < fs[0].start ? fs[0] : fs[fs.length - 1];
      if (f.programDateTime) return f.programDateTime / 1000 + (t - f.start);
    }
    if (this.video.getStartDate) {
      const d = this.video.getStartDate().getTime();
      if (!isNaN(d)) return d / 1000 + t;
    }
    return null;
  },
  toTime(e) {
    const fs = this.frags();
    if (fs && fs.length) {
      let f = fs.find((x) => x.programDateTime && e * 1000 >= x.programDateTime && e * 1000 < x.programDateTime + x.duration * 1000);
      if (!f) f = e * 1000 < fs[0].programDateTime ? fs[0] : fs[fs.length - 1];
      return f.start + (e - f.programDateTime / 1000);
    }
    const d = this.video.getStartDate ? this.video.getStartDate().getTime() : NaN;
    return isNaN(d) ? null : e - d / 1000;
  },
  epoch() { return this.toEpoch(this.video.currentTime); },
  seekEpoch(e) { const t = this.toTime(e); if (t != null) this.video.currentTime = Math.max(0, t); },
  range() {
    const s = this.video.seekable;
    return s && s.length ? [s.start(0), s.end(s.length - 1)] : [0, 0];
  },

  toggle() { if (!this.recId) return; this.video.paused ? this.video.play().catch(() => {}) : this.video.pause(); },
  skip(d) {
    const [a, b] = this.range();
    this.previewEnd = null;
    if (Math.abs(d) < 1) this.video.pause();
    this.video.currentTime = Math.min(b, Math.max(a, this.video.currentTime + d));
  },
  goLive() { const [, b] = this.range(); this.video.currentTime = Math.max(0, b - 3); this.video.play().catch(() => {}); },
  setIn() { const e = this.epoch(); if (e == null) return; this.inTs = e; if (this.outTs != null && this.outTs <= e) this.outTs = null; this.ui(true); },
  setOut() { const e = this.epoch(); if (e == null) return; this.outTs = e; if (this.inTs != null && this.inTs >= e) this.inTs = null; this.ui(true); },
  preview() {
    if (this.inTs == null || this.outTs == null) return toast("Erst In- und Out-Punkt setzen", true);
    this.seekEpoch(this.inTs);
    this.previewEnd = this.outTs;
    this.video.play().catch(() => {});
  },

  ui(fields = false) {
    const r = this.rec();
    const d = this.delay();
    const e = this.recId ? this.epoch() : null;
    $("#ed-clock").textContent = fmtClock(e != null ? e - d : null);
    $("#ed-live").hidden = !(r && r.status === "recording");
    const [a, b] = this.range();
    const seek = $("#ed-seek");
    seek.min = a; seek.max = b || 1;
    if (!this.seeking) seek.value = this.video.currentTime;
    const ea = this.toEpoch(a), eb = this.toEpoch(b);
    $("#tl-start").textContent = ea ? fmtClock(ea - d) : "–";
    $("#tl-end").textContent = eb ? fmtClock(eb - d) : "–";

    // markierter Bereich auf der Zeitleiste
    const rng = $("#tl-range");
    if (this.inTs != null && b > a) {
      const ti = this.toTime(this.inTs), to = this.outTs != null ? this.toTime(this.outTs) : this.video.currentTime;
      const left = ((ti - a) / (b - a)) * 100, right = ((Math.max(to, ti) - a) / (b - a)) * 100;
      rng.style.display = "block";
      rng.style.left = `${Math.max(0, left)}%`;
      rng.style.width = `${Math.max(0.3, Math.min(100, right) - Math.max(0, left))}%`;
    } else rng.style.display = "none";

    if (fields) {
      $("#ed-in").value = this.inTs != null ? timeVal(this.inTs - d) : "";
      $("#ed-out").value = this.outTs != null ? timeVal(this.outTs - d) : "";
    }
    $("#ed-len").textContent = this.inTs != null && this.outTs != null ? fmtDur(this.outTs - this.inTs) : "–";
  },

  async exportClip() {
    if (!this.recId) throw new Error("Keine Aufnahme gewählt");
    if (this.inTs == null || this.outTs == null) throw new Error("Erst In- und Out-Punkt setzen");
    const res = await api("POST", "/api/clips", { recording_id: this.recId, start_ts: this.inTs, end_ts: this.outTs,
      mode: $("#ed-mode").value, title: $("#ed-title").value });
    if ($("#ed-autodl").checked) { pendingDl.add(res.id); savePending(); }
    toast("Clip wird erstellt …");
    refresh();
  },

  async calibrate() {
    const r = this.rec();
    if (!r) throw new Error("Keine Aufnahme gewählt");
    const shown = $("#cal-time").value;
    if (!shown) throw new Error("Uhrzeit im Bild eintragen");
    const raw = this.epoch();
    const p = parts(raw);
    let real = berlinEpoch(+p.year, +p.month, +p.day, shown);
    if (raw - real > 43200) real += 86400; else if (real - raw > 43200) real -= 86400;
    const delay = Math.round((raw - real) * 10) / 10;
    await api("PUT", `/api/recordings/${r.id}/delay`, { delay_s: delay });
    if ($("#cal-channel").checked) {
      const ch = S.channels.find((c) => c.name === r.channel);
      if (ch) await api("PUT", `/api/channels/${ch.id}`, { name: ch.name, url: ch.url, delay_s: delay });
    }
    toast(`Korrektur: ${delay} s`);
    await refresh();
    this.ui(true);
  },
};
Editor.init();

refresh();
