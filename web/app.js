/* Studio front end - talks to app.py over a small JSON API. */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
let INFO = null;

// ------------------------------------------------------------- helpers --

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
  let res;
  try {
    res = await fetch(path, opts);
  } catch {
    throw new Error("Can't reach Studio. Is the Studio window still open?");
  }
  const data = await res.json().catch(() => ({ error: "Unexpected response from Studio." }));
  if (!res.ok) throw new Error(data.error || "Something went wrong.");
  return data;
}

function uploadFile(kind, file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/upload?kind=${kind}&name=${encodeURIComponent(file.name)}`);
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText); } catch { /* keep {} */ }
      xhr.status < 300 ? resolve(data) : reject(new Error(data.error || "Upload failed."));
    };
    xhr.onerror = () => reject(new Error("Upload failed - is the Studio window still open?"));
    xhr.send(file);
  });
}

/** Poll a background job until it finishes. onUpdate gets every snapshot. */
function pollJob(jobId, onUpdate, interval = 700) {
  return new Promise((resolve, reject) => {
    const tick = async () => {
      let job;
      try {
        job = await api(`/api/jobs/${jobId}`);
      } catch (e) {
        return reject(e);
      }
      onUpdate && onUpdate(job);
      if (job.status === "running") setTimeout(tick, interval);
      else resolve(job);
    };
    tick();
  });
}

function toast(message, type = "info", ms = 5000) {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.innerHTML = `<i class="tdot"></i><div></div>`;
  el.lastChild.textContent = message;
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), ms);
}

function fmtDuration(sec) {
  if (sec == null) return "";
  sec = Math.round(sec);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  if (h) return `${h}h ${m}m`;
  if (m) return `${m}m ${String(s).padStart(2, "0")}s`;
  return `${s}s`;
}

function fmtBytes(n) {
  if (n > 1e9) return (n / 1e9).toFixed(1) + " GB";
  if (n > 1e6) return (n / 1e6).toFixed(1) + " MB";
  return Math.max(1, Math.round(n / 1e3)) + " KB";
}

function extOf(name) {
  const i = name.lastIndexOf(".");
  return i < 0 ? "" : name.slice(i).toLowerCase();
}

function stemOf(name) {
  const i = name.lastIndexOf(".");
  return i < 0 ? name : name.slice(0, i);
}

function downloadUrl(fileUrl) {
  return fileUrl.split("?")[0].replace(/^\/files\//, "/download/");
}

function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

function store(key, value) {
  try { value == null ? localStorage.removeItem(key) : localStorage.setItem(key, value); } catch { /* ignore */ }
}
function recall(key) {
  try { return localStorage.getItem(key); } catch { return null; }
}

/** Wire a dropzone + hidden file input to a handler(file). */
function setupDropzone(zone, input, handler) {
  const open = () => input.click();
  zone.addEventListener("click", open);
  zone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); }
  });
  zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("over"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("over"));
  zone.addEventListener("drop", (e) => {
    e.preventDefault();
    zone.classList.remove("over");
    const file = e.dataTransfer.files && e.dataTransfer.files[0];
    if (file) handler(file);
  });
  input.addEventListener("change", () => {
    const file = input.files[0];
    input.value = "";
    if (file) handler(file);
  });
}

function setUploadProgress(zone, fraction) {
  const bar = $(".upload-bar", zone);
  if (fraction == null) { bar.hidden = true; return; }
  bar.hidden = false;
  $("i", bar).style.width = `${Math.round(fraction * 100)}%`;
}

function savedBox(result, extraNote) {
  const box = document.createElement("div");
  box.className = "saved-box reveal";
  box.innerHTML = `
    <div class="title"><svg><use href="#i-check"/></svg><span></span></div>
    <div class="path"></div>
    <div class="btn-row" style="margin-top:10px">
      <button class="btn primary"><svg><use href="#i-folder"/></svg>Show in folder</button>
      <a class="btn ghost" download><svg><use href="#i-download"/></svg>Download</a>
    </div>`;
  const size = result.size_mb != null ? `${result.size_mb} MB` : `${result.size_kb} KB`;
  $(".title span", box).textContent = `Saved ${result.name} (${size})`;
  $(".path", box).textContent = result.path;
  $("button", box).addEventListener("click", () =>
    api("/api/open-folder", { path: result.path }).catch((e) => toast(e.message, "error")));
  $("a", box).href = downloadUrl(result.url);
  if (extraNote) {
    const note = document.createElement("div");
    note.className = "hint";
    note.textContent = extraNote;
    box.insertBefore(note, box.querySelector(".btn-row"));
  }
  return box;
}

// ------------------------------------------------------------- tabs + top --

function showTab(name) {
  $$(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tab").forEach((t) => (t.hidden = t.id !== `tab-${name}`));
  const tab = $(`#tab-${name}`);
  if (name === "thumb" && INFO) loadThumbInfo();
  $("#page-title").textContent = tab.dataset.title;
  $("#page-sub").textContent = tab.dataset.sub;
  store("studio.tab", name);
}

let comfyTimer = null;
const COMFY = { state: "offline", data: null };

async function refreshComfy() {
  let s;
  try { s = await api("/api/comfyui"); } catch { return; /* server gone - ignore */ }
  COMFY.data = s;
  COMFY.state = s.online ? "online" : s.state;
  const labels = { online: "ComfyUI online", starting: "Starting ComfyUI…", failed: "ComfyUI didn't start", offline: "ComfyUI offline" };
  $("#comfy-dot").className = "dot " + { online: "on", starting: "wait", failed: "off", offline: "off" }[COMFY.state];
  $("#comfy-text").textContent = labels[COMFY.state];
  $("#comfy-pill").title = s.online ? `ComfyUI is running (${s.gpu || s.url}). Click for options.`
    : "Click to start ComfyUI or change its settings.";
  // pop-over contents
  $("#cp-dot").className = $("#comfy-dot").className;
  $("#cp-state").textContent = labels[COMFY.state];
  $("#cp-detail").textContent = {
    online: s.started_by_studio ? "Studio started it and will stop it when you close Studio (if that's switched on below)."
      : `Running on ${s.gpu || s.url}.`,
    starting: `Loading - usually under a minute${s.since ? ` (${s.since}s so far)` : ""}. AI video can start once it's online.`,
    failed: "It quit while starting. The end of its log is below; the full log is in workspace\\comfyui.log.",
    offline: s.folder ? "Press Start ComfyUI." : "Studio couldn't find ComfyUI. Type its folder below, then press Start ComfyUI.",
  }[COMFY.state];
  $("#cp-error").hidden = !(COMFY.state === "failed" && s.error);
  $("#cp-error").textContent = s.error || "";
  $("#cp-start").hidden = COMFY.state === "online" || COMFY.state === "starting";
  $("#cp-stop").hidden = !(s.started_by_studio && COMFY.state !== "offline");
  const folder = $("#cp-folder");
  if (document.activeElement !== folder && !folder.dataset.touched) folder.value = s.folder || "";
  $("#cp-auto").checked = s.autostart;
  $("#cp-stopclose").checked = s.stop_on_close;
  GEN.comfyOnline = s.online;
  updateStartState();
  clearTimeout(comfyTimer);
  comfyTimer = setTimeout(refreshComfy, COMFY.state === "starting" ? 2000 : 10000);
}

// ----------------------------------------------------------- shot editor --
const SE = { project: null, data: null, sel: null, kind: "ai" };

async function openShotEditor(projectId, title) {
  SE.project = projectId; SE.sel = null; SE.title = title || "";
  $("#shots-title").textContent = title ? `Edit shots: ${title}` : "Edit shots";
  $("#shots-modal").hidden = false;
  document.body.classList.add("modal-open");
  await loadShots();
}

function closeShotEditor() {
  $("#shots-modal").hidden = true;
  document.body.classList.remove("modal-open");
  const v = $("#se-preview"); v.pause(); v.removeAttribute("src");
}

async function loadShots(data) {
  try { SE.data = data || await api("/api/shots", { project_id: SE.project }); }
  catch (e) { toast(e.message, "error", 8000); closeShotEditor(); return; }
  renderShots();
}

function shotLabel(sh) {
  if (sh.kind === "diagram") return `${sh.diagram?.type || ""} diagram`;
  if (sh.kind === "stock") return sh.stock_query || "stock";
  if (sh.kind === "own") return sh.file_name || "your clip";
  if (sh.kind === "presenter") return "presenter speaks this scene";
  return sh.subject || (sh.image || "").slice(0, 40);
}

function renderShots() {
  const d = SE.data, box = $("#se-scenes");
  box.innerHTML = "";
  d.scenes.forEach((sc) => {
    const el = document.createElement("div");
    el.className = "se-scene" + (sc.edited ? " edited" : "");
    el.innerHTML = `<p><b>Scene ${sc.index + 1}</b></p><div class="se-shots"></div>`;
    el.querySelector("p").append(document.createTextNode(sc.text));
    const row = el.querySelector(".se-shots");
    sc.shots.forEach((sh) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "se-shot" + (SE.sel && SE.sel.scene === sc.index && SE.sel.shot === sh.index ? " on" : "");
      b.innerHTML = (sh.thumb ? `<img alt="" loading="lazy">` : `<div class="ph">${sh.kind === "ai" || sh.kind === "presenter" ? "not made yet" : "made when finishing"}</div>`)
        + `<span><i class="${sh.changed ? "chg" : ""}">${sh.changed ? "changed" : sh.kind}</i></span>`;
      if (sh.thumb) b.querySelector("img").src = sh.thumb;
      b.querySelector("span").append(document.createTextNode(shotLabel(sh)));
      b.addEventListener("click", () => { SE.sel = { scene: sc.index, shot: sh.index }; renderShots(); fillShotForm(); });
      row.appendChild(b);
    });
    box.appendChild(el);
  });
  const n = d.cluster_shots, rv = d.review;
  $("#shots-title").textContent = (rv ? "Storyboard" : "Edit shots") + (SE.title ? `: ${SE.title}` : "");
  $("#se-redraw").hidden = !(rv && rv.redraw);
  if (rv) {
    // The video is waiting for you: these are the pictures it will be animated from
    $("#se-redraw").textContent = `Draw the ${rv.redraw} changed picture${rv.redraw === 1 ? "" : "s"} again`;
    $("#se-apply").textContent = "Approve - animate it";
    $("#se-apply").disabled = false;
    $("#se-apply").className = "btn " + (rv.redraw ? "ghost" : "primary");
    $("#se-sub").textContent = rv.redraw
      ? `You changed ${rv.redraw} picture${rv.redraw === 1 ? "" : "s"}. Have ${rv.redraw === 1 ? "it" : "them"} drawn again to see the result first (a few minutes each, once a GPU is free), or approve and the new one${rv.redraw === 1 ? " goes" : "s go"} straight into the video without you seeing ${rv.redraw === 1 ? "it" : "them"} first.`
      : "These are the pictures your video will be made from. Click one to change what it shows or to get another version. Nothing is animated until you approve.";
  } else {
    $("#se-apply").className = "btn primary";
    $("#se-apply").textContent = n ? `Remake ${n} shot${n === 1 ? "" : "s"} on the cluster` : "Finish the video again";
    $("#se-apply").disabled = !d.edited_scenes;
    $("#se-sub").textContent = d.edited_scenes
      ? (n ? `${n} AI shot${n === 1 ? "" : "s"} will be made on the cluster (only those), then the video is finished here.`
           : "Your changes are made on this PC: press the button to finish the video again (a few minutes).")
      : "Click a shot to change it. Only the shots you change are made again.";
  }
  const w = $("#se-watch");
  w.hidden = !d.final;
  if (d.final) w.href = d.final;
  if (!SE.sel) { $("#se-form").hidden = true; $("#se-none").hidden = false; }
}

function currentShot() {
  if (!SE.sel) return null;
  const sc = SE.data.scenes.find((x) => x.index === SE.sel.scene);
  return sc && { sc, sh: sc.shots.find((x) => x.index === SE.sel.shot) };
}

function showKind(k) {
  SE.kind = k;
  $$("#se-kind button").forEach((b) => b.classList.toggle("on", b.dataset.k === k));
  $$("#se-form [data-for]").forEach((el) => (el.hidden = el.dataset.for !== k));
}

function diagramFields() {
  const t = $("#se-dtype").value;
  $("#se-labels-f").hidden = t === "stat";
  $("#se-value-f").hidden = $("#se-text-f").hidden = t !== "stat";
}

function fillShotForm() {
  const cur = currentShot();
  if (!cur) return;
  const { sc, sh } = cur;
  $("#se-none").hidden = true; $("#se-form").hidden = false;
  $("#se-which").textContent = `Scene ${sc.index + 1}, shot ${sh.index + 1}`;
  const big = $("#se-big-a");               // the drawn picture, large (click = full size)
  big.hidden = !(sh.still && (sh.kind || "ai") === "ai");
  if (!big.hidden) { big.href = sh.still; $("#se-big").src = sh.still; }
  $("#se-image").value = sh.image || "";
  $("#se-motion").value = sh.motion || "";
  const dg = sh.diagram || {};
  $("#se-dtype").value = dg.type || "flow";
  $("#se-labels").value = (dg.labels || []).join("\n");
  $("#se-dtitle").value = dg.title || "";
  $("#se-dvalue").value = dg.value || "";
  $("#se-dtext").value = dg.text || "";
  diagramFields();
  const v = $("#se-preview"); v.hidden = true; v.pause();
  $("#se-stock").value = sh.stock_query || sh.subject || "";
  $("#se-stock-hint").textContent = SE.data.stock_ok ? "Searched on Pexels, then Pixabay, when the video is finished."
    : "Stock footage needs a free Pexels key: enter it under Stock photos on the start card first.";
  $("#se-save-stock").disabled = !SE.data.stock_ok;
  $("#se-own-now").textContent = sh.kind === "own" && sh.file_name ? `Now using: ${sh.file_name}` : "";
  $("#se-revert").hidden = !sc.edited;
  showKind(sh.kind || "ai");
}

function diagramSpec() {
  const t = $("#se-dtype").value;
  const spec = { type: t, labels: $("#se-labels").value.split("\n").map((x) => x.trim()).filter(Boolean),
                 title: $("#se-dtitle").value.trim() };
  if (t === "stat") Object.assign(spec, { value: $("#se-dvalue").value.trim(), text: $("#se-dtext").value.trim() });
  return spec;
}

async function saveShot(change, uploadId) {
  try {
    const d = await api("/api/shots/edit", { project_id: SE.project, scene: SE.sel.scene, shot: SE.sel.shot, change,
                                            upload_id: uploadId || null });
    SE.data = d;
    if (change.kind === "presenter") SE.sel.shot = 0;      // the scene is now that one shot
    renderShots(); fillShotForm();
    toast("Shot changed. Press the button at the top when you're done.", "ok", 3500);
  } catch (e) { toast(e.message, "error", 7000); }
}

