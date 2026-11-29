// KlipYerOnline desktop UI. Tanpa framework: Tauri memberi window.__TAURI__ (withGlobalTauri).
const { invoke, convertFileSrc } = window.__TAURI__.core;
const { listen } = window.__TAURI__.event;

const $ = (id) => document.getElementById(id);
const state = { status: null, projects: [], current: null, job: null, logLines: 0 };

// ---------- util ----------
function ytId(url) {
  const m = String(url).match(/(?:v=|youtu\.be\/|\/live\/|\/shorts\/|\/embed\/)([\w-]{11})/);
  return m ? m[1] : null;
}
const thumb = (id) => (id ? `https://i.ytimg.com/vi/${id}/mqdefault.jpg` : "");

function dur(s) {
  s = Math.round(Number(s) || 0);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), ss = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

function ago(sec) {
  const d = Date.now() / 1000 - sec;
  if (d < 60) return "baru saja";
  if (d < 3600) return `${Math.floor(d / 60)} menit lalu`;
  if (d < 86400) return `${Math.floor(d / 3600)} jam lalu`;
  return new Date(sec * 1000).toLocaleDateString("id-ID", { day: "numeric", month: "short", year: "numeric" });
}

let toastTimer;
function toast(msg, bad = false) {
  const t = $("toast");
  const wasHidden = t.hidden;
  t.textContent = msg;
  t.className = "toast" + (bad ? " bad" : "");
  if (wasHidden) fx.enter(t);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => fx.leave(t), bad ? 6000 : 2500);
}

async function call(cmd, args) {
  try {
    return await invoke(cmd, args);
  } catch (e) {
    toast(String(e), true);
    throw e;
  }
}

// ---------- status ----------
async function loadStatus() {
  const s = (state.status = await call("status"));
  const chips = [
    [s.python_ok, s.venv ? "Python .venv" : "Python (tanpa .venv)"],
    [s.ffmpeg, "ffmpeg"],
    [s.node, "Node.js"],
    [s.llm.length ? true : null, s.llm.length ? `LLM: ${s.llm.join(" → ")}` : "LLM: heuristik"],
    [s.youtube ? true : null, s.youtube ? "Upload YouTube siap" : "Upload YouTube belum disetel"],
  ];
  $("chips").replaceChildren(...chips.map(([ok, label]) => {
    const c = document.createElement("span");
    c.className = "chip " + (ok === true ? "ok" : ok === false ? "bad" : "");
    c.textContent = label;
    return c;
  }));
  $("settings-dot").hidden = s.python_ok && s.ffmpeg;
  if (s.busy) showJob(s.busy.label, s.busy.kind);
  updateUploadButtons();
}

// ---------- job ----------
const STAGES = ["Metadata", "Transkrip", "Cari momen", "Pilih clip", "Render"];
const job = { stage: 0, pct: 0, durMin: 0 };

function showJob(label, kind) {
  state.job = { label, kind };
  state.lastError = null;
  $("err-card").hidden = true;
  Object.assign(job, { stage: 0, pct: 2, durMin: 0 });
  if ($("job").hidden) fx.enter($("job"));
  const vid = kind === "pipeline" ? ytId(label) : label.split(" ")[1];
  $("job-title").textContent = kind === "upload" ? `Upload ke YouTube (${vid})`
    : kind === "rerender" ? `Render ulang clip ${label.split(" ")[2]}` : label;
  $("job-thumb").src = thumb(vid) || "";
  $("job-last").textContent = "";
  $("stages").hidden = kind !== "pipeline";
  renderStages();
  setBusy(true);
}

function renderStages() {
  $("stages").replaceChildren(...STAGES.map((name, i) => {
    const s = document.createElement("span");
    s.className = "stage" + (i < job.stage ? " done" : i === job.stage ? " now" : "");
    s.textContent = name;
    return s;
  }));
  const pct = Math.min(job.pct, 100);
  fx.bar($("bar-fill"), pct / 100);
  $("job-pct").textContent = state.job?.kind === "pipeline" ? `${Math.round(pct)}%` : "";
}

