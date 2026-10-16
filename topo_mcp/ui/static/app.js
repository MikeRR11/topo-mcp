// Panel de topo-mcp: vistas En curso, Historial + Detalle, Galería y Mapa 2D.
// JavaScript sin paso de compilación. OpenLayers y proj4 vienen de /static/vendor (sin internet).

"use strict";

// ------------------------------------------------------------------ formato (es-CO)

const LOCALE = "es-CO";
const nfCache = new Map();
function nf(value, digits = 2, minDigits = 0) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  const key = `${digits}:${minDigits}`;
  if (!nfCache.has(key)) {
    nfCache.set(key, new Intl.NumberFormat(LOCALE, { maximumFractionDigits: digits, minimumFractionDigits: minDigits }));
  }
  return nfCache.get(key).format(Number(value));
}
function fmtCount(n) {
  if (n === null || n === undefined) return "—";
  const a = Math.abs(n);
  if (a >= 1e9) return `${nf(n / 1e9, 1)} mil M`;
  if (a >= 1e6) return `${nf(n / 1e6, 1)} M`;
  return nf(n, 0);
}
function fmtValue(v, unit) {
  if (typeof v !== "number") return esc(String(v));
  if (unit === "pts" || (Number.isInteger(v) && Math.abs(v) >= 10000)) return fmtCount(v);
  if (unit === "%") return nf(v, 1);
  const a = Math.abs(v);
  if (unit === "m") return nf(v, a >= 100 ? 2 : 3);
  return nf(v, a >= 1000 ? 0 : a >= 100 ? 1 : a >= 1 ? 2 : 3);
}
function fmtBytes(b) {
  if (b === null || b === undefined) return "—";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  let v = b;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${nf(v, i ? 1 : 0)} ${u[i]}`;
}
function fmtDur(s) {
  if (s === null || s === undefined || !Number.isFinite(s)) return "—";
  s = Math.max(0, s);
  if (s < 10) return `${nf(s, 1)} s`;
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const ss = Math.floor(s % 60);
  if (h) return `${h} h ${String(m).padStart(2, "0")} min`;
  return `${m}:${String(ss).padStart(2, "0")}`;
}
const dtTime = new Intl.DateTimeFormat(LOCALE, { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
const dtDay = new Intl.DateTimeFormat(LOCALE, { weekday: "long", day: "numeric", month: "long", year: "numeric" });
const dtShort = new Intl.DateTimeFormat(LOCALE, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false });
const fmtTime = (ts) => (ts ? dtTime.format(new Date(ts * 1000)) : "—");
const fmtDay = (ts) => (ts ? dtDay.format(new Date(ts * 1000)) : "—");
const fmtShort = (ts) => (ts ? dtShort.format(new Date(ts * 1000)) : "—");

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}
const basename = (p) => String(p || "").split(/[\\/]/).pop();
const icon = (name, cls = "i") => `<svg class="${cls}"><use href="#i-${name}" /></svg>`;

// ------------------------------------------------------------------ catálogos

const TOOLS = {
  inspect_cloud: "Inspección de nube", inspect_raster: "Inspección de ráster", reproject: "Reproyección",
  clean_noise: "Limpieza de ruido", thin: "Submuestreo", clip: "Recorte", merge_clouds: "Unión de nubes",
  convert_format: "Conversión de formato", classify_ground: "Clasificación de suelo",
  classify_above_ground: "Clasificación sobre el suelo", create_surface: "Superficie (MDT/MDS)",
  analyze_gaps: "Diagnóstico de huecos", refine_dtm: "Refinado del MDT", make_contours: "Curvas de nivel",
  extract_profile: "Perfil longitudinal", compute_volume: "Cálculo de volumen", compare_surfaces: "Comparación de superficies",
  view: "Vista de control", open_in_viewer: "Abrir en visor", process_terrain: "Flujo completo de terreno",
  run_pipeline: "Pipeline PDAL", list_pdal_stages: "Etapas PDAL", job_history: "Historial",
};
const toolName = (t) => TOOLS[t] || t;
const STATUS = { queued: "En cola", running: "En curso", done: "Terminado", error: "Error", interrupted: "Interrumpido" };
const KIND_GROUPS = [
  ["all", "Todos", null],
  ["cloud", "Nubes", ["cloud"]],
  ["dtm", "MDT / MDS", ["dtm", "dsm", "chm", "intensity", "raster"]],
  ["confidence", "Confianza", ["confidence"]],
  ["gaps", "Huecos", ["gaps"]],
  ["contours", "Curvas", ["contours"]],
  ["diff", "Cambios", ["diff"]],
  ["png", "Imágenes", ["png"]],
  ["table", "Perfiles y tablas", ["profile", "csv"]],
];
const CLASS_COLORS = {
  0: "#9e9e9e", 1: "#bdbdbd", 2: "#a0522d", 3: "#9ccc65", 4: "#43a047", 5: "#1b5e20", 6: "#e53935", 7: "#ff00ff",
  9: "#1e88e5", 10: "#6d4c41", 11: "#424242", 13: "#ffb300", 14: "#ffd600", 15: "#fb8c00", 17: "#8d6e63", 18: "#d500f9",
};
const GAP_CAUSES = {
  ocluido_edificacion: ["Bajo edificación", "#fb8c00"],
  ocluido_vegetacion: ["Bajo vegetación", "#7cb342"],
  sin_datos: ["Sin datos", "#fdd835"],
  ocluido_sin_clasificar: ["Sin clasificar", "#90a4ae"],
};
const MASKED = "#e53935";
const RASTER_KINDS = ["dtm", "dsm", "chm", "intensity", "raster", "confidence", "diff"];

// ------------------------------------------------------------------ estado y API

const S = {
  projects: [],
  project: load("topo.project", ""),
  active: [],
  seq: 0,
  skew: 0,
  detailTab: "resumen",
  galleryKind: "all",
  hist: { q: "", tool: "", status: "", open: new Set() },
  authLost: false,
};
const now = () => Date.now() / 1000 + S.skew;

function load(key, def) {
  try { return localStorage.getItem(key) ?? def; } catch (_) { return def; }
}
function save(key, value) {
  try { localStorage.setItem(key, value); } catch (_) { /* sin almacenamiento */ }
}

class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

async function api(path, opts = {}) {
  const init = { credentials: "same-origin", headers: { Accept: "application/json" }, ...opts };
  if (opts.body && typeof opts.body !== "string") {
    init.body = JSON.stringify(opts.body);
    init.headers["Content-Type"] = "application/json";
    init.method = init.method || "POST";
  }
  const res = await fetch(path, init);
  let data = null;
  try { data = await res.json(); } catch (_) { /* sin cuerpo JSON */ }
  if (res.status === 401) { authLost(); throw new ApiError(401, "Sesión no válida"); }
  if (!res.ok) throw new ApiError(res.status, (data && data.error) || `Error ${res.status}`);
  return data;
}

function authLost() {
  if (S.authLost) return;
  S.authLost = true;
  live.stop();
  document.getElementById("view").innerHTML = `<div class="empty"><div class="big">La sesión del panel cambió</div>
    El panel se reinició o el enlace es de una sesión anterior. Ábrelo de nuevo desde topo-mcp o con
    <code>topo-mcp-ui</code>.</div>`;
  setConn("down", "Sin sesión");
}

const qs = (o) => new URLSearchParams(Object.entries(o).filter(([, v]) => v !== "" && v !== null && v !== undefined)).toString();

// ------------------------------------------------------------------ avisos y modal

function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.innerHTML = msg;
  document.getElementById("toasts").appendChild(el);
  setTimeout(() => el.remove(), kind === "err" ? 9000 : 5000);
}

const modal = {
  el: document.getElementById("modal"),
  open(html, narrow = false) {
    document.getElementById("modal-body").innerHTML = html;
    this.el.querySelector(".modal-card").classList.toggle("narrow", narrow);
    this.el.hidden = false;
  },
  close() { this.el.hidden = true; document.getElementById("modal-body").innerHTML = ""; },
};
modal.el.addEventListener("click", (e) => { if (e.target.closest("[data-close]")) modal.close(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !modal.el.hidden) modal.close(); });

// ------------------------------------------------------------------ conexión en vivo (SSE + respaldo)

function setConn(state, text) {
  const el = document.getElementById("conn");
  el.dataset.state = state;
  el.querySelector(".txt").textContent = text || { live: "En vivo", poll: "Actualizando cada 2 s", down: "Sin conexión", connecting: "Conectando…" }[state];
}

const live = {
  es: null, pollTimer: null, failures: 0, stopped: false,
  start() { this.stopped = false; this.connect(); },
  stop() { this.stopped = true; this.es?.close(); clearInterval(this.pollTimer); },
  connect() {
    if (this.stopped || !window.EventSource) { this.poll(); return; }
    this.es?.close();
    const es = new EventSource(`/api/stream?after=${S.seq}`);
    this.es = es;
    es.onopen = () => { this.failures = 0; setConn("live"); };
    es.onmessage = (m) => { try { onEvent(JSON.parse(m.data)); } catch (err) { console.warn(err); } };
    es.onerror = () => {
      this.failures += 1;
      if (this.failures >= 3 || es.readyState === EventSource.CLOSED) {
        es.close();
        this.poll();
        setTimeout(() => { if (!this.stopped) { clearInterval(this.pollTimer); this.pollTimer = null; this.failures = 0; this.connect(); } }, 60000);
      } else {
        setConn("connecting", "Reconectando…");
      }
    };
  },
  poll() {
    if (this.pollTimer) return;
    setConn("poll");
    this.pollTimer = setInterval(async () => {
      try {
        const r = await api(`/api/events?after=${S.seq}`);
        setConn("poll");
        r.events.forEach(onEvent);
        S.seq = Math.max(S.seq, r.seq || 0);
      } catch (err) {
        if (err.status !== 401) setConn("down");
      }
    }, 2000);
  },
};

const timers = new Map();
function schedule(key, fn, ms) {
  if (timers.has(key)) return;
  timers.set(key, setTimeout(() => { timers.delete(key); fn(); }, ms));
}

function onEvent(e) {
  if (e.seq) S.seq = Math.max(S.seq, e.seq);
  schedule("active", refreshActive, 250);
  const r = route();
  if (r.name === "historial") {
    schedule("hist", () => loadHistory(false), 1200);
    if (r.id && (e.job_id === r.id || e.parent_id === r.id)) schedule("detail", () => loadDetail(r.id, false), 500);
  }
  if (e.kind === "product.added" || e.kind === "job.imported" || e.kind === "job.created") {
    schedule("projects", loadProjects, 1500);
    if (r.name === "galeria") schedule("gallery", () => renderGallery(false), 1500);
  }
  if (r.name === "curso" && !e.parent_id && /^job\.(done|error|interrupted|imported)$/.test(e.kind)) {
    schedule("recent", loadRecent, 800);
  }
  if (e.kind === "job.error" && !e.parent_id) {
    toast(`<b>${esc(toolName(e.tool))}</b> terminó con error<br><span class="muted">${esc(e.msg || "")}</span>`, "err");
  } else if (e.kind === "job.done" && !e.parent_id) {
    toast(`<b>${esc(toolName(e.tool))}</b> terminó en ${fmtDur(e.data?.seconds)}`, "ok");
  }
}

// ------------------------------------------------------------------ proyectos y barra superior

async function loadProjects() {
  try {
    const r = await api("/api/projects");
    S.projects = r.projects;
  } catch (_) { return; }
  const sel = document.getElementById("project-select");
  const opts = [`<option value="">Todos los proyectos</option>`].concat(
    S.projects.map((p) => `<option value="${esc(p.dir)}" title="${esc(p.dir)}">${esc(p.name)}${p.exists ? "" : " (no encontrado)"}</option>`));
  sel.innerHTML = opts.join("");
  if (S.project && !S.projects.some((p) => p.dir === S.project)) S.project = "";
  sel.value = S.project;
  document.getElementById("project-list").innerHTML = S.projects.slice(0, 12).map((p) => `
    <li><button type="button" data-project="${esc(p.dir)}" class="${p.dir === S.project ? "sel" : ""}" title="${esc(p.dir)}">
      <span class="pdot ${p.active ? "on" : ""}"></span><span class="pname">${esc(p.name)}</span><span class="pcount">${nf(p.jobs, 0)}</span>
    </button></li>`).join("") || `<li class="muted" style="padding:4px 10px;font-size:12px">Aún no hay proyectos.</li>`;
}

function setProject(dir) {
  S.project = dir;
  save("topo.project", dir);
  document.getElementById("project-select").value = dir;
  document.querySelectorAll("#project-list button").forEach((b) => b.classList.toggle("sel", b.dataset.project === dir));
  render();
}

document.getElementById("project-select").addEventListener("change", (e) => setProject(e.target.value));
document.getElementById("project-list").addEventListener("click", (e) => {
  const b = e.target.closest("[data-project]");
  if (b) setProject(b.dataset.project === S.project ? "" : b.dataset.project);
});
document.getElementById("theme-toggle").addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
  document.documentElement.dataset.theme = next;
  save("topo.theme", next);
  updateThemeIcon();
  if (mapState.map) mapState.map.render();
});
function updateThemeIcon() {
  const light = document.documentElement.dataset.theme === "light";
  document.querySelector("#theme-toggle use").setAttribute("href", light ? "#i-moon" : "#i-sun");
}
document.getElementById("import-btn").addEventListener("click", () => {
  modal.open(`<h2>Importar historial</h2>
    <p class="muted">Indexa el <code>jobs.jsonl</code> de un proyecto para que su trabajo anterior aparezca en el historial.
    Escribe la carpeta del proyecto, su carpeta <code>topo_out</code> o la ruta del archivo.</p>
    <form id="import-form">
      <div class="form-row"><label for="import-path">Ruta</label>
        <input id="import-path" type="text" placeholder="D:\\levantamientos\\obra2" autocomplete="off" required></div>
      <div class="form-actions"><button type="button" class="btn" data-close>Cancelar</button>
        <button type="submit" class="btn primary">${icon("import")}Importar</button></div>
    </form>`, true);
  const form = document.getElementById("import-form");
  document.getElementById("import-path").focus();
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const path = document.getElementById("import-path").value.trim();
    try {
      const r = await api("/api/import", { body: { path } });
      modal.close();
      toast(`Importado <b>${esc(basename(r.project.replace(/[\\/]topo_out$/i, "")))}</b>: ${nf(r.imported, 0)} trabajos nuevos, ${nf(r.matched, 0)} fusionados, ${nf(r.skipped, 0)} ya estaban.`, "ok");
      await loadProjects();
      render();
    } catch (err) {
      toast(esc(err.message), "err");
    }
  });
});

// ------------------------------------------------------------------ enrutador

function route() {
  const h = location.hash.replace(/^#\/?/, "");
  const [path, query] = h.split("?");
  const parts = path.split("/").filter(Boolean);
  return { name: parts[0] || "curso", id: parts[1] ? decodeURIComponent(parts[1]) : null, query: new URLSearchParams(query || "") };
}

let lastRoute = "";
function render() {
  if (S.authLost) return;
  const r = route();
  document.querySelectorAll(".nav-item[data-route]").forEach((a) => a.classList.toggle("active", a.dataset.route === r.name));
  const v = document.getElementById("view");
  const changed = lastRoute !== r.name;
  lastRoute = r.name;
  if (r.name !== "mapa") destroyMap();
  v.classList.toggle("flush", r.name === "mapa");
  if (r.name === "historial") renderHistory(r.id, changed);
  else if (r.name === "galeria") renderGallery(true);
  else if (r.name === "mapa") renderMap(r.query.get("focus"));
  else renderLive();
}
window.addEventListener("hashchange", render);

// ------------------------------------------------------------------ En curso

function displayPct(j, t = now()) {
  let pct = j.status === "done" ? 1 : (j.pct ?? 0);
  let est = false;
  if (j.status === "running") {
    if (j.eta_s && j.step_until !== null && j.step_until !== undefined && j.step_started) {
      const f = Math.min(Math.max((t - j.step_started) / j.eta_s, 0), 0.95);
      pct = j.pct + (j.step_until - j.pct) * f;
      est = true;
    } else {
      const kid = (j.children || []).find((c) => c.status === "running");
      if (kid && j.step_until !== null && j.step_until !== undefined) {
        const k = displayPct(kid, t);
        pct = j.pct + (j.step_until - j.pct) * k.pct;
        est = k.est;
      }
    }
  }
  return { pct: Math.min(Math.max(pct, 0), 1), est };
}

function stepsHtml(j) {
  // Pasos propios y subtrabajos en orden cronológico; cada subtrabajo queda sangrado bajo el
  // paso del padre durante el que empezó.
  const ic = (st) => (st === "done" ? icon("check") : st === "error" ? icon("x") : st === "interrupted" ? icon("alert") : "");
  const items = (j.steps || []).map((s) => ({ t: s.started, html: `<li class="${s.status}"><span class="st-ic">${ic(s.status)}</span><span>${esc(s.label)}</span>
      <span class="st-t" ${s.status === "running" ? `data-elapsed="${s.started}"` : ""}>${fmtDur(s.seconds)}</span></li>` }));
  for (const k of j.children || []) {
    const cur = k.status === "running" && k.step ? `<span class="st-sub">${esc(k.step)}</span>` : "";
    items.push({ t: k.started + 1e-6, html: `<li class="child ${k.status}"><span class="st-ic">${ic(k.status)}</span>
      <span>${esc(toolName(k.tool))}${cur}</span>
      <span class="st-t" ${k.status === "running" ? `data-elapsed="${k.started}"` : ""}>${fmtDur(k.seconds)}</span></li>` });
  }
  return items.sort((a, b) => a.t - b.t).map((x) => x.html).join("");
}

function liveCard(j) {
  const input = (j.inputs || [])[0];
  const { pct, est } = displayPct(j);
  const nSteps = (j.steps || []).length;
  const kids = j.children || [];
  const runningKid = kids.find((k) => k.status === "running");
  const stepLine = j.status === "running"
    ? `Paso ${nSteps || 1}${kids.length ? ` · subtrabajo ${kids.length}` : ""} <b>${esc(runningKid ? `${toolName(runningKid.tool)} · ${runningKid.step || ""}` : (j.step || "Iniciando…"))}</b>`
    : j.status === "done" ? `Terminado <span class="muted">· ${fmtShort(j.ended)}</span>`
      : j.status === "error" ? `Falló en <b>${esc(j.step || "el inicio")}</b>` : `Interrumpido en <b>${esc(j.step || "—")}</b>`;
  const errBox = (title, msg) => `<div class="err-box" style="margin-top:12px">${icon("alert")}<div>${title ? `<div class="etype">${esc(title)}</div>` : ""}${esc(msg)}</div></div>`;
  const err = (j.error ? errBox(j.error_type, j.error) : "")
    + kids.filter((k) => k.error).map((k) => errBox(`${toolName(k.tool)}${k.error_type ? ` · ${k.error_type}` : ""}`, k.error)).join("");
  const warns = (j.warnings || []).map((w) => `<div class="warn-box" style="margin-top:8px">${icon("alert")}<div>${esc(w)}</div></div>`).join("");
  const prods = (j.products || []).slice(-8).map((p) => `<button class="prod-chip" type="button" data-product="${p.id}" title="${esc(p.path)}">
      <span class="k">${esc(p.kind_label)}</span><span class="nm">${esc(p.name)}</span></button>`).join("");
  return `<article class="card job-card ${j.status}" data-job="${esc(j.id)}">
    <div class="jc-head">
      <span class="dot-s ${j.status}"></span>
      <div><div class="jc-title">${esc(toolName(j.tool))}</div><div class="jc-tool mono">${esc(j.tool)}</div></div>
      ${input ? `<span class="jc-file" title="${esc(input)}">· ${esc(basename(input))}</span>` : ""}
      <div class="jc-meta">${j.client ? `<span>${esc(j.client)}</span>` : ""}<span class="pill ${j.status}">${STATUS[j.status] || j.status}</span>
        <a class="btn" href="#/historial/${encodeURIComponent(j.id)}">Detalle</a></div>
    </div>
    <div class="jc-step">${stepLine}</div>
    <div class="jc-progress">
      <div class="bar ${est ? "est" : ""} ${j.status !== "running" ? j.status : ""}"><span style="width:${(pct * 100).toFixed(1)}%"></span></div>
      <div class="jc-pct num" data-pct>${est ? `<span class="approx">≈</span>` : ""}${nf(pct * 100, 0)} %</div>
    </div>
    <div class="jc-times"><span>Transcurrido <b class="num" ${j.status === "running" ? `data-elapsed="${j.started}"` : ""}>${fmtDur(j.seconds)}</b></span>
      <span class="num" data-eta>${etaText(j, pct, est)}</span><span class="muted">Inicio ${fmtTime(j.started)}</span></div>
    ${err}${warns}
    <div class="jc-body">
      <div><div class="mini-title">Pasos</div><ul class="steps">${stepsHtml(j) || `<li class="muted">Sin pasos declarados</li>`}</ul></div>
      <div><div class="mini-title">Productos</div><div class="prod-chips">${prods || `<span class="muted">Todavía ninguno</span>`}</div></div>
    </div>
  </article>`;
}

function etaText(j, pct, est) {
  if (j.status !== "running" || pct < 0.03) return "";
  const elapsed = now() - j.started;
  const rest = elapsed * (1 - pct) / pct;
  return `${est ? "≈ " : "~ "}${fmtDur(rest)} restante`;
}

async function refreshActive() {
  try {
    const r = await api("/api/jobs/active");
    S.active = r.jobs;
    S.skew = (r.now || now()) - Date.now() / 1000;
    if (!S.seq) S.seq = r.seq;
  } catch (_) { return; }
  const running = S.active.filter((j) => j.status === "running" || j.status === "queued").length;
  const badge = document.getElementById("active-badge");
  badge.hidden = !running;
  badge.textContent = `● ${running} ${running === 1 ? "activo" : "activos"}`;
  document.getElementById("nav-active").textContent = running ? String(running) : "";
  document.title = running ? `(${running}) topo-mcp · Panel` : "topo-mcp · Panel";
  if (route().name === "curso") paintLive();
}

async function renderLive() {
  const v = document.getElementById("view");
  v.innerHTML = `<div class="page-head"><div><h1>En curso</h1><div class="sub">Trabajos activos y terminados en la última media hora, en vivo.</div></div></div>
    <div id="live-cards" class="live-grid"><div class="skeleton" style="height:160px"></div></div>
    <div class="section-title">Recientes</div><div id="recent" class="card recent"><div class="skeleton" style="height:120px;margin:10px"></div></div>`;
  await refreshActive();
  paintLive();
  await loadRecent();
}

async function loadRecent() {
  try {
    const r = await api(`/api/jobs?${qs({ project: S.project, limit: 12 })}`);
    const el = document.getElementById("recent");
    if (!el) return;
    el.innerHTML = r.jobs.length ? r.jobs.map(recentRow).join("") : `<div class="empty">Sin historial todavía.</div>`;
  } catch (_) { /* aviso ya mostrado */ }
}

function paintLive() {
  const el = document.getElementById("live-cards");
  if (!el) return;
  const jobs = S.active.filter((j) => !S.project || j.project_dir === S.project);
  el.innerHTML = jobs.length ? jobs.map(liveCard).join("") : `<div class="card empty">
    <div class="big">No hay trabajos en curso</div>
    Cuando Claude ejecute una herramienta de topo-mcp, su avance aparecerá aquí paso a paso.</div>`;
}

function summaryOf(j) {
  if (j.error) return j.error;
  const m = j.metrics || {};
  const keys = Object.keys(m);
  if (keys.length) return keys.slice(0, 3).map((k) => `${k} ${fmtValue(m[k])}`).join(" · ");
  const inp = (j.inputs || [])[0];
  return inp ? basename(inp) : "";
}

function recentRow(j) {
  return `<div class="recent-row" data-href="#/historial/${encodeURIComponent(j.id)}">
    <span class="t num">${fmtTime(j.started)}</span><span class="dot-s ${j.status}"></span>
    <span class="tool">${esc(toolName(j.tool))}</span><span class="sum">${esc(summaryOf(j))}</span>
    <span class="num muted">${fmtDur(j.seconds)}</span></div>`;
}

// tic de 1 s: tiempos transcurridos y avance estimado sin consultar al servidor
setInterval(() => {
  const t = now();
  document.querySelectorAll("[data-elapsed]").forEach((el) => { el.textContent = fmtDur(t - Number(el.dataset.elapsed)); });
  if (route().name !== "curso") return;
  for (const j of S.active) {
    if (j.status !== "running") continue;
    const card = document.querySelector(`.job-card[data-job="${CSS.escape(j.id)}"]`);
    if (!card) continue;
    const { pct, est } = displayPct(j, t);
    card.querySelector(".bar > span").style.width = `${(pct * 100).toFixed(1)}%`;
    card.querySelector(".bar").classList.toggle("est", est);
    card.querySelector("[data-pct]").innerHTML = `${est ? `<span class="approx">≈</span>` : ""}${nf(pct * 100, 0)} %`;
    card.querySelector("[data-eta]").textContent = etaText(j, pct, est);
  }
}, 1000);

// ------------------------------------------------------------------ Historial

let histJobs = [];

async function renderHistory(id, changed) {
  const v = document.getElementById("view");
  if (changed || !document.getElementById("hist-list")) {
    v.innerHTML = `<div class="page-head"><div><h1>Historial</h1><div class="sub">Línea de tiempo por proyecto, de insumo a producto.</div></div></div>
      <div class="hist">
        <div>
          <div class="hist-filters">
            <input id="h-q" type="search" placeholder="Buscar herramienta, archivo o error" value="${esc(S.hist.q)}">
            <select id="h-status"><option value="">Todos los estados</option>${Object.entries(STATUS).map(([k, l]) => `<option value="${k}">${l}</option>`).join("")}</select>
            <select id="h-tool"><option value="">Todas las herramientas</option></select>
          </div>
          <div id="hist-list" class="card hist-list"><div class="skeleton" style="height:300px;margin:10px"></div></div>
        </div>
        <div id="detail" class="card detail"><div class="empty"><div class="big">Selecciona un trabajo</div>Verás su resumen, parámetros, pipeline PDAL y archivos.</div></div>
      </div>`;
    document.getElementById("h-status").value = S.hist.status;
    const onFilter = () => {
      S.hist.q = document.getElementById("h-q").value.trim();
      S.hist.status = document.getElementById("h-status").value;
      S.hist.tool = document.getElementById("h-tool").value;
      loadHistory(true);
    };
    document.getElementById("h-q").addEventListener("input", () => schedule("hq", onFilter, 300));
    document.getElementById("h-status").addEventListener("change", onFilter);
    document.getElementById("h-tool").addEventListener("change", onFilter);
    await loadHistory(true);
  } else {
    markSelected(id);
  }
  if (id) loadDetail(id, true);
}

async function loadHistory(full) {
  const el = document.getElementById("hist-list");
  if (!el) return;
  let r;
  try {
    r = await api(`/api/jobs?${qs({ project: S.project, q: S.hist.q, status: S.hist.status, tool: S.hist.tool, limit: 400 })}`);
  } catch (_) { return; }
  histJobs = r.jobs;
  const toolSel = document.getElementById("h-tool");
  if (toolSel && full) {
    const tools = [...new Set(histJobs.map((j) => j.tool))].sort();
    const cur = S.hist.tool;
    toolSel.innerHTML = `<option value="">Todas las herramientas</option>` + tools.map((t) => `<option value="${esc(t)}">${esc(toolName(t))}</option>`).join("");
    toolSel.value = cur;
  }
  const scroll = el.scrollTop;
  if (!histJobs.length) {
    el.innerHTML = `<div class="empty"><div class="big">Sin trabajos</div>Usa “Importar historial…” para indexar un jobs.jsonl existente.</div>`;
    return;
  }
  const groups = new Map();
  for (const j of histJobs) {
    const key = `${j.project_dir || ""}|${fmtDay(j.started)}`;
    if (!groups.has(key)) groups.set(key, { project: j.project_name || "Sin proyecto", day: fmtDay(j.started), jobs: [] });
    groups.get(key).jobs.push(j);
  }
  el.innerHTML = [...groups.values()].map((g) => `<div class="grp-head"><span class="proj">${esc(g.project)}</span><span>${esc(g.day)}</span></div>
    <ul class="tl">${g.jobs.map((j) => tlItem(j, false)).join("")}</ul>`).join("");
  el.scrollTop = scroll;
  for (const pid of S.hist.open) expandKids(pid);
  markSelected(route().id);
}

function tlItem(j, child) {
  const file = (j.inputs || [])[0];
  const kids = j.children ? `<button class="twisty" type="button" data-twisty="${esc(j.id)}" aria-label="Ver subtrabajos">${S.hist.open.has(j.id) ? "▾" : "▸"} ${j.children}</button>` : "";
  return `<li><div class="tl-item ${child ? "child" : ""}" data-job="${esc(j.id)}" data-href="#/historial/${encodeURIComponent(j.id)}">
      <span class="t num">${fmtTime(j.started)}</span>
      <span class="node"><span class="dot-s ${j.status}"></span></span>
      <span class="name"><b>${esc(toolName(j.tool))}</b>${file ? `<span class="file">${esc(basename(file))}</span>` : ""}</span>
      <span class="dur num">${kids}${j.status === "running" ? `<span data-elapsed="${j.started}">${fmtDur(j.seconds)}</span>` : fmtDur(j.seconds)}</span>
    </div><ul class="tl-kids" data-kids="${esc(j.id)}"></ul></li>`;
}

async function expandKids(pid) {
  const ul = document.querySelector(`[data-kids="${CSS.escape(pid)}"]`);
  if (!ul) return;
  try {
    const r = await api(`/api/jobs?${qs({ parent: pid, limit: 200 })}`);
    ul.innerHTML = r.jobs.reverse().map((k) => tlItem(k, true)).join("");
    markSelected(route().id);
  } catch (_) { /* nada */ }
}

function markSelected(id) {
  document.querySelectorAll(".tl-item").forEach((el) => el.classList.toggle("sel", el.dataset.job === id));
}

let detailJob = null;

async function loadDetail(id, showLoading) {
  const el = document.getElementById("detail");
  if (!el) return;
  if (showLoading && (!detailJob || detailJob.id !== id)) el.innerHTML = `<div class="skeleton" style="height:28px;width:40%"></div><div class="skeleton" style="height:240px;margin-top:16px"></div>`;
  try {
    detailJob = await api(`/api/jobs/${encodeURIComponent(id)}`);
  } catch (err) {
    el.innerHTML = `<div class="empty"><div class="big">No se pudo cargar el trabajo</div>${esc(err.message)}</div>`;
    return;
  }
  markSelected(id);
  paintDetail();
}

function paintDetail() {
  const j = detailJob;
  const el = document.getElementById("detail");
  if (!el || !j) return;
  const tabs = [["resumen", "Resumen"], ["parametros", "Parámetros"]];
  if (j.pipeline) tabs.push(["pipeline", "Pipeline PDAL"]);
  tabs.push(["archivos", `Archivos<span class="n">${j.products.length}</span>`], ["eventos", `Eventos<span class="n">${j.events.length}</span>`]);
  if (!tabs.some(([k]) => k === S.detailTab)) S.detailTab = "resumen";
  const parent = j.parent ? `<a href="#/historial/${encodeURIComponent(j.parent.id)}">↑ ${esc(toolName(j.parent.tool))}</a>` : "";
  el.innerHTML = `<div class="detail-head">
      <div><h2>${esc(toolName(j.tool))}</h2>
        <div class="meta"><span class="mono">${esc(j.tool)}</span><span>${fmtShort(j.started)}</span>
          <span class="num">${j.status === "running" ? `<span data-elapsed="${j.started}">${fmtDur(j.seconds)}</span>` : fmtDur(j.seconds)}</span>
          ${j.project_name ? `<span title="${esc(j.project_dir)}">${esc(j.project_name)}</span>` : ""}${parent}</div></div>
      <div class="right">${j.source === "import" ? `<span class="pill import" title="Importado de jobs.jsonl">jobs.jsonl</span>` : ""}
        <span class="pill ${j.status}">${STATUS[j.status] || j.status}</span></div>
    </div>
    <div class="tabs" role="tablist">${tabs.map(([k, l]) => `<button class="tab ${k === S.detailTab ? "on" : ""}" role="tab" data-tab="${k}">${l}</button>`).join("")}</div>
    <div id="tab-body">${tabBody(j, S.detailTab)}</div>`;
}

function tabBody(j, tab) {
  if (tab === "parametros") return paramsHtml(j);
  if (tab === "pipeline") return pipelineHtml(j.pipeline);
  if (tab === "archivos") return filesHtml(j.products);
  if (tab === "eventos") return eventsHtml(j.events);
  return summaryHtml(j);
}

function summaryHtml(j) {
  const parts = [];
  if (j.error) parts.push(`<div class="err-box">${icon("alert")}<div>${j.error_type ? `<div class="etype">${esc(j.error_type)}${j.steps.length ? ` · en «${esc(j.steps[j.steps.length - 1].label)}»` : ""}</div>` : ""}${esc(j.error)}
    ${Object.keys(j.params || {}).length ? `<div style="margin-top:6px"><a href="#" data-tab-link="parametros">Ver los parámetros usados</a></div>` : ""}</div></div>`);
  for (const w of j.events.filter((e) => e.kind === "job.warning")) parts.push(`<div class="warn-box" style="margin-top:8px">${icon("alert")}<div>${esc(w.msg)}</div></div>`);
  const result = (j.result && typeof j.result === "object") ? j.result : {};
  for (const w of result.warnings || []) parts.push(`<div class="warn-box" style="margin-top:8px">${icon("alert")}<div>${esc(typeof w === "string" ? w : JSON.stringify(w))}</div></div>`);
  if (j.highlights.length) {
    parts.push(`<div class="kpis" style="margin-top:${parts.length ? 14 : 0}px">${j.highlights.map((h) => `<div class="kpi">
      <div class="v num">${fmtValue(h.value, h.unit)}${h.unit && h.unit !== "pts" ? `<span class="u">${esc(h.unit)}</span>` : ""}</div>
      <div class="l">${esc(h.label)}</div></div>`).join("")}</div>`);
  }
  const classes = result.classes;
  if (classes && typeof classes === "object" && Object.keys(classes).length) {
    const total = Object.values(classes).reduce((a, b) => a + (Number(b) || 0), 0) || 1;
    const rows = Object.entries(classes).sort((a, b) => b[1] - a[1]).map(([k, n]) => {
      const code = parseInt(k, 10);
      const pct = (100 * n) / total;
      return `<div class="class-bar"><span>${esc(k)}</span><span class="track"><span style="width:${pct.toFixed(2)}%;background:${CLASS_COLORS[code] || "#00bcd4"}"></span></span>
        <span class="val num">${nf(pct, 1)} % · ${fmtCount(n)}</span></div>`;
    }).join("");
    parts.push(`<div class="section-title">Puntos por clase ASPRS</div><div class="class-bars">${rows}</div>`);
  }
  const byCause = result.gaps_by_cause || result.gap_control?.gaps_by_cause;
  if (byCause && Object.values(byCause).some((v) => v)) {
    parts.push(`<div class="section-title">Huecos por causa</div><div class="chips">${Object.entries(byCause).filter(([, n]) => n).map(([c, n]) => {
      const [label, color] = GAP_CAUSES[c] || [c, "#90a4ae"];
      return `<span class="chip" style="cursor:default"><span class="dot-s" style="background:${color};margin-right:6px"></span>${esc(label)}<span class="n">${nf(n, 0)}</span></span>`;
    }).join("")}</div>`);
  }
  const largest = result.largest_gaps || result.gap_control?.largest_gaps;
  if (Array.isArray(largest) && largest.length) {
    parts.push(`<table class="kv" style="margin-top:10px"><tr><th>Hueco</th><td class="muted">Área · causa · distancia máx. · acción</td></tr>${largest.slice(0, 5).map((g) => `<tr><th>#${esc(g.id)}</th>
      <td class="num">${nf(g.area_m2, 1)} m² · ${esc((GAP_CAUSES[g.cause] || [g.cause])[0])} · ${nf(g.max_interp_dist_m, 1)} m · ${esc(g.action)}</td></tr>`).join("")}</table>`);
  }
  if (j.children.length) {
    parts.push(`<div class="section-title">Subtrabajos</div><ul class="steps">${j.children.map((k) => `<li class="${k.status}">
      <span class="st-ic"><span class="dot-s ${k.status}"></span></span><a href="#/historial/${encodeURIComponent(k.id)}">${esc(toolName(k.tool))}</a>
      <span class="st-t">${fmtDur(k.seconds)}</span></li>`).join("")}</ul>`);
  }
  if (j.steps.length) {
    parts.push(`<div class="section-title">Pasos</div><ul class="steps">${stepsHtml({ steps: j.steps })}</ul>`);
  }
  const inputs = j.inputs || [];
  if (inputs.length) {
    parts.push(`<div class="section-title">Insumos</div><table class="kv">${inputs.map((p) => `<tr><th>${esc(basename(p))}</th>
      <td class="mono" style="font-size:12px">${esc(p)} <button class="ghost-btn" style="padding:1px 6px" data-copy="${esc(p)}" title="Copiar ruta">${icon("copy")}</button></td></tr>`).join("")}</table>`);
  }
  if (j.products.length) {
    parts.push(`<div class="section-title">Productos</div><div class="prod-chips">${j.products.map((p) => `<button class="prod-chip" type="button" data-product="${p.id}" title="${esc(p.path)}">
      <span class="k">${esc(p.kind_label)}</span><span class="nm">${esc(p.name)}</span></button>`).join("")}</div>`);
  }
  return parts.join("") || `<div class="empty">Sin métricas registradas.</div>`;
}

function paramsHtml(j) {
  const p = j.params || {};
  const keys = Object.keys(p);
  if (!keys.length) return `<div class="empty">Sin parámetros registrados.</div>`;
  return `<table class="kv">${keys.map((k) => `<tr><th>${esc(k)}</th><td class="mono">${
    typeof p[k] === "object" && p[k] !== null ? `<pre class="code" style="max-height:200px">${highlight(p[k])}</pre>` : esc(typeof p[k] === "number" ? nf(p[k], 6) : String(p[k]))
  }</td></tr>`).join("")}</table>`;
}

function highlight(obj) {
  const json = esc(JSON.stringify(obj, null, 2));
  return json.replace(/(&quot;(?:\\.|[^&\\]|&(?!quot;))*?&quot;)(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g, (m, str, colon, lit) => {
    if (str) return colon ? `<span class="k">${str}</span>${colon}` : `<span class="s">${str}</span>`;
    if (lit) return `<span class="b">${m}</span>`;
    return `<span class="n">${m}</span>`;
  });
}

function pipelineHtml(pipeline) {
  const stages = Array.isArray(pipeline) ? pipeline : (pipeline?.pipeline || []);
  const chain = stages.map((s) => {
    const t = typeof s === "string" ? s : (s.type || "?");
    const c = t.startsWith("readers.") ? "r" : t.startsWith("writers.") ? "w" : "f";
    return `<span class="stage ${c}">${esc(t)}</span>`;
  }).join(`<span class="stage-arrow">→</span>`);
  return `${chain ? `<div class="stage-list">${chain}</div>` : ""}
    <div class="code-wrap"><button class="btn copy" type="button" data-copy-json>${icon("copy")}Copiar JSON</button>
    <pre class="code">${highlight(pipeline)}</pre></div>`;
}

function fileActions(p) {
  if (!p.exists) return `<span class="muted">No encontrado en disco</span>`;
  const a = [];
  a.push(`<button class="btn" data-view="${p.id}">Ver</button>`);
  if (p.mappable) a.push(`<a class="btn" href="#/mapa?focus=${p.id}">${icon("map")}Mapa</a>`);
  if (["cloud"].includes(p.kind)) a.push(`<button class="btn" data-open="cloudcompare" data-ids="${p.id}">${icon("open")}CloudCompare</button>`);
  if (p.kind !== "png" && p.kind !== "csv" && p.kind !== "profile") a.push(`<button class="btn" data-open="qgis" data-ids="${p.id}">${icon("open")}QGIS</button>`);
  a.push(`<button class="btn" data-open="folder" data-ids="${p.id}" title="Abrir la carpeta">${icon("folder")}</button>`);
  a.push(`<a class="btn" href="/api/products/${p.id}/file?download=1" title="Descargar">${icon("download")}</a>`);
  a.push(`<button class="btn" data-copy="${esc(p.path)}" title="Copiar ruta">${icon("copy")}</button>`);
  return a.join("");
}

function filesHtml(products) {
  if (!products.length) return `<div class="empty">Este trabajo no registró archivos.</div>`;
  return `<div class="files">${products.map((p) => `<div class="file-row ${p.exists ? "" : "missing"}">
      <div class="th">${p.exists && p.thumb ? `<img loading="lazy" alt="" src="/api/products/${p.id}/thumb.png?size=160" onerror="this.replaceWith(document.createTextNode('${esc(p.kind_label)}'))">` : esc(p.kind_label)}</div>
      <div style="min-width:0"><div class="fn" title="${esc(p.path)}">${esc(p.name)}</div>
        <div class="fm"><span>${esc(p.kind_label)}</span><span class="num">${fmtBytes(p.size)}</span>${p.mtime ? `<span>${fmtShort(p.mtime)}</span>` : ""}</div></div>
      <div class="acts">${fileActions(p)}</div></div>`).join("")}</div>`;
}

function eventsHtml(events) {
  if (!events.length) return `<div class="empty">Sin eventos (trabajo importado de jobs.jsonl).</div>`;
  return `<ul class="events">${events.map((e) => `<li><span class="num muted">${fmtTime(e.ts)}</span><span class="ek">${esc(e.kind)}</span>
    <span>${esc(e.step || e.msg || "")}${e.pct !== null && e.pct !== undefined ? ` <span class="muted num">· ${nf(e.pct * 100, 0)} %</span>` : ""}</span></li>`).join("")}</ul>`;
}

// ------------------------------------------------------------------ Galería y visor de productos

let galleryProducts = [];

async function renderGallery(full) {
  const v = document.getElementById("view");
  if (full || !document.getElementById("gallery")) {
    v.innerHTML = `<div class="page-head"><div><h1>Galería</h1><div class="sub">Miniaturas de los productos${S.project ? " del proyecto" : " de todos los proyectos"}.</div></div>
      <div class="tools"><div id="kind-chips" class="chips"></div></div></div>
      <div id="gallery" class="gallery">${Array.from({ length: 8 }, () => `<div class="card skeleton" style="aspect-ratio:4/3.6"></div>`).join("")}</div>`;
  }
  try {
    galleryProducts = (await api(`/api/products?${qs({ project: S.project, limit: 1500 })}`)).products;
  } catch (_) { return; }
  paintGallery();
}

function paintGallery() {
  const counts = Object.fromEntries(KIND_GROUPS.map(([k, , kinds]) => [k, kinds ? galleryProducts.filter((p) => kinds.includes(p.kind)).length : galleryProducts.length]));
  const chips = document.getElementById("kind-chips");
  if (!chips) return;
  chips.innerHTML = KIND_GROUPS.filter(([k]) => k === "all" || counts[k]).map(([k, l]) => `<button class="chip ${S.galleryKind === k ? "on" : ""}" data-kind="${k}">${l}<span class="n">${counts[k]}</span></button>`).join("");
  const kinds = KIND_GROUPS.find(([k]) => k === S.galleryKind)?.[2];
  const list = galleryProducts.filter((p) => !kinds || kinds.includes(p.kind));
  document.getElementById("gallery").innerHTML = list.length ? list.map((p) => `<article class="card tile" data-view="${p.id}" title="${esc(p.path)}">
      <div class="img">${p.exists && p.thumb ? `<img loading="lazy" alt="" src="/api/products/${p.id}/thumb.png" onerror="this.outerHTML='<span class=ph>Sin miniatura</span>'">` : `<span class="ph">${p.exists ? esc(p.kind_label) : "No encontrado"}</span>`}
        <span class="kind">${esc(p.kind_label)}</span></div>
      <div class="cap"><div class="nm">${esc(p.name)}</div><div class="mt"><span>${esc(toolName(p.tool || ""))}</span><span class="num">${fmtBytes(p.size)}</span></div></div>
    </article>`).join("") : `<div class="empty" style="grid-column:1/-1"><div class="big">Sin productos</div>Los archivos que generen las herramientas aparecerán aquí.</div>`;
}

async function openViewer(id) {
  modal.open(`<div class="viewer"><div class="stage-img"><div class="skeleton" style="width:100%;height:420px"></div></div><div class="side"><div class="skeleton" style="height:200px"></div></div></div>`);
  let p;
  try { p = await api(`/api/products/${id}/meta`); } catch (err) {
    try { p = await api(`/api/products/${id}`); p.meta = { error: err.message }; } catch (e2) { modal.close(); toast(esc(e2.message), "err"); return; }
  }
  const m = p.meta || {};
  const cloud = p.kind === "cloud";
  const imgUrl = (o = {}) => p.kind === "png" ? `/api/products/${id}/file`
    : cloud || RASTER_KINDS.includes(p.kind) ? `/api/products/${id}/preview.png?${qs(o)}`
      : `/api/products/${id}/thumb.png?size=1024`;
  const rows = [];
  if (m.crs) rows.push(["CRS", `${esc(m.crs.name)} <span class="muted">(${esc(m.crs.code)})</span>`]);
  if (m.width) rows.push(["Tamaño", `${nf(m.width, 0)} × ${nf(m.height, 0)} ${m.type === "raster" ? "celdas" : "px"}`]);
  if (m.resolution) rows.push(["Resolución", `${nf(m.resolution[0], 3)} m`]);
  if (m.stats) rows.push(["Rango", `${nf(m.stats.min, 2)} a ${nf(m.stats.max, 2)}`], ["Celdas con dato", `${nf(m.stats.valid_pct, 1)} %`]);
  if (m.points) rows.push(["Puntos", fmtCount(m.points)]);
  if (m.z_range) rows.push(["Cotas", `${nf(m.z_range[0], 2)} a ${nf(m.z_range[1], 2)} m`]);
  if (m.layers) rows.push(["Capas", m.layers.map((l) => `${esc(l.name)} (${nf(l.features, 0)})`).join(", ")]);
  rows.push(["Tamaño en disco", fmtBytes(p.size)]);
  if (p.mtime) rows.push(["Modificado", fmtShort(p.mtime)]);
  if (m.error) rows.push(["Aviso", esc(m.error)]);
  const cloudControls = cloud ? `<div class="form-row"><label>Color</label><select id="v-color"><option value="elevation">Elevación</option><option value="classification">Clasificación</option><option value="intensity">Intensidad</option><option value="rgb">RGB</option></select></div>
    <div class="form-row"><label>Vista</label><select id="v-view"><option value="top">Planta</option><option value="front">Frontal</option><option value="side">Lateral</option></select></div>` : "";
  document.getElementById("modal-body").innerHTML = `<div class="viewer">
    <div class="stage-img">${p.exists ? `<img id="v-img" alt="${esc(p.name)}" src="${imgUrl(cloud ? { color_by: "classification" } : {})}" onerror="this.outerHTML='<div class=empty>No se pudo generar la vista.</div>'">` : `<div class="empty">El archivo ya no está en disco.</div>`}</div>
    <div class="side"><h3 id="modal-title">${esc(p.name)}</h3><div class="muted">${esc(p.kind_label)}${p.tool ? ` · ${esc(toolName(p.tool))}` : ""}</div>
      <div class="acts">${fileActions(p).replace(/<button class="btn" data-view="\d+">Ver<\/button>/, "")}</div>
      ${cloudControls}
      <table class="kv">${rows.map(([k, v]) => `<tr><th style="font-family:inherit">${k}</th><td class="num">${v}</td></tr>`).join("")}</table>
      <div class="mono muted" style="font-size:11.5px;margin-top:10px;word-break:break-all">${esc(p.path)}</div>
      ${p.job_id ? `<div style="margin-top:10px"><a href="#/historial/${encodeURIComponent(p.job_id)}" data-close>Ver el trabajo que lo generó →</a></div>` : ""}
    </div></div>`;
  if (cloud) {
    document.getElementById("v-color").value = "classification";
    const upd = () => {
      const img = document.getElementById("v-img");
      if (img) img.src = imgUrl({ color_by: document.getElementById("v-color").value, view: document.getElementById("v-view").value });
    };
    document.getElementById("v-color").addEventListener("change", upd);
    document.getElementById("v-view").addEventListener("change", upd);
  }
}

// ------------------------------------------------------------------ acciones (delegadas)

async function openWith(app, ids) {
  try {
    const r = await api("/api/actions/open", { body: { app, ids } });
    toast(app === "folder" ? "Carpeta abierta en el explorador." : `Abriendo en ${esc(basename(r.app))}…`, "ok");
  } catch (err) {
    toast(esc(err.message), "err");
  }
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("Copiado al portapapeles.", "ok");
  } catch (_) {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    toast("Copiado al portapapeles.", "ok");
  }
}

document.addEventListener("click", (e) => {
  const t = e.target;
  const tw = t.closest("[data-twisty]");
  if (tw) {
    e.stopPropagation();
    const id = tw.dataset.twisty;
    if (S.hist.open.has(id)) {
      S.hist.open.delete(id);
      const ul = document.querySelector(`[data-kids="${CSS.escape(id)}"]`);
      if (ul) ul.innerHTML = "";
      tw.textContent = tw.textContent.replace("▾", "▸");
    } else {
      S.hist.open.add(id);
      tw.textContent = tw.textContent.replace("▸", "▾");
      expandKids(id);
    }
    return;
  }
  const open = t.closest("[data-open]");
  if (open) { openWith(open.dataset.open, open.dataset.ids.split(",").map(Number)); return; }
  const cp = t.closest("[data-copy]");
  if (cp) { copyText(cp.dataset.copy); return; }
  if (t.closest("[data-copy-json]")) { copyText(JSON.stringify(detailJob?.pipeline, null, 2)); return; }
  const view = t.closest("[data-view]");
  if (view) { openViewer(Number(view.dataset.view)); return; }
  const prod = t.closest("[data-product]");
  if (prod) { openViewer(Number(prod.dataset.product)); return; }
  const tab = t.closest("[data-tab]");
  if (tab) { S.detailTab = tab.dataset.tab; paintDetail(); return; }
  const tl = t.closest("[data-tab-link]");
  if (tl) { e.preventDefault(); S.detailTab = tl.dataset.tabLink; paintDetail(); return; }
  const kind = t.closest("[data-kind]");
  if (kind) { S.galleryKind = kind.dataset.kind; paintGallery(); return; }
  const href = t.closest("[data-href]");
  if (href && !t.closest("a,button")) { location.hash = href.dataset.href; }
});

// ------------------------------------------------------------------ Mapa 2D (OpenLayers en el CRS del producto)

const mapState = { map: null, layers: {}, products: [], viewCode: null, base: null, valueTimer: null, popup: null };

function destroyMap() {
  if (mapState.map) {
    mapState.map.setTarget(null);
    mapState.map = null;
  }
  mapState.layers = {};
}

function ensureProjection(crs, extent) {
  const ol = window.ol;
  if (!crs || !crs.proj4) {
    const code = "LOCAL";
    if (!ol.proj.get(code)) ol.proj.addProjection(new ol.proj.Projection({ code, units: "m", extent: extent || [0, 0, 1, 1] }));
    return code;
  }
  if (!window.proj4.defs(crs.code)) {
    window.proj4.defs(crs.code, crs.proj4);
    ol.proj.proj4.register(window.proj4);
  }
  return crs.code;
}

const LAYER_DEFS = [
  { key: "base", title: "MDT sombreado", kinds: ["dtm", "dsm", "chm", "intensity", "raster"], raster: true, on: true, opacity: 1 },
  { key: "confidence", title: "Confianza", kinds: ["confidence"], raster: true, on: false, opacity: 0.65 },
  { key: "diff", title: "Cambios", kinds: ["diff"], raster: true, on: false, opacity: 0.8 },
  { key: "gaps", title: "Huecos por causa", kinds: ["gaps"], raster: false, on: true, opacity: 0.85 },
  { key: "contours", title: "Curvas de nivel", kinds: ["contours"], raster: false, on: true, opacity: 1 },
];

function stemOf(p) { return p.name.replace(/\.[^.]+$/, ""); }

function relatedTo(base, def) {
  const options = mapState.products.filter((p) => def.kinds.includes(p.kind));
  if (!options.length) return null;
  if (base) {
    const s = stemOf(base);
    const rel = options.find((p) => stemOf(p).startsWith(s));
    if (rel) return rel;
  }
  return options[0];
}

async function renderMap(focusId) {
  const v = document.getElementById("view");
  const ol = window.ol;
  if (!ol || !window.proj4) {
    v.innerHTML = `<div class="map-msg"><div><div class="big" style="font-weight:600;margin-bottom:6px">Mapa no disponible</div>
      Faltan las librerías OpenLayers y proj4 en <code>topo_mcp/ui/static/vendor</code>. Las demás vistas funcionan con normalidad.</div></div>`;
    return;
  }
  let project = S.project;
  let focus = null;
  if (focusId) {
    try { focus = await api(`/api/products/${focusId}`); project = focus.project_dir || project; } catch (_) { /* sin foco */ }
  }
  if (!project && S.projects.length) project = S.projects[0].dir;
  v.innerHTML = `<div class="map-wrap"><div id="map" class="map"></div><aside class="map-panel" id="map-panel"><div class="skeleton" style="height:300px"></div></aside></div>`;
  if (!project) {
    document.getElementById("map").innerHTML = `<div class="map-msg"><div>Todavía no hay proyectos con productos para mostrar.</div></div>`;
    document.getElementById("map-panel").innerHTML = "";
    return;
  }
  try {
    mapState.products = (await api(`/api/products?${qs({ project, limit: 2000 })}`)).products.filter((p) => p.mappable && p.exists);
  } catch (_) { return; }
  if (!mapState.products.length) {
    document.getElementById("map").innerHTML = `<div class="map-msg"><div>Este proyecto aún no tiene rásters ni vectores para el mapa.</div></div>`;
    document.getElementById("map-panel").innerHTML = "";
    return;
  }
  const baseDef = LAYER_DEFS[0];
  const first = (focus && baseDef.kinds.includes(focus.kind)) ? mapState.products.find((p) => p.id === focus.id) : null;
  const sel = {};
  sel.base = first || relatedTo(null, baseDef);
  for (const d of LAYER_DEFS.slice(1)) {
    sel[d.key] = (focus && d.kinds.includes(focus.kind)) ? mapState.products.find((p) => p.id === focus.id) : relatedTo(sel.base, d);
  }
  const ref = sel.base || Object.values(sel).find(Boolean);
  let meta;
  try { meta = (await api(`/api/products/${ref.id}/meta`)).meta; } catch (err) { toast(esc(err.message), "err"); return; }
  const code = ensureProjection(meta.crs, meta.extent);
  mapState.viewCode = code;
  mapState.crs = meta.crs;
  const extent = meta.extent;
  const map = new ol.Map({
    target: "map",
    layers: [],
    controls: ol.control.defaults.defaults({ attribution: false, rotate: false }).extend([new ol.control.ScaleLine({ units: "metric" })]),
    view: new ol.View({ projection: code, center: ol.extent.getCenter(extent), zoom: 2, maxZoom: 28 }),
  });
  mapState.map = map;
  map.getView().fit(extent, { padding: [30, 30, 30, 30] });
  const el = document.getElementById("map");
  el.insertAdjacentHTML("beforeend", `<div class="map-tools"><button class="icon-btn" id="map-fit" title="Ajustar a la extensión">${icon("fit")}</button></div>
    <div class="readout" id="readout"><span class="crs">${esc(code)}</span><span><span class="lbl">E</span><span class="num" id="ro-x">—</span></span>
      <span><span class="lbl">N</span><span class="num" id="ro-y">—</span></span><span><span class="lbl">Z</span><span class="num" id="ro-z">—</span></span>
      <span id="ro-f" class="muted"></span></div>`);
  document.getElementById("map-fit").addEventListener("click", () => map.getView().fit(extent, { padding: [30, 30, 30, 30], duration: 300 }));
  const pop = document.createElement("div");
  pop.className = "popup";
  pop.hidden = true;
  mapState.popup = new ol.Overlay({ element: pop, positioning: "bottom-center", offset: [0, -12], stopEvent: false });
  map.addOverlay(mapState.popup);

  paintMapPanel(sel);
  for (const d of LAYER_DEFS) if (sel[d.key]) await setLayer(d, sel[d.key], d.on);

  map.on("pointermove", (evt) => {
    if (evt.dragging) return;
    const [x, y] = evt.coordinate;
    document.getElementById("ro-x").textContent = nf(x, 2, 2);
    document.getElementById("ro-y").textContent = nf(y, 2, 2);
    let label = "";
    map.forEachFeatureAtPixel(evt.pixel, (f, layer) => {
      if (layer === mapState.layers.contours?.layer && f.get("ELEV") !== undefined) { label = `Curva ${nf(f.get("ELEV"), 2)} m`; return true; }
      return false;
    }, { hitTolerance: 3 });
    document.getElementById("ro-f").textContent = label;
    clearTimeout(mapState.valueTimer);
    const base = mapState.layers.base;
    if (!base || !base.layer.getVisible()) { document.getElementById("ro-z").textContent = "—"; return; }
    mapState.valueTimer = setTimeout(async () => {
      try {
        const r = await api(`/api/products/${base.product.id}/value?x=${x}&y=${y}`);
        const z = document.getElementById("ro-z");
        if (z) z.textContent = r.value === null ? "sin dato" : `${nf(r.value, 2, 2)} m`;
      } catch (_) { /* fuera del ráster */ }
    }, 120);
  });
  map.on("singleclick", (evt) => {
    let hit = null;
    map.forEachFeatureAtPixel(evt.pixel, (f, layer) => { if (layer === mapState.layers.gaps?.layer) { hit = f; return true; } return false; });
    if (!hit) { pop.hidden = true; return; }
    const [label, color] = GAP_CAUSES[hit.get("causa")] || [hit.get("causa") || "Hueco", "#90a4ae"];
    pop.innerHTML = `<b><span class="dot-s" style="background:${color};margin-right:6px"></span>Hueco #${esc(hit.get("gap_id") ?? "")} · ${esc(label)}</b>
      <div class="row"><span>Área</span><span class="num">${nf(hit.get("area_m2"), 1)} m²</span></div>
      <div class="row"><span>Distancia máx.</span><span class="num">${nf(hit.get("dist_max_m"), 1)} m</span></div>
      <div class="row"><span>Acción</span><span>${esc(hit.get("accion") || "—")}</span></div>`;
    pop.hidden = false;
    mapState.popup.setPosition(evt.coordinate);
  });
}

function paintMapPanel(sel) {
  const panel = document.getElementById("map-panel");
  const crs = mapState.crs;
  panel.innerHTML = `<h3>${icon("layers")}Capas</h3>` + LAYER_DEFS.map((d) => {
    const options = mapState.products.filter((p) => d.kinds.includes(p.kind));
    if (!options.length) return "";
    const cur = sel[d.key];
    return `<div class="layer ${d.on ? "" : "off"}" data-layer="${d.key}">
      <div class="lh"><label><input type="checkbox" data-lt="${d.key}" ${d.on ? "checked" : ""}>${d.title}</label></div>
      ${options.length > 1 ? `<select data-ls="${d.key}">${options.map((p) => `<option value="${p.id}" ${cur && cur.id === p.id ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select>`
        : `<div class="src mono" title="${esc(options[0].path)}">${esc(options[0].name)}</div>`}
      <div class="op">Opacidad <input type="range" min="0" max="100" value="${Math.round(d.opacity * 100)}" data-lo="${d.key}"><span class="num" data-lov="${d.key}">${Math.round(d.opacity * 100)} %</span></div>
      <div class="legend" data-legend="${d.key}">${staticLegend(d.key)}</div>
    </div>`;
  }).join("") + `<div class="muted" style="font-size:11.5px">Sistema: ${esc(crs ? `${crs.name} (${crs.code})` : "coordenadas locales sin CRS")}. Sin mapa base: todo se dibuja sin internet.</div>`;
  panel.querySelectorAll("[data-lt]").forEach((cb) => cb.addEventListener("change", () => {
    const d = LAYER_DEFS.find((x) => x.key === cb.dataset.lt);
    d.on = cb.checked;
    cb.closest(".layer").classList.toggle("off", !cb.checked);
    const L = mapState.layers[d.key];
    if (L) L.layer.setVisible(cb.checked);
  }));
  panel.querySelectorAll("[data-ls]").forEach((s) => s.addEventListener("change", async () => {
    const d = LAYER_DEFS.find((x) => x.key === s.dataset.ls);
    const p = mapState.products.find((x) => x.id === Number(s.value));
    await setLayer(d, p, d.on);
  }));
  panel.querySelectorAll("[data-lo]").forEach((r) => r.addEventListener("input", () => {
    const d = LAYER_DEFS.find((x) => x.key === r.dataset.lo);
    d.opacity = r.value / 100;
    panel.querySelector(`[data-lov="${d.key}"]`).textContent = `${r.value} %`;
    const L = mapState.layers[d.key];
    if (L) L.layer.setOpacity(d.opacity);
  }));
}

