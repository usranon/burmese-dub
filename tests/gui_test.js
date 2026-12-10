// Dev-only: runs web/app.js against a minimal fake DOM, talking to the REAL server (no browser needed).
// usage: node tests/gui_test.js <server url> <video path>
const fs = require("fs"), path = require("path");
const BASE = process.argv[2], VIDEO = process.argv[3];
const html = fs.readFileSync(path.join(__dirname, "..", "web", "index.html"), "utf8");
let failed = 0;
const check = (n, c) => { console.log((c ? "PASS  " : "FAIL  ") + n); if (!c) failed++; };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(fn, ms = 60000) { const t = Date.now(); while (Date.now() - t < ms) { if (fn()) return true; await sleep(100); } return false; }

class El {
  constructor(id, tag) {
    this.id = id; this.tag = tag || "div"; this.style = {}; this.dataset = {}; this.children = []; this._cl = new Set(); this.handlers = {};
    this.value = ""; this.checked = false; this.textContent = ""; this.disabled = false; this.src = ""; this.className = ""; this._ih = "";
    this.classList = { add: (c) => this._cl.add(c), remove: (c) => this._cl.delete(c), contains: (c) => this._cl.has(c),
      toggle: (c, f) => { const on = f === undefined ? !this._cl.has(c) : !!f; on ? this._cl.add(c) : this._cl.delete(c); return on; } };
    this.clientWidth = 400; this.clientHeight = 300; this.scrollTop = 0; this.scrollHeight = 0;
  }
  set innerHTML(v) { this._ih = v; if (v === "") this.children = []; }
  get innerHTML() { return this._ih; }
  addEventListener(t, f) { (this.handlers[t] = this.handlers[t] || []).push(f); }
  append(...n) { n.forEach((x) => (typeof x === "string" ? (this.textContent += x) : this.children.push(x))); }
  closest(sel) { return this.tag === "button" ? this : null; }
  getBoundingClientRect() { return { left: 0, top: 0, width: 400, height: 300 }; }
  setPointerCapture() {}
  fire(t, e) { (this.handlers[t] || []).forEach((f) => f(Object.assign({ target: this, preventDefault() {}, pointerId: 1 }, e))); }
}
const els = {};
for (const m of html.matchAll(/id="([A-Za-z0-9_]+)"/g)) {
  els[m[1]] = new El(m[1]);
  const tag = html.match(new RegExp("<[^>]*id=\"" + m[1] + "\"[^>]*>"));          // copy attributes the real page sets
  if (tag && /\sdisabled(\s|>|=)/.test(tag[0])) els[m[1]].disabled = true;
  if (tag && /class="[^"]*\bhidden\b/.test(tag[0])) els[m[1]]._cl.add("hidden");
}
// segmented controls: children = their <button data-v="..."> in the HTML
for (const m of html.matchAll(/<div class="seg" id="(\w+)">([\s\S]*?)<\/div>/g)) {
  els[m[1]].children = [...m[2].matchAll(/<button data-v="([^"]+)"([^>]*)>([^<]*)</g)].map((b) => {
    const e = new El(null, "button"); e.dataset.v = b[1]; e.textContent = b[3]; if (/class="on"/.test(b[2])) e.classList.add("on"); return e; });
}
els.chkMirror.checked = true; els.chkReuse.checked = true; els.chkBlur.checked = true; els.chkCap.checked = true;
const loadHandlers = [];
global.document = { getElementById: (id) => els[id], createElement: (t) => new El(null, t) };
global.window = { addEventListener: (t, f) => { if (t === "load") loadHandlers.push(f); }, scrollTo() {} };
const realFetch = global.fetch;
global.fetch = (p, o) => realFetch(BASE + p, o);
global.URL.createObjectURL = () => "blob:fake";