// Tebak tahap dari baris log pipeline (src/pipeline.py, src/scan.py).
function trackProgress(line) {
  let m;
  if ((m = line.match(/\] (.+) \((.+), (\d+):(\d\d):(\d\d)\)$/)) && job.stage === 0) {
    $("job-title").textContent = m[1];
    job.durMin = (+m[3] * 3600 + +m[4] * 60 + +m[5]) / 60;
    job.pct = 5;
  } else if ((m = line.match(/transkrip (\d+)-(\d+) menit/))) {
    job.stage = 1;
    job.pct = 5 + 40 * Math.min(+m[2] / (job.durMin || +m[2]), 1);
  } else if (/transkrip seluruh video|satu per satu/.test(line)) {
    job.stage = 1; job.pct = Math.max(job.pct, 6);
  } else if (/ scan \d|kandidat \(/.test(line)) {
    job.stage = 2; job.pct = Math.max(job.pct, 48);
  } else if (/refine \(/.test(line)) {
    job.stage = 3; job.pct = 62;
  } else if ((m = line.match(/render clip (\d+)\/(\d+)/))) {
    job.stage = 4; job.pct = 70 + (30 * +m[1]) / +m[2];
  } else if (/facecam:/.test(line)) {
    job.stage = 4; job.pct = Math.max(job.pct, 70);
  } else {
    return;
  }
  renderStages();
}

function setBusy(busy) {
  $("go").disabled = busy;
  $("go-label").textContent = busy ? "Sedang jalan..." : "Buat clip";
  updateUploadButtons();
}

function appendLog(line, err) {
  const pre = $("logs-body");
  const atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 8;
  const span = document.createElement("span");
  if (err) span.className = "err";
  span.textContent = line + "\n";
  pre.append(span);
  if (++state.logLines > 3000) { pre.firstChild.remove(); state.logLines--; }
  $("logs-count").textContent = `(${state.logLines})`;
  if (atBottom) pre.scrollTop = pre.scrollHeight;
}

// ---------- kartu error (baris KLIP_ERROR dari src/errors.py) ----------
const SETTINGS_CODES = new Set(["YT_SIGNIN", "YT_FORBIDDEN"]);
function showError(err) {
  $("err-title").textContent = err.title || "Terjadi kesalahan";
  $("err-hint").textContent = err.hint || "Lihat log untuk detailnya.";
  $("err-tech").textContent = err.technical || "";
  $("err-settings").hidden = !SETTINGS_CODES.has(err.code);
  $("err-card").hidden = false;
}
$("err-close").addEventListener("click", () => ($("err-card").hidden = true));
$("err-log").addEventListener("click", () => $("logs").classList.remove("collapsed"));
$("err-settings").addEventListener("click", () => window.dispatchEvent(new Event("open-settings")));

listen("job-log", ({ payload }) => {
  if (payload.line.startsWith("KLIP_MANUAL ")) {
    try {
      const m = JSON.parse(payload.line.slice(12));
      const parts = m.prompt.split(/[\\/]/);
      state.manualPending = { videoId: parts[parts.length - 2], n: m.candidates };
    } catch { /* abaikan */ }
    return;
  }
  if (payload.line.startsWith("KLIP_ERROR ")) {
    try { state.lastError = JSON.parse(payload.line.slice(11)); } catch { /* baris rusak: abaikan */ }
    return;
  }
  appendLog(payload.line, payload.err);
  if (!payload.err || !/^\s*\d+%\|/.test(payload.line)) $("job-last").textContent = payload.line;
  if (payload.kind === "pipeline") trackProgress(payload.line);
});

listen("job-done", async ({ payload }) => {
  const ok = payload.code === 0;
  const wasUpload = payload.kind === "upload";
  state.job = null;
  fx.leave($("job"));
  setBusy(false);
  appendLog(`--- selesai (kode ${payload.code ?? "dibatalkan"}) ---`, !ok);
  if (ok && state.manualPending) {     // fase 1 AI manual selesai: tampilkan prompt, tunggu jawaban
    const m = state.manualPending;
    state.manualPending = null;
    await showManual(m);
    return;
  }
  if (ok) {
    toast(wasUpload ? "Upload selesai" : payload.kind === "rerender" ? "Clip sudah dirender ulang" : "Clip siap!");
  } else if (state.lastError && payload.kind === "rerender") {
    toast(state.lastError.hint || state.lastError.title, true);   // tetap di halaman project
  } else if (state.lastError) {
    showError(state.lastError);
    if (state.lastError.code === "MANUAL_ANSWER") $("manual-card").hidden = false;
    show("home");
  } else {
    toast(payload.code == null ? "Job dibatalkan" : "Job berhenti. Lihat log untuk detailnya.", true);
    if (payload.code != null) $("logs").classList.remove("collapsed");
  }
  state.lastError = null;
  await loadProjects();
  if (ok && payload.kind === "pipeline" && state.projects[0]) openProject(state.projects[0].id);
  else if (state.current) openProject(state.current.id);
});

$("job-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("form-error").hidden = true;
  const url = $("url").value.trim();
  const label = url;
  const opts = {
    url,
    top: Math.max(1, Math.min(50, parseInt($("top").value, 10) || 3)),
    effects: $("effects").value,
    quick: $("quick").checked,
    cuts: $("cuts").checked,
    layout: $("layout").value,
    captions: $("captions").value,
    manual: $("manual").checked,
    hook: $("hook").checked,
    title: $("show-title").checked,
    note: $("show-note").checked,
    zoom: $("zoom").checked,
    cut_pad: $("cut-pad").value,
  };
  const lk = looks.main.get();
  Object.assign(opts, { font: lk.font, cap_color: lk.color, cap_size: lk.size, cap_motion: lk.motion, upper: lk.upper });
  try {
    await invoke("start_pipeline", { opts });
    state.lastOpts = opts;
    $("manual-card").hidden = true;
    $("logs-body").replaceChildren();
    state.logLines = 0;
    showJob(label, "pipeline");
    $("url").value = "";
  } catch (err) {
    $("form-error").textContent = String(err);
    $("form-error").hidden = false;
  }
});

$("cancel").addEventListener("click", () => call("cancel"));
$("logs-toggle").addEventListener("click", () => $("logs").classList.toggle("collapsed"));

