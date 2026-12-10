"use strict";
/* Burmese Dub - GUI logic (vanilla JS, no libraries). Talks to bd_server.py on the same address. */

const $ = (id) => document.getElementById(id);
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const fmtTime = (s) => { s = Math.max(0, Math.round(s)); return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0"); };
const fmtMB = (b) => (b / 1e6).toFixed(1) + " MB";
function fmtEta(s) {
  if (s < 60) return "less than a minute";
  if (s < 3600) return Math.round(s / 60) + " min";
  return Math.floor(s / 3600) + " h " + Math.round((s % 3600) / 60) + " min";
}
const clock = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const stamp = (t) => { const d = new Date(t * 1000); return d.toLocaleDateString([], { month: "short", day: "numeric" }) + " " + clock(t); };

const S = {
  state: null, info: null, lang: "en", voice: 0, t: 1, active: "blur", look: null, poll: null,
  pick: "recent", browsePath: "", saveTimer: null, cancelling: false, settingsProv: "gemini",
};

async function api(path, body) {
  const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  const ct = r.headers.get("Content-Type") || "";
  if (ct.indexOf("image") === 0) return r.ok ? r.blob() : Promise.reject(new Error("Could not make the picture"));
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || ("Error " + r.status));
  return j;
}

function banner(msg, show) {
  const b = $("banner");
  b.textContent = msg || "";
  b.classList.toggle("hidden", !show);
}
function oops(e) { banner(e.message || String(e), true); window.scrollTo({ top: 0, behavior: "smooth" }); }

/* ---------------------------------------------------------------- segmented buttons */
function seg(id, onPick) {
  $(id).addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    [...$(id).children].forEach((x) => x.classList.toggle("on", x === b));
    onPick(b.dataset.v);
  });
}
function segSet(id, v) { [...$(id).children].forEach((x) => x.classList.toggle("on", x.dataset.v === String(v))); }

/* ---------------------------------------------------------------- look editor */
function renderBoxes() {
  const L = S.look, st = $("stage");
  const W = $("frame").clientWidth || st.clientWidth, H = $("frame").clientHeight || st.clientHeight;
  const place = (el, b) => {
    el.style.left = b.x * 100 + "%"; el.style.top = b.y * 100 + "%";
    el.style.width = b.w * 100 + "%"; el.style.height = b.h * 100 + "%";
  };
  const bb = $("blurBox"), cb = $("capBox");
  place(bb, L.blur); place(cb, L.caption);
  bb.style.borderRadius = Math.round(L.blur.radius * Math.min(L.blur.w * W, L.blur.h * H)) + "px";
  bb.classList.toggle("hidden", !L.blur.enabled);
  cb.classList.toggle("hidden", !L.caption.enabled);
  $("capText").style.fontSize = Math.max(8, L.caption.size * Math.min(W, H)) + "px";
  $("capText").style.padding = "0 6px";
  bb.classList.toggle("active", S.active === "blur");
  cb.classList.toggle("active", S.active === "caption");
  $("valPower").textContent = Math.round(L.blur.power * 100) + "%";
  $("valRadius").textContent = Math.round(L.blur.radius * 100) + "%";
  $("valSize").textContent = (L.caption.size * 100).toFixed(1) + "%";
}

function syncControls() {
  const L = S.look;
  $("chkBlur").checked = L.blur.enabled; $("chkCap").checked = L.caption.enabled;
  $("rngPower").value = Math.round(L.blur.power * 100);
  $("rngRadius").value = Math.round(L.blur.radius * 100);
  $("rngSize").value = Math.round(L.caption.size * 1000);
  renderBoxes();
}

function scheduleSave() {
  clearTimeout(S.saveTimer);
  S.saveTimer = setTimeout(() => api("/api/settings", { look: S.look }).catch(() => {}), 1200);
}

function bindBox(el, key) {
  let mode = null, sx = 0, sy = 0, start = null;
  el.addEventListener("pointerdown", (e) => {
    if (S.active !== key) return;
    mode = e.target.classList.contains("handle") ? "resize" : "move";
    sx = e.clientX; sy = e.clientY; start = Object.assign({}, S.look[key]);
    el.setPointerCapture(e.pointerId); e.preventDefault();
  });
  el.addEventListener("pointermove", (e) => {
    if (!mode) return;
    const r = $("stage").getBoundingClientRect();
    const dx = (e.clientX - sx) / r.width, dy = (e.clientY - sy) / r.height, b = S.look[key];
    if (mode === "move") { b.x = clamp(start.x + dx, 0, 1 - b.w); b.y = clamp(start.y + dy, 0, 1 - b.h); }
    else { b.w = clamp(start.w + dx, 0.05, 1 - b.x); b.h = clamp(start.h + dy, 0.04, 1 - b.y); }
    renderBoxes();
  });
  const end = () => { if (mode) { mode = null; scheduleSave(); } };
  el.addEventListener("pointerup", end); el.addEventListener("pointercancel", end);
}