function staticLegend(key) {
  if (key === "gaps") {
    return Object.values(GAP_CAUSES).map(([l, c]) => `<div class="sw"><i style="background:${c}"></i>${l}</div>`).join("")
      + `<div class="sw"><i style="background:transparent;border:2px dashed ${MASKED}"></i>Enmascarado (sin dato)</div>`;
  }
  if (key === "contours") {
    return `<div class="ln"><i style="border-color:#3e2723;border-top-width:2.4px"></i>Maestra</div><div class="ln"><i style="border-color:#6d4c41"></i>Intermedia</div>`;
  }
  return "";
}

function rampLegend(info) {
  if (!info || !info.stops) return "";
  return `<div>${esc(info.label)}${info.unit ? ` (${esc(info.unit)})` : ""}</div>
    <div class="ramp" style="background:linear-gradient(90deg, ${info.stops.join(",")})"></div>
    <div class="ends num"><span>${nf(info.min, 2)}</span><span>${nf(info.max, 2)}</span></div>`;
}

function gapStyle(f) {
  const ol = window.ol;
  const [, color] = GAP_CAUSES[f.get("causa")] || [null, "#90a4ae"];
  const masked = f.get("accion") === "enmascarado";
  return new ol.style.Style({
    fill: new ol.style.Fill({ color: hexA(color, masked ? 0.35 : 0.55) }),
    stroke: new ol.style.Stroke({ color: masked ? MASKED : hexA("#3e2723", 0.8), width: masked ? 2 : 1, lineDash: masked ? [6, 4] : undefined }),
  });
}