// ---------- AI manual (salin prompt -> chat AI -> tempel jawaban) ----------
async function showManual(m) {
  state.manualPrompt = await call("manual_prompt", { videoId: m.videoId });
  $("mn-count").textContent = `${m.n} kandidat momen`;
  $("mn-answer").value = "";
  $("manual-card").hidden = false;
  show("home");
  toast("Prompt siap. Ikuti tiga langkahnya.");
}
$("mn-copy").addEventListener("click", async () => {
  await navigator.clipboard.writeText(state.manualPrompt || "");
  toast("Perintah disalin");
});
$("mn-gpt").addEventListener("click", () => call("open", { target: "https://chatgpt.com/" }));
$("mn-gemini").addEventListener("click", () => call("open", { target: "https://gemini.google.com/app" }));
$("mn-close").addEventListener("click", () => ($("manual-card").hidden = true));
$("mn-go").addEventListener("click", async () => {
  const answer = $("mn-answer").value.trim();
  if (!answer) return toast("Tempel jawaban AI dulu", true);
  if (!answer.includes("{")) return toast("Jawabannya belum berisi JSON. Tempel seluruh jawaban AI.", true);
  if (!state.lastOpts) return toast("Mulai lagi dari kotak link di atas", true);
  const opts = { ...state.lastOpts, manual: true, answer };
  await call("start_pipeline", { opts });
  $("manual-card").hidden = true;
  $("logs-body").replaceChildren();
  state.logLines = 0;
  showJob(opts.url, "pipeline");
});

// ---------- editor clip (judul, gaya caption, teks caption -> render ulang) ----------
async function openEditor(p, n) {
  const d = await call("clip_lines", { videoId: p.id, n });
  if (!d.lines) return toast("Clip ini belum bisa diedit", true);
  state.editing = { videoId: p.id, n, lines: d.lines.length };
  $("ed-head").textContent = `Edit clip #${n}`;
  $("ed-title").value = d.title || "";
  $("ed-captions").value = d.captions || "karaoke";
  $("ed-show-title").checked = d.show_title !== false;
  $("ed-show-note").checked = d.show_note !== false;
  $("ed-note-wrap").hidden = !d.has_note;          // clip tanpa catatan: toggle tidak berguna
  $("ed-zoom").checked = d.zoom !== false;
  looks.edit.set(d.look);
  $("ed-lines").value = d.lines.join("\n");
  $("ed-info").textContent = `${d.lines.length} baris`;
  $("edit-wrap").hidden = false;
  fx.enter($("edit-wrap").firstElementChild, "dialog");
  fx.lock(true);
  $("ed-title").focus();
}
function closeEditor() {
  state.editing = null;
  fx.lock(false);
  fx.leave($("edit-wrap"), "dialog");
}
$("ed-close").addEventListener("click", closeEditor);
$("edit-wrap").addEventListener("click", (e) => { if (e.target === $("edit-wrap")) closeEditor(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("edit-wrap").hidden) closeEditor(); });
$("ed-lines").addEventListener("input", () => {
  const n = $("ed-lines").value.split("\n").length, want = state.editing?.lines;
  $("ed-info").textContent = n === want ? `${n} baris` : `${n} baris (harus ${want}, jangan tambah atau hapus baris)`;
});
$("ed-go").addEventListener("click", async () => {
  const ed = state.editing;
  const lines = $("ed-lines").value.split("\n");
  if (lines.length !== ed.lines) return toast(`Jumlah baris harus ${ed.lines}`, true);
  const edit = { title: $("ed-title").value.trim(), captions: $("ed-captions").value, lines,
                 show_title: $("ed-show-title").checked, show_note: $("ed-show-note").checked, zoom: $("ed-zoom").checked, look: looks.edit.get() };
  await call("start_rerender", { videoId: ed.videoId, n: ed.n, edit });
  closeEditor();
  $("logs-body").replaceChildren();
  state.logLines = 0;
  showJob(`edit ${ed.videoId} ${ed.n}`, "rerender");
  $("logs").classList.remove("collapsed");
  toast("Render ulang dimulai");
});

// ---------- project ----------
const RECENT = 4;
function projectCard(p) {
  const el = $("tpl-project").content.firstElementChild.cloneNode(true);
  el.querySelector("img").src = thumb(p.video || p.id);
  el.querySelector(".count").textContent = `${p.clips.length} clip`;
  el.querySelector(".p-title").textContent = p.title || p.id;
  el.querySelector(".p-sub").textContent = `${p.channel || ""} · ${ago(p.mtime)}`;
  el.addEventListener("click", () => openProject(p.id));
  return el;
}

async function loadProjects() {
  state.projects = await call("projects");
  const ps = state.projects;
  $("projects").replaceChildren(...ps.map(projectCard));
  $("recent").replaceChildren(...ps.slice(0, RECENT).map(projectCard));
  $("empty").hidden = $("empty-all").hidden = ps.length > 0;
  $("nav-count").textContent = ps.length || "";
  // ringkasan angka di Beranda
  const clips = ps.flatMap((p) => p.clips);
  fx.count($("kpi-projects"), ps.length);
  fx.count($("kpi-clips"), clips.filter((c) => c.exists).length);
  fx.count($("kpi-dur"), clips.reduce((a, c) => a + (c.duration || 0), 0), dur);
  fx.count($("kpi-yt"), clips.filter((c) => c.youtube_id).length);
  fx.reveal(document.querySelectorAll(".view:not([hidden]) .reveal"));
}