function initShotEditor() {
  $("#se-close").addEventListener("click", closeShotEditor);
  $("#shots-modal").addEventListener("click", (e) => { if (e.target.id === "shots-modal") closeShotEditor(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#shots-modal").hidden) closeShotEditor(); });
  $$("#se-kind button").forEach((b) => b.addEventListener("click", () => showKind(b.dataset.k)));
  $("#se-dtype").addEventListener("change", diagramFields);
  $("#se-save-ai").addEventListener("click", () =>
    saveShot({ kind: "ai", image: $("#se-image").value, motion: $("#se-motion").value }));
  $("#se-reroll").addEventListener("click", () =>
    saveShot({ kind: "ai", image: $("#se-image").value, motion: $("#se-motion").value, reroll: true }));
  $("#se-save-diagram").addEventListener("click", () => saveShot({ kind: "diagram", diagram: diagramSpec() }));
  $("#se-dpreview").addEventListener("click", async () => {
    const btn = $("#se-dpreview"); btn.disabled = true; btn.textContent = "Drawing…";
    try {
      const r = await api("/api/shots/preview", { diagram: diagramSpec() });
      const v = $("#se-preview"); v.src = r.url; v.hidden = false; v.play().catch(() => {});
    } catch (e) { toast(e.message, "error", 6000); }
    btn.disabled = false; btn.textContent = "Preview";
  });
  $("#se-save-stock").addEventListener("click", () => saveShot({ kind: "stock", stock_query: $("#se-stock").value }));
  $("#se-save-presenter").addEventListener("click", () => saveShot({ kind: "presenter" }));
  $("#se-reroll-presenter").addEventListener("click", () => saveShot({ kind: "presenter", reroll: true }));
  $("#se-own-pick").addEventListener("click", () => $("#se-own-input").click());
  $("#se-own-input").addEventListener("change", async (e) => {
    const f = e.target.files[0]; e.target.value = "";
    if (!f) return;
    try {
      toast("Uploading…", "info", 2000);
      const up = await uploadFile("thumb", f);
      await saveShot({ kind: "own" }, up.upload_id);
    } catch (err) { toast(err.message, "error", 7000); }
  });
  $("#se-revert").addEventListener("click", async () => {
    try { await loadShots(await api("/api/shots/revert", { project_id: SE.project, scene: SE.sel.scene })); fillShotForm(); }
    catch (e) { toast(e.message, "error"); }
  });
  $("#se-redraw").addEventListener("click", async () => {
    try {
      await queueAction("redraw", SE.data.review.id, true);
      toast("Sent: the changed pictures are drawn again, then Studio shows you the storyboard again.", "ok", 8000);
      closeShotEditor();
    } catch (e) { toast(e.message, "error", 8000); }
  });
  $("#se-apply").addEventListener("click", async () => {
    if (SE.data.review) {
      try {
        await queueAction("approve", SE.data.review.id, true);
        toast("Approved: the video is on its way to be animated.", "ok", 7000);
        closeShotEditor();
      } catch (e) { toast(e.message, "error", 8000); }
      return;
    }
    try {
      const r = await api("/api/shots/apply", { project_id: SE.project });
      if (r.queued) {
        toast("Sent to the cluster queue: only the changed shots are made, then the video is finished here.", "ok", 8000);
        refreshQueue(true);
      } else {
        toast("Finishing the video again on this PC - it takes a few minutes.", "ok", 6000);
      }
      closeShotEditor();
    } catch (e) { toast(e.message, "error", 8000); }
  });
}

// Phone: a QR code for the view-only progress page (phone.py)
async function refreshPhone() {
  let p;
  try { p = await api("/api/phone"); } catch { return; }
  const on = p.enabled && p.running;
  $("#phone-dot").className = `dot ${on ? "on" : ""}`;
  $("#pp-dot").className = `dot ${on ? "on" : p.enabled ? "off" : ""}`;
  $("#pp-on").checked = p.enabled;
  const link = p.remote || p.home || p.tailscale;
  $("#pp-how").textContent = p.remote
    ? "Scan this with your phone's camera. This link works on any network, at home or away."
    : "Scan this with your phone's camera while it's on the same Wi-Fi as this PC.";
  $("#pp-remote").checked = p.remote_on;
  $("#pp-startup").checked = !!p.startup;
  const ri = $("#pp-remote-info");
  const msg = { on: "On: the code above now works from anywhere. Scan it once; the app keeps working when you leave home.",
    starting: "Switching it on...", missing: "Tailscale isn't installed on this PC yet. Install it, sign in, then come back here.",
    signed_out: p.remote_detail, setup: p.remote_detail, error: p.remote_detail }[p.remote_state] || "";
  ri.hidden = !p.remote_on || !msg;
  ri.textContent = msg;
  if (p.remote_on && p.remote_setup) {
    const a = document.createElement("a");
    a.href = p.remote_setup; a.target = "_blank"; a.rel = "noopener";
    a.textContent = p.remote_state === "missing" ? " Get Tailscale" : " Open Tailscale's page to allow it";
    ri.append(a);
  }
  clearTimeout(refreshPhone.timer);
  if (p.remote_on && p.remote_state !== "on" && !$("#phone-pop").hidden) refreshPhone.timer = setTimeout(refreshPhone, 3000);
  $("#pp-qr").innerHTML = on ? p.qr : "";
  $("#pp-qr").hidden = !on || !p.qr;
  for (const svg of document.querySelectorAll(".phone-qr svg")) {   // a long link makes a bigger code: scale it, never crop it
    const w = parseFloat(svg.getAttribute("width")), h = parseFloat(svg.getAttribute("height"));
    if (!svg.getAttribute("viewBox") && w && h) svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
  }
  $("#pp-link").textContent = !p.enabled ? "The phone page is switched off."
    : !on ? "" : link || "This PC isn't on a network, so a phone can't reach it.";
  // The second code only works with Tailscale on the phone too, so it is hidden once "Reach from anywhere" is on
  $("#pp-ts").hidden = !on || !p.tailscale || !p.home || p.remote_on;
  $("#pp-qr-ts").innerHTML = p.qr_tailscale || "";
  $("#pp-link-ts").textContent = p.tailscale || "";
  $("#pp-error").hidden = !p.error || !p.enabled;
  $("#pp-error").textContent = p.error || "";
  $("#pp-new").disabled = !on;
}

function initPhonePop() {
  const pill = $("#phone-pill"), pop = $("#phone-pop");
  const toggle = (open) => {
    pop.hidden = !open;
    pill.setAttribute("aria-expanded", open);
    if (open) { $("#comfy-pop").hidden = true; refreshPhone(); }
  };
  pill.addEventListener("click", (e) => { e.stopPropagation(); toggle(pop.hidden); });
  document.addEventListener("click", (e) => { if (!pop.hidden && !e.target.closest("#phone-wrap")) toggle(false); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !pop.hidden) toggle(false); });
  $("#pp-on").addEventListener("change", (e) =>
    api("/api/phone", { action: e.target.checked ? "on" : "off" }).then(refreshPhone).catch((err) => toast(err.message, "error")));
  $("#pp-startup").addEventListener("change", (e) =>
    api("/api/phone", { action: e.target.checked ? "startup_on" : "startup_off" }).then(refreshPhone)
      .catch((err) => { toast(err.message, "error"); refreshPhone(); }));
  $("#pp-remote").addEventListener("change", (e) =>
    api("/api/phone", { action: e.target.checked ? "remote_on" : "remote_off" }).then(refreshPhone).catch((err) => toast(err.message, "error")));
  $("#pp-new").addEventListener("click", async () => {
    try { await api("/api/phone", { action: "new_key" }); toast("New phone link made. Scan the new code.", "ok", 5000); }
    catch (err) { toast(err.message, "error"); }
    refreshPhone();
  });
  refreshPhone();
}

function initComfyPop() {
  const pill = $("#comfy-pill"), pop = $("#comfy-pop");
  const toggle = (open) => {
    pop.hidden = !open;
    pill.setAttribute("aria-expanded", open);
    if (open) refreshComfy();
  };
  pill.addEventListener("click", (e) => { e.stopPropagation(); toggle(pop.hidden); });
  document.addEventListener("click", (e) => { if (!pop.hidden && !e.target.closest(".comfy-wrap")) toggle(false); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !pop.hidden) toggle(false); });
  $("#cp-folder").addEventListener("input", (e) => (e.target.dataset.touched = "1"));
  $("#cp-start").addEventListener("click", async () => {
    const folder = $("#cp-folder").value.trim();
    const body = folder && folder !== (COMFY.data && COMFY.data.folder) ? { folder } : {};
    try {
      await api("/api/comfyui/start", body);
      delete $("#cp-folder").dataset.touched;
      toast("Starting ComfyUI - it takes about a minute.", "info");
    } catch (e) { toast(e.message, "error", 8000); }
    refreshComfy();
  });
  $("#cp-stop").addEventListener("click", async () => {
    try { await api("/api/comfyui/stop", {}); toast("ComfyUI stopped.", "ok", 3000); }
    catch (e) { toast(e.message, "error", 8000); }
    refreshComfy();
  });
  $("#cp-auto").addEventListener("change", (e) =>
    api("/api/comfyui/settings", { autostart: e.target.checked }).then(refreshComfy).catch((err) => toast(err.message, "error")));
  $("#cp-stopclose").addEventListener("change", (e) =>
    api("/api/comfyui/settings", { stop_on_close: e.target.checked }).then(refreshComfy).catch((err) => toast(err.message, "error")));
}

// ======================================================== VIDEO GENERATOR ==

const GEN = { uploadId: null, projectId: null, analysis: null, jobId: null, comfyOnline: false, visuals: "ai" };

function genResetUI() {
  Object.assign(GEN, { uploadId: null, projectId: null, analysis: null, savedStyle: null });
  setTimeout(refreshMusicPlan, 0);
  $("#gen-style-note").innerHTML = "";
  if ($("#gen-running").dataset.status !== "running") hideScene();
  $("#gen-start-confirm h3").textContent = "Start the video generation?";
  setTimeout(loadUnfinished, 0);
  $("#gen-drop").hidden = false;
  $("#gen-file").hidden = true;
  $("#gen-check").hidden = true;
  $("#gen-ready").hidden = true;
  $("#gen-reset").hidden = true;
  setUploadProgress($("#gen-drop"), null);
  setTiles(null);
}

function setTiles(p) {
  $("#tile-scenes").textContent = p ? p.scene_count : "–";
  $("#tile-length").textContent = p ? `${p.est_minutes} min` : "–";
  const voice = INFO && INFO.voices.find((v) => v.id === $("#gen-voice").value);
  $("#tile-voice").textContent = p && voice ? voice.label.split(" ")[0] : "–";
  $("#tile-visuals").textContent = !p ? "–" : GEN.visuals === "ai" && GEN.style
    ? styleInfo(GEN.style).label : { ai: "AI", server: "Server", stock: "Stock", test: "Test" }[GEN.visuals];
}

async function onScript(file) {
  if (!INFO.script_exts.includes(extOf(file.name))) {
    return toast(`${file.name} isn't a script file. Use ${INFO.script_exts.join(", ")}.`, "error");
  }
  const zone = $("#gen-drop");
  try {
    setUploadProgress(zone, 0);
    const up = await uploadFile("script", file, (f) => setUploadProgress(zone, f));
    GEN.uploadId = up.upload_id;
    const a = await api("/api/script/check", { upload_id: up.upload_id });
    GEN.analysis = a;
    zone.hidden = true;
    $("#gen-unfinished").hidden = true;
    $("#gen-file").hidden = false;
    $("#gen-reset").hidden = false;
    $("#gen-file-name").textContent = a.name;
    $("#gen-file-facts").textContent =
      `${a.word_count.toLocaleString()} words in the file · ` +
      (a.kind === "documentary" ? "documentary script" : "plain script");
    renderCheck(a);
  } catch (e) {
    toast(e.message, "error");
  } finally {
    setUploadProgress(zone, null);
  }
}

function renderCheck(a) {
  const card = $("#gen-check");
  const badge = $("#gen-check-badge");
  const issues = $("#gen-issues");
  const notes = $("#gen-notes");
  issues.innerHTML = "";
  notes.innerHTML = "";
  a.issues.forEach((t) => { const li = document.createElement("li"); li.textContent = t; issues.appendChild(li); });
  if (a.notes) { const li = document.createElement("li"); li.textContent = a.notes; notes.appendChild(li); }
  $("#gen-format-confirm").hidden = true;
  $("#gen-asis-confirm").hidden = true;
  $("#gen-ready").hidden = true;

  if (!a.can_format) {
    badge.className = "status-badge bad";
    badge.innerHTML = `<svg><use href="#i-xcircle"/></svg>`;
    $("#gen-check-title").textContent = "This script can't be used yet";
    $("#gen-check-sub").textContent = "Fix the file and import it again.";
  } else if (a.needs_format) {
    badge.className = "status-badge warn";
    badge.innerHTML = `<svg><use href="#i-alert"/></svg>`;
    $("#gen-check-title").textContent = "Your script needs formatting";
    $("#gen-check-sub").textContent =
      `${a.issues.length} thing${a.issues.length === 1 ? "" : "s"} to fix before it can be narrated`;
    $("#gen-format-confirm").hidden = false;
  } else {
    badge.className = "status-badge ok";
    badge.innerHTML = `<svg><use href="#i-check"/></svg>`;
    $("#gen-check-title").textContent = "Your script looks good";
    $("#gen-check-sub").textContent = `${a.scene_count} scenes, ready to go`;
    $("#gen-asis-confirm").hidden = false;
  }
  card.hidden = false;
  card.classList.remove("reveal"); void card.offsetWidth; card.classList.add("reveal");
}

async function prepareScript(format) {
  const btns = [$("#gen-format-yes"), $("#gen-asis-yes")];
  btns.forEach((b) => (b.disabled = true));
  try {
    const p = await api("/api/script/prepare", {
      upload_id: GEN.uploadId, format, lines_per_scene: Number($("#gen-lps").value),
    });
    GEN.projectId = p.project_id;
    renderReady(p, format);
    if (format) toast(`Script formatted into ${p.scene_count} scenes.`, "ok");
  } catch (e) {
    toast(e.message, "error");
  } finally {
    btns.forEach((b) => (b.disabled = false));
  }
}

function renderReady(p, formatted) {
  const continuing = formatted === "continue";
  SRV.pack = null; SRV.ready = null;
  if (GEN.visuals === "server") setTimeout(refreshServer, 0);
  $("#gen-check").hidden = true;
  $("#gen-unfinished").hidden = true;
  $("#gen-ready-title").textContent = continuing
    ? `Continue: ${p.clips_done} of ${p.scene_count} clips made` : `Script ready: ${p.scene_count} scenes`;
  $("#gen-ready-sub").textContent =
    `About ${p.est_minutes} min of narration · ` +
    (continuing ? "picks up where it left off" : formatted ? "formatted by Studio" : "used as it is") +
    (p.has_visual_prompts ? " · visuals from your [VISUAL] directions" : "");
  $("#gen-start-confirm h3").textContent = continuing
    ? "Continue the video generation?" : "Start the video generation?";
  const list = $("#gen-scenes");
  list.innerHTML = "";
  p.preview.forEach((s) => {
    const li = document.createElement("li");
    li.innerHTML = `<div class="n"></div><div><div class="say"></div><div class="draw" hidden><b>Draws</b><span></span></div></div>`;
    $(".n", li).textContent = s.n;
    $(".say", li).textContent = s.text;
    if (s.prompt) { $(".draw", li).hidden = false; $(".draw span", li).textContent = s.prompt; }
    list.appendChild(li);
  });
  if (p.scene_count > p.preview.length) {
    const li = document.createElement("li");
    li.innerHTML = `<div></div><div class="muted small"></div>`;
    li.lastChild.textContent = `…and ${p.scene_count - p.preview.length} more scenes`;
    list.appendChild(li);
  }
  setTiles(p);
  // Continuing keeps the look its clips were made in; new videos use the last pick.
  GEN.savedStyle = continuing ? p.style : null;
  SP.impact = {};   // clip counts may have changed since last time
  setTimeout(refreshMusicPlan, 0);
  const last = recall("studio.style");
  setStyle(continuing ? p.style : (last && INFO.styles.some((s) => s.key === last) ? last : "documentary"),
           { remember: false });
  const card = $("#gen-ready");
  card.hidden = false;
  card.classList.remove("reveal"); void card.offsetWidth; card.classList.add("reveal");
  card.scrollIntoView({ behavior: "smooth", block: "nearest" });
  updateStartState();
}

async function loadUnfinished() {
  let data;
  try { data = await api("/api/projects"); } catch { return; }
  const card = $("#gen-unfinished");
  const list = $("#gen-unfinished-list");
  const items = data.projects.filter((p) => !p.running);
  list.innerHTML = "";
  items.forEach((p) => {
    const li = document.createElement("li");
    li.innerHTML = `<div class="u-meta"><div class="u-name"></div><div class="u-facts"></div>
      <div class="u-bar"><i></i></div></div><button class="btn primary">Continue</button>`;
    $(".u-name", li).textContent = p.name;
    const started = new Date(p.created * 1000).toLocaleDateString([], { day: "numeric", month: "short" });
    $(".u-facts", li).textContent = `${p.clips_done} of ${p.scene_count} clips made · started ${started}`;
    $(".u-bar i", li).style.width = `${Math.round((p.clips_done / p.scene_count) * 100)}%`;
    $("button", li).addEventListener("click", () => continueProject(p.project_id));
    list.appendChild(li);
  });
  const scriptLoaded = $("#gen-drop").hidden;   // a script is on screen already
  const running = $("#gen-running").dataset.status === "running";
  card.hidden = !items.length || scriptLoaded || running;
}

async function continueProject(projectId) {
  try {
    const p = await api("/api/projects/open", { project_id: projectId });
    Object.assign(GEN, { uploadId: null, projectId: p.project_id, analysis: null });
    $("#gen-drop").hidden = true;
    $("#gen-file").hidden = false;
    $("#gen-reset").hidden = false;
    $("#gen-file-name").textContent = p.name;
    $("#gen-file-facts").textContent = `Unfinished video · ${p.clips_done} of ${p.scene_count} clips already made`;
    renderReady(p, "continue");
  } catch (e) {
    toast(e.message, "error");
  }
}

function setVisuals(v) {
  GEN.visuals = v;
  $$("#gen-visuals button").forEach((b) => {
    b.classList.toggle("on", b.dataset.v === v);
    b.setAttribute("aria-checked", b.dataset.v === v);
  });
  const aiLike = v === "ai" || v === "server";
  $("#gen-workflow-field").hidden = !aiLike;
  $("#gen-style-field").hidden = !aiLike;
  $("#gen-cliplen-wrap").hidden = !aiLike;
  $("#gen-upscale-group").hidden = !aiLike;
  $("#gen-server-field").hidden = v !== "server";
  $("#gen-key-field").hidden = v === "test" || v === "server";
  if (v === "server") { refreshServer(); if (typeof applyClusterQuality === "function" && QL) applyClusterQuality(); }
  $("#gen-key-opt").textContent = v === "stock" && !INFO.pexels_key_set ? "(needed)" : "(optional)";
  const notes = {
    ai: "Wan makes a clip for every scene through ComfyUI. Allow a few minutes per scene (Wan 2.2 14B: longer).",
    stock: "Quick draft: matching stock video clips from Pexels (a photo with a slow zoom where no clip fits), never the same clip twice. Done in minutes on this PC - handy for checking a script before the long cluster run. Needs a free Pexels key.",
    test: "Coloured placeholder backgrounds. A quick check of the voice and timing.",
    server: "The AI clips are made on your GPU server (PuTTY + WinSCP); this PC adds the voice and puts the video together.",
  };
  $("#gen-start-note").textContent = notes[v];
  if (GEN.projectId) $("#tile-visuals").textContent =
    v === "ai" && GEN.style ? styleInfo(GEN.style).label : { ai: "AI", server: "Server", stock: "Stock", test: "Test" }[v];
  updateStartState();
}

function updateStartState() {
  const start = $("#gen-start");
  if (!start || !INFO) return;
  let reason = "";
  if (GEN.visuals === "server" && QL.quality === "best") {
    if (!(CL.state && CL.state.connected)) reason = "Connect Studio to the cluster first (Connect this PC, then Test).";
  } else if (GEN.visuals === "server") {
    const r = SRV.ready;
    if (!(CL.state && CL.state.connected) && (!r || !r.ready))
      reason = "Connect Studio to the cluster first (Connect this PC, then Test).";
  }
  if (GEN.visuals === "ai") {
    if (!INFO.workflows.length) reason = "Export your Wan workflow from ComfyUI (Workflow › Export (API)) into the ai_video_pipeline folder, then refresh this page.";
    else if (!GEN.comfyOnline) reason = COMFY.state === "starting"
      ? "ComfyUI is starting - this takes about a minute."
      : "ComfyUI isn't running. Click the ComfyUI pill at the top right to start it.";
  }
  const running = GEN.jobId && $("#gen-running").dataset.status === "running";
  if (running) reason = "A video is already being generated.";
  start.disabled = !!reason;
  start.title = reason || (GEN.visuals === "server" && CL.state && CL.state.connected
    ? "Add this video to the cluster queue" : "Start generation");
  $("#gen-workflow-hint").textContent = GEN.visuals === "ai" ? reason : "";
}

async function startGeneration() {
  $("#gen-start").disabled = true;
  try {
    const r = await api("/api/generate", {
      project_id: GEN.projectId,
      voice: $("#gen-voice").value,
      visuals: GEN.visuals,
      workflow: $("#gen-workflow").value,
      style: GEN.style,
      clip_frames: Number($("#gen-cliplen .on").dataset.f),
      smooth: $("#gen-smooth").checked,
      crossfade: $("#gen-crossfade").checked,
      upscale: GEN.visuals === "ai" || (GEN.visuals === "server" && QL.quality === "best")
        ? $("#gen-upscale .on").dataset.u : "off",
      quality: GEN.visuals === "server" ? QL.quality : "standard",
      speed: QL.speed,
      sfx_level: GEN.visuals === "server" && QL.quality === "best" ? QL.sfx : "off",
      grade: $("#gen-grade").value || "none",
      grain: $("#gen-grain").checked ? 6 : 0,
      resolution: $("#gen-res .on").dataset.r,
      music_mode: MUSIC.mode,
      music_track: MUSIC.mode === "one" ? $("#gen-music-track").value : null,
      captions: $("#gen-captions").checked || $("#gen-capanim").checked,
      caption_style: $("#gen-capanim").checked ? "animated" : "plain",
      subtitles: $("#gen-subtitles").checked,
      mix: GEN.visuals === "server" && QL.quality === "best" && $("#cl-mix").checked,
      presenter: GEN.visuals === "server" && QL.quality === "best" ? $("#cl-presenter").value : "off",
      presenter_look: $("#cl-presenter-look").value,
      gpus: Number($("#cl-gpus").value) || 1,
      takes: Number($("#cl-takes").value) || 1,
      storyboard: $("#cl-storyboard").checked,
      steady: $("#cl-steady").checked,
      pexels_key: $("#gen-key").value.trim(),
    });
    if (r.queued) {
      toast(`Added to the cluster queue: ${r.queued.title}. Load another script to add more.`, "ok", 7000);
      refreshQueue(true);
      updateStartState();
      return;
    }
    toast("Video generation started.", "ok");
    followGeneration(r.job_id);
  } catch (e) {
    toast(e.message, "error", 8000);
    updateStartState();
  }
}

// ------------------------------------------------------------ style picker --

const SECONDS_PER_CLIP = 240;               // matches app.py's estimate
const PREVIEWS = {};                        // "project|style" -> preview image url
const SP = { key: null, busy: false, impact: {} };

function styleInfo(key) {
  return (INFO.styles || []).find((s) => s.key === key) || INFO.styles[0];
}

function swatchCss(colors) {
  return `linear-gradient(135deg, ${colors[0]}, ${colors[1]} 55%, ${colors[2]})`;
}

function styleBlurb(s) {
  return s.prompt || "The look written into your script's visual directions";
}

function alertHtml(cls, icon, text) {
  const d = document.createElement("div");
  d.className = `alert ${cls}`;
  d.innerHTML = `<svg><use href="#${icon}"/></svg><div></div>`;
  d.lastChild.textContent = text;
  return d;
}

/** How many already-made clips a run in `key` keeps (cached per project+style). */
async function styleImpact(key) {
  if (!GEN.projectId) return null;
  const k = `${GEN.projectId}|${key}`;
  if (!SP.impact[k]) {
    try { SP.impact[k] = await api("/api/style/impact", { project_id: GEN.projectId, style: key }); }
    catch { return null; }
  }
  return SP.impact[k];
}

function impactText(im) {
  const lost = im.made - im.kept;
  const hours = (lost * SECONDS_PER_CLIP) / 3600;
  const extra = hours >= 1 ? `about ${hours.toFixed(1)} h` : `about ${Math.max(1, Math.round(hours * 60))} min`;
  const keep = GEN.savedStyle ? ` Choose ${styleInfo(GEN.savedStyle).label} to keep them.` : "";
  return `${lost} clip${lost === 1 ? "" : "s"} already made will be remade in this style (${extra} extra).${keep}`;
}

async function setStyle(key, { remember = true } = {}) {
  const s = styleInfo(key);
  GEN.style = s.key;
  if (remember) store("studio.style", s.key);
  $("#gen-style-swatch").style.background = swatchCss(s.colors);
  $("#gen-style-name").textContent = s.label;
  $("#gen-style-desc").textContent = styleBlurb(s);
  if (GEN.projectId && GEN.visuals === "ai") $("#tile-visuals").textContent = s.label;
  const note = $("#gen-style-note");
  note.innerHTML = "";
  const im = await styleImpact(s.key);
  if (GEN.style !== s.key || !im || !im.made) return;   // changed meanwhile, or nothing made yet
  note.appendChild(im.kept < im.made
    ? alertHtml("warn", "i-alert", impactText(im))
    : alertHtml("ok", "i-check", `Keeps the ${im.kept} clip${im.kept === 1 ? "" : "s"} already made.`));
}

function buildStyleTiles() {
  const root = $("#style-groups");
  if (root.childElementCount) return;
  const groupClass = { Drawing: "g-drawing", Illustration: "g-illustration", Painting: "g-painting", "3D & realistic": "g-3d" };
  const groups = [];
  INFO.styles.forEach((s) => {
    let g = groups.find((x) => x.name === s.group);
    if (!g) groups.push((g = { name: s.group, items: [] }));
    g.items.push(s);
  });
  groups.forEach((g) => {
    const sec = document.createElement("section");
    sec.className = "style-group";
    sec.innerHTML = `<h3></h3><div class="style-tiles"></div>`;
    $("h3", sec).textContent = g.name;
    g.items.forEach((s) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = `style-tile ${groupClass[s.group] || ""}`;
      b.dataset.key = s.key;
      b.innerHTML = `<div class="tile-swatch"></div><span></span>`;
      $(".tile-swatch", b).style.background = swatchCss(s.colors);
      $("span", b).textContent = s.label;
      b.title = styleBlurb(s);
      b.addEventListener("click", () => selectStyleTile(s.key));
      $(".style-tiles", sec).appendChild(b);
    });
    root.appendChild(sec);
  });
}