function loadFrame() {
  if (!S.info) return;
  $("noFrame").classList.add("hidden");
  $("frame").src = "/api/frame?video=" + encodeURIComponent(S.info.path) + "&t=" + S.t.toFixed(1) + "&_=" + Date.now();
}

/* ---------------------------------------------------------------- video picker */
function openSheet() {
  $("sheet").classList.remove("hidden");
  S.pick === "recent" ? listRecent() : listBrowse(S.browsePath);
}
async function listRecent() {
  $("sheetList").innerHTML = "<p class='muted'>Searching your phone ...</p>";
  try {
    const items = await api("/api/recent?kind=video");
    $("sheetList").innerHTML = items.length ? "" : "<p class='muted'>No videos found. Try 'Browse folders'.</p>";
    items.forEach((v) => {
      const b = document.createElement("button");
      b.className = "item";
      b.innerHTML = "";
      b.append(v.name);
      const s = document.createElement("small");
      s.textContent = v.folder + " \u00b7 " + fmtMB(v.size) + " \u00b7 " + v.when;
      b.append(s);
      b.onclick = () => chooseVideo(v.path);
      $("sheetList").append(b);
    });
  } catch (e) { $("sheetList").textContent = e.message; }
}
async function listBrowse(path) {
  try {
    const d = await api("/api/browse?kind=video&path=" + encodeURIComponent(path || ""));
    S.browsePath = d.path;
    const box = $("sheetList"); box.innerHTML = "";
    const head = document.createElement("div"); head.className = "muted"; head.textContent = d.path; box.append(head);
    if (d.parent) { const u = document.createElement("button"); u.className = "item dir"; u.textContent = "\u2191 Up"; u.onclick = () => listBrowse(d.parent); box.append(u); }
    d.dirs.forEach((n) => { const b = document.createElement("button"); b.className = "item dir"; b.textContent = "\u25b8 " + n; b.onclick = () => listBrowse(d.path + "/" + n); box.append(b); });
    d.files.forEach((f) => { const b = document.createElement("button"); b.className = "item"; b.append(f.name); const s = document.createElement("small"); s.textContent = fmtMB(f.size); b.append(s); b.onclick = () => chooseVideo(f.path); box.append(b); });
  } catch (e) { $("sheetList").textContent = e.message; }
}

async function chooseVideo(path) {
  $("sheet").classList.add("hidden");
  banner("", false);
  try {
    S.info = await api("/api/info?video=" + encodeURIComponent(path));
    $("btnPick").textContent = S.info.name;
    $("videoInfo").textContent = fmtTime(S.info.duration) + " \u00b7 " + S.info.width + "\u00d7" + S.info.height +
      (S.info.hasSrt ? " \u00b7 has an SRT already" : "");
    S.t = Math.min(5, S.info.duration / 3);
    $("rngTime").max = Math.max(1, S.info.duration - 0.5); $("rngTime").value = S.t; $("rngTime").disabled = false;
    $("timeLbl").textContent = fmtTime(S.t);
    $("btnPreview").disabled = false;
    updateStart();
    loadFrame();
  } catch (e) { oops(e); }
}

function ready() { return !!(S.state && S.state.hasKey[S.state.provider]); }
function updateStart() {
  $("btnStart").disabled = !(S.info && ready());
  if (S.info && S.state && !ready()) banner("Add your translator key first: tap the gear icon at the top.", true);
}