// ---------- navigasi ----------
const NAV_OF = { home: "home", projects: "projects", project: "projects", settings: "settings" };
function show(view) {
  for (const v of ["home", "projects", "project", "settings"]) $(`view-${v}`).hidden = view !== v;
  state.view = view;
  markNav();
  fx.toTop();
  fx.reveal($(`view-${view}`).querySelectorAll(".reveal"));
}
function markNav() {
  const cur = NAV_OF[state.view] || "home";
  let target = null;
  document.querySelectorAll(".sb-nav .nav-item").forEach((b) => {
    const on = b.dataset.nav === cur;
    b.classList.toggle("active", on);
    if (on) { b.setAttribute("aria-current", "page"); target = b; } else b.removeAttribute("aria-current");
  });
  fx.slide($("sb-ind"), target, document.querySelector(".sb-nav"));
}
function navigate(where) {
  state.current = null;
  if (where === "settings") openSettings();
  else show(where);
}
document.querySelectorAll("[data-nav]").forEach((b) => b.addEventListener("click", () => navigate(b.dataset.nav)));

// sidebar bisa diciutkan, diingat antar sesi
function setCollapsed(on) {
  document.documentElement.classList.toggle("sb-collapsed", on);
  const btn = $("sb-collapse");
  btn.querySelector("use").setAttribute("href", on ? "#i-panel-open" : "#i-panel-close");
  btn.title = on ? "Lebarkan sidebar" : "Ciutkan sidebar";
  btn.setAttribute("aria-label", btn.title);
  localStorage.setItem("klip-sb", on ? "1" : "0");
}
$("sb-collapse").addEventListener("click", () => {
  setCollapsed(!document.documentElement.classList.contains("sb-collapsed"));
  setTimeout(markNav, 220);     // posisi item berubah setelah transisi lebar
});
setCollapsed(localStorage.getItem("klip-sb") === "1");
window.addEventListener("resize", () => markNav());

function openProject(id) {
  const p = state.projects.find((x) => x.id === id);
  if (!p) return show("home");
  state.current = p;
  $("proj-title").textContent = p.title || p.id;
  const total = p.clips.reduce((a, c) => a + (c.duration || 0), 0);
  $("proj-sub").textContent = `${p.channel || ""} · ${p.clips.length} clip · total ${dur(total)} · ${ago(p.mtime)}`;
  $("clips").replaceChildren(...p.clips.map((c, i) => clipCard(p, c, i + 1)));
  if (!p.clips.length) emptyDoc($("clips"), "Belum ada clip di project ini.");
  updateUploadButtons();
  state.docs = { summary: undefined, transcript: undefined };
  $("doc-search").value = "";
  show("project");
  selectTab("clips");
}

// ---------- tab Ringkasan / Transkrip ----------
function selectTab(name) {
  let active = null;
  document.querySelectorAll(".tab").forEach((t) => {
    const on = t.dataset.tab === name;
    t.classList.toggle("active", on);
    t.setAttribute("aria-selected", on);
    if (on) active = t;
  });
  fx.slide($("seg-thumb"), active, $("tabs"), "x");
  document.querySelectorAll(".tab-panel").forEach((p) => (p.hidden = p.dataset.panel !== name));
  $("doc-search-wrap").hidden = name === "clips";
  fx.reveal(document.querySelectorAll(`.tab-panel[data-panel="${name}"], #clips .reveal`));
  state.tab = name;
  if (name !== "clips") loadDoc(name);
}
document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => selectTab(t.dataset.tab)));

async function loadDoc(which) {
  const p = state.current;
  if (!p) return;
  if (state.docs[which] === undefined) {
    state.docs[which] = await call("project_doc", { videoId: p.id, which });
  }
  which === "summary" ? renderSummary() : renderTranscript();
}

// Teks dengan bagian yang cocok ditandai <mark>, tanpa innerHTML.
function marked(text, q) {
  const frag = document.createDocumentFragment();
  if (!q) { frag.append(text); return frag; }
  const low = text.toLowerCase();
  let i = 0, j;
  while ((j = low.indexOf(q, i)) !== -1) {
    frag.append(text.slice(i, j));
    const m = document.createElement("mark");
    m.textContent = text.slice(j, j + q.length);
    frag.append(m);
    i = j + q.length;
  }
  frag.append(text.slice(i));
  return frag;
}

function tsButton(t) {
  const b = document.createElement("button");
  b.className = "ts";
  b.textContent = dur(t);
  b.title = "Buka di YouTube pada detik ini";
  b.addEventListener("click", () => call("open", { target: `https://youtu.be/${state.current.id}?t=${Math.floor(t)}` }));
  return b;
}

function emptyDoc(el, msg) {
  const p = document.createElement("p");
  p.className = "empty";
  p.textContent = msg;
  el.replaceChildren(p);
}