function showPreviewImage(url) {
  $("#sp-img").hidden = !url;
  $("#sp-empty").hidden = !!url;
  if (url) $("#sp-img").src = url;
  $("#sp-preview").textContent = url ? "Try another take" : "Preview on scene 1";
}

async function selectStyleTile(key) {
  SP.key = key;
  const s = styleInfo(key);
  $$("#style-groups .style-tile").forEach((b) => {
    b.classList.toggle("on", b.dataset.key === key);
    b.setAttribute("aria-pressed", b.dataset.key === key);
  });
  $("#sp-name").textContent = s.label;
  $("#sp-prompt").textContent = styleBlurb(s);
  $("#sp-img").alt = `Scene 1 in the ${s.label} style`;
  showPreviewImage(PREVIEWS[`${GEN.projectId}|${key}`]);
  $("#sp-use").textContent = key === GEN.style ? "Keep this style" : `Use ${s.label}`;
  const box = $("#sp-impact");
  box.innerHTML = "";
  const im = await styleImpact(key);
  if (SP.key !== key || !im || !im.made) return;
  if (im.kept < im.made) box.appendChild(alertHtml("warn", "i-alert", impactText(im)));
  else box.appendChild(alertHtml("ok", "i-check", `Keeps the ${im.kept} clip${im.kept === 1 ? "" : "s"} already made.`));
}

function openStylePicker() {
  buildStyleTiles();
  $$("#style-groups .style-tile").forEach((b) =>
    b.classList.toggle("current", !!GEN.savedStyle && b.dataset.key === GEN.savedStyle));
  $("#style-modal").hidden = false;
  document.body.classList.add("modal-open");
  selectStyleTile(GEN.style);
  const on = $("#style-groups .style-tile.on");
  if (on) { on.scrollIntoView({ block: "nearest" }); on.focus({ preventScroll: true }); }
}

function closeStylePicker() {
  $("#style-modal").hidden = true;
  document.body.classList.remove("modal-open");
  $("#gen-style-btn").focus({ preventScroll: true });
}

async function previewStyle() {
  if (SP.busy) return;
  if (!GEN.projectId) return toast("Import a script first, then preview styles on its first scene.", "error");
  const key = SP.key;
  const fresh = !!PREVIEWS[`${GEN.projectId}|${key}`];
  SP.busy = true;
  $("#sp-preview").disabled = true;
  $("#sp-busy").hidden = false;
  $("#sp-busy-text").textContent = "Asking ComfyUI…";
  try {
    const r = await api("/api/style/preview", {
      project_id: GEN.projectId, style: key, workflow: $("#gen-workflow").value, scene: 0, fresh,
    });
    const job = await pollJob(r.job_id, (j) => {
      if (j.status === "running") $("#sp-busy-text").textContent = j.detail || "Drawing scene 1…";
    }, 1000);
    if (job.status !== "done") throw new Error(job.error || "The preview didn't finish.");
    const url = `${job.result.image_url}${job.result.image_url.includes("?") ? "&" : "?"}t=${Date.now()}`;
    PREVIEWS[`${GEN.projectId}|${key}`] = url;
    if (SP.key === key) showPreviewImage(url);
    else toast(`${styleInfo(key).label} preview is ready. Click that style to see it.`, "ok");
  } catch (e) {
    toast(e.message, "error", 8000);
  } finally {
    SP.busy = false;
    $("#sp-preview").disabled = false;
    $("#sp-busy").hidden = true;
  }
}

function initStylePicker() {
  $("#gen-style-btn").addEventListener("click", openStylePicker);
  $("#style-close").addEventListener("click", closeStylePicker);
  $("#style-modal").addEventListener("click", (e) => { if (e.target.id === "style-modal") closeStylePicker(); });
  $("#sp-preview").addEventListener("click", previewStyle);
  $("#sp-use").addEventListener("click", () => {
    setStyle(SP.key);
    closeStylePicker();
    toast(`Style set to ${styleInfo(SP.key).label}.`, "ok", 3000);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("#style-modal").hidden) closeStylePicker();
  });
  const saved = recall("studio.style");
  setStyle(saved && INFO.styles.some((s) => s.key === saved) ? saved : "documentary", { remember: false });
}

// ----------------------------------------------------------------- motion --

function setClipLength(f) {
  $$("#gen-cliplen button").forEach((b) => {
    b.classList.toggle("on", b.dataset.f === String(f));
    b.setAttribute("aria-checked", b.dataset.f === String(f));
  });
  $("#gen-cliplen-hint").textContent = {
    33: "Fastest. Each clip is about 2 seconds, so long scenes repeat more.",
    49: "A good balance: about 1.5x the time per clip of 2 s clips.",
    81: "Smoothest scenes, least repetition. About twice the time per clip.",
  }[f];
  store("studio.clipFrames", String(f));
}

function initMotion() {
  const saved = recall("studio.clipFrames");
  setClipLength(["33", "49", "81"].includes(saved) ? saved : "49");
  $$("#gen-cliplen button").forEach((b) => b.addEventListener("click", () => setClipLength(b.dataset.f)));
  ["smooth", "crossfade"].forEach((k) => {
    const el = $(`#gen-${k}`);
    const v = recall(`studio.${k}`);
    if (v !== null) el.checked = v === "1";
    el.addEventListener("change", () => store(`studio.${k}`, el.checked ? "1" : "0"));
  });
}

// ---------------------------------------------------------------- GPU server --

const QL = { quality: "best", speed: "full", sfx: "medium" };
const QL_HINT = {
  best: "Best: Qwen3.5 turns each scene into 1-3 shot descriptions, Qwen-Image draws a still for each, "
      + "Wan 2.2 image-to-video animates it (5 s, 720p), then the upscale above runs on the cluster (SeedVR2 7B for Best) "
      + "and Stable Audio adds an ambience track. The workflow and clip length settings aren't used.",
  standard: "Standard: your chosen ComfyUI workflow, one clip per scene, as before.",
};

function applyClusterQuality() {
  const best = QL.quality === "best";
  pickSeg("#cl-quality", "q", QL.quality);
  pickSeg("#cl-speed", "s", QL.speed);
  pickSeg("#cl-sfx", "x", QL.sfx);
  $("#cl-speed-group").hidden = !best;
  $("#cl-sfx-group").hidden = !best;
  $("#cl-mix-row").hidden = !best;
  $("#cl-presenter-row").hidden = !best;
  $("#cl-story-row").hidden = !best;
  $("#cl-takes-row").hidden = !best;
  $("#cl-steady-row").hidden = !best;
  $("#cl-presenter-look-f").hidden = $("#cl-presenter").value === "off";
  $("#cl-mix-hint").textContent = "The planner uses animated diagrams for how-it-works moments"
    + (INFO.pexels_key_set ? ", and stock footage for everyday things"
      : " (and stock footage too, once a Pexels key is entered under Stock photos)")
    + ". Those shots are made on this PC, which saves GPU time.";
  $("#cl-quality-hint").textContent = QL_HINT[QL.quality] +
    (best && QL.speed === "fast" ? " Faster uses 4-step Lightning versions: about 5x quicker, a bit less detail." : "");
  if (GEN.visuals === "server") {
    $("#gen-workflow-field").hidden = best;
    $("#gen-cliplen-wrap").hidden = best;
  }
  updateStartState();
}

function initClusterQuality() {
  const q = recall("studio.clQuality"), sp = recall("studio.clSpeed"), sx = recall("studio.clSfx");
  if (["best", "standard"].includes(q)) QL.quality = q;
  if (["full", "fast"].includes(sp)) QL.speed = sp;
  if (["off", "low", "medium", "high"].includes(sx)) QL.sfx = sx;
  $$("#cl-quality button").forEach((b) => b.addEventListener("click", () => {
    QL.quality = b.dataset.q; store("studio.clQuality", QL.quality); applyClusterQuality(); }));
  $$("#cl-speed button").forEach((b) => b.addEventListener("click", () => {
    QL.speed = b.dataset.s; store("studio.clSpeed", QL.speed); applyClusterQuality(); }));
  $$("#cl-sfx button").forEach((b) => b.addEventListener("click", () => {
    QL.sfx = b.dataset.x; store("studio.clSfx", QL.sfx); applyClusterQuality(); }));
  const mix = $("#cl-mix");
  mix.checked = recall("studio.clMix") !== "0";
  mix.addEventListener("change", () => store("studio.clMix", mix.checked ? "1" : "0"));
  const pres = $("#cl-presenter"), look = $("#cl-presenter-look");
  if (["off", "intro", "both"].includes(recall("studio.clPresenter"))) pres.value = recall("studio.clPresenter");
  look.value = recall("studio.clPresenterLook") || "";
  pres.addEventListener("change", () => { store("studio.clPresenter", pres.value); applyClusterQuality(); });
  look.addEventListener("change", () => store("studio.clPresenterLook", look.value));
  const gpus = $("#cl-gpus");                   // how many GPUs share one video (1-10), remembered
  if (/^([1-9]|10)$/.test(recall("studio.clGpus") || "")) gpus.value = recall("studio.clGpus");
  gpus.addEventListener("change", () => store("studio.clGpus", gpus.value));
  $("#cl-partition").addEventListener("change", () => renderNodes());
  const story = $("#cl-storyboard"), takes = $("#cl-takes");     // storyboard first / takes per shot, remembered
  story.checked = recall("studio.clStoryboard") === "1";
  story.addEventListener("change", () => store("studio.clStoryboard", story.checked ? "1" : "0"));
  const steady = $("#cl-steady");                                 // steady shots: on unless you switched it off
  steady.checked = recall("studio.clSteady") !== "0";
  steady.addEventListener("change", () => store("studio.clSteady", steady.checked ? "1" : "0"));
  if (["1", "2", "3"].includes(recall("studio.clTakes"))) takes.value = recall("studio.clTakes");
  takes.addEventListener("change", () => store("studio.clTakes", takes.value));
  applyClusterQuality();
}

function initFinish() {
  const grade = $("#gen-grade");
  fillSelect(grade, (INFO.presets || []).map((p) => ({ value: p.key, label: p.key === "none" ? "None" : p.label })));
  const g = recall("studio.grade");
  grade.value = (INFO.presets || []).some((p) => p.key === g) ? g : "none";
  grade.addEventListener("change", () => store("studio.grade", grade.value));
  const grain = $("#gen-grain");
  grain.checked = recall("studio.grain") === "1";
  grain.addEventListener("change", () => store("studio.grain", grain.checked ? "1" : "0"));
  const anim = $("#gen-capanim");
  anim.checked = recall("studio.capanim") === "1";
  anim.addEventListener("change", () => store("studio.capanim", anim.checked ? "1" : "0"));
  const subs = $("#gen-subtitles");
  subs.checked = recall("studio.subtitles") !== "0";
  subs.addEventListener("change", () => store("studio.subtitles", subs.checked ? "1" : "0"));
}