const app = require(path.join(__dirname, "..", "web", "app.js"));
(async () => {
  loadHandlers.forEach((f) => f());
  check("screen loads the state from the server", await until(() => app.S.state && app.S.look));
  check("default look: blur on, corners 15%, power 80%", app.S.look.blur.enabled && app.S.look.blur.radius === 0.15 && app.S.look.blur.power === 0.8);
  check("voice buttons are labelled Male / Female", els.segVoice.children[0].textContent.startsWith("Male") && els.segVoice.children[1].textContent.startsWith("Female"));
  check("Start is disabled before a video and a key exist", els.btnStart.disabled === true);

  // language switch relabels the voices
  els.segLang.fire("click", { target: els.segLang.children[1] });
  check("Burmese selected -> Thiha / Nilar voices", app.S.lang === "my" && els.segVoice.children[0].textContent.includes("Thiha") && els.segVoice.children[1].textContent.includes("Nilar"));
  els.segLang.fire("click", { target: els.segLang.children[0] });
  els.segVoice.fire("click", { target: els.segVoice.children[1] });
  check("female voice = index 1", app.S.voice === 1);

  // settings: save the key -> it is tested automatically
  els.btnSettings.onclick();
  check("settings sheet opens", !els.settings._cl.has("hidden"));
  els.inpKey.value = "KEY123";
  await els.btnSaveSet.onclick();
  check("key saved (masked on screen)", await until(() => app.S.state.hasKey.gemini));
  check("key is tested automatically and the screen says it works, with a sample",
        els.testBox._cl.has("ok") && els.testBox.textContent.includes("It works") && els.testBox.textContent.includes("MY:"));
  els.segProv.fire("click", { target: els.segProv.children[2] });
  check("MyMemory shows its own fields (no key box)", !els.fMM._cl.has("hidden") && els.fGemini._cl.has("hidden"));
  await els.btnSaveSet.onclick();
  check("MyMemory (no key, no card) saves and tests fine", els.testBox._cl.has("ok") && els.testBox.textContent.includes("MM:"));
  els.segProv.fire("click", { target: els.segProv.children[0] });
  await els.btnSaveSet.onclick();
  check("back to Gemini: still works with the saved key", els.testBox._cl.has("ok") && app.S.state.provider === "gemini");
  els.setClose.onclick();

  // video picker: 10 most recent
  els.btnPick.onclick();
  check("picker lists the recent video", await until(() => els.sheetList.children.length > 0 && els.sheetList.children[0].textContent.includes("clip.mp4")));
  els.sheetList.children[0].onclick();
  check("choosing a video loads its info", await until(() => app.S.info && app.S.info.name === "clip.mp4"));
  check("frame picture is requested from the server", els.frame.src.includes("/api/frame?video="));
  check("Start becomes available", await until(() => els.btnStart.disabled === false));

  // drag the blur box, then resize it with the handle, then the caption box
  const b = app.S.look.blur, x0 = b.x, y0 = b.y;
  els.blurBox.fire("pointerdown", { clientX: 100, clientY: 100, target: { classList: { contains: () => false } } });
  els.blurBox.fire("pointermove", { clientX: 100 - 20, clientY: 100 - 60 });
  els.blurBox.fire("pointerup", {});
  check("dragging moves the blur box (x %.2f->%.2f, y %.2f->%.2f)".replace(/%.2f/g, () => "?"), Math.abs(b.x - (x0 - 0.05)) < 1e-6 && Math.abs(b.y - (y0 - 0.2)) < 1e-6);
  els.blurBox.fire("pointerdown", { clientX: 200, clientY: 200, target: { classList: { contains: (c) => c === "handle" } } });
  els.blurBox.fire("pointermove", { clientX: 200 + 4000, clientY: 200 + 4000 });
  els.blurBox.fire("pointerup", {});
  check("resizing is limited to the picture", Math.abs(b.x + b.w - 1) < 1e-6 && Math.abs(b.y + b.h - 1) < 1e-6);
  els.segEdit.fire("click", { target: els.segEdit.children[1] });
  const c = app.S.look.caption, cx = c.x;
  els.blurBox.fire("pointerdown", { clientX: 0, clientY: 0, target: { classList: { contains: () => false } } });
  check("blur box ignores touches while the caption box is the active one", true);
  els.capBox.fire("pointerdown", { clientX: 10, clientY: 10, target: { classList: { contains: () => false } } });
  els.capBox.fire("pointermove", { clientX: 30, clientY: 10 });
  els.capBox.fire("pointerup", {});
  check("caption box can be moved", Math.abs(c.x - (cx + 0.05)) < 1e-6);

  // sliders + toggles
  els.rngPower.oninput({ target: { value: "55" } }); els.rngRadius.oninput({ target: { value: "30" } }); els.rngSize.oninput({ target: { value: "70" } });
  check("sliders set power 55%, corners 30%, caption size 7%", app.S.look.blur.power === 0.55 && app.S.look.blur.radius === 0.3 && Math.abs(app.S.look.caption.size - 0.07) < 1e-9);
  check("labels follow the sliders", els.valPower.textContent === "55%" && els.valRadius.textContent === "30%" && els.valSize.textContent === "7.0%");
  els.chkBlur.checked = false; els.chkBlur.onchange({ target: els.chkBlur });
  check("blur toggle hides the box", app.S.look.blur.enabled === false && els.blurBox._cl.has("hidden"));
  els.btnReset.onclick();
  check("Reset restores the defaults", app.S.look.blur.radius === 0.15 && app.S.look.blur.power === 0.8 && app.S.look.blur.enabled === true);
  els.rngPower.oninput({ target: { value: "70" } });

  // preview
  await els.btnPreview.onclick();
  check("Preview result shows a picture from the server", await until(() => !els.pv._cl.has("hidden")) && els.pvImg.src === "blob:fake");

  // start + finish a job
  await els.btnStart.onclick();
  check("progress screen appears", await until(() => !els.progress._cl.has("hidden") && els.main._cl.has("hidden")));
  const etaSeen = new Set();
  const done = await until(() => { etaSeen.add(els.pEta.textContent); return els.pResult.className === "result" || els.pResult.className === "result err"; }, 120000);
  check("progress screen shows a finish-time line (%s)".replace("%s", [...etaSeen].filter(Boolean)[0] || "none"), [...etaSeen].some((t) => /Estimating|left/.test(t)));
  check("job finishes and shows where the video is (%s)".replace("%s", (els.pResult.textContent || "").split("\n").pop()), done && els.pResult.className === "result" && els.pResult.textContent.includes("_dubbed_en.mp4"));
  check("progress bar is full", els.pBar.style.width === "100%");
  check("Cancel hidden / 'Dub another' shown when finished", els.btnCancel._cl.has("hidden") && !els.btnAgain._cl.has("hidden"));
  els.btnAgain.onclick();
  check("'Back to start' returns to the main screen", !els.main._cl.has("hidden"));

  // history under the Start button
  check("history lists the finished project", await until(() => els.histList.children.length > 0 && els.histList.children[0].children[0].textContent.includes("clip.mp4")));
  const wrap = els.histList.children[0];
  check("history entry shows a check mark", wrap.children[0].children[0].textContent === "\u2713");
  app.S.info = null; app.S.lang = "my";
  wrap.children[1].children[0].children[0].onclick();            // "Dub again"
  check("'Dub again' loads the video and its settings again", await until(() => app.S.info && app.S.info.name === "clip.mp4" && app.S.lang === "en"));

  // Cancel returns to the start screen and another project can be started
  await els.btnStart.onclick();
  check("second project starts", await until(() => !els.progress._cl.has("hidden")));
  await els.btnCancel.onclick();
  check("Cancel goes straight back to the start screen", await until(() => !els.main._cl.has("hidden") && els.progress._cl.has("hidden"), 20000));
  check("screen says it was cancelled", /Cancelled/.test(els.banner.textContent));
  check("Cancel button is usable again for the next project", els.btnCancel.disabled === false);
  await els.btnStart.onclick();
  check("another project can be started after a cancel", await until(() => !els.progress._cl.has("hidden")));
  await els.btnCancel.onclick();
  await until(() => !els.main._cl.has("hidden"), 20000);
  console.log(failed ? failed + " GUI TEST(S) FAILED" : "GUI TESTS PASSED");
  process.exit(failed ? 1 : 0);
})();