function renderSummary() {
  const s = state.docs.summary;
  const q = $("doc-search").value.trim().toLowerCase();
  const box = $("sum-chapters");
  $("sum-overview").textContent = s?.overview || "";
  if (!s?.chapters?.length) {
    return emptyDoc(box, "Belum ada ringkasan. Ringkasan dibuat saat pipeline jalan dengan LLM (bukan mode cepat).");
  }
  const clips = state.current.clips;
  const out = [];
  s.chapters.forEach((c, i) => {
    const end = s.chapters[i + 1]?.start ?? Infinity;
    const hit = (txt) => !q || txt.toLowerCase().includes(q);
    const pts = c.points.filter((p) => hit(p.text));
    if (q && !hit(c.title) && !hit(c.summary) && !pts.length) return;
    const sec = document.createElement("section");
    sec.className = "chapter";
    const h = document.createElement("h4");
    h.append(tsButton(c.start), marked(c.title, q));
    const n = clips.filter((k) => k.start >= c.start && k.start < end).length;
    if (n) {
      const b = document.createElement("span");
      b.className = "has-clip";
      b.textContent = `${n} clip`;
      h.append(b);
    }
    const sum = document.createElement("p");
    sum.className = "ch-sum";
    sum.append(marked(c.summary, q));
    sec.append(h, sum, ...pts.map((p) => {
      const row = document.createElement("div");
      row.className = "pt";
      const span = document.createElement("span");
      span.append(marked(p.text, q));
      row.append(tsButton(p.t), span);
      return row;
    }));
    out.push(sec);
  });
  out.length ? box.replaceChildren(...out) : emptyDoc(box, "Tidak ada yang cocok.");
}

function renderTranscript() {
  const rows = state.docs.transcript;
  const box = $("tr-rows");
  if (!rows?.length) return emptyDoc(box, "Belum ada transkrip. Transkrip penuh dibuat saat pipeline jalan tanpa mode cepat.");
  const q = $("doc-search").value.trim().toLowerCase();
  const shown = q ? rows.filter((r) => r.text.toLowerCase().includes(q)) : rows;
  if (!shown.length) return emptyDoc(box, "Tidak ada yang cocok.");
  box.replaceChildren(...shown.slice(0, 4000).map((r) => {
    const row = document.createElement("div");
    row.className = "tr-row";
    const span = document.createElement("span");
    span.append(marked(r.text, q));
    row.append(tsButton(r.t), span);
    return row;
  }));
}

let searchTimer;
$("doc-search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => (state.tab === "summary" ? renderSummary() : renderTranscript()), 150);
});

function clipCard(p, c, n) {
  const el = $("tpl-clip").content.firstElementChild.cloneNode(true);
  const video = el.querySelector("video");
  if (c.exists) {
    video.src = convertFileSrc(c.path);
  } else {
    video.remove();
    const miss = document.createElement("div");
    miss.className = "missing";
    miss.textContent = "File clip tidak ada";
    el.querySelector(".player").append(miss);
  }
  el.querySelector(".rank").textContent = `#${n}`;
  const score = el.querySelector(".score");
  if (c.llm_score != null) score.textContent = `${c.llm_score}/10`;
  else score.remove();
  el.querySelector(".c-title").textContent = c.title || `Clip ${n}`;
  const layoutName = { cam: "facecam", canvas: "kanvas blur", center: "crop tengah", track: "ikuti wajah" }[c.layout] || c.layout;
  const meta = [dur(c.duration), layoutName, `sumber ${dur(c.start)}`];
  if (c.cut > 0.5) meta.push(`jump cut −${Math.round(c.cut)}s`);
  if (c.hook) meta.push("hook");
  el.querySelector(".c-meta").textContent = meta.join(" · ");
  el.querySelector(".c-reason").textContent = [c.note ? `Konteks: ${c.note}.` : "", c.reason && c.reason !== "heuristik" ? c.reason : ""]
    .filter(Boolean).join(" ");
  el.querySelector(".c-text p").textContent = c.text || "";

  el.querySelector(".act-edit").disabled = !c.edit;
  el.querySelector(".act-edit").title = c.edit ? "Edit judul dan caption" : "Clip lama: jalankan ulang pipeline untuk bisa diedit";
  el.querySelector(".act-edit").addEventListener("click", () => openEditor(p, n));
  el.querySelector(".act-folder").disabled = !c.exists;
  el.querySelector(".act-folder").addEventListener("click", () => call("open", { target: c.path }));
  el.querySelector(".act-copy").addEventListener("click", async () => {
    await navigator.clipboard.writeText(c.title || "");
    toast("Judul disalin");
  });
  el.querySelector(".act-source").addEventListener("click", () => call("open", { target: c.link }));
  el.querySelector(".act-delete").addEventListener("click", () => deleteClip(p, c, n, el));

  const up = el.querySelector(".act-upload");
  if (c.youtube_id) {
    const a = document.createElement("button");
    a.className = "uploaded";
    a.innerHTML = '<svg><use href="#i-check"/></svg>';
    a.append(`di YouTube (${c.youtube_privacy || "?"})`);
    a.addEventListener("click", () => call("open", { target: `https://youtu.be/${c.youtube_id}` }));
    up.replaceWith(a);
  } else {
    up.dataset.n = n;
    up.disabled = !c.exists;
    up.addEventListener("click", () => startUpload([n]));
  }
  return el;
}