const CQ = { timer: null, items: [] };
const CQ_LABEL = { new: "Waiting", sending: "Sending", queued: "Queued", running: "On the GPU",
  downloading: "Downloading", waiting: "Next here", finishing: "Finishing", done: "Done",
  failed: "Failed", cancelled: "Cancelled", review: "Your turn" };

function cqRow(it) {
  const li = document.createElement("li");
  const job = it.job_id ? ` · job ${it.job_id}` : "";
  const active = !["done", "failed", "cancelled"].includes(it.state);
  li.innerHTML = `<div class="cq-title"></div><span class="cq-state ${it.state}"></span>
    <div class="cq-detail"></div><div class="cq-actions"></div>
    ${["running", "finishing"].includes(it.state) ? '<div class="cq-bar"><i></i></div>' : ""}`;
  li.querySelector(".cq-title").textContent = it.title;
  li.querySelector(".cq-title").title = `${it.title} · ${it.scenes} scenes · ${it.partition}${job}`;
  li.querySelector(".cq-state").textContent = CQ_LABEL[it.state] || it.state;
  const d = li.querySelector(".cq-detail");
  d.textContent = (it.error && it.state === "failed" ? `${it.detail}: ${it.error}` : it.detail) + (it.state === "queued" ? "" : job && !String(it.detail).includes("Job") ? job : "") + (etaText(it) ? ` · ${etaText(it)}` : "");
  d.classList.toggle("err", it.state === "failed");
  const bar = li.querySelector(".cq-bar i");
  if (bar) bar.style.width = `${Math.round((it.progress || 0) * 100)}%`;
  const acts = li.querySelector(".cq-actions");
  const add = (label, cls, fn) => {
    const b = document.createElement("button");
    b.className = `btn ${cls}`; b.type = "button"; b.textContent = label;
    b.addEventListener("click", fn); acts.appendChild(b);
  };
  if (it.state === "done") add("Open", "ghost", () => queueAction("open", it.id));
  if (it.state === "review") add("Look at the storyboard", "primary", () => openShotEditor(it.project_id, it.title));
  if (it.state === "done" && it.quality === "best") add("Edit shots", "ghost", () => openShotEditor(it.project_id, it.title));
  if (it.state === "done" && it.quality === "best" && !it.steady) add("Make again with steady shots", "ghost", () => {
    if (confirm("Make this video again with steady shots?\n\nThe same pictures are animated again on the cluster with the camera held still (about as long as the first time). The video as it is now is kept as final_video_before_steady.mp4 in the same folder.")) queueAction("steady", it.id);
  });
  if (["failed", "cancelled"].includes(it.state)) add("Try again", "ghost", () => queueAction("retry", it.id));
  if (active) add("Cancel", "link", () => queueAction("cancel", it.id));
  else add("Remove", "link", () => queueAction("remove", it.id));
  return li;
}

const CQ_STEPS = [["Send", ["new", "sending"]], ["Queue", ["queued"]], ["GPU", ["running"]],
  ["Download", ["downloading"]], ["Finish", ["waiting", "finishing"]]];

// "about 1 h 20 min left · ready around 14:35" for a video running on the cluster (it.eta: when, in seconds)
function etaText(it) {
  if (it.state !== "running" || !it.eta) return "";
  const left = Math.max(0, it.eta - Date.now() / 1000), m = Math.round(left / 60);
  const span = m < 2 ? "a minute or two" : m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")} min`;
  const at = new Date(it.eta * 1000);
  const day = at.toDateString() === new Date().toDateString() ? "" : at.toLocaleDateString([], { weekday: "short" }) + " ";
  return `about ${span} left · ${it.stage === "storyboard" ? "storyboard" : "ready"} around ${day}${at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
}

function ago(t) {
  if (!t) return "";
  const m = Math.max(0, Math.round((Date.now() / 1000 - t) / 60));
  return m < 1 ? "just now" : m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
}

function cqLead(it) {
  const box = $("#cq-lead");
  if (!it) { box.hidden = true; box.innerHTML = ""; return; }
  const wasOpen = box.querySelector("details")?.open;
  // "Storyboard first" videos have one more step: you looking at the pictures
  const steps = it.stage === "storyboard" || it.rounds
    ? [...CQ_STEPS.slice(0, 3), ["Storyboard", ["review"]], ...CQ_STEPS.slice(3)] : CQ_STEPS;
  const idx = steps.findIndex(([, st]) => st.includes(it.state));
  const finished = ["done"].includes(it.state);
  const pct = Math.round((it.progress || 0) * 100);
  const phaseStart = { sending: it.started, queued: it.submitted, running: it.running_since }[it.state];
  const lines = (it.state === "running" || it.state === "queued") && it.cluster_tail?.length ? it.cluster_tail : (it.log || []);
  box.hidden = false;
  box.innerHTML = `<div class="l-head"><div class="l-title"></div><span class="cq-state ${it.state}"></span></div>
    <ol class="cq-steps">${steps.map(([name], k) =>
      `<li class="${finished || k < idx ? "done" : k === idx ? "active" : ""}">${name}</li>`).join("")}</ol>
    <div class="cq-big"><div class="cq-bar"><i style="width:${pct}%"></i></div><div class="cq-pct">${pct}%</div></div>
    <div class="l-detail"></div><div class="l-meta"></div>
    <details><summary>Live log</summary><pre></pre></details>
    <div class="l-actions"></div>`;
  box.querySelector(".l-title").textContent = it.title;
  box.querySelector(".cq-state").textContent = CQ_LABEL[it.state] || it.state;
  box.querySelector(".l-detail").textContent = it.state === "failed" && it.error ? `${it.detail}: ${it.error}` : it.detail;
  const meta = [etaText(it), it.job_id ? `Slurm job ${it.job_id}${it.gpus > 1 ? ` + ${it.gpus - 1} more` : ""}` : "",
    it.gpus > 1 ? `${it.partition}, ${it.gpus} GPUs` : it.partition, it.takes > 1 ? `${it.takes} takes per shot` : "", it.steady ? "steady shots" : "",
    `${it.scenes} scene${it.scenes === 1 ? "" : "s"}${it.shots ? `, ${it.shots} shots` : ""}`,
    phaseStart ? `this step: ${ago(phaseStart)}` : "", `added ${ago(it.added)} ago`].filter(Boolean);
  box.querySelector(".l-meta").textContent = meta.join(" · ");
  const pre = box.querySelector("pre");
  pre.textContent = lines.length ? lines.slice(-14).join("\n") : "Nothing yet.";
  const det = box.querySelector("details");
  det.open = wasOpen ?? CQ.logOpen ?? false;
  det.addEventListener("toggle", () => { CQ.logOpen = det.open; if (det.open) pre.scrollTop = pre.scrollHeight; });
  if (det.open) pre.scrollTop = pre.scrollHeight;
  const acts = box.querySelector(".l-actions");
  const add = (label, cls, fn) => {
    const b = document.createElement("button");
    b.className = `btn ${cls}`; b.type = "button"; b.textContent = label;
    b.addEventListener("click", fn); acts.appendChild(b);
  };
  if (it.state === "done") add("Open video", "ghost", () => queueAction("open", it.id));
  if (it.state === "review") add("Look at the storyboard", "primary", () => openShotEditor(it.project_id, it.title));
  if (it.state === "done" && it.quality === "best") add("Edit shots", "ghost", () => openShotEditor(it.project_id, it.title));
  if (!["done", "failed", "cancelled"].includes(it.state)) add("Cancel", "link", () => queueAction("cancel", it.id));
}

function renderQueue() {
  const list = $("#cq-list");
  list.innerHTML = "";
  const active = (x) => !["done", "failed", "cancelled"].includes(x.state);
  // Shown in detail: the one you clicked, otherwise the first video in the queue (oldest still going)
  let lead = CQ.items.find((x) => x.id === CQ.focus);
  if (!lead) lead = [...CQ.items].reverse().find(active) || null;
  cqLead(lead);
  CQ.items.forEach((it) => {
    if (lead && it.id === lead.id) return;
    const li = cqRow(it);
    li.addEventListener("click", (e) => {
      if (e.target.closest("button")) return;
      CQ.focus = it.id; renderQueue();
    });
    list.appendChild(li);
  });
  $("#cq-card").hidden = !CQ.items.length;
  $("#cq-clear").hidden = !CQ.items.some((x) => ["done", "failed", "cancelled"].includes(x.state));
}

async function refreshQueue(soon) {
  try {
    const r = await api("/api/cluster/queue");
    const before = Object.fromEntries(CQ.items.map((x) => [x.id, x.state]));
    CQ.items = r.items;
    CQ.items.forEach((x) => {
      if (before[x.id] && before[x.id] !== "done" && x.state === "done") toast(`Video ready: ${x.title}`, "ok", 8000);
      if (before[x.id] && before[x.id] !== "failed" && x.state === "failed") toast(`Cluster video failed: ${x.title}`, "error", 8000);
    });
    renderQueue();
  } catch { /* Studio closing */ }
  clearTimeout(CQ.timer);
  const busy = CQ.items.some((x) => !["done", "failed", "cancelled"].includes(x.state));
  CQ.timer = setTimeout(refreshQueue, soon || busy ? 5000 : 30000);
}

async function queueAction(action, id, strict) {
  if (action === "cancel" && !confirm("Stop this video? If it's on the cluster, its Slurm job is cancelled (scancel).")) return;
  try {
    const r = await api("/api/cluster/queue", { action, id });
    CQ.items = r.items; renderQueue();
  } catch (e) { if (strict) throw e; toast(e.message, "error"); }
}

const CL = { state: null };

function clForm() {
  return { host: $("#cl-host").value.trim(), user: $("#cl-user").value.trim(),
           partition: $("#cl-partition").value };
}

function renderCluster(msg, kind) {
  const st = CL.state || {};
  const dot = $("#cl-dot"), status = $("#cl-status");
  dot.className = "cl-dot" + (st.connected ? " ok" : kind === "bad" ? " bad" : "");
  status.className = "hint" + (st.connected && !msg ? " ok" : "");
  status.textContent = msg || (st.connected ? `Connected to ${st.user}@${st.host}` :
    st.has_key ? "Key made - press Test once you've typed your password in the window."
               : "Not connected yet.");
  $("#cl-help").hidden = !!st.connected;
  updateStartState();
}

// How busy each GPU group is, and how many jobs the cluster lets you run at once there. That limit is
// also the most GPUs you can pick for one video in that group.
function renderNodes() {
  const box = $("#cl-nodes"), gp = $("#cl-gpus"), part = $("#cl-partition").value;
  const all = (CL.nodes && CL.nodes.nodes) || {};
  const shown = [...$("#cl-partition").options].map((o) => o.value).filter((k) => all[k]);
  const cap = Math.max(1, Math.min(CL.nodes?.max_gpus || 10, all[part]?.limit || 10));
  const want = Math.min(cap, Number(recall("studio.clGpus")) || Number(gp.value) || 1);
  if (gp.options.length !== cap) fillSelect(gp, Array.from({ length: cap }, (_, k) => ({ value: String(k + 1), label: String(k + 1) })));
  gp.value = String(want);
  box.hidden = !shown.length || !CL.state?.connected;
  box.innerHTML = "";
  for (const k of shown) {
    const n = all[k], row = document.createElement("div");
    row.className = "cl-node" + (k === part ? " on" : "");
    const mine = n.mine || n.mine_waiting ? ` · yours: ${n.mine} running${n.mine_waiting ? `, ${n.mine_waiting} waiting` : ""}` : "";
    row.textContent = `${k}: ${n.free} free, ${n.busy} in use, ${n.out} out of order` +
      ` · you may run ${n.limit ? n.limit : "any number"} at once${mine}`;
    box.append(row);
  }
  if (shown.length) {
    const foot = document.createElement("div");
    foot.className = "cl-node-foot";
    const left = all[part] && all[part].limit ? Math.max(0, all[part].limit - all[part].mine) : null;
    foot.textContent = (left === null ? "" : `Right now ${left} more job${left === 1 ? "" : "s"} of yours could start on ${part}. `) +
      `Checked ${new Date(CL.nodes.checked * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}. `;
    const again = document.createElement("a");
    again.href = "#"; again.textContent = "Check again";
    again.addEventListener("click", (e) => { e.preventDefault(); loadNodes(true); });
    foot.append(again);
    box.append(foot);
  }
}

async function loadNodes(refresh) {
  if (!CL.state?.connected) { renderNodes(); return; }
  try { CL.nodes = await api("/api/cluster/nodes", { refresh: !!refresh }); } catch { /* keep the last answer */ }
  renderNodes();
}

async function loadCluster() {
  try { CL.state = await api("/api/cluster/state"); } catch { return; }
  const st = CL.state;
  fillSelect($("#cl-partition"), st.partitions.map((p) => ({ value: p.key, label: p.label })));
  $("#cl-host").value = st.host || "";
  $("#cl-user").value = st.user || "";
  $("#cl-partition").value = st.partition || "bigbatch";
  renderCluster();
  loadNodes();
}

async function clusterAction(path, busyText) {
  const btns = [$("#cl-connect"), $("#cl-test")];
  btns.forEach((b) => (b.disabled = true));
  renderCluster(busyText);
  try {
    const r = await api(path, clForm());
    CL.state = r;
    if (r.test) {
      renderCluster(`Connected to ${r.user}@${r.host}` + (r.test.host ? ` (${r.test.host})` : "") +
        (r.test.sbatch ? "" : " - but sbatch wasn't found there"), r.test.sbatch ? "" : "bad");
      toast("The cluster answered. Press go to send your video.", "ok", 5000);
      loadNodes(true);
    } else if (r.opened !== undefined) {
      renderCluster(r.opened ? "Type your password in the window that opened, then press Test." : "");
    } else renderCluster();
  } catch (e) {
    CL.state = Object.assign({}, CL.state, { connected: false });
    renderCluster(e.message, "bad");
  } finally {
    btns.forEach((b) => (b.disabled = false));
  }
}

function initCluster() {
  $("#cl-connect").addEventListener("click", () => clusterAction("/api/cluster/connect", "Opening the connect window..."));
  $("#cl-test").addEventListener("click", () => clusterAction("/api/cluster/test", "Asking the cluster..."));
  ["#cl-host", "#cl-user", "#cl-partition"].forEach((sel) => $(sel).addEventListener("change", () =>
    api("/api/cluster/save", clForm()).then((r) => { CL.state = r; renderCluster(); renderNodes(); })
      .catch((e) => renderCluster(e.message, "bad"))));
  loadCluster();
  setInterval(() => { if (GEN.visuals === "server" && !document.hidden) loadNodes(); }, 120000);
}

const SRV = { pack: null, ready: null };

function serverCommands(folder) {
  return `unzip ${folder}.zip\ncd ${folder}\nbash download_models.sh\nbash run_server.sh`;
}

function renderServer() {
  const p = SRV.pack, r = SRV.ready;
  $("#srv-show").hidden = !p;
  if (p) {
    const up = { off: "no upscale", fast: "fast upscale", best: "best upscale" }[p.upscale];
    $("#srv-pack-note").textContent = `Made ${p.made}: ${p.scenes} scenes · ${WORKFLOW_LABELS[p.workflow] || p.workflow}`
      + ` · ${styleInfo(p.style).label} · ${p.clip_frames === 33 ? 2 : p.clip_frames === 49 ? 3 : 5} s clips · ${up}`
      + `${p.smooth ? " + smooth motion" : ""}. Saved as ${p.folder}.zip in this project's server folder.`;
    $("#srv-cmds").textContent = serverCommands(p.folder);
  }
  const note = $("#srv-import-note");
  if (r && r.ready) {
    note.textContent = `${r.ready} of ${r.scenes} scene clips are here` +
      (r.ready < r.scenes ? " - scenes without one get a plain background." : ". Ready to finish.");
    note.classList.add("ok");
  } else {
    note.textContent = "Pick studio_results.zip.";
    note.classList.remove("ok");
  }
  updateStartState();
}

async function refreshServer() {
  if (!GEN.projectId) return;
  try {
    const s = await api("/api/server/status", { project_id: GEN.projectId });
    SRV.pack = s.pack; SRV.ready = s.ready;
  } catch { SRV.pack = null; SRV.ready = null; }
  renderServer();
}

async function makeServerJob() {
  const btn = $("#srv-make");
  btn.disabled = true;
  try {
    const r = await api("/api/server/pack", {
      project_id: GEN.projectId, workflow: $("#gen-workflow").value, style: GEN.style,
      clip_frames: Number($("#gen-cliplen .on").dataset.f), upscale: $("#gen-upscale .on").dataset.u,
      smooth: $("#gen-smooth").checked,
    });
    SRV.pack = r; SRV.ready = r.ready;
    renderServer();
    toast(`Server job made: ${r.folder}.zip (${r.scenes} scenes). Its folder is open.`, "ok", 6000);
  } catch (e) {
    toast(e.message, "error", 8000);
  } finally {
    btn.disabled = false;
  }
}

async function importServerResults(file) {
  const note = $("#srv-import-note");
  note.classList.remove("ok");
  try {
    const up = await uploadFile("results", file, (f) => (note.textContent = `Reading ${Math.round(f * 100)}%`));
    note.textContent = "Putting the clips in place...";
    const r = await api("/api/server/import", { project_id: GEN.projectId, upload_id: up.upload_id });
    SRV.ready = { scenes: r.scenes, ready: r.ready };
    renderServer();
    let msg = `Imported ${r.imported} clip(s).`;
    if (r.missing.length) msg += ` Missing: scene ${r.missing.join(", ")}.`;
    if (r.note) msg += " " + r.note;
    toast(msg, r.missing.length ? "info" : "ok", 7000);
  } catch (e) {
    note.textContent = "Pick studio_results.zip.";
    toast(e.message, "error", 8000);
  }
}