/* ---------------------------------------------------------------- settings */
const PROV_HELP = {
  gemini: "Best quality: follows the style rules (native Burmese/English, nothing skipped, numbers as words). Free key, no card: aistudio.google.com/apikey",
  openai: "Free AI services that need no card. Pick one, make a free account, paste its key. Quality in Burmese varies - the test shows a sample.",
  mymemory: "No key and no account. Plain machine translation: lowest quality, about 5,000 characters a day (50,000 with an email).",
};
function showProvFields(p) {
  S.settingsProv = p;
  segSet("segProv", p);
  $("provHelp").textContent = PROV_HELP[p];
  $("fGemini").classList.toggle("hidden", p !== "gemini");
  $("fOpenAI").classList.toggle("hidden", p !== "openai");
  $("fMM").classList.toggle("hidden", p !== "mymemory");
  const st = S.state;
  $("keyState").textContent = st.keys.gemini ? "(saved: " + st.keys.gemini + ")" : "(not saved yet)";
  $("keyState2").textContent = st.keys.openai ? "(saved: " + st.keys.openai + ")" : "(not saved yet)";
  const preset = $("selPreset").value, pr = (st.presets || []).find((x) => x.id === preset);
  $("rowBase").classList.toggle("hidden", preset !== "custom");
  if (p === "openai" && pr && pr.get) $("provHelp").textContent += " Get a key: " + pr.get;
}
function showSettings() {
  const st = S.state, o = st.openai || {};
  $("selPreset").innerHTML = "";
  (st.presets || []).forEach((p) => { const op = document.createElement("option"); op.value = p.id; op.textContent = p.label; $("selPreset").append(op); });
  $("selPreset").value = o.preset || "groq";
  $("inpBase").value = o.base || ""; $("inpModel2").value = o.model && o.model !== "auto" ? o.model : "";
  $("inpModel").value = st.model === "auto" ? "" : st.model;
  $("inpEmail").value = st.mymemoryEmail || "";
  $("inpKey").value = ""; $("inpKey2").value = "";
  $("verLbl").textContent = st.version || "";
  $("testBox").classList.add("hidden"); $("updMsg").textContent = "";
  showProvFields(st.provider);
  $("settings").classList.remove("hidden");
}
function renderTest(r) {
  const b = $("testBox");
  b.classList.remove("hidden", "ok", "warn", "bad");
  if (r.ok) {
    b.classList.add("ok");
    b.textContent = "\u2713 It works (" + r.model + ", " + r.seconds + " s).\nSample translation:\n" + r.sample;
  } else if (r.limit) {
    b.classList.add("warn");
    b.textContent = (r.limit === "day" ? "Daily limit reached. " : r.limit === "minute" ? "Per-minute limit reached. " : "Free limit reached. ") + "The key itself is fine.\n" + r.message;
  } else {
    b.classList.add("bad");
    b.textContent = "\u2717 Not working.\n" + r.message;
  }
}
async function saveAndTest() {
  const p = S.settingsProv, body = { provider: p, api_keys: {} };
  if (p === "gemini") { if ($("inpKey").value.trim()) body.api_keys.gemini = $("inpKey").value.trim(); body.model = $("inpModel").value.trim() || "auto"; }
  if (p === "openai") {
    if ($("inpKey2").value.trim()) body.api_keys.openai = $("inpKey2").value.trim();
    body.openai = { preset: $("selPreset").value, base: $("inpBase").value.trim(), model: $("inpModel2").value.trim() || "auto" };
  }
  if (p === "mymemory") body.mymemory_email = $("inpEmail").value.trim();
  const btn = $("btnSaveSet");
  btn.disabled = true; btn.textContent = "Testing ...";
  const box = $("testBox"); box.className = "testbox warn"; box.textContent = "Saving and testing with a small real request ...";
  try {
    S.state = await api("/api/settings", body);
    showProvFields(p);
    renderTest(await api("/api/test", { provider: p }));
    banner("", false); updateStart();
  } catch (e) { box.className = "testbox bad"; box.textContent = e.message; }
  btn.disabled = false; btn.textContent = "Save & test";
}
async function checkUpdate() {
  $("updMsg").textContent = "Checking ...";
  try {
    const r = await api("/api/update", {});
    if (!r.changed) { $("updMsg").textContent = "You have the newest version."; return; }
    $("updMsg").textContent = "Updated. Restarting the app ...";
    setTimeout(async function wait() {
      try { await api("/api/ping"); location.reload(); } catch (e) { setTimeout(wait, 1500); }
    }, 2500);
  } catch (e) { $("updMsg").textContent = e.message; }
}