function updateUploadButtons() {
  const ready = !!state.status?.youtube && !state.job;
  document.querySelectorAll(".act-upload").forEach((b) => {
    b.disabled = !ready;
    b.title = state.status?.youtube ? "" : "Simpan .secrets/client_secret.json dulu (lihat README)";
  });
  // hapus ditolak selama ada job (file bisa sedang ditulis atau di-upload)
  document.querySelectorAll(".act-delete, #proj-delete").forEach((b) => {
    b.disabled = !!state.job;
    b.title = state.job ? "Tunggu job yang sedang jalan selesai" : b.getAttribute("aria-label") || "";
  });
  const pending = state.current?.clips.some((c) => !c.youtube_id && c.exists);
  $("upload-all").disabled = !ready || !pending;
}

async function startUpload(only) {
  const p = state.current;
  const privacy = $("privacy").value;
  if (privacy === "public" && !confirmPublic()) return;
  await call("start_upload", { videoId: p.id, privacy, only });
  $("logs-body").replaceChildren();
  state.logLines = 0;
  showJob(`upload ${p.id}`, "upload");
  $("logs").classList.remove("collapsed");
}

// Tanpa dialog bawaan (alert/confirm memblokir webview): klik dua kali untuk public.
let publicArmed = 0;
function confirmPublic() {
  if (Date.now() - publicArmed < 4000) return true;
  publicArmed = Date.now();
  toast("Upload PUBLIC: klik sekali lagi untuk yakin");
  return false;
}

$("upload-all").addEventListener("click", () => startUpload(null));
$("proj-folder").addEventListener("click", () => state.current && call("open", { target: state.current.dir }));
$("back").addEventListener("click", () => navigate("projects"));
$("home-btn").addEventListener("click", () => navigate("home"));
$("refresh").addEventListener("click", loadProjects);

// ---------- hapus project / clip ----------
// Dialog sendiri: confirm() bawaan memblokir webview dan tidak bisa diberi gaya.
let confirmDone = null;
function askConfirm({ title, text, ok = "Hapus", check = null }) {
  $("cf-title").textContent = title;
  $("cf-text").textContent = text;
  $("cf-ok").textContent = ok;
  $("cf-check-wrap").hidden = !check;
  if (check) {
    $("cf-check-label").textContent = check;
    $("cf-check").checked = true;
  }
  $("confirm-wrap").hidden = false;
  fx.enter($("confirm-wrap").firstElementChild, "dialog");
  fx.lock(true);
  $("cf-cancel").focus();          // fokus awal di pilihan yang aman
  return new Promise((resolve) => (confirmDone = resolve));
}
function closeConfirm(ok) {
  if (!confirmDone) return;
  const done = confirmDone;
  confirmDone = null;
  fx.lock(false);
  fx.leave($("confirm-wrap"), "dialog");
  done({ ok, checked: $("cf-check").checked });
}
$("cf-ok").addEventListener("click", () => closeConfirm(true));
$("cf-cancel").addEventListener("click", () => closeConfirm(false));
$("confirm-wrap").addEventListener("click", (e) => { if (e.target === $("confirm-wrap")) closeConfirm(false); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && confirmDone) closeConfirm(false); });

// Pemutar video memegang file-nya; lepas dulu supaya Windows mengizinkan file dihapus.
function releaseVideos(scope) {
  scope.querySelectorAll("video").forEach((v) => {
    v.pause();
    v.removeAttribute("src");
    v.load();
  });
}

async function reopen(id) {
  await loadProjects();
  openProject(id);
}

$("proj-delete").addEventListener("click", async () => {
  const p = state.current;
  if (!p) return;
  const r = await askConfirm({
    title: "Hapus project ini?",
    text: `"${p.title || p.id}" beserta ${p.clips.length} clip-nya dihapus permanen dari komputer. Clip yang sudah di-upload tetap ada di YouTube.`,
    ok: "Hapus project",
    check: "Hapus juga cache audio dan transkrip",
  });
  if (!r.ok) return;
  releaseVideos($("clips"));
  try {
    await call("delete_project", { videoId: p.id, cache: r.checked });
  } catch {
    return reopen(p.id);
  }
  toast("Project dihapus");
  await loadProjects();
  navigate("projects");
});

async function deleteClip(p, c, n, card) {
  const r = await askConfirm({
    title: `Hapus clip #${n}?`,
    text: `"${c.title || `Clip ${n}`}" dihapus permanen dari komputer.` +
      (c.youtube_id ? " Video yang sudah di-upload tetap ada di YouTube." : ""),
    ok: "Hapus clip",
  });
  if (!r.ok) return;
  releaseVideos(card);
  try {
    await call("delete_clip", { videoId: p.id, n });
  } catch {
    return reopen(p.id);
  }
  toast("Clip dihapus");
  await reopen(p.id);            // nomor clip setelahnya bergeser
}