function initServer() {
  $("#srv-make").addEventListener("click", makeServerJob);
  $("#srv-show").addEventListener("click", () =>
    api("/api/server/show", { project_id: GEN.projectId }).catch((e) => toast(e.message, "error")));
  $("#srv-copy").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("#srv-cmds").textContent); toast("Commands copied.", "ok", 2500); }
    catch { toast("Couldn't copy - select the commands and press Ctrl+C.", "error"); }
  });
  $("#srv-import").addEventListener("click", () => $("#srv-import-file").click());
  $("#srv-import-file").addEventListener("change", (e) => {
    const f = e.target.files[0];
    e.target.value = "";
    if (f) importServerResults(f);
  });
}

// ------------------------------------------------- upscaling & video size --

const ENH = { info: null };
const UPSCALE_TEXT = {
  off: "Clips stay the size the AI made them; they're enlarged smoothly when the video is put together.",
  fast: "Real-ESRGAN sharpens every clip to 1080p. Adds a few seconds per clip.",
  best: "SeedVR2 restores each clip at 1080p: cleaner edges, real texture, steady from frame to frame. "
      + "About a minute or more per clip.",
};

function pickSeg(sel, attr, value) {
  $$(`${sel} button`).forEach((b) => {
    b.classList.toggle("on", b.dataset[attr] === value);
    b.setAttribute("aria-checked", b.dataset[attr] === value);
  });
}

function updateUpscaleHint() {
  const u = $("#gen-upscale .on").dataset.u;
  const r = $("#gen-res .on").dataset.r;
  const info = ENH.info;
  let text = UPSCALE_TEXT[u];
  if (info && info.online) {
    if (u === "fast" && !info.fast) text += " Not installed yet: put RealESRGAN_x2plus.pth in ComfyUI\\models\\upscale_models.";
    if (u === "best" && !info.best) text += info.fast
      ? " SeedVR2 isn't installed yet, so the fast upscaler will be used."
      : " SeedVR2 isn't installed yet (see the setup guide).";
    if ($("#gen-smooth").checked) text += info.film
      ? " Smooth motion uses AI frame interpolation (FILM)."
      : "";
  }
  if (r === "4k") text += " 4K: clips are upscaled to 1080p, then enlarged and sharpened to 3840x2160. "
      + "Putting the video together takes about 3-4x longer.";
  $("#gen-upscale-hint").textContent = text;
}

async function refreshEnhancers() {
  try { ENH.info = await api("/api/enhancers"); } catch { ENH.info = null; }
  updateUpscaleHint();
}

function initQuality() {
  const u = recall("studio.upscale");
  const r = recall("studio.resolution");
  pickSeg("#gen-upscale", "u", ["off", "fast", "best"].includes(u) ? u : "off");
  pickSeg("#gen-res", "r", ["1080p", "4k"].includes(r) ? r : "1080p");
  $$("#gen-upscale button").forEach((b) => b.addEventListener("click", () => {
    pickSeg("#gen-upscale", "u", b.dataset.u); store("studio.upscale", b.dataset.u); updateUpscaleHint();
  }));
  $$("#gen-res button").forEach((b) => b.addEventListener("click", () => {
    pickSeg("#gen-res", "r", b.dataset.r); store("studio.resolution", b.dataset.r); updateUpscaleHint();
  }));
  $("#gen-smooth").addEventListener("change", updateUpscaleHint);
  updateUpscaleHint();
  refreshEnhancers();
}

const WORKFLOW_LABELS = {
  "wan22_t2v_14B_fast_720p.json": "Wan 2.2 14B · 720p · best quality",
  "wan22_t2v_14B_fast_480p.json": "Wan 2.2 14B · 480p · faster",
  "wan_t2v_workflow.json": "Wan 2.1 1.3B · 480p · fastest",
};

// ------------------------------------------------------------------ music --

const MUSIC = { tracks: [], mode: "script", plan: null, editing: null, playing: null };

function fmtClock(sec) {
  sec = Math.round(sec || 0);
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
}

async function loadMusic() {
  try {
    const data = await api("/api/music");
    MUSIC.tracks = data.tracks;
  } catch (e) {
    return toast(e.message, "error");
  }
  renderTracks();
  fillTrackSelect();
  refreshMusicPlan();
}

function fillTrackSelect() {
  const sel = $("#gen-music-track");
  const keep = sel.value || recall("studio.musicTrack");
  sel.innerHTML = "";
  if (!MUSIC.tracks.length) {
    const o = document.createElement("option");
    o.value = ""; o.textContent = "No songs yet - add some in the Music library";
    sel.appendChild(o);
    return;
  }
  MUSIC.tracks.forEach((t) => {
    const o = document.createElement("option");
    o.value = t.file;
    o.textContent = `${t.title}  (${fmtClock(t.duration)})`;
    sel.appendChild(o);
  });
  if (keep && MUSIC.tracks.some((t) => t.file === keep)) sel.value = keep;
}

function setMusicMode(m) {
  MUSIC.mode = m;
  store("studio.music", m);
  $$("#gen-music button").forEach((b) => {
    b.classList.toggle("on", b.dataset.m === m);
    b.setAttribute("aria-checked", b.dataset.m === m);
  });
  $("#gen-music-track").hidden = m !== "one";
  refreshMusicPlan();
}

const refreshMusicPlan = debounce(async () => {
  const summary = $("#gen-music-summary");
  const n = MUSIC.tracks.length;
  const songs = `${n} song${n === 1 ? "" : "s"} in your library`;
  if (MUSIC.mode === "off") { summary.textContent = "No music in this video."; renderPlan(null); return; }
  if (MUSIC.mode === "one") {
    const t = MUSIC.tracks.find((x) => x.file === $("#gen-music-track").value);
    summary.textContent = t ? `"${t.title}" plays softly under the whole video, a little louder in the pauses.`
      : "Add a song in the Music library first.";
  }
  if (!GEN.projectId) {
    if (MUSIC.mode === "script") summary.textContent = `Music directions in your script are followed. ${songs}.`;
    renderPlan(null);
    return;
  }
  let plan;
  try {
    plan = await api("/api/music/plan", { project_id: GEN.projectId, mode: "script" });
  } catch { return; }
  MUSIC.plan = plan;
  renderPlan(plan);
  if (MUSIC.mode !== "script") return;
  const c = plan.cues.length;
  if (!c) {
    summary.textContent = "No music directions in this script." +
      (n ? " Choose One song to add music anyway, or open the Music library to add directions." : "");
  } else if (!n) {
    summary.textContent = `${c} music direction${c === 1 ? "" : "s"} found. Add songs in the Music library to hear them.`;
  } else {
    const playing = plan.cues.filter((x) => x.track).length;
    summary.textContent = `${c} music direction${c === 1 ? "" : "s"} · ${playing} with a song from your library` +
      (plan.extra_seconds ? ` · adds ${Math.round(plan.extra_seconds)}s of music-only moments` : "");
  }
}, 150);

function renderPlan(plan) {
  const box = $("#music-plan");
  box.innerHTML = "";
  if (!GEN.projectId || !plan) {
    const p = document.createElement("p");
    p.className = "plan-note";
    p.textContent = "Import a script on the Video Generator tab to see which song plays where.";
    box.appendChild(p);
    return;
  }
  const note = document.createElement("p");
  note.className = "plan-note";
  if (!plan.cues.length) {
    note.textContent = "This script has no music directions yet. Add lines like the ones below to your script and import it again" +
      (plan.has_original ? "." : ", or read them from the original script:");
    box.appendChild(note);
    if (!plan.has_original) {
      const b = document.createElement("button");
      b.className = "btn ghost";
      b.innerHTML = `<svg><use href="#i-upload"/></svg>Read the original script`;
      b.addEventListener("click", () => $("#music-orig-input").click());
      box.appendChild(b);
    }
    return;
  }
  note.textContent = MUSIC.mode === "script" ? "Each music direction in your script and the song it gets:"
    : `Music is set to "${MUSIC.mode === "one" ? "One song" : "None"}", so these directions are ignored this time.`;
  box.appendChild(note);
  const ul = document.createElement("ul");
  ul.className = "cue-list";
  const kindLabel = { background: "Background", featured: "On its own", stop: "Stops" };
  plan.cues.forEach((c) => {
    const li = document.createElement("li");
    li.className = "cue";
    li.innerHTML = `<div class="cue-top"><span class="where"></span><span class="kind"></span></div>
      <div class="cue-text"></div><div class="cue-song"></div>`;
    $(".where", li).textContent = c.at_end ? "After the last scene" : `Scene ${c.scene}`;
    $(".kind", li).textContent = kindLabel[c.kind] + (c.kind === "featured" && c.seconds ? ` · ${Math.round(c.seconds)}s` : "");
    $(".kind", li).classList.add(c.kind);
    $(".cue-text", li).textContent = c.text;
    const song = $(".cue-song", li);
    if (c.kind === "stop") song.remove();
    else if (c.track) {
      song.innerHTML = `<svg><use href="#i-music"/></svg><span></span><em></em>`;
      $("span", song).textContent = c.track;
      $("em", song).textContent = { named: "· named in the script", mood: "· mood match", closest: "· closest match" }[c.how] || "";
    } else {
      song.classList.add("missing");
      song.textContent = "No songs in your library yet";
    }
    ul.appendChild(li);
  });
  box.appendChild(ul);
}

function renderTracks() {
  const ul = $("#music-tracks");
  ul.innerHTML = "";
  $("#music-empty").hidden = MUSIC.tracks.length > 0;
  MUSIC.tracks.forEach((t) => {
    const li = document.createElement("li");
    li.className = "song";
    li.innerHTML = `<div class="track-row">
        <button class="play" type="button" aria-label="Play"><svg><use href="#i-play"/></svg></button>
        <div class="track-meta"><div class="track-title"></div><div class="track-sub"></div></div>
        <button class="icon-btn edit" type="button" title="Change moods"><svg><use href="#i-sliders"/></svg></button>
        <button class="icon-btn del" type="button" title="Remove from the library"><svg><use href="#i-trash"/></svg></button>
      </div>`;
    $(".track-title", li).textContent = t.title;
    const sub = $(".track-sub", li);
    const dur = document.createElement("span");
    dur.textContent = fmtClock(t.duration);
    sub.appendChild(dur);
    if (t.moods.length) {
      t.moods.forEach((m) => {
        const c = document.createElement("span");
        c.className = "mood";
        c.textContent = (INFO.moods.find((x) => x.key === m) || { label: m }).label;
        sub.appendChild(c);
      });
    } else {
      const c = document.createElement("span");
      c.className = "mood none";
      c.textContent = "· no moods yet - press the sliders to add some";
      sub.appendChild(c);
    }
    const play = $(".play", li);
    if (MUSIC.playing === t.file) { play.classList.add("on"); play.innerHTML = `<svg><use href="#i-pause"/></svg>`; }
    play.addEventListener("click", () => togglePlay(t));
    $(".edit", li).classList.toggle("on", MUSIC.editing === t.file);
    $(".edit", li).addEventListener("click", () => {
      MUSIC.editing = MUSIC.editing === t.file ? null : t.file;
      renderTracks();
    });
    $(".del", li).addEventListener("click", async () => {
      if (!confirm(`Remove "${t.title}" from your music library? The file is deleted from the music folder.`)) return;
      if (MUSIC.playing === t.file) togglePlay(t);
      try { MUSIC.tracks = (await api("/api/music/delete", { file: t.file })).tracks; } catch (e) { return toast(e.message, "error"); }
      renderTracks(); fillTrackSelect(); refreshMusicPlan();
    });
    if (MUSIC.editing === t.file) {
      const ed = document.createElement("div");
      ed.className = "mood-editor";
      INFO.moods.forEach((m) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "mood-toggle" + (t.moods.includes(m.key) ? " on" : "");
        b.textContent = m.label;
        b.addEventListener("click", async () => {
          const moods = t.moods.includes(m.key) ? t.moods.filter((x) => x !== m.key) : [...t.moods, m.key];
          try { MUSIC.tracks = (await api("/api/music/update", { file: t.file, moods })).tracks; }
          catch (e) { return toast(e.message, "error"); }
          renderTracks(); refreshMusicPlan();
        });
        ed.appendChild(b);
      });
      li.appendChild(ed);
    }
    ul.appendChild(li);
  });
}

function togglePlay(t) {
  const audio = $("#music-audio");
  if (MUSIC.playing === t.file) {
    audio.pause();
    MUSIC.playing = null;
  } else {
    audio.src = t.url;
    audio.play().catch(() => toast("That song couldn't be played here, but it can still be used.", "info"));
    MUSIC.playing = t.file;
  }
  renderTracks();
}

async function addSongs(files) {
  const zone = $("#music-drop");
  let added = 0;
  for (const file of files) {
    if (!INFO.music_exts.includes(extOf(file.name))) {
      toast(`${file.name} isn't a music file. Use ${INFO.music_exts.join(", ")}.`, "error");
      continue;
    }
    try {
      setUploadProgress(zone, 0);
      const up = await uploadFile("music", file, (f) => setUploadProgress(zone, f));
      const r = await api("/api/music/add", { upload_id: up.upload_id });
      MUSIC.tracks = r.tracks;
      added++;
    } catch (e) {
      toast(`${file.name}: ${e.message}`, "error");
    }
  }
  setUploadProgress(zone, null);
  if (added) toast(`Added ${added} song${added === 1 ? "" : "s"}. Check their moods are right.`, "ok");
  renderTracks(); fillTrackSelect(); refreshMusicPlan();
}

async function readOriginalScript(file) {
  try {
    const up = await uploadFile("script", file);
    const r = await api("/api/music/cues-from", { project_id: GEN.projectId, upload_id: up.upload_id });
    toast(r.placed ? `Found ${r.placed} music direction${r.placed === 1 ? "" : "s"}.`
      : "That script has no music directions in it.", r.placed ? "ok" : "info", 6000);
    refreshMusicPlan();
  } catch (e) {
    toast(e.message, "error", 8000);
  }
}

function openMusic() {
  $("#music-modal").hidden = false;
  document.body.classList.add("modal-open");
  loadMusic();
}

function closeMusic() {
  $("#music-modal").hidden = true;
  document.body.classList.remove("modal-open");
  $("#music-audio").pause();
  MUSIC.playing = null;
  MUSIC.editing = null;
}

function initMusic() {
  $("#music-formats").textContent = INFO.music_exts.map((e) => e.slice(1)).join(" · ");
  const input = $("#music-input");
  input.accept = "audio/*," + INFO.music_exts.join(",");
  const zone = $("#music-drop");
  zone.addEventListener("click", () => input.click());
  zone.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } });
  zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("over"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("over"));
  zone.addEventListener("drop", (e) => { e.preventDefault(); zone.classList.remove("over"); addSongs([...e.dataTransfer.files]); });
  input.addEventListener("change", () => { addSongs([...input.files]); input.value = ""; });
  const orig = document.createElement("input");
  orig.type = "file"; orig.id = "music-orig-input"; orig.hidden = true; orig.accept = INFO.script_exts.join(",");
  orig.addEventListener("change", () => { if (orig.files[0]) readOriginalScript(orig.files[0]); orig.value = ""; });
  document.body.appendChild(orig);
  $("#music-audio").addEventListener("ended", () => { MUSIC.playing = null; renderTracks(); });
  $("#gen-music-open").addEventListener("click", openMusic);
  $("#music-close").addEventListener("click", closeMusic);
  $("#music-modal").addEventListener("click", (e) => { if (e.target.id === "music-modal") closeMusic(); });
  $("#music-folder").addEventListener("click", () =>
    api("/api/open-folder", { path: INFO.music_folder }).catch((e) => toast(e.message, "error")));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#music-modal").hidden) closeMusic(); });
  $$("#gen-music button").forEach((b) => b.addEventListener("click", () => setMusicMode(b.dataset.m)));
  $("#gen-music-track").addEventListener("change", () => { store("studio.musicTrack", $("#gen-music-track").value); refreshMusicPlan(); });
  const saved = recall("studio.music");
  setMusicMode(["script", "one", "off"].includes(saved) ? saved : "script");
  loadMusic();
}

// ------------------------------------------- loading scene + finish time --

function finishClock(ms) {
  const d = new Date(ms);
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const dayStart = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((dayStart(d) - dayStart(new Date())) / 86400000);
  if (days <= 0) return time;
  if (days === 1) return `${time} tomorrow`;
  return `${time} on ${d.toLocaleDateString([], { weekday: "long" })}`;
}

function timeLeftText(sec) {
  return sec < 60 ? "less than a minute left" : `about ${fmtDuration(sec)} left`;
}

/** Smooth the finish time so it doesn't jump around between updates. */
function smoothFinish(etaSec) {
  if (etaSec == null) return null;
  const target = Date.now() + etaSec * 1000;
  GEN.finishAt = GEN.finishAt ? GEN.finishAt + (target - GEN.finishAt) * 0.35 : target;
  return GEN.finishAt;
}

function showScene(jobId) {
  if (!GEN.tree || GEN.treeSeed !== jobId) {  // same job = same tree, even after a refresh
    GEN.tree = new GrowingTree($("#gen-tree"), jobId);
    GEN.treeSeed = jobId;
  }
  GEN.tree.setState("running");
  GEN.finishAt = null;
  $("#scene-eyebrow").textContent = "Growing your video";
  $("#scene-stage").textContent = "Getting started…";
  $("#scene-eta").textContent = "Working out the finish time…";
  $("#scene-left").textContent = "";
  $("#scene-watch").hidden = true;
  $("#scene-close").hidden = true;
  $("#gen-scene").hidden = false;
}

function hideScene() {
  setFocus(false);
  $("#gen-scene").hidden = true;
  document.title = "Studio Server";
}