const contourStyles = {};
function contourStyle(f, resolution) {
  const ol = window.ol;
  const master = f.get("TIPO") === "maestra";
  if (!master) {
    contourStyles.minor ??= new ol.style.Style({ stroke: new ol.style.Stroke({ color: hexA("#5d4037", 0.75), width: 0.8 }) });
    return contourStyles.minor;
  }
  const style = new ol.style.Style({ stroke: new ol.style.Stroke({ color: "#3e2723", width: 1.7 }) });
  if (resolution < 1.5 && f.get("ELEV") !== undefined) {
    style.setText(new ol.style.Text({
      text: nf(f.get("ELEV"), 1), placement: "line", font: "600 11px Segoe UI, system-ui, sans-serif",
      fill: new ol.style.Fill({ color: "#2b1d16" }), stroke: new ol.style.Stroke({ color: "rgba(255,255,255,0.85)", width: 3 }),
    }));
  }
  return style;
}

function hexA(hex, a) {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
}

const Z_ORDER = { base: 1, diff: 2, confidence: 3, gaps: 4, contours: 5 };

async function setLayer(def, product, visible) {
  const ol = window.ol;
  const map = mapState.map;
  if (!map || !product) return;
  const old = mapState.layers[def.key];
  let layer;
  let info = null;
  try {
    const meta = (await api(`/api/products/${product.id}/meta`)).meta;
    const code = meta.crs ? ensureProjection(meta.crs, meta.extent) : mapState.viewCode;
    if (def.raster) {
      const style = def.key === "base" ? "hillshade" : def.key;
      info = await api(`/api/products/${product.id}/overlay.json?style=${style}`);
      layer = new ol.layer.Image({
        source: new ol.source.ImageStatic({ url: `/api/products/${product.id}/overlay.png?style=${style}`, imageExtent: info.extent, projection: code, interpolate: def.key !== "confidence" }),
        opacity: def.opacity, visible,
      });
    } else {
      const gj = await api(`/api/products/${product.id}/geojson`);
      const features = new ol.format.GeoJSON().readFeatures(gj, { dataProjection: code, featureProjection: mapState.viewCode });
      layer = new ol.layer.Vector({
        source: new ol.source.Vector({ features }),
        style: def.key === "gaps" ? gapStyle : contourStyle,
        opacity: def.opacity, visible, declutter: def.key === "contours",
      });
      if (gj.truncated) toast(`Se muestran ${nf(gj.features.length, 0)} de ${nf(gj.total, 0)} elementos de ${esc(product.name)}.`);
    }
  } catch (err) {
    toast(`No se pudo cargar ${esc(product.name)}: ${esc(err.message)}`, "err");
    return;
  }
  if (!mapState.map) return; // se salió del mapa mientras cargaba
  layer.setZIndex(Z_ORDER[def.key]);
  if (old) map.removeLayer(old.layer);
  map.addLayer(layer);
  mapState.layers[def.key] = { layer, product, info };
  const leg = document.querySelector(`[data-legend="${def.key}"]`);
  if (leg && info) leg.innerHTML = rampLegend(info);
}

// ------------------------------------------------------------------ arranque

async function boot() {
  updateThemeIcon();
  await loadProjects();
  await refreshActive();
  render();
  live.start();
  setInterval(loadProjects, 60000);
}
boot();