// ---------- pengaturan ----------
async function loadSettings() {
  const s = await call("settings");
  document.querySelectorAll(".state[data-key]").forEach((el) => {
    const on = s.env[el.dataset.key];
    el.textContent = on ? "· tersimpan" : "· belum diisi";
    el.className = "state " + (on ? "on" : "off");
  });
  document.querySelectorAll("[data-env]").forEach((el) => (el.value = s.env[el.dataset.env] || ""));
  $("yt-state").textContent = s.client_secret
    ? (s.youtube_token ? "client_secret.json tersimpan · sudah login" : "client_secret.json tersimpan · login saat upload pertama")
    : "Belum ada. Lihat README bagian Upload ke YouTube untuk membuatnya.";
  $("yt-logout").disabled = !s.youtube_token;
  const c = s.cookies || {};
  $("ck-state").textContent = !c.present ? "Belum ada (tidak wajib)."
    : c.error ? `Ada, tapi bermasalah: ${c.error}`
    : `${c.count} cookie YouTube · ${c.logged_in ? "login" : "tanpa login"}${c.expires ? ` · berlaku sampai ${c.expires}` : ""}`;
  $("ck-clear").disabled = !c.present;
  renderSystem();
}

function renderSystem() {
  const s = state.status;
  if (!s) return;
  const items = [
    [s.python_ok ? (s.venv ? "ok" : "warn") : "bad", "Python",
      s.python_ok ? (s.venv ? ".venv dipakai" : "Python sistem dipakai, belum ada .venv (py -3.12 -m venv .venv)") : "Tidak ditemukan"],
    [s.ffmpeg ? "ok" : "bad", "ffmpeg", s.ffmpeg ? "Terpasang" : "Tidak ditemukan: winget install Gyan.FFmpeg, lalu buka ulang aplikasi"],
    [s.node ? "ok" : "warn", "Node.js", s.node ? "Terpasang (dipakai yt-dlp untuk YouTube)" : "Tidak ada: YouTube bisa gagal tanpa JS runtime"],
    [s.gpu ? "ok" : "warn", "GPU NVIDIA", s.gpu ? "Terdeteksi (transkrip dan render lebih cepat)" : "Tidak terdeteksi: transkrip pakai CPU, jauh lebih lambat"],
  ];
  $("sys-list").replaceChildren(...items.map(([lvl, name, msg]) => {
    const li = document.createElement("li");
    const dot = document.createElement("span");
    dot.className = `dot ${lvl}`;
    const b = document.createElement("strong");
    b.textContent = name;
    li.append(dot, b, document.createTextNode(` ${msg}`));
    return li;
  }));
  $("sys-root").textContent = s.root;
}

async function openSettings() {
  state.current = null;
  show("settings");
  await loadSettings();
}

document.querySelectorAll("[data-save]").forEach((btn) => btn.addEventListener("click", async () => {
  const input = $(btn.dataset.input);
  if (input.type === "password" && !input.value.trim()) return toast("Isi dulu key-nya", true);
  await call("set_env", { key: btn.dataset.save, value: input.value });
  if (input.type === "password") input.value = "";
  toast("Tersimpan");
  await Promise.all([loadSettings(), loadStatus()]);
}));
document.querySelectorAll("[data-clear]").forEach((btn) => btn.addEventListener("click", async () => {
  await call("set_env", { key: btn.dataset.clear, value: "" });
  toast("Dihapus");
  await Promise.all([loadSettings(), loadStatus()]);
}));

async function importFile(input, cmd, okMsg) {
  const file = input.files[0];
  input.value = "";
  if (!file) return;
  const content = await file.text();
  const res = await call(cmd, { content });
  toast(okMsg(res));
  await Promise.all([loadSettings(), loadStatus()]);
}
$("f-client").addEventListener("change", (e) => importFile(e.target, "save_client_secret", () => "client_secret.json tersimpan"));
$("f-cookies").addEventListener("change", (e) => importFile(e.target, "save_cookies",
  (r) => `cookies tersimpan (${r.count} cookie${r.expires ? `, sampai ${r.expires}` : ""})`));
$("yt-logout").addEventListener("click", async () => { await call("forget", { what: "youtube_token" }); toast("Keluar dari akun YouTube"); loadSettings(); });
$("ck-clear").addEventListener("click", async () => { await call("forget", { what: "cookies" }); toast("cookies dihapus"); loadSettings(); });
$("sys-recheck").addEventListener("click", async () => { await loadStatus(); renderSystem(); toast("Sudah diperiksa"); });

$("chips").addEventListener("click", openSettings);
window.addEventListener("open-settings", openSettings);
document.querySelectorAll(".back-home").forEach((b) => b.addEventListener("click", () => show("home")));

// ---------- tampilan teks caption (font, warna, ukuran, animasi, kapital) + preview ----------
const COLORS = [["#FFC31F", "Kuning"], ["#BCFF1A", "Hijau limau"], ["#FF4D4D", "Merah"],
  ["#4DD2FF", "Biru"], ["#FF6AD5", "Pink"], ["#FFFFFF", "Putih"]];
const LOOK_DEFAULT = { font: "Montserrat ExtraBold", color: "#FFC31F", size: "sedang", motion: true, upper: true };
const SIZE_PX = { kecil: 21, sedang: 25, besar: 30 };
const fontCss = {};     // family -> nama FontFace yang dimuat dari folder fonts/ (untuk preview)
let fontList = [];