function updateScene(j) {
  if (!GEN.tree) return;
  GEN.tree.setGrowth(j.progress);
  GEN.tree.setPaused(j.paused);
  $("#scene-eyebrow").textContent = j.paused ? "Paused" : "Growing your video";
  if (j.paused || j.pause_requested) {
    const visuals = j.stages.find((s) => s.key === "visuals");
    const pct = Math.round(j.progress * 100);
    $("#scene-pct").innerHTML = `${pct}<small>%</small>`;
    $("#scene-bar").style.width = `${(j.progress * 100).toFixed(1)}%`;
    $("#scene-stage").textContent = j.paused
      ? `Paused after ${visuals ? visuals.detail.toLowerCase() : "a clip"} · your GPU is free`
      : "Pausing after the clip that's being made now…";
    $("#scene-eta").textContent = j.paused ? "Paused. Press Resume to carry on" : "Finishing this clip first";
    $("#scene-left").textContent = `Worked for ${fmtDuration(j.elapsed)} so far`;
    GEN.finishAt = null;  // the finish time moves on by however long it's paused
    document.title = `Paused ${pct}% · Studio Server`;
    return;
  }
  const pct = Math.round(j.progress * 100);
  $("#scene-pct").innerHTML = `${pct}<small>%</small>`;
  $("#scene-bar").style.width = `${(j.progress * 100).toFixed(1)}%`;
  const active = j.stages.find((s) => s.state === "active");
  $("#scene-stage").textContent = active
    ? `${active.label}${active.detail ? " · " + active.detail : ""}` : "Getting started…";
  const finish = smoothFinish(j.eta);
  if (finish) {
    $("#scene-eta").textContent = `Ready around ${finishClock(finish)}`;
    $("#scene-left").textContent =
      `${timeLeftText((finish - Date.now()) / 1000)} · running for ${fmtDuration(j.elapsed)}`;
  } else {
    $("#scene-eta").textContent = "Working out the finish time…";
    $("#scene-left").textContent = `Running for ${fmtDuration(j.elapsed)}`;
  }
  document.title = `${pct}% · Studio Server`;  // shows on the taskbar too
}

function sceneFinish(j) {
  if (!GEN.tree) return;
  GEN.tree.setPaused(false);
  $("#scene-close").hidden = false;
  $("#scene-pause").hidden = true;
  if (j.status === "done") {
    GEN.tree.setState("done");
    document.title = "Video ready · Studio Server";
    $("#scene-pct").innerHTML = `100<small>%</small>`;
    $("#scene-bar").style.width = "100%";
    $("#scene-eyebrow").textContent = "Your video is ready";
    $("#scene-stage").textContent = "In full bloom";
    $("#scene-eta").textContent =
      `Finished at ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
    $("#scene-left").textContent = `Took ${fmtDuration(j.elapsed)}`;
    $("#scene-watch").hidden = false;
  } else {
    GEN.tree.setState("failed");
    document.title = "Studio Server";
    const cancelled = j.status === "cancelled";
    $("#scene-eyebrow").textContent = cancelled ? "Generation cancelled" : "Generation stopped";
    $("#scene-stage").textContent = cancelled
      ? "The clips already made are kept. Start it again to carry on."
      : "Something went wrong - details are below. Clips already made are kept.";
    $("#scene-eta").textContent = `Stopped after ${fmtDuration(j.elapsed)}`;
    $("#scene-left").textContent = "";
  }
}

function setFocus(on) {
  $("#gen-scene").classList.toggle("focus", on);
  document.body.classList.toggle("scene-focused", on);
  $("#scene-focus").textContent = on ? "Leave focus view" : "Focus view";
}

function followGeneration(jobId) {
  GEN.jobId = jobId;
  $("#gen-unfinished").hidden = true;
  store("studio.genJob", jobId);
  showScene(jobId);
  window.scrollTo({ top: 0, behavior: "smooth" });
  $("#gen-idle").hidden = true;
  $("#gen-running").hidden = false;
  $("#gen-result").hidden = true;
  $("#gen-alerts").innerHTML = "";
  $("#gen-running-actions").hidden = false;
  $("#gen-running").dataset.status = "running";
  updateStartState();
  pollJob(jobId, renderGenJob, 1000).then(finishGenJob).catch((e) => {
    toast(e.message, "error");
    store("studio.genJob", null);
  });
}

function syncPauseButtons(j) {
  const visualsActive = j.stages.some((s) => s.key === "visuals" && s.state === "active");
  const show = j.status === "running" && (visualsActive || j.paused || j.pause_requested);
  const label = j.paused ? "Resume" : j.pause_requested ? "Keep going" : "Pause";
  for (const id of ["#scene-pause", "#gen-pause"]) {
    const b = $(id);
    b.hidden = !show;
    b.textContent = label;
    b.title = j.paused ? "Carry on making clips"
      : j.pause_requested ? "Don't pause after all" : "Pause after the current clip - frees up your GPU";
  }
}

async function togglePause() {
  const j = GEN.lastJob;
  if (!j || j.status !== "running") return;
  const action = j.paused || j.pause_requested ? "resume" : "pause";
  try {
    await api(`/api/jobs/${j.id}/${action}`, {});
    if (action === "pause") toast("Pausing after the clip that's being made now. That can take a few minutes.");
  } catch (e) {
    toast(e.message, "error", 7000);
  }
}

function renderGenJob(j) {
  GEN.lastJob = j;
  syncPauseButtons(j);
  const pct = Math.round(j.progress * 100);
  $("#gen-ring").style.strokeDashoffset = String(477.5 * (1 - j.progress));
  $("#gen-pct").innerHTML = `${pct}<small>%</small>`;
  const ul = $("#gen-stages");
  ul.innerHTML = "";
  j.stages.forEach((s) => {
    const li = document.createElement("li");
    li.className = s.state;
    li.innerHTML = `<i class="sdot"></i><span class="sname"></span><span class="spct"></span><span class="sdetail"></span>`;
    $(".sname", li).textContent = s.label;
    $(".spct", li).textContent = s.state === "pending" ? "–" : `${Math.round(s.progress * 100)}%`;
    $(".sdetail", li).textContent = s.detail || "";
    ul.appendChild(li);
  });
  updateScene(j);
  $("#gen-elapsed").textContent = `Running for ${fmtDuration(j.elapsed)}`;
  $("#gen-eta").textContent = j.status === "running" && GEN.finishAt
    ? `Ready around ${finishClock(GEN.finishAt)}` : "";
  const pill = $("#gen-status-pill");
  const label = { running: "Generating", done: "Finished", error: "Failed", cancelled: "Cancelled" }[j.status];
  pill.innerHTML = `<i class="dot ${j.status === "running" ? "on" : j.status === "done" ? "on" : "off"}"></i><span></span>`;
  $("span", pill).textContent = label;
  $("#nav-busy-generate").hidden = j.status !== "running";
  const pre = $("#gen-log");
  const atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 20;
  pre.textContent = j.log.join("\n");
  if (atBottom) pre.scrollTop = pre.scrollHeight;
}

function finishGenJob(j) {
  sceneFinish(j);
  $("#gen-pause").hidden = true;
  loadUnfinished();
  $("#gen-running").dataset.status = j.status;
  $("#gen-running-actions").hidden = true;
  store("studio.genJob", null);
  const alerts = $("#gen-alerts");
  alerts.innerHTML = "";
  const alert = (cls, icon, text) => {
    const d = document.createElement("div");
    d.className = `alert ${cls}`;
    d.innerHTML = `<svg><use href="#${icon}"/></svg><div></div>`;
    d.lastChild.textContent = text;
    alerts.appendChild(d);
  };
  (j.warnings || []).forEach((w) => alert("warn", "i-alert", w));
  if (j.status === "done") {
    $("#gen-result").hidden = false;
    GEN.lastProjectId = j.result.project_id;
    $("#gen-video").src = j.result.video_url;
    $("#gen-download").href = downloadUrl(j.result.video_url);
    $("#gen-open-folder").onclick = () =>
      api("/api/open-folder", { path: j.result.path }).catch((e) => toast(e.message, "error"));
    alert("ok", "i-check", `Your video is ready (${j.result.size_mb} MB). It's saved in ${j.result.folder}`);
    toast("Your video is ready!", "ok", 8000);
  } else if (j.status === "cancelled") {
    alert("warn", "i-alert", "Generation was cancelled. The clips already made are kept. Press the round start button again to carry on from where it stopped.");
  } else {
    alert("error", "i-xcircle", j.error || "Generation failed. Open the log below for details.");
    $("details.log").open = true;
  }
  updateStartState();
}

// ============================================================ THUMBNAILS ==

const TH = { id: null, frames: [], frame: null, projectId: null, info: null, busy: false,
             color: "white", accent: "yellow", rendering: false, pending: false, rendered: false };

function thOpts() {
  return {
    title: $("#th-title").value, subtitle: $("#th-sub").value,
    layout: $("#th-layout .on").dataset.l, font: $("#th-font").value,
    size: Number($("#th-size").value), color: TH.color, accent: TH.accent,
    caps: $("#th-caps").checked, shade: $("#th-shade").checked, outline: $("#th-outline").checked,
    pop: $("#th-pop").checked, vignette: $("#th-vignette").checked, look: $("#th-look").value,
  };
}

function thBusy(text) {
  $("#th-busy").hidden = text == null;
  if (text != null) $("#th-busy-text").textContent = text;
}

async function loadThumbInfo() {
  try { TH.info = await api("/api/thumb/info"); } catch (e) { return toast(e.message, "error"); }
  const sel = $("#th-video");
  const keep = sel.value;
  sel.innerHTML = "";
  if (!TH.info.videos.length) {
    const o = document.createElement("option");
    o.value = ""; o.textContent = "No finished videos yet";
    sel.appendChild(o);
  }
  TH.info.videos.forEach((v) => {
    const o = document.createElement("option");
    o.value = v.project_id;
    o.textContent = `${v.name} · ${new Date(v.created * 1000).toLocaleDateString([], { day: "numeric", month: "short" })}`;
    sel.appendChild(o);
  });
  if (keep) sel.value = keep;
  $("#th-video-go").disabled = !TH.info.videos.length;
  const font = $("#th-font");
  if (!font.options.length) {
    fillSelect(font, TH.info.fonts.map((f) => ({ value: f.key, label: f.label })));
    const saved = recall("studio.thFont");
    if (saved && TH.info.fonts.some((f) => f.key === saved)) font.value = saved;
    buildSwatches($("#th-color"), "color");
    buildSwatches($("#th-accent"), "accent");
  }
  fillLooks();
}

function fillLooks() {
  const look = $("#th-look");
  const keep = look.value || "none";
  fillSelect(look, INFO.presets.map((p) => ({ value: p.key, label: p.key === "none" ? "None" : p.label })));
  look.value = INFO.presets.some((p) => p.key === keep) ? keep : "none";
}

function buildSwatches(box, which) {
  box.innerHTML = "";
  Object.entries(TH.info.colors).forEach(([name, hex]) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "swatch" + (TH[which] === name ? " on" : "");
    b.style.background = hex;
    b.title = name[0].toUpperCase() + name.slice(1);
    b.addEventListener("click", () => {
      TH[which] = name;
      $$(".swatch", box).forEach((x) => x.classList.toggle("on", x === b));
      scheduleThumb();
    });
    box.appendChild(b);
  });
  const c = document.createElement("label");
  c.className = "swatch custom";
  c.title = "Any colour";
  c.innerHTML = `<input type="color" value="#ffffff">`;
  $("input", c).addEventListener("input", (e) => {
    TH[which] = e.target.value;
    $$(".swatch", box).forEach((x) => x.classList.toggle("on", x === c));
    scheduleThumb();
  });
  box.appendChild(c);
}

function renderFrames() {
  const box = $("#th-frames");
  box.innerHTML = "";
  TH.frames.forEach((f) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "frame" + (f.id === TH.frame ? " on" : "");
    b.innerHTML = `<img alt=""><span class="tag"></span>`;
    $("img", b).src = f.url;
    $(".tag", b).textContent = f.label;
    b.title = f.label;
    b.addEventListener("click", () => { TH.frame = f.id; renderFrames(); renderThumb(); });
    box.appendChild(b);
  });
}

async function thumbJob(start, busyText) {
  if (TH.busy) return toast("Wait for the current picture to finish.", "info");
  TH.busy = true;
  thBusy(busyText);
  try {
    const r = await start();
    TH.id = r.thumb_id;
    const job = await pollJob(r.job_id, (j) => thBusy(j.detail || busyText), 700);
    if (job.status !== "done") throw new Error(job.error || "That didn't work.");
    const before = new Set(TH.frames.map((f) => f.id));
    TH.frames = job.result.frames;
    const added = TH.frames.filter((f) => !before.has(f.id));
    if (added.length && (!TH.frame || busyText.startsWith("Asking"))) TH.frame = added[0].id;
    if (job.result.title_hint && !$("#th-title").value) $("#th-title").value = job.result.title_hint;
    if (job.result.prompt_hint && !$("#th-ai-prompt").value) $("#th-ai-prompt").value = job.result.prompt_hint;
    if (job.result.style) $("#th-ai-style").value = job.result.style;
    renderFrames();
    renderThumb();
  } catch (e) {
    toast(e.message, "error", 8000);
  } finally {
    TH.busy = false;
    thBusy(null);
  }
}

function thumbFromProject(projectId) {
  TH.projectId = projectId;
  return thumbJob(() => api("/api/thumb/add", { thumb_id: TH.id, project_id: projectId }), "Finding the best frames");
}

async function thumbFromFile(file) {
  const ok = INFO.image_in_exts.includes(extOf(file.name)) || INFO.video_in_exts.includes(extOf(file.name));
  if (!ok) return toast(`${file.name} isn't a video or picture Studio can use.`, "error");
  thBusy("Uploading");
  let up;
  try { up = await uploadFile("thumb", file, (f) => thBusy(`Uploading ${Math.round(f * 100)}%`)); }
  catch (e) { thBusy(null); return toast(e.message, "error"); }
  const isVideo = INFO.video_in_exts.includes(extOf(file.name)) && extOf(file.name) !== ".gif";
  return thumbJob(() => api("/api/thumb/add", { thumb_id: TH.id, upload_id: up.upload_id }),
    isVideo ? "Finding the best frames" : "Adding your picture");
}

function thumbAI() {
  const prompt = $("#th-ai-prompt").value.trim();
  if (!prompt) return toast("Describe the picture you want first.", "error");
  return thumbJob(() => api("/api/thumb/ai", {
    thumb_id: TH.id, prompt, style: $("#th-ai-style").value, workflow: $("#gen-workflow").value,
  }), "Asking ComfyUI for a picture (about a minute)");
}

async function renderThumb() {
  if (!TH.id || !TH.frame) return;
  if (TH.rendering) { TH.pending = true; return; }
  TH.rendering = true;
  try {
    const r = await api("/api/thumb/render", { thumb_id: TH.id, frame: TH.frame, opts: thOpts() });
    const img = $("#th-img");
    img.src = r.preview_url;
    img.hidden = false;
    $("#th-empty").hidden = true;
    const f = TH.frames.find((x) => x.id === TH.frame);
    $("#th-frame-label").textContent = f ? f.label : "";
    showThumbSave();
  } catch (e) {
    toast(e.message, "error");
  } finally {
    TH.rendering = false;
    if (TH.pending) { TH.pending = false; renderThumb(); }
  }
}
const scheduleThumb = debounce(renderThumb, 220);

function showThumbSave() {
  const card = $("#th-save");
  const name = $("#th-name");
  if (!name.dataset.touched) {
    const t = $("#th-title").value.replace(/\*/g, "").trim();
    name.value = (t ? t.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 60) : "thumbnail") + "_thumbnail";
  }
  $("#th-saved").hidden = true;
  if (card.hidden) { card.hidden = false; card.classList.remove("reveal"); void card.offsetWidth; card.classList.add("reveal"); }
}

async function saveThumb() {
  const name = $("#th-name").value.trim();
  if (!name) return toast("Type a file name first.", "error");
  const btn = $("#th-save-btn");
  btn.disabled = true;
  try {
    const r = await api("/api/thumb/save", { thumb_id: TH.id, frame: TH.frame, opts: thOpts(),
                                             filename: name, format: $("#th-format").value });
    const box = $("#th-saved");
    box.innerHTML = "";
    box.appendChild(savedBox(r, r.note));
    box.hidden = false;
    toast(`Saved ${r.name}`, "ok");
  } catch (e) {
    toast(e.message, "error");
  } finally {
    btn.disabled = false;
  }
}

function initThumbs() {
  fillSelect($("#th-ai-style"), INFO.styles.map((s) => ({ value: s.key, label: s.label })));
  $("#th-video-go").addEventListener("click", () => {
    const pid = $("#th-video").value;
    if (pid) thumbFromProject(pid);
  });
  const input = $("#th-input");
  input.accept = "image/*,video/*," + INFO.image_in_exts.concat(INFO.video_in_exts).join(",");
  $("#th-upload").addEventListener("click", () => input.click());
  input.addEventListener("change", () => { if (input.files[0]) thumbFromFile(input.files[0]); input.value = ""; });
  $("#th-ai-go").addEventListener("click", thumbAI);
  $("#th-ai-prompt").addEventListener("keydown", (e) => e.key === "Enter" && thumbAI());
  ["#th-title", "#th-sub"].forEach((sel) => $(sel).addEventListener("input", scheduleThumb));
  $$("#th-layout button").forEach((b) => b.addEventListener("click", () => {
    $$("#th-layout button").forEach((x) => x.classList.toggle("on", x === b));
    renderThumb();
  }));
  $("#th-font").addEventListener("change", () => { store("studio.thFont", $("#th-font").value); renderThumb(); });
  ["#th-look", "#th-caps", "#th-shade", "#th-outline", "#th-pop", "#th-vignette"].forEach((sel) =>
    $(sel).addEventListener("change", renderThumb));
  wireSliders("#th-controls", scheduleThumb, { "th-size": "%" });
  $("#th-name").addEventListener("input", (e) => (e.target.dataset.touched = "1"));
  $("#th-save-btn").addEventListener("click", saveThumb);
  $("#th-name").addEventListener("keydown", (e) => e.key === "Enter" && saveThumb());
  $("#gen-thumb").addEventListener("click", () => {
    const pid = GEN.lastProjectId || GEN.projectId;
    showTab("thumb");
    if (pid) thumbFromProject(pid);
  });
  const stage = $(".thumb-stage");
  stage.addEventListener("dragover", (e) => e.preventDefault());
  stage.addEventListener("drop", (e) => { e.preventDefault(); if (e.dataTransfer.files[0]) thumbFromFile(e.dataTransfer.files[0]); });
}