/* ---------------------------------------------------------------- job */
function showProgress(on) {
  $("main").classList.toggle("hidden", on);
  $("progress").classList.toggle("hidden", !on);
}
function resetCancelButton() { $("btnCancel").disabled = false; $("btnCancel").textContent = "Cancel"; }
function renderJob(j) {
  if (S.cancelling && j.state !== "running") {          // Cancel: go straight back to the start screen
    S.cancelling = false; resetCancelButton(); showProgress(false);
    banner("Cancelled. You can start another project.", true);
    if (S.poll) { clearInterval(S.poll); S.poll = null; }
    loadHistory();
    return;
  }
  $("pBar").style.width = (j.percent || 0) + "%";
  $("pTitle").textContent = j.cancelling ? "Cancelling ..." : j.state === "running" ? (j.stage || "Starting ...") : j.state === "done" ? "Finished" : j.state === "cancelled" ? "Cancelled" : "Stopped";
  $("pText").textContent = Math.round(j.percent || 0) + "%  \u00b7  " + fmtTime(j.seconds || 0) + " so far";
  if (j.state === "running" && !j.cancelling) {
    $("pEta").textContent = j.eta == null ? "Estimating the finish time ..." : "About " + fmtEta(j.eta) + " left  \u00b7  done around " + clock(j.finish_at);
  } else $("pEta").textContent = "";
  const log = $("pLog"); log.textContent = (j.log || []).slice(-14).join("\n"); log.scrollTop = log.scrollHeight;
  const running = j.state === "running";
  $("btnCancel").classList.toggle("hidden", !running);
  $("btnAgain").classList.toggle("hidden", running);
  const res = $("pResult");
  if (j.state === "done" && j.result) {
    res.className = "result"; res.textContent = "Your dubbed video is ready:\n" + j.result.output; res.style.whiteSpace = "pre-wrap";
  } else if (j.state === "error") {
    res.className = "result err"; res.textContent = j.error || "Something went wrong."; res.style.whiteSpace = "pre-wrap";
  } else res.className = "result hidden";
  if (!running && S.poll) { clearInterval(S.poll); S.poll = null; loadHistory(); }
}
function poll() {
  if (S.poll) return;
  S.poll = setInterval(async () => { try { renderJob(await api("/api/job")); } catch (e) { /* server busy */ } }, 1000);
}

/* ---------------------------------------------------------------- history */
const ICON = { done: "\u2713", error: "\u2717", cancelled: "\u23f9", running: "\u2026" };
function fmtDur(s) { return s < 60 ? s + " s" : Math.round(s / 60) + " min"; }
async function loadHistory() {
  let items = [];
  try { items = await api("/api/history"); } catch (e) { return; }
  const box = $("histList");
  box.innerHTML = "";
  if (!items.length) { box.textContent = "Nothing yet. Finished and stopped projects appear here."; return; }
  items.forEach((h) => {
    const wrap = document.createElement("div"); wrap.className = "hist";
    const head = document.createElement("button"); head.className = "head";
    const ico = document.createElement("span"); ico.className = "ico " + h.state; ico.textContent = ICON[h.state] || "";
    head.append(ico); head.append(h.name);
    const sm = document.createElement("small");
    sm.textContent = (h.lang === "my" ? "Burmese" : "English") + " \u00b7 " + stamp(h.started) + (h.seconds ? " \u00b7 took " + fmtDur(h.seconds) : "") + (h.state === "running" ? " \u00b7 running" : "");
    head.append(sm);
    const more = document.createElement("div"); more.className = "more hidden";
    more.textContent = h.state === "done" ? "Saved: " + h.output : h.state === "error" ? (h.error || "Stopped with an error.") : h.state === "cancelled" ? "Cancelled." : "Still running.";
    const btns = document.createElement("div"); btns.className = "btns";
    const again = document.createElement("button"); again.textContent = "Dub again";
    again.onclick = () => dubAgain(h);
    const rm = document.createElement("button"); rm.className = "ghost"; rm.textContent = "Remove";
    rm.onclick = async () => { try { await api("/api/history/remove", { id: h.id }); loadHistory(); } catch (e) { oops(e); } };
    btns.append(again); btns.append(rm); more.append(btns);
    head.onclick = () => more.classList.toggle("hidden");
    wrap.append(head); wrap.append(more); box.append(wrap);
  });
}
async function dubAgain(h) {
  await chooseVideo(h.video);
  if (!S.info) return;
  S.lang = h.lang || "en"; S.voice = h.voice || 0;
  segSet("segLang", S.lang); segSet("segVoice", S.voice);
  $("chkMirror").checked = h.mirror !== false;
  if (h.look) { S.look = JSON.parse(JSON.stringify(h.look)); syncControls(); }
  window.scrollTo({ top: 0, behavior: "smooth" });
}