function fillFonts(sel, want) {
  const list = fontList.length ? fontList : [{ family: LOOK_DEFAULT.font }];
  sel.replaceChildren(...list.map((f) => {
    const o = document.createElement("option");
    o.value = f.family;
    o.textContent = f.family.replace(/ Regular$/, "");
    return o;
  }));
  sel.value = list.some((f) => f.family === want) ? want : LOOK_DEFAULT.font;
}

function makeLook(mountId, onChange) {
  const root = $("tpl-look").content.firstElementChild.cloneNode(true);
  $(mountId).replaceChildren(root);
  const q = (k) => root.querySelector(`[data-k="${k}"]`);
  const sw = root.querySelector(".swatches");
  sw.replaceChildren(...COLORS.map(([hex, label]) => {
    const l = document.createElement("label");
    l.className = "swatch";
    l.title = label;
    l.style.setProperty("--c", hex);
    const r = document.createElement("input");
    r.type = "radio";
    r.name = `${mountId}-color`;
    r.value = hex;
    r.setAttribute("aria-label", label);
    l.append(r);
    return l;
  }));
  const api = {
    get: () => ({
      font: q("font").value || LOOK_DEFAULT.font,
      color: sw.querySelector("input:checked")?.value || LOOK_DEFAULT.color,
      size: q("size").value, motion: q("motion").checked, upper: q("upper").checked,
    }),
    set(v) {
      v = { ...LOOK_DEFAULT, ...(v || {}) };
      fillFonts(q("font"), v.font);
      q("size").value = SIZE_PX[v.size] ? v.size : "sedang";
      q("motion").checked = !!v.motion;
      q("upper").checked = !!v.upper;
      const r = [...sw.querySelectorAll("input")].find((x) => x.value === String(v.color).toUpperCase());
      (r || sw.querySelector("input")).checked = true;
      preview(false);
    },
    refreshFonts() {
      fillFonts(q("font"), q("font").value || LOOK_DEFAULT.font);
      preview(false);
    },
  };
  function preview(animate = true) {
    const v = api.get();
    const lp = root.querySelector(".lp");
    lp.style.fontFamily = fontCss[v.font] ? `"${fontCss[v.font]}", sans-serif` : "sans-serif";
    lp.style.fontSize = `${SIZE_PX[v.size]}px`;
    lp.style.textTransform = v.upper ? "uppercase" : "none";
    lp.style.setProperty("--hl", v.color);
    if (animate && v.motion) fx.tilt(lp);
  }
  root.addEventListener("change", () => {
    preview();
    onChange?.(api.get());
  });
  return api;
}

const looks = {
  main: makeLook("look-main", (v) => localStorage.setItem("klip-look", JSON.stringify(v))),
  edit: makeLook("look-edit"),
};
try { looks.main.set(JSON.parse(localStorage.getItem("klip-look") || "null")); } catch { looks.main.set(null); }
looks.edit.set(null);

// Font dari folder fonts/ repo: daftar dari Python (nama family untuk libass), file dimuat untuk preview.
async function loadFonts() {
  try {
    fontList = (await invoke("fonts")).fonts || [];
  } catch {
    fontList = [];
  }
  const root = String(state.status?.root || "").replace(/^\\\\\?\\/, "");
  await Promise.all(fontList.map(async (f, i) => {
    if (!root) return;
    try {
      const face = new FontFace(`klip-font-${i}`, `url("${convertFileSrc(`${root}\\fonts\\${f.file}`)}")`);
      document.fonts.add(await face.load());
      fontCss[f.family] = `klip-font-${i}`;
    } catch { /* preview memakai font cadangan */ }
  }));
  Object.values(looks).forEach((l) => l.refreshFonts());
}

// Jendela aplikasi, bukan halaman web: menu klik kanan browser hanya di kolom teks.
document.addEventListener("contextmenu", (e) => {
  if (!e.target.closest("input, textarea")) e.preventDefault();
});

// ---------- opsi clip diingat antar sesi ----------
const OPT_IDS = ["top", "effects", "layout", "captions", "quick", "cuts", "manual", "hook", "show-title", "show-note",
  "zoom", "cut-pad"];
function restoreOptions() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem("klip-opts") || "{}"); } catch { /* data rusak: pakai bawaan */ }
  for (const id of OPT_IDS) {
    const el = $(id);
    if (!(id in saved)) continue;
    if (el.type === "checkbox") el.checked = !!saved[id];
    else if (el.tagName !== "SELECT" || [...el.options].some((o) => o.value === saved[id])) el.value = saved[id];
  }
}
function saveOptions() {
  const o = {};
  for (const id of OPT_IDS) o[id] = $(id).type === "checkbox" ? $(id).checked : $(id).value;
  localStorage.setItem("klip-opts", JSON.stringify(o));
}
OPT_IDS.forEach((id) => $(id).addEventListener("change", saveOptions));

// ---------- start ----------
fx.initScroll();
restoreOptions();
show("home");
loadStatus().catch(() => {}).then(loadFonts);
loadProjects().catch(() => {});