// ----------------------------------------------------------- preset manager --

const FORMAT_LABEL = { xmp: "Lightroom .xmp", lrtemplate: ".lrtemplate", json: "Studio .json", cube: "LUT .cube" };

function presetRow(p, mine) {
  const li = document.createElement("li");
  li.className = "pm-row";
  li.innerHTML = `<div class="pm-name"><strong></strong><span></span></div><div class="pm-acts"></div>`;
  $("strong", li).textContent = p.label;
  $("span", li).textContent = mine
    ? (p.is_lut ? "LUT" : p.has_original ? `Imported from ${p.from} · original file kept` : p.from ? `Imported from ${p.from}` : "Saved in Studio")
      + (p.group.includes("·") ? ` · ${p.group.split("· ")[1]}` : "")
    : p.group;
  const acts = $(".pm-acts", li);
  (p.formats || ["xmp", "json"]).forEach((fmt) => {
    const b = document.createElement("button");
    b.className = "btn ghost";
    b.textContent = `Export ${FORMAT_LABEL[fmt]}`;
    b.addEventListener("click", () => exportPreset(p.key, fmt));
    acts.appendChild(b);
  });
  if (mine) {
    const ren = document.createElement("button");
    ren.className = "btn ghost"; ren.textContent = "Rename";
    ren.addEventListener("click", () => {
      const name = $(".pm-name", li);
      name.innerHTML = `<input class="input" maxlength="60">`;
      const input = $("input", name);
      input.value = p.label; input.focus(); input.select();
      const done = async (save) => {
        if (save && input.value.trim() && input.value.trim() !== p.label) {
          try { INFO.presets = (await api("/api/presets/rename", { key: p.key, name: input.value.trim() })).presets; }
          catch (e) { toast(e.message, "error"); }
          rebuildPhotoPresets(); rebuildVideoPresets();
        }
        renderPresetManager();
      };
      input.addEventListener("keydown", (e) => { if (e.key === "Enter") done(true); if (e.key === "Escape") { e.stopPropagation(); done(false); } });
      input.addEventListener("blur", () => done(true));
    });
    const del = document.createElement("button");
    del.className = "btn danger"; del.textContent = "Delete";
    del.addEventListener("click", async () => {
      if (!confirm(`Delete the preset "${p.label}"?`)) return;
      try { INFO.presets = (await api("/api/presets/delete", { key: p.key })).presets; }
      catch (e) { return toast(e.message, "error"); }
      if (PHOTO.preset === p.key) { PHOTO.preset = "none"; applyPhoto(); }
      if (VID.preset === p.key) { VID.preset = "none"; }
      rebuildPhotoPresets(); rebuildVideoPresets(); renderPresetManager();
    });
    acts.append(ren, del);
  }
  return li;
}

function renderPresetManager() {
  const mine = INFO.presets.filter((p) => p.source === "user");
  const built = INFO.presets.filter((p) => p.source === "builtin");
  const ul = $("#pm-mine"); ul.innerHTML = "";
  mine.forEach((p) => ul.appendChild(presetRow(p, true)));
  $("#pm-empty").hidden = mine.length > 0;
  $("#pm-export-all").disabled = !mine.length;
  const bl = $("#pm-builtin"); bl.innerHTML = "";
  built.forEach((p) => bl.appendChild(presetRow(p, false)));
}