/* ---------------------------------------------------------------- start */
async function init() {
  try { S.state = await api("/api/state"); } catch (e) { return oops(e); }
  S.look = JSON.parse(JSON.stringify(S.state.look));
  const vs = S.state.voices.en; $("segVoice").children[0].textContent = vs[0].split(" (")[0]; $("segVoice").children[1].textContent = vs[1].split(" (")[0];
  syncControls();
  loadHistory();
  if (S.state.busy) { showProgress(true); renderJob(await api("/api/job")); poll(); }
}

window.addEventListener("load", () => {
  seg("segLang", (v) => { S.lang = v; const vs = S.state.voices[v]; $("segVoice").children[0].textContent = vs[0].split(" (")[0]; $("segVoice").children[1].textContent = vs[1].split(" (")[0]; });
  seg("segVoice", (v) => { S.voice = +v; });
  seg("segEdit", (v) => { S.active = v; renderBoxes(); });
  seg("segPick", (v) => { S.pick = v; v === "recent" ? listRecent() : listBrowse(S.browsePath); });
  seg("segProv", (v) => showProvFields(v));
  $("selPreset").onchange = () => showProvFields("openai");
  bindBox($("blurBox"), "blur"); bindBox($("capBox"), "caption");
  $("frame").addEventListener("load", renderBoxes);
  window.addEventListener("resize", renderBoxes);

  $("btnPick").onclick = openSheet; $("sheetClose").onclick = () => $("sheet").classList.add("hidden");
  $("btnSettings").onclick = showSettings; $("setClose").onclick = () => $("settings").classList.add("hidden");
  $("pvClose").onclick = () => $("pv").classList.add("hidden");
  $("rngTime").oninput = (e) => { S.t = +e.target.value; $("timeLbl").textContent = fmtTime(S.t); };
  $("rngTime").onchange = loadFrame;
  $("chkBlur").onchange = (e) => { S.look.blur.enabled = e.target.checked; renderBoxes(); scheduleSave(); };
  $("chkCap").onchange = (e) => { S.look.caption.enabled = e.target.checked; renderBoxes(); scheduleSave(); };
  $("rngPower").oninput = (e) => { S.look.blur.power = e.target.value / 100; renderBoxes(); scheduleSave(); };
  $("rngRadius").oninput = (e) => { S.look.blur.radius = e.target.value / 100; renderBoxes(); scheduleSave(); };
  $("rngSize").oninput = (e) => { S.look.caption.size = e.target.value / 1000; renderBoxes(); scheduleSave(); };
  $("btnReset").onclick = () => { S.look = JSON.parse(JSON.stringify(S.state.defaultLook)); syncControls(); scheduleSave(); };

  $("btnPreview").onclick = async () => {
    $("btnPreview").disabled = true; $("btnPreview").textContent = "Making the preview ...";
    try {
      const blob = await api("/api/preview", { video: S.info.path, t: S.t, look: S.look, lang: S.lang });
      $("pvImg").src = URL.createObjectURL(blob); $("pv").classList.remove("hidden");
    } catch (e) { oops(e); }
    $("btnPreview").disabled = false; $("btnPreview").textContent = "Preview result";
  };

  $("btnSaveSet").onclick = saveAndTest;
  $("btnUpdate").onclick = checkUpdate;

  $("btnStart").onclick = async () => {
    banner("", false);
    try {
      const j = await api("/api/start", { video: S.info.path, lang: S.lang, voice: S.voice, look: S.look,
        mirror: $("chkMirror").checked, reuse_srt: $("chkReuse").checked });
      showProgress(true); renderJob(j); poll();
    } catch (e) { oops(e); }
  };
  $("btnCancel").onclick = async () => {
    S.cancelling = true; $("btnCancel").disabled = true; $("btnCancel").textContent = "Cancelling ...";
    try { renderJob(await api("/api/cancel", {})); } catch (e) { oops(e); }
  };
  $("btnAgain").onclick = () => { showProgress(false); banner("", false); loadHistory(); };
  setInterval(() => { if (!document.hidden) fetch("/api/ping").catch(() => {}); }, 20000);   // lets the server know the screen is open
  init();
});

if (typeof module !== "undefined") module.exports = { clamp, fmtTime, fmtMB, S };