function showPresetSaved(r, note) {
  const box = $("#pm-saved");
  box.innerHTML = "";
  box.appendChild(savedBox(r, note));
  box.hidden = false;
  box.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function exportPreset(key, fmt) {
  try {
    const r = await api("/api/presets/export", { key, format: fmt });
    showPresetSaved(r, fmt === "xmp" ? "In Lightroom Classic: Develop → Presets panel → + → Import Presets, and choose this file." : null);
    toast(`Exported ${r.name}`, "ok", 3000);
  } catch (e) { toast(e.message, "error", 7000); }
}

async function openPresetManager() {
  try { INFO.presets = (await api("/api/presets")).presets; } catch { /* keep what we have */ }
  $("#pm-saved").hidden = true;
  renderPresetManager();
  $("#presets-modal").hidden = false;
  document.body.classList.add("modal-open");
}

function closePresetManager() {
  $("#presets-modal").hidden = true;
  document.body.classList.remove("modal-open");
}

function initPresetManager() {
  const input = $("#pm-input");
  input.accept = INFO.preset_exts.join(",");
  $("#pm-import").addEventListener("click", () => input.click());
  input.addEventListener("change", async () => { const f = [...input.files]; input.value = ""; await importPresets(f); });
  $("#pm-close").addEventListener("click", closePresetManager);
  $("#presets-modal").addEventListener("click", (e) => { if (e.target.id === "presets-modal") closePresetManager(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#presets-modal").hidden) closePresetManager(); });
  $("#pm-folder").addEventListener("click", () =>
    api("/api/open-folder", { path: INFO.presets_folder }).catch((e) => toast(e.message, "error")));
  $("#pm-export-all").addEventListener("click", async () => {
    try {
      const r = await api("/api/presets/export-all", {});
      showPresetSaved(r, `${r.count} preset${r.count === 1 ? "" : "s"}: Lightroom .xmp files, Studio .json files and LUTs, in one .zip.`);
    } catch (e) { toast(e.message, "error"); }
  });
  const modal = $("#presets-modal");
  modal.addEventListener("dragover", (e) => e.preventDefault());
  modal.addEventListener("drop", (e) => { e.preventDefault(); importPresets([...e.dataTransfer.files]); });
}

// =========================================================== PHOTO EDITOR ==

const PHOTO = { imageId: null, name: "", preset: "none", originalUrl: "", editedUrl: "", busy: false, pending: false, edited: false, thumbs: {} };

function rebuildPhotoPresets() {
  if (!PHOTO.imageId) return;
  if (!INFO.presets.some((p) => p.key === PHOTO.preset)) PHOTO.preset = "none";
  buildPresets($("#photo-presets"), PHOTO.thumbs, (key) => { PHOTO.preset = key; applyPhoto(); },
    PHOTO.preset, (gone) => { if (gone === PHOTO.preset) { PHOTO.preset = "none"; applyPhoto(); } rebuildPhotoPresets(); rebuildVideoPresets(); });
}

function photoParams() {
  return {
    image_id: PHOTO.imageId,
    preset: PHOTO.preset,
    strength: Number($("#photo-strength").value) / 100,
    brightness: Number($("#photo-brightness").value),
    contrast: Number($("#photo-contrast").value),
    saturation: Number($("#photo-saturation").value),
  };
}

function resetPhotoUI() {
  Object.assign(PHOTO, { imageId: null, preset: "none", editedUrl: "", edited: false });
  $("#photo-drop").hidden = false;
  $("#photo-view").hidden = true;
  $("#photo-edit").hidden = true;
  $("#photo-save").hidden = true;
  $("#photo-help").hidden = false;
  setUploadProgress($("#photo-drop"), null);
}

function resetPhotoSliders() {
  $("#photo-strength").value = 100;
  ["brightness", "contrast", "saturation"].forEach((k) => ($(`#photo-${k}`).value = 0));
  $$("#photo-edit .slider input").forEach((i) => i.dispatchEvent(new Event("sync")));
}

async function onPhoto(file) {
  if (!INFO.image_in_exts.includes(extOf(file.name))) {
    return toast(`${extOf(file.name) || file.name} isn't a supported image format.`, "error");
  }
  const zone = $("#photo-drop");
  try {
    setUploadProgress(zone, 0);
    const up = await uploadFile("image", file, (f) => setUploadProgress(zone, f));
    const r = await api("/api/image/open", { upload_id: up.upload_id });
    Object.assign(PHOTO, { imageId: r.image_id, name: r.name, preset: "none",
                           originalUrl: r.preview_url, editedUrl: r.preview_url, edited: false });
    zone.hidden = true;
    $("#photo-view").hidden = false;
    $("#photo-help").hidden = true;
    $("#photo-save").hidden = true;
    $("#photo-saved").hidden = true;
    $("#photo-img").src = r.preview_url;
    $("#photo-meta").textContent =
      `${r.name} · ${r.width} × ${r.height}${r.kind ? " · " + r.kind : ""}${r.has_alpha ? " · has transparency" : ""}`;
    PHOTO.thumbs = r.thumbs;
    rebuildPhotoPresets();
    resetPhotoSliders();
    $("#photo-edit").hidden = false;
  } catch (e) {
    toast(e.message, "error");
  } finally {
    setUploadProgress(zone, null);
  }
}

function buildPresets(container, thumbs, onPick, selected = "none", onChange = null) {
  container.innerHTML = "";
  let group = null;
  INFO.presets.forEach((p) => {
    if (p.group !== group) {
      group = p.group;
      if (group) {
        const h = document.createElement("div");
        h.className = "preset-group";
        h.textContent = group;
        container.appendChild(h);
      }
    }
    const b = document.createElement("div");
    b.className = "preset" + (p.key === selected ? " on" : "");
    b.dataset.key = p.key;
    b.tabIndex = 0;
    b.setAttribute("role", "button");
    b.title = p.from ? `${p.label} (imported from ${p.from})` : p.label;
    b.innerHTML = `<img alt=""><span></span>`;
    if (thumbs[p.key]) $("img", b).src = thumbs[p.key];
    $("span", b).textContent = p.label;
    const pick = () => {
      $$(".preset", container).forEach((x) => x.classList.toggle("on", x === b));
      onPick(p.key);
    };
    b.addEventListener("click", pick);
    b.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
    if (p.source === "user") {
      const del = document.createElement("button");
      del.className = "del-preset";
      del.type = "button";
      del.title = "Delete this preset";
      del.textContent = "×";
      del.addEventListener("click", async (e) => {
        e.stopPropagation();
        if (!confirm(`Delete the preset "${p.label}"?`)) return;
        try {
          INFO.presets = (await api("/api/presets/delete", { key: p.key })).presets;
          toast(`Deleted "${p.label}".`, "ok", 3000);
          onChange && onChange(p.key);
        } catch (err) { toast(err.message, "error"); }
      });
      b.appendChild(del);
    }
    container.appendChild(b);
  });
}

/** Import preset files (or .zip packs) and refresh both editors' tiles. */
async function importPresets(files) {
  let lastKey = null, count = 0;
  for (const file of files) {
    if (!INFO.preset_exts.includes(extOf(file.name))) {
      toast(`${file.name}: presets can be ${INFO.preset_exts.join(", ")} files.`, "error", 7000);
      continue;
    }
    try {
      const up = await uploadFile("preset", file);
      const r = await api("/api/presets/import", {
        upload_id: up.upload_id, name: file.name, image_id: PHOTO.imageId, video_id: VID.videoId });
      INFO.presets = r.presets;
      Object.assign(PHOTO.thumbs, r.thumbs_image || {});
      Object.assign(VID.thumbs, r.thumbs_video || {});
      lastKey = r.key;
      count += r.keys.length;
      if (r.problems.length) toast(`${r.problems.length} preset(s) in ${file.name} couldn't be used: ${r.problems.slice(0, 2).join("; ")}`, "info", 9000);
    } catch (e) {
      toast(`${file.name}: ${e.message}`, "error", 8000);
    }
  }
  if (count) toast(`Imported ${count} preset${count === 1 ? "" : "s"}.`, "ok");
  rebuildPhotoPresets(); rebuildVideoPresets();
  if (!$("#presets-modal").hidden) renderPresetManager();
  return lastKey;
}

/** Import / save-as-preset wiring shared by the Photo and Video editors. */
function wirePresetTools(kind, state, params, rebuild, apply) {
  const input = $(`#${kind}-preset-input`);
  input.accept = INFO.preset_exts.join(",");
  $(`#${kind}-import`).addEventListener("click", () => input.click());
  $(`#${kind}-manage`).addEventListener("click", openPresetManager);
  input.addEventListener("change", async () => {
    const files = [...input.files];
    input.value = "";
    const lastKey = await importPresets(files);
    if (lastKey) {
      state.preset = lastKey;
      rebuild();
      apply();
    }
  });
  const box = $(`#${kind}-save-preset`);
  const form = $(".save-preset-form", box);
  const openBtn = $('[data-act="open"]', box);
  const nameIn = $("input", form);
  const close = () => { form.hidden = true; openBtn.hidden = false; };
  openBtn.addEventListener("click", () => {
    const label = (INFO.presets.find((x) => x.key === state.preset) || {}).label;
    nameIn.value = state.preset === "none" ? "" : `${label} (my version)`;
    form.hidden = false; openBtn.hidden = true; nameIn.focus(); nameIn.select();
  });
  $('[data-act="cancel"]', form).addEventListener("click", close);
  const save = async () => {
    const p = params();
    const body = { name: nameIn.value.trim(), base: state.preset, strength: p.strength ?? 1,
                   brightness: p.brightness, contrast: p.contrast, saturation: p.saturation,
                   image_id: PHOTO.imageId, video_id: VID.videoId };
    try {
      const r = await api("/api/presets/save", body);
      INFO.presets = r.presets;
      Object.assign(PHOTO.thumbs, r.thumbs_image || {});
      Object.assign(VID.thumbs, r.thumbs_video || {});
      state.preset = r.key;
      close();
      toast(`Saved the preset "${body.name}". It's in both editors now.`, "ok");
      if (kind === "photo") resetPhotoSliders(); else resetVideoSliders();
      rebuildPhotoPresets(); rebuildVideoPresets();
      rebuild();
      apply();
    } catch (e) {
      toast(e.message, "error");
    }
  };
  $('[data-act="save"]', form).addEventListener("click", save);
  nameIn.addEventListener("keydown", (e) => { if (e.key === "Enter") save(); if (e.key === "Escape") close(); });
}

async function applyPhoto() {
  if (!PHOTO.imageId) return;
  if (PHOTO.busy) { PHOTO.pending = true; return; }  // apply the latest settings once free
  PHOTO.busy = true;
  $("#photo-busy").hidden = false;
  try {
    const r = await api("/api/image/apply", photoParams());
    PHOTO.editedUrl = r.preview_url;
    $("#photo-img").src = r.preview_url;
    PHOTO.edited = true;
    showPhotoSave();
  } catch (e) {
    toast(e.message, "error");
  } finally {
    PHOTO.busy = false;
    $("#photo-busy").hidden = true;
    if (PHOTO.pending) { PHOTO.pending = false; applyPhoto(); }
  }
}

function showPhotoSave() {
  const card = $("#photo-save");
  const label = (INFO.presets.find((p) => p.key === PHOTO.preset) || { label: "edited" }).label;
  const suggested = `${stemOf(PHOTO.name)}${PHOTO.preset === "none" ? "_edited" : "_" + label.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`;
  const nameInput = $("#photo-name");
  if (!nameInput.dataset.touched) nameInput.value = suggested;
  $("#photo-saved").hidden = true;
  if (card.hidden) {
    card.hidden = false;
    card.classList.remove("reveal"); void card.offsetWidth; card.classList.add("reveal");
  }
}

async function savePhoto() {
  const name = $("#photo-name").value.trim();
  if (!name) return toast("Type a file name first.", "error");
  const btn = $("#photo-save-btn");
  btn.disabled = true;
  try {
    const r = await api("/api/image/save", {
      image_id: PHOTO.imageId, filename: name,
      format: $("#photo-format").value, quality: Number($("#photo-quality").value),
    });
    const box = $("#photo-saved");
    box.innerHTML = "";
    box.appendChild(savedBox(r, r.note));
    box.hidden = false;
    toast(`Saved ${r.name}`, "ok");
  } catch (e) {
    toast(e.message, "error");
  } finally {
    btn.disabled = false;
  }
}

// =========================================================== VIDEO EDITOR ==

const VID = { videoId: null, name: "", info: null, preset: "none", originalUrl: "", editedUrl: "",
              job: null, dirty: false, lastApplied: null, thumbs: {} };

function rebuildVideoPresets() {
  if (!VID.videoId) return;
  if (!INFO.presets.some((p) => p.key === VID.preset)) VID.preset = "none";
  buildPresets($("#video-presets"), VID.thumbs, (key) => { VID.preset = key; applyVideo(); },
    VID.preset, (gone) => { if (gone === VID.preset) { VID.preset = "none"; markVideoDirty(true); } rebuildVideoPresets(); rebuildPhotoPresets(); });
}

function resetVideoSliders() {
  ["brightness", "contrast", "saturation"].forEach((k) => ($(`#video-${k}`).value = 0));
  $$("#video-edit .slider input").forEach((el) => el.dispatchEvent(new Event("sync")));
}

function videoParams() {
  return {
    video_id: VID.videoId,
    preset: VID.preset,
    brightness: Number($("#video-brightness").value),
    contrast: Number($("#video-contrast").value),
    saturation: Number($("#video-saturation").value),
    aspect: $("#video-aspect .on").dataset.a,
    trim_start: Number($("#video-trim-start").value) || 0,
    trim_end: Number($("#video-trim-end").value) || 0,
    youtube_ready: $("#video-yt").checked,
  };
}

function resetVideoUI() {
  Object.assign(VID, { videoId: null, editedUrl: "", dirty: false, lastApplied: null });
  $("#video-drop").hidden = false;
  $("#video-view").hidden = true;
  $("#video-edit").hidden = true;
  $("#video-save").hidden = true;
  $("#video-help").hidden = false;
  $("#video-player").removeAttribute("src");
  setUploadProgress($("#video-drop"), null);
}

function videoBusy(text, fraction) {
  const busy = $("#video-busy");
  if (text == null) { busy.hidden = true; $("#nav-busy-video").hidden = true; return; }
  busy.hidden = false;
  $("#nav-busy-video").hidden = false;
  $("#video-busy-text").textContent = text;
  const bar = $("#video-busy-bar");
  bar.parentElement.classList.toggle("indeterminate", fraction == null);
  bar.style.width = fraction == null ? "" : `${Math.round(fraction * 100)}%`;
}

function setWhich(which) {
  const player = $("#video-player");
  const url = which === "edited" ? VID.editedUrl : VID.originalUrl;
  $$("#video-which button").forEach((b) => b.classList.toggle("on", b.dataset.w === which));
  if (!url || player.dataset.which === which) return;
  player.dataset.which = which;
  player.src = url;
}

async function onVideo(file) {
  if (!INFO.video_in_exts.includes(extOf(file.name))) {
    return toast(`${extOf(file.name) || file.name} isn't a supported video format.`, "error");
  }
  const zone = $("#video-drop");
  try {
    setUploadProgress(zone, 0);
    const up = await uploadFile("video", file, (f) => setUploadProgress(zone, f));
    setUploadProgress(zone, null);
    zone.hidden = true;
    $("#video-help").hidden = true;
    $("#video-view").hidden = false;
    $("#video-save").hidden = true;
    $("#video-edit").hidden = true;
    $("#video-player").removeAttribute("src");
    $("#video-meta").textContent = `${up.name} · ${fmtBytes(up.size)}`;
    videoBusy("Getting your video ready", null);
    const { job_id } = await api("/api/video/open", { upload_id: up.upload_id });
    const job = await pollJob(job_id, (j) => videoBusy(j.detail || "Getting your video ready", j.progress), 500);
    videoBusy(null);
    if (job.status !== "done") throw new Error(job.error || "Couldn't open that video.");
    const r = job.result;
    Object.assign(VID, { videoId: r.video_id, name: r.name, info: r.info, preset: "none",
                         originalUrl: r.preview_url, editedUrl: "", dirty: false, lastApplied: null });
    const player = $("#video-player");
    player.dataset.which = "";
    setWhich("original");
    $('#video-which [data-w="edited"]').disabled = true;
    const i = r.info;
    $("#video-meta").textContent =
      `${r.name} · ${i.width}×${i.height} · ${fmtDuration(i.duration)}${i.has_audio ? "" : " · no sound"}`;
    VID.thumbs = r.thumbs;
    rebuildVideoPresets();
    ["brightness", "contrast", "saturation"].forEach((k) => ($(`#video-${k}`).value = 0));
    $$("#video-edit .slider input").forEach((el) => el.dispatchEvent(new Event("sync")));
    $$("#video-aspect button").forEach((b) => b.classList.toggle("on", b.dataset.a === "keep"));
    $("#video-trim-start").value = 0;
    $("#video-trim-end").value = i.duration.toFixed(1);
    $("#video-trim-start").max = $("#video-trim-end").max = i.duration.toFixed(1);
    $("#video-yt").checked = true;
    $("#video-yt").closest(".toggle").hidden = !i.has_audio;
    markVideoDirty(false);
    $("#video-edit").hidden = false;
  } catch (e) {
    videoBusy(null);
    toast(e.message, "error", 8000);
    resetVideoUI();
  }
}

function markVideoDirty(dirty) {
  VID.dirty = dirty;
  $("#video-apply").disabled = !dirty || !!VID.job;
  $("#video-apply-hint").textContent = dirty ? "Changes aren't applied yet." : "";
}

async function applyVideo() {
  if (!VID.videoId || VID.job) return;
  const params = videoParams();
  if (params.trim_end && params.trim_end <= params.trim_start) {
    return toast("The end time has to be after the start time.", "error");
  }
  VID.job = true;
  markVideoDirty(false);
  $$("#video-edit button, #video-edit input").forEach((el) => (el.disabled = true));
  try {
    const { job_id } = await api("/api/video/apply", params);
    VID.job = job_id;
    videoBusy("Applying your edits", 0);
    const job = await pollJob(job_id, (j) => videoBusy(j.detail || "Applying your edits", j.progress), 500);
    if (job.status !== "done") throw new Error(job.error || "Couldn't apply the edits.");
    VID.editedUrl = job.result.preview_url;
    VID.lastApplied = params;
    $('#video-which [data-w="edited"]').disabled = false;
    $("#video-player").dataset.which = "";
    setWhich("edited");
    showVideoSave();
  } catch (e) {
    toast(e.message, "error", 8000);
    markVideoDirty(true);
  } finally {
    VID.job = null;
    videoBusy(null);
    $$("#video-edit button, #video-edit input").forEach((el) => (el.disabled = false));
    $("#video-apply").disabled = !VID.dirty;
  }
}

function showVideoSave() {
  const card = $("#video-save");
  const label = (INFO.presets.find((p) => p.key === VID.preset) || { label: "edited" }).label;
  const suggested = `${stemOf(VID.name)}${VID.preset === "none" ? "_edited" : "_" + label.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`;
  const nameInput = $("#video-name");
  if (!nameInput.dataset.touched) nameInput.value = suggested;
  $("#video-saved").hidden = true;
  if (card.hidden) {
    card.hidden = false;
    card.classList.remove("reveal"); void card.offsetWidth; card.classList.add("reveal");
  }
}

async function saveVideo() {
  const name = $("#video-name").value.trim();
  if (!name) return toast("Type a file name first.", "error");
  if (VID.dirty) {
    // Changes made since the last Apply - apply them first so the saved
    // file matches what's set on screen.
    toast("Applying your latest changes before saving…");
    await applyVideo();
    if (VID.dirty) return;  // applying failed - the error was already shown
  }
  const btn = $("#video-save-btn");
  btn.disabled = true;
  $("#video-saved").hidden = true;
  const prog = $("#video-save-progress");
  try {
    const fmt = $("#video-format").value;
    const { job_id } = await api("/api/video/save", { video_id: VID.videoId, filename: name, format: fmt });
    prog.hidden = false;
    $("#nav-busy-video").hidden = false;
    $("#video-save-cancel").onclick = () => api(`/api/jobs/${job_id}/cancel`, {});
    const job = await pollJob(job_id, (j) => {
      $("#video-save-bar").style.width = `${Math.round(j.progress * 100)}%`;
      $("#video-save-text").textContent = `${j.detail || "Saving"} · ${Math.round(j.progress * 100)}%`;
    }, 500);
    if (job.status === "cancelled") return toast("Saving was cancelled.");
    if (job.status !== "done") throw new Error(job.error || "Couldn't save the video.");
    const box = $("#video-saved");
    box.innerHTML = "";
    box.appendChild(savedBox(job.result));
    box.hidden = false;
    toast(`Saved ${job.result.name}`, "ok");
  } catch (e) {
    toast(e.message, "error", 8000);
  } finally {
    prog.hidden = true;
    $("#nav-busy-video").hidden = true;
    btn.disabled = false;
  }
}

// ================================================================== init ==

function wireSliders(scope, onChange, suffix = {}) {
  $$(`${scope} .slider input[type=range]`).forEach((input) => {
    const out = $(`#${input.id}-out`);
    const sync = () => {
      const v = Number(input.value);
      const s = suffix[input.id];
      out.textContent = s !== undefined ? `${v}${s}` : (v > 0 ? `+${v}` : `${v}`);
    };
    input.addEventListener("input", () => { sync(); onChange && onChange(); });
    input.addEventListener("sync", sync);
    sync();
  });
}

function fillSelect(select, items) {
  select.innerHTML = "";
  items.forEach(({ value, label }) => {
    const o = document.createElement("option");
    o.value = value;
    o.textContent = label;
    select.appendChild(o);
  });
}

async function init() {
  try {
    INFO = await api("/api/info");
  } catch (e) {
    document.body.innerHTML = `<p style="padding:40px;font-size:18px">Studio couldn't start: ${e.message}</p>`;
    return;
  }

  // tabs
  $$(".nav-btn").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
  showTab(recall("studio.tab") || "generate");

  // ---- generator
  $("#gen-formats").textContent = INFO.script_exts.map((e) => e.slice(1)).join(" · ");
  $("#gen-input").accept = INFO.script_exts.join(",");
  setupDropzone($("#gen-drop"), $("#gen-input"), onScript);
  $("#gen-reset").addEventListener("click", genResetUI);
  $("#gen-format-yes").addEventListener("click", () => prepareScript(true));
  $("#gen-asis-yes").addEventListener("click", () => prepareScript(false));
  $("#gen-format-no").addEventListener("click", () =>
    toast("No problem. Fix the file yourself and import it again, or press ✓ to let Studio format it.", "info", 7000));
  fillSelect($("#gen-voice"), INFO.voices.map((v) => ({ value: v.id, label: v.label })));
  const savedVoice = recall("studio.voice");
  if (savedVoice && INFO.voices.some((v) => v.id === savedVoice)) $("#gen-voice").value = savedVoice;
  $("#gen-voice").addEventListener("change", () => {
    store("studio.voice", $("#gen-voice").value);
    if (GEN.projectId) $("#tile-voice").textContent = $("#gen-voice").selectedOptions[0].textContent.split(" ")[0];
  });
  fillSelect($("#gen-workflow"), INFO.workflows.length
    ? INFO.workflows.map((w) => ({ value: w, label: WORKFLOW_LABELS[w] || w }))
    : [{ value: "", label: "No exported workflow found" }]);
  const savedWf = recall("studio.workflow");
  if (savedWf && INFO.workflows.includes(savedWf)) $("#gen-workflow").value = savedWf;
  $("#gen-workflow").addEventListener("change", () => store("studio.workflow", $("#gen-workflow").value));
  $("#gen-key").placeholder = INFO.pexels_key_set ? "Already set on this PC" : "Paste your Pexels key";
  $$("#gen-visuals button").forEach((b) => b.addEventListener("click", () => setVisuals(b.dataset.v)));
  initStylePicker();
  initMotion();
  initQuality();
  initServer();
  initCluster();
  initClusterQuality();
  initFinish();
  $("#cq-clear").addEventListener("click", () => queueAction("clear", ""));
  refreshQueue();
  initMusic();
  initThumbs();
  initPresetManager();
  initShotEditor();
  setVisuals(INFO.workflows.length ? "ai" : "test");
  $("#gen-start").addEventListener("click", startGeneration);
  $("#gen-cancel").addEventListener("click", async () => {
    if (!GEN.jobId || !confirm("Stop generating this video?")) return;
    try { await api(`/api/jobs/${GEN.jobId}/cancel`, {}); } catch (e) { toast(e.message, "error"); }
  });
  $("#gen-another").addEventListener("click", () => {
    hideScene();
    genResetUI();
    $("#gen-running").hidden = true;
    $("#gen-idle").hidden = false;
    window.scrollTo({ top: 0, behavior: "smooth" });
  });
  $("#scene-close").addEventListener("click", hideScene);
  $("#scene-pause").addEventListener("click", togglePause);
  $("#gen-pause").addEventListener("click", togglePause);
  loadUnfinished();
  $("#scene-focus").addEventListener("click", () =>
    setFocus(!$("#gen-scene").classList.contains("focus")));
  $("#scene-watch").addEventListener("click", () => {
    setFocus(false);
    $("#gen-result").scrollIntoView({ behavior: "smooth", block: "center" });
    $("#gen-video").play().catch(() => {});
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && $("#gen-scene").classList.contains("focus")) setFocus(false);
  });
  const lastJob = recall("studio.genJob");  // pick a running generation back up after a refresh
  if (lastJob) {
    api(`/api/jobs/${lastJob}`).then((j) => j.status === "running" ? followGeneration(lastJob)
      : store("studio.genJob", null)).catch(() => store("studio.genJob", null));
  }

  // ---- photo editor
  $("#photo-formats").textContent = "jpg · png · heic · webp · tiff · psd · avif · jxl and more  —  " +
    "camera RAW: cr2 · cr3 · nef · arw · dng · raf · orf · rw2 · pef and more";
  $("#photo-input").accept = "image/*," + INFO.image_in_exts.join(",");
  setupDropzone($("#photo-drop"), $("#photo-input"), onPhoto);
  wireSliders("#photo-edit", debounce(applyPhoto, 250), { "photo-strength": "%" });
  wireSliders("#photo-save", null, { "photo-quality": "" });
  $("#photo-reset").addEventListener("click", () => {
    PHOTO.preset = "none";
    $$("#photo-presets .preset").forEach((b) => b.classList.toggle("on", b.dataset.key === "none"));
    resetPhotoSliders();
    applyPhoto();
  });
  $("#photo-new").addEventListener("click", resetPhotoUI);
  wirePresetTools("photo", PHOTO, photoParams, () => { rebuildPhotoPresets(); rebuildVideoPresets(); }, applyPhoto);
  const cmp = $("#photo-compare");
  const showOriginal = (on) => { if (PHOTO.imageId) $("#photo-img").src = on ? PHOTO.originalUrl : PHOTO.editedUrl; };
  cmp.addEventListener("pointerdown", () => showOriginal(true));
  ["pointerup", "pointerleave", "pointercancel"].forEach((ev) => cmp.addEventListener(ev, () => showOriginal(false)));
  cmp.addEventListener("keydown", (e) => { if (e.key === " " || e.key === "Enter") showOriginal(true); });
  cmp.addEventListener("keyup", () => showOriginal(false));
  fillSelect($("#photo-format"), INFO.image_out_formats.map((f) => ({ value: f, label: f.toUpperCase() })));
  const syncQuality = () => ($("#photo-quality-field").hidden = !["jpg", "webp", "avif"].includes($("#photo-format").value));
  $("#photo-format").addEventListener("change", syncQuality);
  syncQuality();
  $("#photo-name").addEventListener("input", (e) => (e.target.dataset.touched = "1"));
  $("#photo-save-btn").addEventListener("click", savePhoto);
  $("#photo-name").addEventListener("keydown", (e) => e.key === "Enter" && savePhoto());

  // ---- video editor
  $("#video-formats").textContent = INFO.video_in_exts.map((e) => e.slice(1)).join(" · ");
  setupDropzone($("#video-drop"), $("#video-input"), onVideo);
  wireSliders("#video-edit", () => markVideoDirty(true));
  $$("#video-aspect button").forEach((b) => b.addEventListener("click", () => {
    $$("#video-aspect button").forEach((x) => x.classList.toggle("on", x === b));
    markVideoDirty(true);
  }));
  ["#video-trim-start", "#video-trim-end", "#video-yt"].forEach((s) =>
    $(s).addEventListener("change", () => markVideoDirty(true)));
  $$(".set-now").forEach((b) => b.addEventListener("click", (e) => {
    e.preventDefault();
    const player = $("#video-player");
    if (player.dataset.which !== "original") {
      setWhich("original");
      return toast("Switched to the original video. Play it to the moment you want, then press again.");
    }
    $(b.dataset.set === "start" ? "#video-trim-start" : "#video-trim-end").value = player.currentTime.toFixed(1);
    markVideoDirty(true);
  }));
  $("#video-apply").addEventListener("click", applyVideo);
  $("#video-reset").addEventListener("click", () => {
    VID.preset = "none";
    $$("#video-presets .preset").forEach((b) => b.classList.toggle("on", b.dataset.key === "none"));
    ["brightness", "contrast", "saturation"].forEach((k) => ($(`#video-${k}`).value = 0));
    $$("#video-edit .slider input").forEach((el) => el.dispatchEvent(new Event("sync")));
    $$("#video-aspect button").forEach((b) => b.classList.toggle("on", b.dataset.a === "keep"));
    if (VID.info) {
      $("#video-trim-start").value = 0;
      $("#video-trim-end").value = VID.info.duration.toFixed(1);
    }
    markVideoDirty(true);
  });
  $$("#video-which button").forEach((b) => b.addEventListener("click", () => setWhich(b.dataset.w)));
  $("#video-new").addEventListener("click", resetVideoUI);
  wirePresetTools("video", VID, videoParams, () => { rebuildVideoPresets(); rebuildPhotoPresets(); }, applyVideo);
  fillSelect($("#video-format"), INFO.video_out_formats.map((f) => ({ value: f.key, label: f.label })));
  $("#video-name").addEventListener("input", (e) => (e.target.dataset.touched = "1"));
  $("#video-save-btn").addEventListener("click", saveVideo);
  $("#video-name").addEventListener("keydown", (e) => e.key === "Enter" && saveVideo());

  // stop the browser opening files dropped outside a dropzone
  ["dragover", "drop"].forEach((ev) => window.addEventListener(ev, (e) => {
    if (!e.target.closest(".dropzone")) e.preventDefault();
  }));

  // Warn before closing the window/tab mid-generation (the pywebview app
  // window asks natively instead, so skip it there).
  window.addEventListener("beforeunload", (e) => {
    if (window.pywebview) return;
    if ($("#gen-running").dataset.status === "running") { e.preventDefault(); e.returnValue = ""; }
  });

  initComfyPop();
  initPhonePop();
  refreshComfy();
}

init();
