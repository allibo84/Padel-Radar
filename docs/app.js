// Padel Radar - page web (GitHub Pages)
// Données réelles : Supabase (table padel_matches + bucket "padel").
// Mode démo : index.html?demo  -> matchs simulés, rien n'est envoyé nulle part.
{
"use strict";

// ====================================================================== //
// Constantes (mêmes conventions que worker/padel_tracker.py)
// ====================================================================== //
const COURT_W = 10, COURT_L = 20, NET_Y = 10, SERVICE = 6.95;
const ZONE_VOLEE = 4, ZONE_TRANSITION = 7;   // < 4 m du filet = volée, 4-7 = transition, > 7 = fond
const MAX_SPEED = 8;                          // m/s, au-delà = erreur de suivi
const ALIGN_DEPTH = 1.5;                      // partenaires alignés si < 1,5 m d'écart en profondeur
const SPRINT = 4.0;                           // m/s (14,4 km/h) = accélération forte
const CENTRE_GAP = 6.5;                       // m : écart latéral au-delà duquel le centre est ouvert
const BUCKET = "padel";

const cfg = window.PADEL_CONFIG || {};
const DEMO = !!window.PADEL_DEMO || /(^|[?&#])demo\b/.test(location.search + location.hash) ||
             typeof window.supabase === "undefined";
const LIME = "#c0fa5c", BLUE = "#6ecaff", CORAL = "#ff896f", AMBER = "#ffc46b";
const STATUS = { a_calibrer: "À calibrer", pret: "En attente", en_cours: "Analyse en cours", termine: "Terminé", erreur: "Erreur" };

const SECTIONS = [
  { id: "resume", label: "Résumé" },
  { id: "frappes", label: "Frappes", soon: true },
  { id: "placement", label: "Placement" },
  { id: "equipe", label: "Équipe" },
  { id: "physique", label: "Physique" },
  { id: "video", label: "Vidéo" },
  { id: "coach", label: "Coach", soon: true },
];
const TABS = [
  { id: "bilan", label: "Bilan", icon: "M3 3h7v10H3zM14 3h7v6h-7zM3 17h7v4H3zM14 13h7v8h-7z" },
  { id: "matchs", label: "Matchs", icon: "M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2M7 3v4m10-4v4M3 10h18" },
  { id: "progression", label: "Progression", icon: "M3 20V4m0 16h18M6 15l4-5 4 2 6-8" },
];

// ====================================================================== //
// Utilitaires
// ====================================================================== //
const $ = (id) => document.getElementById(id);
const app = $("app");
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const nf = (v, d = 0) => (v === null || v === undefined || Number.isNaN(v)) ? "–"
  : Number(v).toLocaleString("fr-FR", { minimumFractionDigits: d, maximumFractionDigits: d });
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const mmss = (s) => { s = Math.max(0, Math.round(s || 0)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
const fmtDur = (s) => { if (!s) return ""; const m = Math.round(s / 60); return m >= 60 ? `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}` : `${m} min`; };
const fmtDate = (s) => new Date(s).toLocaleDateString("fr-FR", { weekday: "short", day: "numeric", month: "short" });
const fmtTime = (s) => new Date(s).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
function bsearch(arr, v) { let lo = 0, hi = arr.length; while (lo < hi) { const m = (lo + hi) >> 1; if (arr[m] < v) lo = m + 1; else hi = m; } return lo; }
const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* stockage indisponible */ } },
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const fmtSize = (b) => b >= 1e9 ? `${nf(b / 1e9, 2)} Go` : `${nf(b / 1e6, 0)} Mo`;
function pctChange(a, b) { return (a == null || b == null || !b) ? null : 100 * (a - b) / b; }

// ====================================================================== //
// Analyse : portage JS de analyse() du programme + indicateurs dérivés
// tr = { t: Float64Array, x: [4 x Float32Array], y: [4 x Float32Array] } (NaN = joueur non vu)
// ====================================================================== //
function analyse(tr) {
  const t = tr.t, n = t.length, duration = n > 1 ? t[n - 1] - t[0] : 0;
  const joueurs = {}, names = ["J1 (A, gauche)", "J2 (A, droite)", "J3 (B, gauche)", "J4 (B, droite)"];
  for (let s = 0; s < 4; s++) {
    const X = tr.x[s], Y = tr.y[s];
    let nv = 0, dist = 0, vmax = 0, zv = 0, zt = 0, zf = 0, dn = 0;
    for (let i = 0; i < n; i++) {
      if (Number.isNaN(X[i])) continue;
      nv++;
      const d = Math.abs(Y[i] - NET_Y); dn += d;
      if (d < ZONE_VOLEE) zv++; else if (d < ZONE_TRANSITION) zt++; else zf++;
      if (i < n - 1 && !Number.isNaN(X[i + 1])) {
        const dd = Math.hypot(X[i + 1] - X[i], Y[i + 1] - Y[i]), dt = t[i + 1] - t[i];
        if (dt > 0 && dd / dt <= MAX_SPEED) dist += dd;
      }
      const j = bsearch(t, t[i] + 1);
      if (j < n && !Number.isNaN(X[j]) && t[j] - t[i] <= 1.5) {
        const v = Math.hypot(X[j] - X[i], Y[j] - Y[i]) / (t[j] - t[i]);
        if (v <= MAX_SPEED && v > vmax) vmax = v;
      }
    }
    const presMin = n ? nv / n * duration / 60 : 0;
    joueurs[names[s]] = {
      presence_pct: n ? +(100 * nv / n).toFixed(1) : 0,
      distance_m: +dist.toFixed(1),
      distance_par_min_m: presMin > 0 ? +(dist / presMin).toFixed(1) : null,
      vitesse_max_kmh: +(vmax * 3.6).toFixed(1),
      distance_moyenne_au_filet_m: nv ? +(dn / nv).toFixed(2) : null,
      zones_pct: nv ? { volee: +(100 * zv / nv).toFixed(1), transition: +(100 * zt / nv).toFixed(1), fond: +(100 * zf / nv).toFixed(1) }
                    : { volee: 0, transition: 0, fond: 0 },
    };
  }
  const equipes = {};
  for (const [name, a, b] of [["Equipe A (J1+J2)", 0, 1], ["Equipe B (J3+J4)", 2, 3]]) {
    let m = 0, lat = 0, dep = 0, al = 0, net = 0;
    for (let i = 0; i < n; i++) {
      const xa = tr.x[a][i], ya = tr.y[a][i], xb = tr.x[b][i], yb = tr.y[b][i];
      if (Number.isNaN(xa) || Number.isNaN(xb) || Math.sign(ya - NET_Y) !== Math.sign(yb - NET_Y)) continue;
      m++; lat += Math.abs(xa - xb); const d = Math.abs(ya - yb); dep += d;
      if (d < ALIGN_DEPTH) al++;
      if (Math.abs(ya - NET_Y) < ZONE_VOLEE && Math.abs(yb - NET_Y) < ZONE_VOLEE) net++;
    }
    equipes[name] = m ? {
      ecart_lateral_moyen_m: +(lat / m).toFixed(2), ecart_profondeur_moyen_m: +(dep / m).toFixed(2),
      temps_alignes_pct: +(100 * al / m).toFixed(1), temps_au_filet_ensemble_pct: +(100 * net / m).toFixed(1), echantillons: m,
    } : { echantillons: 0 };
  }
  return { duree_analysee_s: +duration.toFixed(1), joueurs, equipes };
}

// Statistiques "par joueur" indexées 0..3 à partir du JSON stocké
function playersOf(stats) {
  const out = [null, null, null, null];
  Object.entries(stats?.joueurs || {}).forEach(([k, v], i) => {
    const s = /^J([1-4])/.exec(k) ? +/^J([1-4])/.exec(k)[1] - 1 : i;
    out[s] = v;
  });
  return out;
}
function teamsOf(stats) {
  const e = Object.entries(stats?.equipes || {});
  return [e[0] ? e[0][1] : null, e[1] ? e[1][1] : null];
}

// Indicateurs calculés dans la page à partir des positions
function derive(tr) {
  const t = tr.t, n = t.length, t0 = n ? t[0] : 0, dur = n > 1 ? t[n - 1] - t0 : 0;
  const nMin = Math.max(1, Math.ceil(dur / 60));
  const P = [];
  for (let s = 0; s < 4; s++) {
    const X = tr.x[s], Y = tr.y[s];
    const perMin = new Float32Array(nMin), presMin = new Float32Array(nMin);
    const heat = new Float32Array(40 * 80);
    let sprints = 0, lastSprint = -1e9, inSprint = false, montees = [], atNet = false;
    let sx = 0, sdn = 0, nv = 0;
    const third = dur / 3; let d1 = 0, d3 = 0, p1 = 0, p3 = 0;
    for (let i = 0; i < n; i++) {
      if (Number.isNaN(X[i])) { inSprint = false; continue; }
      nv++;
      const dn = Math.abs(Y[i] - NET_Y);
      sdn += dn; sx += Y[i] < NET_Y ? X[i] : COURT_W - X[i];   // gauche/droite vu par le joueur
      const gx = clamp(Math.floor(X[i] / COURT_W * 40), 0, 39), gy = clamp(Math.floor(Y[i] / COURT_L * 80), 0, 79);
      heat[gy * 40 + gx]++;
      const mi = Math.min(nMin - 1, Math.floor((t[i] - t0) / 60));
      const dtp = i < n - 1 ? t[i + 1] - t[i] : 0;
      presMin[mi] += dtp;
      const rel = t[i] - t0;
      if (rel < third) p1 += dtp; else if (rel >= 2 * third) p3 += dtp;
      if (i < n - 1 && !Number.isNaN(X[i + 1])) {
        const dd = Math.hypot(X[i + 1] - X[i], Y[i + 1] - Y[i]);
        if (dtp > 0 && dd / dtp <= MAX_SPEED) {
          perMin[mi] += dd;
          if (rel < third) d1 += dd; else if (rel >= 2 * third) d3 += dd;
        }
      }
      // vitesse sur 1 s (comme la vitesse max du programme)
      const j = bsearch(t, t[i] + 1);
      let v = 0;
      if (j < n && !Number.isNaN(X[j]) && t[j] - t[i] <= 1.5) v = Math.hypot(X[j] - X[i], Y[j] - Y[i]) / (t[j] - t[i]);
      if (v > SPRINT && v <= MAX_SPEED) { if (!inSprint && t[i] - lastSprint > 2) sprints++; inSprint = true; lastSprint = t[i]; }
      else inSprint = false;
      // montées au filet (avec hystérésis)
      if (!atNet && dn < ZONE_VOLEE) { atNet = true; montees.push(t[i]); }
      else if (atNet && dn > ZONE_VOLEE + 2.5) atNet = false;
    }
    P.push({
      perMin: Array.from(perMin, (d, k) => presMin[k] > 20 ? d / presMin[k] * 60 : null),
      sprints, montees, heat,
      debut: p1 > 0 ? d1 / p1 * 60 : null, fin: p3 > 0 ? d3 / p3 * 60 : null,
      meanX: nv ? sx / nv : null, meanDn: nv ? sdn / nv : null,
    });
  }
  const T = [];
  const seqs = [];
  for (const [ti, a, b] of [[0, 0, 1], [1, 2, 3]]) {
    let m = 0, gap = 0, pd = 0;
    const kinds = { decal: [], trou: [], filet: [] };
    const open = { decal: null, trou: null, filet: null };
    const close = (k, tt) => { if (open[k] !== null) { if (tt - open[k] >= 2.5) kinds[k].push([open[k], tt]); open[k] = null; } };
    for (let i = 0; i < n; i++) {
      const xa = tr.x[a][i], ya = tr.y[a][i], xb = tr.x[b][i], yb = tr.y[b][i];
      const ok = !Number.isNaN(xa) && !Number.isNaN(xb) && Math.sign(ya - NET_Y) === Math.sign(yb - NET_Y);
      if (!ok) { for (const k in open) close(k, t[i]); continue; }
      m++;
      const lat = Math.abs(xa - xb), dep = Math.abs(ya - yb);
      pd += Math.hypot(xa - xb, ya - yb);
      if (lat > CENTRE_GAP) gap++;
      const cond = { decal: dep > 3, trou: lat > CENTRE_GAP, filet: Math.abs(ya - NET_Y) < ZONE_VOLEE && Math.abs(yb - NET_Y) < ZONE_VOLEE };
      for (const k in cond) { if (cond[k]) { if (open[k] === null) open[k] = t[i]; } else close(k, t[i]); }
    }
    for (const k in open) close(k, n ? t[n - 1] : 0);
    // synchronisation : quand l'un monte au filet, le partenaire y est-il dans les 2 s ?
    let tot = 0, ok = 0;
    for (const [p, q] of [[a, b], [b, a]]) {
      for (const tm of P[p].montees) {
        tot++;
        const i0 = bsearch(t, tm - 1), i1 = bsearch(t, tm + 2);
        for (let i = i0; i < Math.min(i1, n); i++) {
          const yq = tr.y[q][i];
          if (!Number.isNaN(yq) && Math.abs(yq - NET_Y) < ZONE_VOLEE) { ok++; break; }
        }
      }
    }
    T.push({
      distPartenaire: m ? pd / m : null, centreOuvert: m ? 100 * gap / m : null,
      synchro: tot ? 100 * ok / tot : null, montees: tot,
    });
    const lab = { decal: "Partenaires décalés", trou: "Centre ouvert", filet: "Montée au filet ensemble" };
    for (const k of ["filet", "decal", "trou"]) {
      kinds[k].sort((u, v) => (v[1] - v[0]) - (u[1] - u[0]));
      kinds[k].slice(0, 2).forEach(([s0, s1]) => seqs.push({ team: ti, kind: k, label: lab[k], t0: s0 - t0, t1: s1 - t0 }));
    }
  }
  seqs.sort((u, v) => u.t0 - v.t0);
  return { P, T, seqs, nMin, dur };
}

// Positions allégées (≈ 5 images/s) pour la relecture animée
function lighten(tr) {
  const n = tr.t.length;
  if (n < 2) return tr;
  const step = (tr.t[n - 1] - tr.t[0]) / (n - 1);
  const k = Math.max(1, Math.round(0.2 / step));
  const m = Math.ceil(n / k);
  const out = { t: new Float64Array(m), x: [], y: [] };
  for (let i = 0; i < m; i++) out.t[i] = tr.t[i * k] - tr.t[0];
  for (let s = 0; s < 4; s++) {
    out.x[s] = new Float32Array(m); out.y[s] = new Float32Array(m);
    for (let i = 0; i < m; i++) { out.x[s][i] = tr.x[s][i * k]; out.y[s][i] = tr.y[s][i * k]; }
  }
  return out;
}

// Lecture de positions.csv(.gz) produit par le programme
async function parsePositions(buf) {
  let bytes = new Uint8Array(buf);
  if (bytes[0] === 0x1f && bytes[1] === 0x8b) {
    const ds = new DecompressionStream("gzip");
    bytes = new Uint8Array(await new Response(new Blob([bytes]).stream().pipeThrough(ds)).arrayBuffer());
  }
  const text = new TextDecoder().decode(bytes);
  const lines = text.split(/\r?\n/);
  const head = lines[0].split(";");
  const it = head.indexOf("t"), is = head.indexOf("slot"), ix = head.indexOf("x_m"), iy = head.indexOf("y_m");
  const rows = [];
  for (let l = 1; l < lines.length; l++) {
    if (!lines[l]) continue;
    const c = lines[l].split(";");
    rows.push([+c[it], +c[is], +c[ix], +c[iy]]);
  }
  if (!rows.length) return null;
  const times = [...new Set(rows.map((r) => r[0]))].sort((a, b) => a - b);
  const diffs = []; for (let i = 1; i < Math.min(times.length, 2000); i++) diffs.push(times[i] - times[i - 1]);
  diffs.sort((a, b) => a - b);
  const step = diffs.length ? diffs[diffs.length >> 1] : 1 / 30;
  const t0 = times[0], n = Math.round((times[times.length - 1] - t0) / step) + 1;
  const tr = { t: new Float64Array(n), x: [], y: [] };
  for (let i = 0; i < n; i++) tr.t[i] = t0 + i * step;
  for (let s = 0; s < 4; s++) { tr.x[s] = new Float32Array(n).fill(NaN); tr.y[s] = new Float32Array(n).fill(NaN); }
  for (const [tt, s, x, y] of rows) {
    const i = Math.round((tt - t0) / step);
    if (s >= 0 && s < 4 && i >= 0 && i < n) { tr.x[s][i] = x; tr.y[s][i] = y; }
  }
  // même lissage que le programme : médiane glissante 0,3 s qui ignore les trous
  const w = Math.max(3, Math.round(0.3 / step) | 1), half = w >> 1, buf2 = [];
  for (let s = 0; s < 4; s++) for (const A of [tr.x[s], tr.y[s]]) {
    const src = A.slice();
    for (let i = 0; i < n; i++) {
      if (Number.isNaN(src[i])) continue;
      buf2.length = 0;
      for (let j = Math.max(0, i - half); j <= Math.min(n - 1, i + half); j++) if (!Number.isNaN(src[j])) buf2.push(src[j]);
      buf2.sort((a, b) => a - b);
      const L = buf2.length;
      A[i] = L % 2 ? buf2[L >> 1] : (buf2[L / 2 - 1] + buf2[L / 2]) / 2;
    }
  }
  return tr;
}

// ====================================================================== //
// Données simulées (mode démo)
// ====================================================================== //
function rng(seed) { let a = seed >>> 0; return () => { a = (a + 0x6D2B79F5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; }

function simulate(seed, durS, level) {
  const R = rng(seed), dt = 0.2, n = Math.round(durS / dt);
  const tr = { t: new Float64Array(n), x: [], y: [] };
  for (let s = 0; s < 4; s++) { tr.x[s] = new Float32Array(n); tr.y[s] = new Float32Array(n); }
  // personnalité de chaque joueur : vitesse, goût du filet, retard de réaction
  const pers = [
    { vmax: 5.6 + level * 0.5, net: 2.6 - level * 0.3, lag: 0.5 - level * 0.2, trans: 0.18 - level * 0.08 },
    { vmax: 5.2, net: 3.0, lag: 0.9, trans: 0.12 },
    { vmax: 5.4, net: 2.8, lag: 0.6, trans: 0.10 },
    { vmax: 5.0, net: 3.3, lag: 1.0, trans: 0.16 },
  ];
  const pos = [[2.6, 2], [7.4, 2], [2.6, 18], [7.4, 18]];
  const side = [-1, 1];                              // équipe A côté caméra au début
  const mode = [0, 0], pend = [[0, 0], [0, 0]];      // 0 = défense, 1 = attaque ; changement différé par joueur
  let ball = 0, phase = "pause", phaseEnd = 6, nextSwitch = 9 * 60 + R() * 120, server = 0, points = 0;
  let occl = [0, 0, 0, 0];
  for (let i = 0; i < n; i++) {
    const t = i * dt, prog = t / durS;
    if (t > nextSwitch && phase === "pause") { side[0] *= -1; side[1] *= -1; nextSwitch = t + 8 * 60 + R() * 180; phaseEnd = t + 18; }
    if (t > phaseEnd) {
      if (phase === "pause") { phase = "point"; phaseEnd = t + 5 + R() * 22; mode[server] = 1; mode[1 - server] = 0;
        pend[server][0] = t + 1 + R(); pend[server][1] = t + 1 + R(); pend[1 - server][0] = pend[1 - server][1] = t; }
      else { phase = "pause"; phaseEnd = t + 6 + R() * 9; points++; if (points % 6 === 0) server = 1 - server; }
    }
    if (phase === "point") {
      if (R() < dt / 2.8) { const tm = R() < 0.5 ? 0 : 1; mode[tm] = mode[tm] ? (R() < 0.6 ? 0 : 1) : (R() < 0.55 ? 1 : 0); if (mode[tm]) mode[1 - tm] = 0;
        const p0 = tm * 2; pend[tm][0] = t + pers[p0].lag * R(); pend[tm][1] = t + pers[p0 + 1].lag * (0.4 + R()); }
      ball = clamp(ball + (R() - 0.5) * 0.9, -1.8, 1.8);
    } else ball *= 0.97;
    for (let s = 0; s < 4; s++) {
      const tm = s >> 1, me = pers[s], left = s % 2 === 0;
      let dn, xr;
      if (phase === "pause") { const back = (points % 2 === 0) === left; dn = tm === server ? (back ? 8.6 : 3.2) : (back ? 8.2 : 6.0); xr = left ? 3.0 : 7.0; }
      else {
        const m = t >= pend[tm][s % 2] ? mode[tm] : 1 - mode[tm];
        if (m && R() < dt / 4) pend[tm][s % 2] = t;
        dn = m ? me.net + (R() - 0.5) * 0.25 : 8.0 + (R() - 0.5) * 0.3;
        if (R() < me.trans * dt * 3) dn = 5 + R() * 1.6;
        xr = (left ? 2.7 : 7.3) + ball * (m ? 0.8 : 1.1);
      }
      const ty = NET_Y + side[tm] * dn, tx = side[tm] < 0 ? xr : COURT_W - xr;
      const [px, py] = pos[s];
      let vx = (tx - px) * 1.5, vy = (ty - py) * 1.5;
      const sp = Math.hypot(vx, vy), lim = (phase === "pause" ? 1.6 : me.vmax) * (1 - 0.12 * prog);
      if (sp > lim) { vx *= lim / sp; vy *= lim / sp; }
      pos[s] = [clamp(px + vx * dt, -0.4, COURT_W + 0.4), clamp(py + vy * dt, -0.6, COURT_L + 0.6)];
      if (occl[s] > 0) occl[s]--; else if (R() < 0.004) occl[s] = 2 + Math.floor(R() * 8);
      tr.x[s][i] = occl[s] ? NaN : pos[s][0] + (R() - 0.5) * 0.04;
      tr.y[s][i] = occl[s] ? NaN : pos[s][1] + (R() - 0.5) * 0.04;
    }
    tr.t[i] = t;
  }
  return tr;
}

function courtPhoto() {
  const c = document.createElement("canvas"); c.width = 1280; c.height = 720;
  const g = c.getContext("2d");
  const sky = g.createLinearGradient(0, 0, 0, 720); sky.addColorStop(0, "#1d2733"); sky.addColorStop(1, "#0d1219");
  g.fillStyle = sky; g.fillRect(0, 0, 1280, 720);
  const P = [[150, 690], [1130, 690], [880, 250], [400, 250]];
  g.fillStyle = "#2a5d9c"; g.beginPath(); P.forEach(([x, y], i) => i ? g.lineTo(x, y) : g.moveTo(x, y)); g.closePath(); g.fill();
  g.strokeStyle = "#e8eef5"; g.lineWidth = 4; g.stroke();
  const Hc = homography([[0, 0, ...P[0]], [10, 0, ...P[1]], [10, 20, ...P[2]], [0, 20, ...P[3]]]);
  const at = (u, v) => Hc(u * 10, v * 20);
  const line = (a, b) => { g.beginPath(); g.moveTo(...a); g.lineTo(...b); g.stroke(); };
  g.lineWidth = 3; line(at(0, 3.05 / 20), at(1, 3.05 / 20)); line(at(0, 16.95 / 20), at(1, 16.95 / 20)); line(at(.5, 3.05 / 20), at(.5, 16.95 / 20));
  g.strokeStyle = "#dfe6ee"; g.lineWidth = 6; line(at(0, .5), at(1, .5));
  g.fillStyle = "#ffffff22"; g.fillRect(380, 120, 520, 130);
  return c.toDataURL("image/jpeg", 0.8);
}

const DEMO_NAMES = ["David", "Thomas", "Karim", "Lucas"];
const demoProfiles = [...DEMO_NAMES, "Julien", "Sofia"].map((nom, i) => ({ id: "p" + i, nom, moi: i === 0 }));
function buildDemo() {
  const places = ["Club du Pontet", "Padel Avignon", "Club du Pontet", "Urban Padel", "Club du Pontet", "Padel Avignon", "Urban Padel"];
  const scores = ["6-4 3-6 6-3", "4-6 4-6", "6-2 6-4", "7-5 6-7 4-6", "6-3 6-3", "6-4 7-6", "3-6 6-4 6-2"];
  const now = Date.now(), list = [];
  for (let k = 0; k < 7; k++) {
    const created = new Date(now - (k * 6 + 1) * 86400000 - 3 * 3600000).toISOString();
    const seed = 101 + k, dur = (55 + ((k * 7) % 25)) * 60, level = (6 - k) / 6;
    list.push({ id: "demo-" + k, titre: places[k], fichier: `match_${k + 1}.mp4`, statut: "termine", progression: 100, created_at: created,
      duree_s: dur, _seed: seed, _level: level, stats: null,
      infos: k === 0 ? { moi: 0, score: scores[k] } : { profils: ["p0", k % 3 ? "p1" : "p4", "p2", k % 2 ? "p3" : "p5"], moi: 0, score: scores[k] } });
  }
  list.unshift({ id: "demo-en-cours", titre: "Match du soir", fichier: "VID_20261217.mp4", statut: "en_cours", progression: 37,
    created_at: new Date(now - 2 * 3600000).toISOString(), duree_s: 4100, stats: null, infos: null });
  list.unshift({ id: "demo-calib", titre: null, fichier: "VID_20261217_2.mp4", statut: "a_calibrer", progression: 0,
    created_at: new Date(now - 20 * 60000).toISOString(), duree_s: 3700, frame_path: "demo", stats: null, infos: null });
  for (const m of list) if (m.statut === "termine") m.stats = analyse(simulate(m._seed, m.duree_s, m._level));
  return list;
}

// ====================================================================== //
// Accès aux données : Supabase (réel) ou mémoire (démo)
// ====================================================================== //
let sb = null;
const api = DEMO ? (() => {
  let list = null, photo = null;
  const L = () => (list ||= buildDemo());
  return {
    async session() { return true; },
    async login() { return null; },
    async logout() {},
    async list() { return L().map((m) => ({ ...m })); },
    async get(id) { const m = L().find((x) => x.id === id); return m ? { ...m } : null; },
    async update(id, f) {
      const m = L().find((x) => x.id === id); Object.assign(m, f);
      if (f.statut === "pret") {
        m.statut = "en_cours"; m.progression = 0;
        const timer = setInterval(() => {
          m.progression = Math.min(100, m.progression + 9);
          if (m.progression >= 100) { clearInterval(timer); m._seed = 777; m._level = 0.8; m.stats = analyse(simulate(777, m.duree_s, 0.8)); m.statut = "termine"; }
        }, 700);
      }
      return null;
    },
    async remove(m) { list = L().filter((x) => x.id !== m.id); },
    async url(path) { return path === "demo" ? (photo ||= courtPhoto()) : null; },
    async prevCoins() { return null; },
    async positions(m) { return m._seed ? simulate(m._seed, m.duree_s, m._level) : null; },
    async saveInfos(m, infos) { const x = L().find((y) => y.id === m.id); x.infos = infos; m.infos = infos; },
    async profiles() { return demoProfiles.map((p) => ({ ...p })); },
    async addProfile(nom) { const p = { id: "p" + Date.now(), nom, moi: false }; demoProfiles.push(p); return p; },
    async setMoi(id) { demoProfiles.forEach((p) => { p.moi = p.id === id; }); },
    async thumbs() { return [null, null, null, null]; },
    async pc() { return { url: "demo", online: true }; },
    async token() { return "demo"; },
    addDemoMatch(nom, size) {
      L().unshift({ id: "demo-up-" + Date.now(), titre: null, fichier: nom, statut: "a_calibrer", progression: 0, created_at: new Date().toISOString(),
        duree_s: Math.round(size / 2.2e5), frame_path: "demo", stats: null, infos: null });
    },
  };
})() : (() => {
  sb = window.supabase.createClient(cfg.SUPABASE_URL, cfg.SUPABASE_ANON_KEY);
  const withInfos = (m) => { if (!("infos" in m) || !m.infos) m.infos = store.get("padel-infos-" + m.id, null) || m.infos || null; return m; };
  return {
    async session() { const { data } = await sb.auth.getSession(); return !!data.session; },
    async login(email, pwd) { const { error } = await sb.auth.signInWithPassword({ email, password: pwd }); return error ? error.message : null; },
    async logout() { await sb.auth.signOut(); },
    async list() {
      const { data, error } = await sb.from("padel_matches").select("*").order("created_at", { ascending: false });
      if (error) throw error;
      return data.map(withInfos);
    },
    async get(id) { const { data, error } = await sb.from("padel_matches").select("*").eq("id", id).single(); if (error) throw error; return withInfos(data); },
    async update(id, f) { const { error } = await sb.from("padel_matches").update(f).eq("id", id); return error ? error.message : null; },
    async remove(m) {
      const paths = [m.frame_path, m.heatmap_path, m.positions_path].filter(Boolean);
      if (m.owner) for (let n = 1; n <= 4; n++) paths.push(`${m.owner}/${m.id}/joueur_${n}.jpg`);
      if (paths.length) await sb.storage.from(BUCKET).remove(paths);
      await sb.from("padel_matches").delete().eq("id", m.id);
    },
    async url(path, download = false) {
      if (!path) return null;
      const { data, error } = await sb.storage.from(BUCKET).createSignedUrl(path, 3600, download ? { download: true } : undefined);
      return error ? null : data.signedUrl;
    },
    async prevCoins(id) {
      const { data } = await sb.from("padel_matches").select("coins,created_at").not("coins", "is", null).neq("id", id)
        .order("created_at", { ascending: false }).limit(1);
      return data && data[0] ? data[0].coins : null;
    },
    async positions(m) {
      const u = await this.url(m.positions_path);
      if (!u) return null;
      const r = await fetch(u); if (!r.ok) return null;
      return parsePositions(await r.arrayBuffer());
    },
    async saveInfos(m, infos) {
      m.infos = infos;
      store.set("padel-infos-" + m.id, infos);          // copie locale de secours
      if (m._hasInfosCol) await sb.from("padel_matches").update({ infos }).eq("id", m.id);
    },
    // profils de joueurs (table padel_profils ; sinon gardés sur cet appareil)
    async profiles() {
      const { data, error } = await sb.from("padel_profils").select("id,nom,moi").order("nom");
      if (error) { this._local = true; return store.get("padel-profils", []); }
      this._local = false; return data;
    },
    async addProfile(nom) {
      if (!this._local) {
        const { data: u } = await sb.auth.getUser();
        const { data, error } = await sb.from("padel_profils").insert({ nom, owner: u.user.id }).select("id,nom,moi").single();
        if (!error) return data;
      }
      const L = store.get("padel-profils", []), p = { id: "l" + Date.now() + Math.floor(Math.random() * 1e4), nom, moi: false };
      L.push(p); store.set("padel-profils", L); return p;
    },
    async setMoi(id) {
      if (!this._local) {
        await sb.from("padel_profils").update({ moi: false }).neq("id", id);
        await sb.from("padel_profils").update({ moi: true }).eq("id", id);
      } else store.set("padel-profils", store.get("padel-profils", []).map((p) => ({ ...p, moi: p.id === id })));
    },
    async thumbs(m) {
      if (!m.owner) return [null, null, null, null];
      const paths = [1, 2, 3, 4].map((n) => `${m.owner}/${m.id}/joueur_${n}.jpg`);
      const { data } = await sb.storage.from(BUCKET).createSignedUrls(paths, 3600);
      return [0, 1, 2, 3].map((i) => (data && data[i] && !data[i].error && data[i].signedUrl) || null);
    },
    // adresse du PC (tunnel), publiée par le PC dans la table padel_pc
    async pc() {
      const { data, error } = await sb.from("padel_pc").select("upload_url,vu_le").maybeSingle();
      if (error || !data || !data.upload_url) return null;
      const url = data.upload_url.replace(/\/$/, "");
      let online = false;
      if (Date.now() - new Date(data.vu_le).getTime() < 3 * 60000) {
        try { const r = await fetch(url + "/ping", { signal: AbortSignal.timeout(6000) }); online = r.ok; } catch { online = false; }
      }
      return { url, online };
    },
    async token() { const { data } = await sb.auth.getSession(); return data.session?.access_token; },
  };
})();

// ---------- résultats ouverts depuis un fichier (archive Freebox ou dossier du PC) ----------
// Rien n'est envoyé : le match n'existe que dans cette page, le temps de la consulter.
const LOCAL = [];
{
  const idOf = (a) => (typeof a === "string" ? a : a?.id);
  const loc = (a) => { const id = idOf(a); return id ? LOCAL.find((x) => x.id === id) : null; };
  const wrap = (k, fn) => { const f = api[k].bind(api); api[k] = async (...a) => { const l = loc(a[0]); return l ? fn(l, ...a) : f(...a); }; };
  const list0 = api.list.bind(api);
  api.list = async () => [...LOCAL.map((m) => ({ ...m })), ...(await list0())];
  wrap("get", (l) => ({ ...l }));
  wrap("positions", (l) => l._tr);
  wrap("saveInfos", (l, m, inf) => { l.infos = inf; m.infos = inf; });
  wrap("thumbs", () => [null, null, null, null]);
  wrap("remove", (l) => { LOCAL.splice(LOCAL.indexOf(l), 1); });
  wrap("update", (l, id, f) => { Object.assign(l, f); return null; });
  const url0 = api.url.bind(api);
  api.url = async (path, ...a) => (typeof path === "string" && path.startsWith("blob:") ? path : url0(path, ...a));
}
async function openLocalFiles(files) {
  let stats = null, tr = null, heat = null, name = "";
  for (const f of files) {
    const n = f.name.toLowerCase();
    try {
      if (n.endsWith(".json")) { stats = JSON.parse(await f.text()); name ||= f.name; }
      else if (n.includes("positions") || n.endsWith(".csv") || n.endsWith(".gz")) tr = await parsePositions(await f.arrayBuffer());
      else if (n.endsWith(".png") || n.endsWith(".jpg")) heat = URL.createObjectURL(f);
    } catch (e) { console.warn("fichier illisible", f.name, e); }
  }
  if (!stats && tr) stats = analyse(tr);
  if (!stats || !stats.joueurs) return "Choisis au moins le fichier stats.json ou positions.csv d'un match.";
  const vid = stats.meta?.video ? String(stats.meta.video).split(/[\\/]/).pop() : name;
  const d = files[0]?.lastModified ? new Date(files[0].lastModified) : new Date();
  const m = { id: "local-" + Date.now(), titre: "Archive · " + vid, fichier: vid, statut: "termine", progression: 100, created_at: d.toISOString(),
    duree_s: stats.duree_analysee_s, stats, infos: null, heatmap_path: heat, _isLocal: true, _tr: tr };
  LOCAL.unshift(m);
  S.matches = []; S.cur = null; S.sec = "resume";
  go("bilan", { id: m.id });
  return null;
}

// ====================================================================== //
// État
// ====================================================================== //
const S = {
  tab: "bilan", sec: "resume", matches: [], cur: null, tr: null, lite: null, der: null, loadingPos: false,
  sel: null, pickMode: false, picked: new Set(), cmp: "partenaire", metric: "dpm", seek: null, poll: null, video: null, profils: [], prof: undefined,
};
const profName = (id) => (id && S.profils.find((p) => p.id === id)?.nom) || null;
const infos = (m) => {
  const d = m?.infos || {}, pr = [0, 1, 2, 3].map((i) => (d.profils && d.profils[i]) || null);
  const moiP = S.profils.find((p) => p.moi);
  let moi = Number.isInteger(d.moi) ? d.moi : (moiP && pr.indexOf(moiP.id) >= 0 ? pr.indexOf(moiP.id) : 0);
  return { noms: [0, 1, 2, 3].map((i) => profName(pr[i]) || (d.noms && d.noms[i]) || `J${i + 1}`), profils: pr, moi, score: d.score || "" };
};
const me = () => infos(S.cur).moi;
const nameOf = (s, m = S.cur) => infos(m).noms[s];
const partnerOf = (s) => s ^ 1;
function colorOf(s, m = S.cur) {
  const moi = infos(m).moi;
  if (s === moi) return LIME;
  if (noTeams(m)) return [BLUE, CORAL, AMBER][[0, 1, 2, 3].filter((k) => k !== moi).indexOf(s)];
  if (s === partnerOf(moi)) return BLUE;
  const opp = [0, 1, 2, 3].filter((k) => k >> 1 !== moi >> 1);
  return s === opp[0] ? CORAL : AMBER;
}
const teamName = (ti) => {
  const moi = me();
  return (moi >> 1) === ti ? "Ton équipe" : "Adversaires";
};
// Partenaires qui changent pendant la vidéo (stats.periodes / equipes_non_applicables)
const noTeams = (m = S.cur) => !!m?.stats?.equipes_non_applicables;
const slotOfJ = (j) => { const r = /^J([1-4])/.exec(String(j)); return r ? +r[1] - 1 : null; };
function periodsHtml(m = S.cur, compact = false) {
  const P = (m?.stats?.periodes || []).filter((p) => p && Array.isArray(p.paires));
  if (!P.length || (P.length < 2 && !noTeams(m))) return "";
  const moi = infos(m).moi;
  const pair = (pr) => pr.map((j) => { const k = slotOfJ(j); return k == null ? esc(j) : `<b style="color:${k === moi ? LIME : "inherit"}">${esc(nameOf(k, m))}</b>`; }).join(" + ");
  const reason = Object.values(m.stats.equipes || {}).find((e) => e?.raison)?.raison;
  return `<div class="card periods"><h3>Qui joue avec qui</h3>
    ${noTeams(m) && !compact ? `<p class="muted" style="margin-top:4px">Les partenaires changent pendant la vidéo, donc les stats d'équipe (alignement, écarts, séquences) ne s'appliquent pas à ce match.${reason ? " " + esc(reason) : ""}</p>` : ""}
    <div class="plist">${P.map((p) => `<div class="prow"><span class="tnum muted">${mmss(p.debut_s || 0)} – ${mmss(p.fin_s || 0)}</span>
      <span>${(p.paires || []).map(pair).join(` <span class="muted">contre</span> `)}</span></div>`).join("")}</div></div>`;
}
function stopPoll() { clearInterval(S.poll); S.poll = null; }
function poll(fn, ms) { stopPoll(); S.poll = setInterval(fn, DEMO ? 1200 : ms); }

// ====================================================================== //
// Mise en page générale
// ====================================================================== //
function shell(on) {
  $("tabs").classList.toggle("hidden", !on);
  $("refresh").classList.toggle("hidden", !on);
  $("logout").classList.toggle("hidden", !on || DEMO);
  $("demotag").classList.toggle("hidden", !DEMO);
  $("tabs").innerHTML = TABS.map((t) => `<button data-tab="${t.id}" class="${S.tab === t.id ? "on" : ""}">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="${t.icon}"/></svg>${t.label}${t.id === "matchs" ? `<i class="tabdot ${todoCount() ? "" : "hidden"}" id="tabdot">${todoCount()}</i>` : ""}</button>`).join("");
}
// Matchs qui attendent David (à calibrer, ou en erreur) : bandeau + pastille, même hors de l'onglet Matchs.
function todoList() { return (S.matches || []).filter((m) => m.statut === "a_calibrer" || m.statut === "erreur"); }
function todoCount() { return todoList().length; }
function pendingHtml() {
  const L = todoList(), run = (S.matches || []).filter((m) => m.statut === "en_cours" || m.statut === "pret");
  return L.map((m) => `<button class="card pendband" data-open="${esc(m.id)}"><b>${m.statut === "erreur" ? "Analyse en erreur" : "Nouveau match à calibrer"}</b>
      <span class="muted">${esc(m.titre || m.fichier)} · ${esc(fmtDate(m.created_at))}</span><span class="go">${m.statut === "erreur" ? "Voir" : "Calibrer"} ›</span></button>`).join("")
    + run.map((m) => `<button class="card pendband run" data-open="${esc(m.id)}"><b>${m.statut === "pret" ? "En attente du PC" : `Analyse en cours : ${+m.progression || 0} %`}</b>
      <span class="muted">${esc(m.titre || m.fichier)}</span><span class="go">Voir ›</span></button>`).join("");
}
function paintPending() {
  const b = $("pendband"); if (b) b.innerHTML = pendingHtml();
  const d = $("tabdot"); if (d) { const n = todoCount(); d.textContent = n; d.classList.toggle("hidden", !n); }
}
// Vérification discrète de la liste : toutes les 45 s et au retour sur l'appli (PWA restée ouverte).
const sig = (L) => L.map((m) => m.id + ":" + m.statut + ":" + (m.progression || 0)).join("|");
let bgBusy = false;
async function bgRefresh() {
  if (DEMO || bgBusy || document.hidden || !S.matches) return;
  if (!$("tabs") || $("tabs").classList.contains("hidden")) return;
  bgBusy = true;
  try {
    const L = await api.list();
    if (sig(L) !== sig(S.matches)) {
      S.matches = L;
      if (S.tab === "matchs" && !S.pickMode && !document.querySelector("dialog[open]")) viewList();
      else paintPending();
    }
  } catch { /* hors ligne : on réessaiera */ }
  bgBusy = false;
}
setInterval(bgRefresh, 45000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) bgRefresh(); });
window.addEventListener("focus", bgRefresh);
function go(tab, opts = {}) {
  S.tab = tab; S.pickMode = false; S.picked.clear();
  if (opts.sec) S.sec = opts.sec;
  if (location.hash !== "#" + tab) history.replaceState(null, "", "#" + tab);
  stopPoll(); stopReplay();
  shell(true);
  if (tab === "matchs") return viewList();
  if (tab === "progression") return viewProgress();
  return viewBilan(opts.id);
}

// ====================================================================== //
// Connexion
// ====================================================================== //
function viewLogin(msg) {
  shell(false);
  app.innerHTML = `<form class="card login" id="lf">
    <h1>Bonjour</h1><p class="muted">Connecte-toi pour retrouver tes matchs.</p>
    <input id="em" type="email" placeholder="E-mail" autocomplete="username" required>
    <input id="pw" type="password" placeholder="Mot de passe" autocomplete="current-password" required>
    <button class="btn" type="submit" id="lb">Se connecter</button>
    <p class="err" id="le">${esc(msg || "")}</p>
    <p class="muted">Envie de voir à quoi ça ressemble ? <a href="?demo">Ouvrir la démo</a> (données simulées).</p></form>`;
  $("lf").addEventListener("submit", async (e) => {
    e.preventDefault(); $("lb").disabled = true;
    const err = await api.login($("em").value.trim(), $("pw").value);
    $("lb").disabled = false;
    if (err) $("le").textContent = "Connexion impossible : " + err; else start();
  });
}

// ====================================================================== //
// Onglet Matchs
// ====================================================================== //
async function loadList() {
  try { S.matches = await api.list(); } catch (e) { app.innerHTML = `<p class="err">${esc(e.message)}</p>`; return false; }
  paintPending();
  return true;
}
async function viewList() {
  if (!(await loadList()) || S.tab !== "matchs") return;
  const L = S.matches;
  const done = L.filter((m) => m.statut === "termine");
  const tot = done.reduce((a, m) => a + (m.stats?.duree_analysee_s || 0), 0);
  app.innerHTML = `
    <div class="mhead"><div><h1>Mes matchs</h1>
      <div class="meta"><span>${done.length} analysé${done.length > 1 ? "s" : ""}</span><span>${fmtDur(tot) || "0 min"} de jeu suivies</span></div></div>
      <div class="row"><span class="badge b-soon" id="pcstate">PC…</span>
        ${L.length ? `<button class="ghost" id="pickbtn">${S.pickMode ? "Terminer" : "Supprimer des matchs"}</button>` : ""}
        <label class="btn upbtn">Ajouter une vidéo<input type="file" id="upfile" accept="video/*" class="hidden"></label></div></div>
    <div id="upbox">${uploadHtml()}</div>
    ${S.pickMode ? `<div class="card pickbar"><span class="grow">${S.picked.size ? `${S.picked.size} match${S.picked.size > 1 ? "s" : ""} sélectionné${S.picked.size > 1 ? "s" : ""}` : "Touche les matchs à supprimer"}</span>
      <button class="danger" id="pickdel" ${S.picked.size ? "" : "disabled"}>Supprimer</button></div>` : ""}
    <details class="card" style="margin-bottom:12px"><summary style="cursor:pointer;font-weight:600">Ouvrir un résultat archivé (Freebox ou PC)</summary>
      <p class="muted" style="margin:8px 0">Choisis dans le dossier d'un match <b>stats.json</b>, <b>positions.csv</b> et si tu veux <b>heatmaps.png</b>. Le match s'affiche ici sans rien envoyer.</p>
      <label class="ghost upbtn" style="border:1px solid var(--line)">Choisir les fichiers<input type="file" id="localfiles" multiple accept=".json,.csv,.gz,.png,.jpg" class="hidden"></label>
      <p class="err" id="localerr"></p></details>
    ${L.length ? `<div class="mlist">${L.map((m) => {
      const d = new Date(m.created_at), inf = infos(m);
      return `<button class="mitem ${S.pickMode ? "picking" : ""} ${S.picked.has(m.id) ? "picked" : ""}" ${S.pickMode ? `data-pick="${esc(m.id)}"` : `data-open="${esc(m.id)}"`}>
        <div class="mdate"><b>${d.getDate()}</b><span>${esc(d.toLocaleDateString("fr-FR", { month: "short" }))}</span></div>
        <div><div class="name">${esc(m.titre || m.fichier)}</div>
          <div class="muted">${esc(fmtDate(m.created_at))} · ${esc(fmtTime(m.created_at))}${m.duree_s ? " · " + fmtDur(m.duree_s) : ""}${inf.score ? ` · <span class="score">${esc(inf.score)}</span>` : ""}</div>
          ${m.statut === "en_cours" ? `<div class="pbar"><i style="width:${+m.progression || 0}%"></i></div>` : ""}
          ${m.statut === "a_calibrer" ? `<div class="muted" style="color:#ffd16b">Touche pour calibrer le terrain</div>` : ""}
          ${m.statut === "erreur" && m.message ? `<div class="muted err">${esc(m.message)}</div>` : ""}</div>
        <span class="badge b-${esc(m.statut)}">${esc(STATUS[m.statut] || m.statut)}${m.statut === "en_cours" ? " " + (+m.progression || 0) + " %" : ""}</span></button>`;
    }).join("")}</div>` : `<div class="card center"><h2>Aucun match pour l'instant</h2>
      <p class="muted" style="margin-top:8px">Dépose une vidéo dans le dossier « Padel/a-analyser ». Elle apparaîtra ici dès que le PC l'aura prise en charge.</p></div>`}
    ${DEMO ? `<p class="note">Démo : données simulées. Le match « à calibrer » te permet d'essayer la pose des 4 coins.</p>` : ""}`;
  $("localfiles").onchange = async (e) => { const err = await openLocalFiles([...e.target.files]); if (err && $("localerr")) $("localerr").textContent = err; };
  if ($("pickbtn")) $("pickbtn").onclick = () => { S.pickMode = !S.pickMode; S.picked.clear(); viewList(); };
  if ($("pickdel")) $("pickdel").onclick = () => {
    const sel = S.matches.filter((m) => S.picked.has(m.id)), n = sel.length;
    confirmDialog(`Supprimer ${n} match${n > 1 ? "s" : ""} ?`, "Les statistiques, cartes de chaleur, positions et photos des joueurs seront effacées de Supabase. Les copies sur ta Freebox et les vidéos sur ton PC ne sont pas touchées.", "Supprimer", async () => {
      for (const m of sel) await api.remove(m);
      if (S.cur && S.picked.has(S.cur.id)) { S.cur = null; store.set("padel-last", null); }
      S.pickMode = false; S.picked.clear(); viewList();
    });
  };
  $("upfile").onchange = (e) => { const f = e.target.files[0]; e.target.value = ""; if (f) startUpload(f); };
  api.pc().then((pc) => { const b = $("pcstate"); if (!b) return; b.textContent = pc?.online ? "PC en ligne" : "PC hors ligne"; b.className = "badge " + (pc?.online ? "b-termine" : "b-soon"); }).catch(() => {});
  if (L.some((m) => m.statut !== "termine" && m.statut !== "erreur")) poll(() => { if (S.tab === "matchs" && !document.querySelector("dialog[open]")) viewList(); }, 15000);
}

async function openMatch(id) {
  stopPoll(); stopReplay();
  app.innerHTML = `<p class="center muted">Chargement…</p>`;
  let m;
  try { m = await api.get(id); } catch (e) { app.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
  if (!m) return go("matchs");
  m._hasInfosCol = !DEMO && Object.prototype.hasOwnProperty.call(m, "infos") && m.infos !== undefined;
  if (m.statut === "termine") { store.set("padel-last", id); S.tab = "bilan"; shell(true); return viewBilan(id); }
  S.tab = "matchs"; shell(true);
  if (m.statut === "a_calibrer") return viewCalib(m);
  viewWaiting(m);
}

function manageBlock(m) {
  if (m._isLocal) return `<div class="card" style="margin-top:22px;display:grid;gap:12px"><h3>Résultat ouvert depuis un fichier</h3>
    <p class="muted">Il n'est affiché que sur cet appareil, rien n'a été envoyé. Il disparaît quand tu fermes la page.</p>
    <div class="row"><button class="ghost" data-act="edit">Score et joueurs</button><button class="ghost" data-act="close">Fermer ce résultat</button></div></div>`;
  return `<div class="card" style="margin-top:22px;display:grid;gap:12px">
    <h3>Gérer ce match</h3>
    <div class="muted">Fichier : ${esc(m.fichier)}</div>
    <div class="row">
      <button class="ghost" data-act="edit">Nom, score et joueurs</button>
      ${m.statut === "termine" || m.statut === "erreur" ? `<button class="ghost" data-act="recalib">Refaire la calibration</button>` : ""}
      ${m.positions_path && !DEMO ? `<button class="ghost" data-act="csv">Télécharger les positions</button>` : ""}
      <button class="danger" data-act="delete">Supprimer</button></div></div>`;
}
function bindManage(m) {
  app.querySelectorAll("[data-act]").forEach((b) => b.addEventListener("click", async () => {
    const a = b.dataset.act;
    if (a === "edit") return editDialog(m);
    if (a === "recalib") { await api.update(m.id, { statut: "a_calibrer", message: null }); return openMatch(m.id); }
    if (a === "close") { await api.remove(m); S.cur = null; S.matches = []; store.set("padel-last", null); return go("matchs"); }
    if (a === "csv") { const u = await api.url(m.positions_path, true); if (u) location.href = u; return; }
    if (a === "delete") return confirmDialog("Supprimer ce match ?", "Les statistiques, cartes de chaleur, positions et photos des joueurs seront effacées de Supabase. Les copies sur ta Freebox et les vidéos sur ton PC ne sont pas touchées.", "Supprimer", async () => {
      await api.remove(m); store.set("padel-last", null); S.cur = null; go("matchs");
    });
  }));
}

function viewWaiting(m) {
  app.innerHTML = `<div class="mhead"><div><h1>${esc(m.titre || m.fichier)}</h1>
    <div class="meta"><span>${esc(fmtDate(m.created_at))}</span><span class="badge b-${esc(m.statut)}">${esc(STATUS[m.statut] || m.statut)}</span></div></div></div>
    <div class="card">
      ${m.statut === "en_cours" ? `<h2>Analyse : ${+m.progression || 0} %</h2><div class="pbar" style="height:10px;margin-top:12px"><i style="width:${+m.progression || 0}%"></i></div>
        <p class="muted" style="margin-top:10px">Le PC suit les 4 joueurs image par image. La page se met à jour toute seule.</p>` : ""}
      ${m.statut === "pret" ? `<h2>Calibration enregistrée</h2><p class="muted" style="margin-top:6px">L'analyse démarre dès que le PC est disponible.</p>` : ""}
      ${m.message ? `<p class="${m.statut === "erreur" ? "err" : "muted"}" style="margin-top:10px">${esc(m.message)}</p>` : ""}
      ${m.statut === "erreur" ? `<button class="btn" id="retry" style="margin-top:12px">Relancer l'analyse</button>` : ""}
    </div>${manageBlock(m)}`;
  bindManage(m);
  if ($("retry")) $("retry").onclick = async () => { await api.update(m.id, { statut: "pret", message: null, progression: 0 }); openMatch(m.id); };
  if (m.statut !== "erreur") poll(async () => {
    if (document.querySelector("dialog[open]")) return;
    const x = await api.get(m.id).catch(() => null);
    if (!x) return;
    if (x.statut !== m.statut || x.progression !== m.progression) openMatch(m.id);
  }, 15000);
}

// ---------- calibration au doigt (v2 : repères nommés + lignes) ----------
// x : 0 -> 10 m de gauche à droite vu du téléphone ; y : 0 (fond côté téléphone) -> 20 m
const LANDMARKS = [
  { id: "fond_loin_g", label: "Coin du fond, au loin, à gauche", x: 0, y: 20 },
  { id: "fond_loin_d", label: "Coin du fond, au loin, à droite", x: 10, y: 20 },
  { id: "service_loin_g", label: "Ligne de service au loin, côté gauche", x: 0, y: 20 - 3.05 },
  { id: "service_loin_t", label: "Le T au loin (service + ligne centrale)", x: 5, y: 20 - 3.05 },
  { id: "service_loin_d", label: "Ligne de service au loin, côté droit", x: 10, y: 20 - 3.05 },
  { id: "filet_g", label: "Pied du filet, à gauche", x: 0, y: 10 },
  { id: "filet_c", label: "Milieu du filet, au sol", x: 5, y: 10 },
  { id: "filet_d", label: "Pied du filet, à droite", x: 10, y: 10 },
  { id: "service_proche_g", label: "Ligne de service proche, côté gauche", x: 0, y: 3.05 },
  { id: "service_proche_t", label: "Le T proche (service + ligne centrale)", x: 5, y: 3.05 },
  { id: "service_proche_d", label: "Ligne de service proche, côté droit", x: 10, y: 3.05 },
  { id: "fond_proche_g", label: "Coin du fond côté téléphone, à gauche", x: 0, y: 0 },
  { id: "fond_proche_d", label: "Coin du fond côté téléphone, à droite", x: 10, y: 0 },
];
const LINES = [
  { id: "fond_loin", label: "Ligne de fond au loin", a: [0, 20], b: [10, 20] },
  { id: "service_loin", label: "Ligne de service au loin", a: [0, 16.95], b: [10, 16.95] },
  { id: "centrale", label: "Ligne centrale", a: [5, 3.05], b: [5, 16.95] },
  { id: "service_proche", label: "Ligne de service proche", a: [0, 3.05], b: [10, 3.05] },
  { id: "fond_proche", label: "Ligne de fond côté téléphone", a: [0, 0], b: [10, 0] },
  { id: "laterale_g", label: "Bord gauche du terrain", a: [0, 0], b: [0, 20] },
  { id: "laterale_d", label: "Bord droit du terrain", a: [10, 0], b: [10, 20] },
];
// Homographie terrain (m) -> image (0..1) par moindres carrés, pour l'aperçu des lignes
function homography(pairs) {
  if (pairs.length < 4) return null;
  const A = [], b = [];
  for (const [x0, y0, u, v] of pairs) {
    const x = x0 / 20, y = y0 / 20;
    A.push([x, y, 1, 0, 0, 0, -u * x, -u * y]); b.push(u);
    A.push([0, 0, 0, x, y, 1, -v * x, -v * y]); b.push(v);
  }
  const M = Array.from({ length: 8 }, (_, i) => [...Array.from({ length: 8 }, (_, j) => A.reduce((a, r) => a + r[i] * r[j], 0)), A.reduce((a, r, k) => a + r[i] * b[k], 0)]);
  for (let c = 0; c < 8; c++) {
    let piv = c; for (let r = c + 1; r < 8; r++) if (Math.abs(M[r][c]) > Math.abs(M[piv][c])) piv = r;
    if (Math.abs(M[piv][c]) < 1e-12) return null;
    [M[c], M[piv]] = [M[piv], M[c]];
    for (let r = 0; r < 8; r++) if (r !== c) { const f = M[r][c] / M[c][c]; for (let k = c; k < 9; k++) M[r][k] -= f * M[c][k]; }
  }
  const h = M.map((r, i) => r[8] / r[i]);
  return (x0, y0) => { const x = x0 / 20, y = y0 / 20, w = h[6] * x + h[7] * y + 1; return [(h[0] * x + h[1] * y + h[2]) / w, (h[3] * x + h[4] * y + h[5]) / w]; };
}
const V1_ORDER = ["fond_proche_g", "fond_proche_d", "fond_loin_d", "fond_loin_g"];
function calibFrom(prev) {
  if (!prev) return null;
  if (Array.isArray(prev) && prev.length === 4) return { points: Object.fromEntries(V1_ORDER.map((id, i) => [id, [...prev[i]]])), skipped: new Set(), lignes: {} };
  if (prev.version === 2) return { points: Object.fromEntries((prev.points || []).map((p) => [p.id, [...p.px]])), skipped: new Set(), lignes: Object.fromEntries((prev.lignes || []).map((l) => [l.id, l.px.map((q) => [...q])])) };
  return null;
}
function miniCourt(cur, pts, skipped, lineId) {
  // petit schéma en perspective (vue depuis le téléphone) qui montre le repère à toucher
  const W = 220, H = 150;
  const P = (x, y) => { const k = y / 20, half = 100 - 55 * k; return [W / 2 + (x / 10 - 0.5) * 2 * half, H - 12 - k * (H - 30)]; };
  const seg = (a, b, attrs) => `<line x1="${P(...a)[0]}" y1="${P(...a)[1]}" x2="${P(...b)[0]}" y2="${P(...b)[1]}" ${attrs}/>`;
  let g = `<polygon points="${[[0, 0], [10, 0], [10, 20], [0, 20]].map((q) => P(...q).join(",")).join(" ")}" fill="#2a74c9" stroke="#e8eef5" stroke-width="1.5"/>`;
  for (const L of LINES.slice(1, 4)) g += seg(L.a, L.b, `stroke="#e8eef5" stroke-width="1"`);
  g += seg([-0.4, 10], [10.4, 10], `stroke="#fff" stroke-width="3"`);
  if (lineId) { const L = LINES.find((l) => l.id === lineId); g += seg(L.a, L.b, `stroke="${LIME}" stroke-width="4" stroke-linecap="round"`); }
  for (const m of LANDMARKS) {
    const [x, y] = P(m.x, m.y), on = m.id === cur, done = !!pts[m.id], sk = skipped.has(m.id);
    g += on ? `<circle cx="${x}" cy="${y}" r="9" fill="${LIME}" opacity=".35"/><circle cx="${x}" cy="${y}" r="5" fill="${LIME}"/>`
      : `<circle cx="${x}" cy="${y}" r="3.5" fill="${done ? BLUE : sk ? "#556273" : "#0b1626"}" stroke="${done ? BLUE : "#9fb0c4"}" stroke-width="1"/>`;
  }
  return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;max-width:240px;display:block">${g}<text x="${W / 2}" y="${H - 1}" text-anchor="middle" font-size="10" fill="#8596ab">téléphone</text></svg>`;
}
async function viewCalib(m) {
  if (!m.frame_path) {
    app.innerHTML = `<div class="card"><h2>Préparation</h2><p class="muted" style="margin-top:6px">Le PC prépare encore l'image du terrain…</p>
      ${m.message ? `<p class="muted">${esc(m.message)}</p>` : ""}</div>${manageBlock(m)}`;
    bindManage(m);
    poll(() => openMatch(m.id), 8000);
    return;
  }
  const [url, previous] = await Promise.all([api.url(m.frame_path), api.prevCoins(m.id)]);
  const prev = calibFrom(previous);
  const C = { step: "points", pts: {}, skipped: new Set(), lignes: {}, line: LINES[0].id, hist: [] };
  const curId = () => LANDMARKS.find((l) => !C.pts[l.id] && !C.skipped.has(l.id))?.id || null;
  app.innerHTML = `<div class="mhead"><div><h1>Calibration</h1><div class="meta"><span>${esc(m.titre || m.fichier)}</span></div></div></div>
    <div class="calgrid">
      <div><div class="calib" id="box"><img id="cimg" alt="Image du terrain" draggable="false"><canvas id="ccv"></canvas></div>
        <p class="note">Touche l'image pour placer le repère demandé (garde le doigt appuyé et glisse pour viser avec la loupe). Une fois tous les repères posés, tu peux faire glisser n'importe quel point pour le corriger.</p></div>
      <div class="card calside">
        <div id="cstep"></div>
        <div id="cmini" style="margin:10px 0"></div>
        <div class="row" id="cbtns"></div>
        <p class="muted" id="ccount" style="margin-top:8px"></p>
        <div class="err" id="cbad" style="margin-top:6px;font-size:14px"></div>
        <div class="row" style="margin-top:12px;border-top:1px solid var(--line);padding-top:12px">
          ${prev ? `<button class="ghost" id="cprev">Reprendre la dernière calibration</button>` : ""}
          <button class="ghost" id="creset">Tout recommencer</button></div>
        <button class="btn" id="cok" style="width:100%;margin-top:12px" disabled>Valider et lancer l'analyse</button>
        <p class="err" id="cerr"></p>
      </div></div>
    ${manageBlock(m)}`;
  bindManage(m);
  const box = $("box"), img = $("cimg"), canvas = $("ccv"), ok = $("cok");
  let drag = null, finger = null;
  const nPts = () => Object.keys(C.pts).length;
  function ui() {
    const cur = curId();
    if (C.step === "points") {
      $("cstep").innerHTML = cur ? `<span class="muted">Repère ${LANDMARKS.findIndex((l) => l.id === cur) + 1} sur ${LANDMARKS.length}</span><h2 style="margin-top:4px">${LANDMARKS.find((l) => l.id === cur).label}</h2>`
        : `<h2>Repères placés</h2><p class="muted" style="margin-top:4px">Vérifie que les pointillés verts tombent sur les lignes du terrain. Ajoute des points le long des lignes si l'image est déformée (grand angle), sinon valide.</p>`;
      $("cbtns").innerHTML = (cur ? `<button class="ghost" id="cskip" style="border-color:#ffd16b;color:#ffd16b">Pas visible sur l'image</button>` : "") +
        `<button class="ghost" id="cundo" ${C.hist.length ? "" : "disabled"}>Annuler le dernier</button>` +
        (nPts() >= 4 ? `<button class="${cur ? "ghost" : "btn"}" id="clines">Ajouter des points sur les lignes</button>` : "");
    } else {
      const L = LINES.find((l) => l.id === C.line);
      $("cstep").innerHTML = `<span class="muted">Lignes, facultatif</span><h2 style="margin-top:4px">${L.label}</h2>
        <p class="muted" style="margin-top:4px">Touche l'image en 3 à 6 endroits le long de cette ligne (surtout là où elle paraît courbée), puis choisis la ligne suivante. Les repères ne bougent plus pendant cette étape.</p>
        <div class="who" style="margin-top:10px">${LINES.map((l) => `<button class="chip ${l.id === C.line ? "on" : ""}" data-line="${l.id}">${l.label.replace("Ligne de ", "").replace("Ligne ", "")}${C.lignes[l.id]?.length ? ` · ${C.lignes[l.id].length}` : ""}</button>`).join("")}</div>`;
      $("cbtns").innerHTML = `<button class="ghost" id="cundo" ${C.hist.length ? "" : "disabled"}>Annuler le dernier</button><button class="ghost" id="cback">Retour aux repères</button>`;
    }
    $("cmini").innerHTML = miniCourt(C.step === "points" ? cur : null, C.pts, C.skipped, C.step === "lignes" ? C.line : null);
    $("ccount").textContent = `${nPts()} repère${nPts() > 1 ? "s" : ""} placé${nPts() > 1 ? "s" : ""}${C.skipped.size ? `, ${C.skipped.size} pas visible${C.skipped.size > 1 ? "s" : ""}` : ""}` +
      (Object.values(C.lignes).some((a) => a.length) ? ` · ${Object.values(C.lignes).reduce((a, l) => a + l.length, 0)} points de ligne` : "") + (nPts() < 4 ? " · il en faut au moins 4" : "");
    ok.disabled = nPts() < 4;
    if ($("cskip")) $("cskip").onclick = () => { C.skipped.add(cur); C.hist.push(["skip", cur]); ui(); draw(); };
    if ($("cundo")) $("cundo").onclick = () => {
      const h = C.hist.pop(); if (!h) return;
      if (h[0] === "skip") C.skipped.delete(h[1]); else if (h[0] === "pt") delete C.pts[h[1]]; else if (h[0] === "line") C.lignes[h[1]].pop();
      ui(); draw();
    };
    if ($("clines")) $("clines").onclick = () => { C.step = "lignes"; ui(); draw(); box.scrollIntoView({ behavior: "smooth", block: "start" }); };
    if ($("cback")) $("cback").onclick = () => { C.step = "points"; ui(); draw(); };
    $("cstep").querySelectorAll("[data-line]").forEach((b) => { b.onclick = () => { C.line = b.dataset.line; ui(); draw(); }; });
  }
  function draw() {
    const r = box.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
    canvas.width = r.width * dpr; canvas.height = r.height * dpr;
    const c = canvas.getContext("2d"); c.scale(dpr, dpr);
    const X = ([u, v]) => [u * r.width, v * r.height];
    // aperçu : lignes du terrain recalculées à partir des repères posés
    const pairs = LANDMARKS.filter((l) => C.pts[l.id]).map((l) => [l.x, l.y, ...C.pts[l.id]]);
    const H = homography(pairs);
    C.bad = [];
    if (H) {
      // repères suspects : on cherche le terrain qui colle au plus grand nombre de repères (essais sur 4 repères)
      const lim = Math.max(14, r.width * 0.03), pool = LANDMARKS.filter((l) => C.pts[l.id]);
      const err = (Hx, l) => { const [pu, pv] = Hx(l.x, l.y), [qu, qv] = C.pts[l.id]; return Math.hypot((pu - qu) * r.width, (pv - qv) * r.height); };
      if (pool.length >= 5) {
        let best = null, bestN = 0, bestE = Infinity;
        const n = pool.length;
        for (let a = 0; a < n; a++) for (let b = a + 1; b < n; b++) for (let c2 = b + 1; c2 < n; c2++) for (let d = c2 + 1; d < n; d++) {
          const Hs = homography([pool[a], pool[b], pool[c2], pool[d]].map((q) => [q.x, q.y, ...C.pts[q.id]]));
          if (!Hs) continue;
          const es = pool.map((l) => err(Hs, l)), ins = es.filter((e) => e < lim).length, tot = es.reduce((u, e) => u + Math.min(e, lim), 0);
          if (ins > bestN || (ins === bestN && tot < bestE)) { bestN = ins; bestE = tot; best = es; }
        }
        if (best && bestN >= 4 && bestN < n) pool.forEach((l, i) => { if (best[i] >= lim) C.bad.push(l.id); });
      }
      const Hd = (C.bad.length && homography(pool.filter((l) => !C.bad.includes(l.id)).map((l) => [l.x, l.y, ...C.pts[l.id]]))) || H;
      const segs = [[[0, 0], [10, 0]], [[10, 0], [10, 20]], [[10, 20], [0, 20]], [[0, 20], [0, 0]], [[0, 3.05], [10, 3.05]], [[0, 16.95], [10, 16.95]], [[5, 3.05], [5, 16.95]], [[0, 10], [10, 10]]];
      c.save(); c.setLineDash([6, 5]); c.lineWidth = 2; c.strokeStyle = "rgba(192,250,92,.85)";
      for (const [a, b] of segs) { c.beginPath(); for (let k = 0; k <= 20; k++) { const [x, y] = X(Hd(a[0] + (b[0] - a[0]) * k / 20, a[1] + (b[1] - a[1]) * k / 20)); k ? c.lineTo(x, y) : c.moveTo(x, y); } c.stroke(); }
      c.restore();
    }
    for (const [id, arr] of Object.entries(C.lignes)) {
      const on = id === C.line && C.step === "lignes";
      if (arr.length > 1) { c.beginPath(); arr.forEach((q, i) => { const [x, y] = X(q); i ? c.lineTo(x, y) : c.moveTo(x, y); }); c.strokeStyle = on ? LIME : AMBER; c.lineWidth = 2; c.globalAlpha = 0.7; c.stroke(); c.globalAlpha = 1; }
      arr.forEach((q) => { const [x, y] = X(q); c.beginPath(); c.arc(x, y, 6, 0, 7); c.fillStyle = id === C.line && C.step === "lignes" ? LIME : AMBER; c.fill(); c.lineWidth = 2; c.strokeStyle = "#000a"; c.stroke(); });
    }
    for (const L of LANDMARKS) {
      const q = C.pts[L.id]; if (!q) continue;
      const [x, y] = X(q);
      const bad = C.bad.includes(L.id);
      c.beginPath(); c.arc(x, y, 12, 0, 7); c.fillStyle = "rgba(0,0,0,.55)"; c.fill(); c.lineWidth = 3; c.strokeStyle = bad ? "#ff6b6b" : BLUE; c.stroke();
      c.beginPath(); c.arc(x, y, 2.5, 0, 7); c.fillStyle = "#fff"; c.fill();
    }
    if (finger && img.naturalWidth) {   // loupe
      const [fx, fy] = X(finger), R = Math.min(70, r.width * 0.16), z = 3;
      const lx = fx < r.width / 2 ? r.width - R - 10 : R + 10, ly = R + 10;
      c.save(); c.beginPath(); c.arc(lx, ly, R, 0, 7); c.clip();
      const sw = img.naturalWidth / r.width, sh = img.naturalHeight / r.height;
      c.drawImage(img, (fx - R / z) * sw, (fy - R / z) * sh, (2 * R / z) * sw, (2 * R / z) * sh, lx - R, ly - R, 2 * R, 2 * R);
      c.restore();
      c.beginPath(); c.arc(lx, ly, R, 0, 7); c.lineWidth = 3; c.strokeStyle = LIME; c.stroke();
      c.beginPath(); c.moveTo(lx - 10, ly); c.lineTo(lx + 10, ly); c.moveTo(lx, ly - 10); c.lineTo(lx, ly + 10); c.lineWidth = 1.5; c.strokeStyle = "#fff"; c.stroke();
    }
    const curL = C.step === "points" ? LANDMARKS.find((l) => l.id === curId()) : null;
    const tag = curL ? `Touche : ${curL.label}` : C.step === "lignes" ? `Points sur : ${LINES.find((l) => l.id === C.line).label}` : null;
    if (tag && !finger) {
      c.font = "600 13px Inter, system-ui"; const tw = c.measureText(tag).width;
      c.fillStyle = "rgba(9,14,22,.82)"; c.beginPath(); c.roundRect ? c.roundRect(8, r.height - 34, tw + 20, 26, 8) : c.rect(8, r.height - 34, tw + 20, 26); c.fill();
      c.fillStyle = LIME; c.textAlign = "left"; c.textBaseline = "middle"; c.fillText(tag, 18, r.height - 21);
    }
    const sig = C.bad.join(",");
    if ($("cbad") && $("cbad").dataset.sig !== sig) {
      $("cbad").dataset.sig = sig;
      $("cbad").innerHTML = C.bad.length ? `Ces repères ne collent pas avec les autres (cercle rouge), ils ont peut-être été inversés. Les pointillés verts doivent tomber sur les lignes du terrain.
        <span class="row" style="margin-top:8px">${C.bad.map((id) => `<button class="ghost" data-redo="${id}" style="border-color:#ff6b6b;color:#ff9b9b">Replacer : ${esc(LANDMARKS.find((l) => l.id === id).label)}</button>`).join("")}</span>` : "";
      $("cbad").querySelectorAll("[data-redo]").forEach((b) => { b.onclick = () => { delete C.pts[b.dataset.redo]; C.skipped.delete(b.dataset.redo); C.step = "points"; ui(); draw(); box.scrollIntoView({ behavior: "smooth", block: "start" }); }; });
    }
  }
  const pos = (e) => { const r = box.getBoundingClientRect(); return [clamp((e.clientX - r.left) / r.width, 0, 1), clamp((e.clientY - r.top) / r.height, 0, 1)]; };
  function nearest(p) {
    // étape repères : on peut déplacer les repères ; étape lignes : seulement les points de la ligne en cours,
    // avec une zone de prise plus petite pour pouvoir poser des points serrés ou proches d'un coin
    const r = box.getBoundingClientRect(); let best = null, bd = C.step === "points" ? (curId() ? 0 : 28) : 12;
    const test = (q, ref) => { const d = Math.hypot((q[0] - p[0]) * r.width, (q[1] - p[1]) * r.height); if (d < bd) { bd = d; best = ref; } };
    if (C.step === "points") for (const [id, q] of Object.entries(C.pts)) test(q, ["pt", id]);
    else (C.lignes[C.line] || []).forEach((q, i) => test(q, ["line", C.line, i]));
    return best;
  }
  box.addEventListener("pointerdown", (e) => {
    const p = pos(e), n = nearest(p);
    box.setPointerCapture(e.pointerId);
    if (n) drag = n;
    else if (C.step === "points") { const cur = curId(); if (!cur) return; C.pts[cur] = p; C.hist.push(["pt", cur]); drag = ["pt", cur]; ui(); }
    else { (C.lignes[C.line] ||= []).push(p); C.hist.push(["line", C.line]); drag = ["line", C.line, C.lignes[C.line].length - 1]; ui(); }
    finger = p; draw();
  });
  box.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const p = pos(e); finger = p;
    if (drag[0] === "pt") C.pts[drag[1]] = p; else C.lignes[drag[1]][drag[2]] = p;
    draw();
  });
  const up = () => { drag = null; finger = null; draw(); };
  box.addEventListener("pointerup", up); box.addEventListener("pointercancel", up);
  img.addEventListener("load", draw);
  img.src = url || "";
  window.addEventListener("resize", draw);
  $("creset").onclick = () => { C.pts = {}; C.skipped = new Set(); C.lignes = {}; C.hist = []; C.step = "points"; ui(); draw(); };
  if ($("cprev")) $("cprev").onclick = () => {
    C.pts = { ...prev.points }; C.lignes = JSON.parse(JSON.stringify(prev.lignes)); C.hist = [];
    C.skipped = new Set(LANDMARKS.filter((l) => !C.pts[l.id]).map((l) => l.id)); ui(); draw();
  };
  ok.onclick = async () => {
    ok.disabled = true;
    const r5 = (v) => Number(v.toFixed(5));
    const coins = {
      version: 2, image_w: img.naturalWidth || m.frame_w || null, image_h: img.naturalHeight || m.frame_h || null,
      points: LANDMARKS.filter((l) => C.pts[l.id]).map((l) => ({ id: l.id, px: C.pts[l.id].map(r5) })),
      lignes: Object.entries(C.lignes).filter(([, a]) => a.length).map(([id, a]) => ({ id, px: a.map((q) => q.map(r5)) })),
    };
    const err = await api.update(m.id, { coins, statut: "pret", message: null, progression: 0 });
    if (err) { $("cerr").textContent = "Enregistrement impossible : " + err; ok.disabled = false; return; }
    openMatch(m.id);
  };
  ui(); draw();
}

// ====================================================================== //
// Onglet Bilan (un match analysé, 7 rubriques)
// ====================================================================== //
async function viewBilan(id) {
  if (!S.matches.length && !(await loadList())) return;
  const done = S.matches.filter((m) => m.statut === "termine");
  id = id || (S.cur && S.cur.id) || store.get("padel-last", null);
  let m = done.find((x) => x.id === id) || done[0];
  if (!m) {
    app.innerHTML = `<div id="pendband">${pendingHtml()}</div><div class="card center"><h2>Pas encore de bilan</h2><p class="muted" style="margin-top:8px">Dès qu'un match est analysé, son bilan apparaît ici.</p>
      <button class="btn" style="margin-top:16px" data-tab="matchs">Voir mes matchs</button></div>`;
    return;
  }
  if (!S.cur || S.cur.id !== m.id) {
    try { m = await api.get(m.id) || m; } catch { /* on garde la version de la liste */ }
    m._hasInfosCol = !DEMO && !m._isLocal && Object.prototype.hasOwnProperty.call(m, "infos");
    S.cur = m; S.tr = null; S.lite = null; S.der = null; S.sel = infos(m).moi;
    store.set("padel-last", m.id);
    loadPositions(m);
  }
  renderBilan();
}

async function loadPositions(m) {
  S.loadingPos = true;
  try {
    const tr = await api.positions(m);
    if (S.cur !== m) return;
    if (tr) { S.tr = tr; S.der = derive(tr); S.lite = lighten(tr); if (!m.stats) m.stats = analyse(tr); }
  } catch (e) { console.warn("positions", e); }
  if (S.cur !== m) return;
  S.loadingPos = false;
  if (S.tab === "bilan") renderBilan();
}

function renderBilan() {
  stopReplay();
  const m = S.cur, inf = infos(m), st = m.stats || {};
  const sec = SECTIONS.find((x) => x.id === S.sec) ? S.sec : "resume";
  app.innerHTML = `
    <div class="mhead"><div><h1>${esc(m.titre || m.fichier)}</h1>
      <div class="meta"><span>${esc(fmtDate(m.created_at))} · ${esc(fmtTime(m.created_at))}</span><span>${fmtDur(st.duree_analysee_s)} analysées</span>
      ${inf.score ? `<span class="score">${esc(inf.score)}</span>` : `<button class="ghost" style="min-height:30px;padding:0 10px;font-size:13px" data-act="edit">+ score et joueurs</button>`}</div></div>
      ${S.matches.filter((x) => x.statut === "termine").length > 1 ? `<select id="pick" aria-label="Changer de match" style="width:auto;max-width:100%">
        ${S.matches.filter((x) => x.statut === "termine").map((x) => `<option value="${esc(x.id)}" ${x.id === m.id ? "selected" : ""}>${esc(fmtDate(x.created_at))} · ${esc(x.titre || x.fichier)}</option>`).join("")}</select>` : ""}
    </div>
    <div id="pendband">${pendingHtml()}</div>
    <div class="subnav" role="tablist">${SECTIONS.map((x) => `<button role="tab" data-sec="${x.id}" class="${x.id === sec ? "on" : ""}" aria-selected="${x.id === sec}">${x.label}${x.soon ? `<span class="soon">bientôt</span>` : ""}</button>`).join("")}</div>
    <div id="secbody"></div>
    ${DEMO && !m._isLocal ? `<p class="note">Démo : match simulé, aucune vraie donnée.</p>` : ""}
    ${manageBlock(m)}`;
  if ($("pick")) $("pick").onchange = (e) => viewBilan(e.target.value);
  const body = $("secbody");
  body.innerHTML = ({ resume: secResume, frappes: secFrappes, placement: secPlacement, equipe: secEquipe, physique: secPhysique, video: secVideo, coach: secCoach })[sec]();
  bindManage(m);
  afterRender(sec);
  const on = document.querySelector(".subnav .on"); if (on) on.scrollIntoView({ block: "nearest", inline: "center" });
}

const posNote = () => S.der ? "" : S.loadingPos
  ? `<p class="note">Chargement des positions du match…</p>`
  : `<p class="note">Positions indisponibles pour ce match : seules les statistiques calculées par le PC sont affichées.</p>`;

function chips(active, onlyAttr = "data-player") {
  return `<div class="who">${[0, 1, 2, 3].map((s) => `<button class="chip ${s === active ? "on" : ""}" ${onlyAttr}="${s}" style="--c:${colorOf(s)}"><span class="dot" style="--c:${colorOf(s)}"></span>${esc(nameOf(s))}${s === me() ? " (moi)" : ""}</button>`).join("")}</div>`;
}
function tile(k, v, unit, link, delta) {
  const tag = link ? "button" : "div";
  return `<${tag} class="tile" ${link ? `data-sec="${link}"` : ""}><span class="k">${k}</span><span class="v">${v}${unit ? `<small>${unit}</small>` : ""}</span>${delta || ""}</${tag}>`;
}
function deltaHtml(cur, prev, better = 1, unit = "%") {
  if (cur == null || prev == null) return "";
  const d = unit === "pts" ? cur - prev : pctChange(cur, prev);
  if (d == null) return "";
  const cls = Math.abs(d) < 2 ? "flat" : (d * better > 0 ? "up" : "down");
  const arrow = Math.abs(d) < 2 ? "=" : d > 0 ? "▲" : "▼";
  return `<span class="d ${cls}">${arrow} ${nf(Math.abs(d), 0)} ${unit === "pts" ? "pts" : "%"} vs matchs précédents</span>`;
}
// moyenne de "moi" sur les matchs analysés avant celui-ci
function histAvg(fn, before = S.cur) {
  const prev = S.matches.filter((x) => x.statut === "termine" && x.stats && new Date(x.created_at) < new Date(before.created_at));
  const vals = prev.map((x) => fn(playersOf(x.stats)[infos(x).moi], x)).filter((v) => v != null);
  return vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null;
}

// ---------- Résumé ----------
function skills(s) {
  const pl = playersOf(S.cur.stats), tm = teamsOf(S.cur.stats);
  const mx = (f) => Math.max(...pl.map((p) => (p ? f(p) || 0 : 0)), 1e-9);
  const p = pl[s]; if (!p) return null;
  const phys = 50 * (p.distance_par_min_m || 0) / mx((q) => q.distance_par_min_m) + 50 * (p.vitesse_max_kmh || 0) / mx((q) => q.vitesse_max_kmh);
  const plac = 100 - (p.zones_pct?.transition || 0);
  const coord = tm[s >> 1]?.temps_alignes_pct ?? null;
  return [null, null, null, plac, phys, coord];
}
function facts() {
  const pl = playersOf(S.cur.stats), moi = me(), p = pl[moi], out = [];
  if (!p) return out;
  const rank = (f, hi = true) => { const v = pl.map((q, i) => [q ? f(q) : null, i]).filter((x) => x[0] != null).sort((a, b) => hi ? b[0] - a[0] : a[0] - b[0]); return v.findIndex((x) => x[1] === moi); };
  const name = (i) => esc(nameOf(i));
  const r1 = rank((q) => q.distance_m);
  if (r1 === 0) out.push([LIME, `Tu es le joueur qui a le plus couru : <b>${nf(p.distance_m)} m</b>.`]);
  else if (r1 === 3) out.push([CORAL, `Tu es celui qui a le moins couru (${nf(p.distance_m)} m).`]);
  const z = p.zones_pct || {}, rp = pl[partnerOf(moi)];
  if (rp && !noTeams()) {
    const dv = (z.volee || 0) - (rp.zones_pct?.volee || 0);
    if (Math.abs(dv) >= 5) out.push([dv > 0 ? LIME : CORAL, `Au filet, tu passes <b>${nf(z.volee)} %</b> du temps, ${dv > 0 ? "plus" : "moins"} que ${name(partnerOf(moi))} (${nf(rp.zones_pct?.volee)} %).`]);
  }
  if ((z.transition || 0) >= 20) out.push([CORAL, `<b>${nf(z.transition)} %</b> du temps en zone de transition (entre 4 et 7 m du filet), là où on est le plus exposé.`]);
  const rt = rank((q) => q.zones_pct?.transition, false);
  if (rt === 0 && (z.transition || 0) < 20) out.push([LIME, `C'est toi qui restes le moins en zone de transition (${nf(z.transition)} %).`]);
  const tm = teamsOf(S.cur.stats)[moi >> 1];
  if (!noTeams() && tm?.temps_alignes_pct != null) out.push([tm.temps_alignes_pct >= 55 ? LIME : CORAL, `Avec ${name(partnerOf(moi))}, vous êtes alignés <b>${nf(tm.temps_alignes_pct)} %</b> du temps (moins de 1,5 m d'écart en profondeur).`]);
  const d = S.der?.P[moi];
  if (d?.debut && d?.fin) { const c = pctChange(d.fin, d.debut); if (Math.abs(c) >= 6) out.push([c > 0 ? LIME : CORAL, `En fin de match tu cours ${c > 0 ? "plus" : "moins"} qu'au début (${c > 0 ? "+" : ""}${nf(c)} % de distance par minute).`]); }
  return out.slice(0, 4);
}
function secResume() {
  const s = S.sel ?? me(), pl = playersOf(S.cur.stats), p = pl[s] || {}, z = p.zones_pct || {}, d = S.der?.P[s];
  const tm = teamsOf(S.cur.stats)[s >> 1] || {}, isMe = s === me();
  const H = (fn, better = 1, unit) => isMe ? deltaHtml(fn(p), histAvg(fn), better, unit) : "";
  const fs = facts();
  const who = !infos(S.cur).profils.some(Boolean) ? `<div class="card whoband"><div class="grow"><h3>Qui est qui ?</h3>
      <p class="muted" style="margin-top:4px">Relie les 4 joueurs détectés à tes profils pour suivre leur progression d'un match à l'autre.</p></div>
      <div class="row" id="whoimgs" style="gap:6px">${[0, 1, 2, 3].map((k) => avatar(k, null, 44)).join("")}</div>
      <button class="btn" data-act="edit">Choisir les joueurs</button></div>` : "";
  return `${who}${periodsHtml(S.cur, true)}
    <div class="sec"><h2>${isMe ? "Ton match" : esc(nameOf(s))}</h2></div>
    ${chips(s)}
    <div class="grid g4 tiles" style="margin-top:12px">
      ${tile("Distance parcourue", nf(p.distance_m), "m", "physique", H((q) => q.distance_par_min_m, 1))}
      ${tile("Vitesse max", nf(p.vitesse_max_kmh, 1), "km/h", "physique", H((q) => q.vitesse_max_kmh, 1))}
      ${tile("Temps au filet", nf(z.volee), "%", "placement", H((q) => q.zones_pct?.volee, 1, "pts"))}
      ${tile("En transition", nf(z.transition), "%", "placement", H((q) => q.zones_pct?.transition, -1, "pts"))}
      ${tile("Montées au filet", d ? nf(d.montees.length) : "–", "", "placement")}
      ${tile("Accélérations", d ? nf(d.sprints) : "–", "> 14 km/h", "physique")}
      ${noTeams() ? "" : tile("Alignés avec le partenaire", nf(tm.temps_alignes_pct), "%", "equipe")}
      ${tile("Distance par minute", nf(p.distance_par_min_m), "m", "physique")}
    </div>
    ${posNote()}
    <div class="split" style="margin-top:14px">
      <div class="card"><h2>Ce que montrent les données</h2>
        ${fs.length ? `<ul class="facts" style="margin-top:14px">${fs.map(([c, t]) => `<li style="--c:${c}"><span>${t}</span></li>`).join("")}</ul>` : `<p class="muted" style="margin-top:10px">Pas assez de données pour en tirer des constats.</p>`}
        <p class="note">Constats tirés uniquement des positions mesurées, sans avis sur la technique.</p>
        <button class="ghost" style="margin-top:12px" data-sec="video">▶ Revoir le match en 2D</button></div>
      <div class="card"><div class="row" style="justify-content:space-between"><h2>Profil</h2>
        <select id="cmp" style="width:auto"><option value="partenaire" ${S.cmp === "partenaire" ? "selected" : ""}>vs ${noTeams() ? esc(nameOf(s ^ 1)) : "partenaire"}</option>
          <option value="adv1" ${S.cmp === "adv1" ? "selected" : ""}>vs ${esc(nameOf(s >> 1 ? 0 : 2))}</option>
          <option value="adv2" ${S.cmp === "adv2" ? "selected" : ""}>vs ${esc(nameOf(s >> 1 ? 1 : 3))}</option>
          <option value="aucun" ${S.cmp === "aucun" ? "selected" : ""}>seul</option></select></div>
        <div id="radar" style="margin-top:8px"></div>
        <p class="note">Placement = 100 − % du temps en transition. Physique = distance par minute et vitesse max, rapportées au meilleur des 4 joueurs de ce match. Coordination = % du temps aligné avec le partenaire. Attaque, défense et régularité attendront l'analyse des frappes.</p></div>
    </div>`;
}

function radarSvg(a, b, ca, cb) {
  const W = 380, H = 340, cx = W / 2, cy = H / 2 - 4, R = 104;
  const axes = ["Attaque", "Défense", "Régularité", "Placement", "Physique", "Coordination"];
  const pt = (i, v) => { const ang = -Math.PI / 2 + i * Math.PI / 3; return [cx + Math.cos(ang) * R * v / 100, cy + Math.sin(ang) * R * v / 100]; };
  let g = "";
  for (const lv of [25, 50, 75, 100]) g += `<polygon points="${axes.map((_, i) => pt(i, lv).join(",")).join(" ")}" fill="none" stroke="#24303f" stroke-width="1"/>`;
  axes.forEach((lab, i) => {
    const [x, y] = pt(i, 100), [lx, ly] = pt(i, 128), miss = a[i] == null;
    g += `<line x1="${cx}" y1="${cy}" x2="${x}" y2="${y}" stroke="#24303f" ${miss ? 'stroke-dasharray="3 4"' : ""}/>`;
    g += `<text x="${lx}" y="${ly}" text-anchor="middle" dominant-baseline="middle" font-size="12.5" font-weight="600" fill="${miss ? "#5f6f84" : "#dbe4ef"}">${lab}</text>`;
    if (miss) g += `<text x="${lx}" y="${ly + 14}" text-anchor="middle" font-size="10.5" fill="#5f6f84">bientôt</text>`;
    else g += `<text x="${lx}" y="${ly + 14}" text-anchor="middle" font-size="11.5" font-weight="700" fill="${ca}">${nf(a[i])}${b && b[i] != null ? ` <tspan fill="${cb}">· ${nf(b[i])}</tspan>` : ""}</text>`;
  });
  const shape = (v, c, op) => {
    const idx = v.map((x, i) => (x == null ? null : i)).filter((i) => i != null);
    if (!idx.length) return "";
    const pts = [[cx, cy], ...idx.map((i) => pt(i, clamp(v[i], 0, 100)))];
    return `<polygon points="${pts.map((p) => p.join(",")).join(" ")}" fill="${c}" fill-opacity="${op}" stroke="${c}" stroke-width="2" stroke-linejoin="round"/>` +
      idx.map((i) => { const [x, y] = pt(i, clamp(v[i], 0, 100)); return `<circle cx="${x}" cy="${y}" r="3.5" fill="${c}"/>`; }).join("");
  };
  return `<svg class="radar" viewBox="0 0 ${W} ${H}" role="img" aria-label="Radar de compétences">${g}${b ? shape(b, cb, 0.12) : ""}${shape(a, ca, 0.22)}</svg>`;
}

// ---------- Frappes / Coach (pas encore mesurés) ----------
function soon(title, text, items) {
  return `<div class="card soonbox"><div class="row" style="justify-content:space-between"><h2>${title}</h2><span class="badge b-soon">Bientôt</span></div>
    <p style="margin-top:10px;color:#c8d3e1">${text}</p>
    <div class="feas" style="margin-top:14px">${items.map(([a, b]) => `<div><span>${a}</span><span class="muted">${b}</span></div>`).join("")}</div></div>`;
}
function secFrappes() {
  return soon("Analyse des frappes",
    "Le programme suit aujourd'hui les joueurs, pas encore la balle ni les gestes. Pour compter et reconnaître les coups, il faudra ajouter et valider un modèle de détection de balle et de gestes. Rien n'est affiché ici tant que ce n'est pas mesuré.",
    [["Nombre de frappes", "intermédiaire"], ["Coups droits et revers", "complexe"], ["Volées, lobs, smashs", "complexe"], ["Bandejas et víboras", "complexe"],
     ["Vitesse et direction de balle", "complexe"], ["Points gagnants et fautes directes", "complexe"], ["Durée des échanges", "intermédiaire"]]);
}
function secCoach() {
  return soon("Coach personnalisé",
    "Le coach s'appuiera sur les frappes et les points pour proposer trois axes de travail, des exercices et un objectif pour le prochain match. En attendant, le Résumé donne des constats factuels tirés des déplacements.",
    [["Trois points à améliorer", "après les frappes"], ["Exercices recommandés", "après les frappes"], ["Objectifs du prochain match", "après les frappes"]]) +
    `<button class="ghost" style="margin-top:14px" data-sec="resume">Voir les constats du Résumé</button>`;
}

// ---------- Placement ----------
function secPlacement() {
  const s = S.sel ?? me(), pl = playersOf(S.cur.stats), p = pl[s] || {}, z = p.zones_pct || {}, d = S.der?.P[s];
  const side = d?.meanX == null ? "–" : d.meanX < 4.3 ? "plutôt à gauche" : d.meanX > 5.7 ? "plutôt à droite" : "au centre";
  return `<div class="sec"><h2>Placement</h2></div>${chips(s)}
    <div class="split" style="margin-top:14px">
      <div class="card"><div class="row" style="justify-content:space-between"><h3>Carte de chaleur · ${esc(nameOf(s))}</h3>
        <span class="legend"><span>peu</span><span style="width:70px;height:8px;border-radius:5px;background:linear-gradient(90deg,#1b82c1,#20e0dc,#c0fa5c,#ffbc52)"></span><span>souvent</span></span></div>
        <div class="court" style="margin-top:12px">${S.der ? `<canvas id="heat" style="max-width:340px"></canvas>` : `<div id="heatimg" class="muted center">${S.loadingPos ? "Chargement…" : ""}</div>`}</div>
        <p class="note">Vue de dessus, côté téléphone en bas. Le point blanc marque la position moyenne.</p></div>
      <div class="grid">
        <div class="card"><h3>Zones</h3>
          <div class="zbar"><i style="width:${z.volee || 0}%;background:${LIME}"></i><i style="width:${z.transition || 0}%;background:${AMBER}"></i><i style="width:${z.fond || 0}%;background:${BLUE}"></i></div>
          <div class="legend"><span><i class="dot" style="--c:${LIME}"></i>Filet ${nf(z.volee)} %</span><span><i class="dot" style="--c:${AMBER}"></i>Transition ${nf(z.transition)} %</span><span><i class="dot" style="--c:${BLUE}"></i>Défense ${nf(z.fond)} %</span></div></div>
        <div class="grid g2 tiles">
          ${tile("Distance moyenne au filet", nf(p.distance_moyenne_au_filet_m, 1), "m")}
          ${tile("Montées au filet", d ? nf(d.montees.length) : "–", "")}
          ${tile("Côté occupé (vu par le joueur)", esc(side), "")}
          ${tile("Temps détecté", nf(p.presence_pct), "%")}
        </div></div></div>
    ${posNote()}
    <div class="sec"><h2>Les 4 joueurs</h2><span class="legend"><span><i class="dot" style="--c:${LIME}"></i>filet</span><span><i class="dot" style="--c:${AMBER}"></i>transition</span><span><i class="dot" style="--c:${BLUE}"></i>défense</span></span></div>
    <div class="card"><div class="grid" style="gap:14px">${[0, 1, 2, 3].map((k) => { const q = pl[k]?.zones_pct || {}; return `<div>
      <div class="row" style="justify-content:space-between"><span class="row" style="gap:7px"><i class="dot" style="--c:${colorOf(k)}"></i>${esc(nameOf(k))}</span><span class="muted">${nf(pl[k]?.distance_moyenne_au_filet_m, 1)} m du filet en moyenne</span></div>
      <div class="zbar"><i style="width:${q.volee || 0}%;background:${LIME}"></i><i style="width:${q.transition || 0}%;background:${AMBER}"></i><i style="width:${q.fond || 0}%;background:${BLUE}"></i></div></div>`; }).join("")}</div></div>`;
}

// ---------- Équipe ----------
function secEquipe() {
  const tm = teamsOf(S.cur.stats), D = S.der?.T || [null, null], moi = me(), mine = moi >> 1;
  const order = [mine, 1 - mine];
  const rows = [
    ["Temps alignés", (t) => t?.temps_alignes_pct, "%", 0],
    ["Au filet ensemble", (t) => t?.temps_au_filet_ensemble_pct, "%", 0],
    ["Écart latéral moyen", (t) => t?.ecart_lateral_moyen_m, "m", 1],
    ["Écart en profondeur", (t) => t?.ecart_profondeur_moyen_m, "m", 1],
    ["Distance entre partenaires", (t, d) => d?.distPartenaire, "m", 1],
    ["Centre ouvert (> 6,5 m)", (t, d) => d?.centreOuvert, "%", 0],
    ["Montées synchronisées", (t, d) => d?.synchro, "%", 0],
  ];
  const seqs = S.der?.seqs || [];
  if (noTeams()) return `<div class="sec"><h2>Équipe</h2></div>${periodsHtml()}`;
  return `<div class="sec"><h2>Équipe</h2></div>${periodsHtml()}
    <div class="card"><div class="hb" style="grid-template-columns:minmax(0,1.3fr) minmax(0,1fr) minmax(0,1fr);gap:10px 14px">
      <span></span>${order.map((ti) => `<b style="text-align:left;color:${ti === mine ? LIME : CORAL}">${teamName(ti)}<br><span class="muted" style="font-weight:500">${esc(nameOf(ti * 2))} + ${esc(nameOf(ti * 2 + 1))}</span></b>`).join("")}
      ${rows.map(([lab, f, u, dec]) => {
        const vals = order.map((ti) => f(tm[ti], D[ti])), mx = Math.max(...vals.map((v) => v || 0), u === "%" ? 100 : 1e-9);
        return `<span>${lab}</span>${vals.map((v, j) => `<span><b style="display:block;text-align:left">${nf(v, dec)} ${v == null ? "" : u}</b>
          <span class="t" style="display:block;height:8px;background:#1b2635;border-radius:5px;margin-top:4px;overflow:hidden"><i style="display:block;height:100%;width:${v == null ? 0 : 100 * v / mx}%;background:${order[j] === mine ? LIME : CORAL};border-radius:5px"></i></span></span>`).join("")}`;
      }).join("")}</div>
      <p class="note">Alignés = moins de 1,5 m d'écart en profondeur. Montées synchronisées = quand l'un arrive au filet, l'autre y est aussi dans les 2 secondes.</p></div>
    ${posNote()}
    <div class="sec"><h2>Séquences à revoir</h2><span class="muted">${seqs.length} repérées</span></div>
    ${seqHtml(seqs)}`;
}
function seqHtml(seqs) {
  if (!seqs.length) return `<p class="muted">${S.der ? "Aucune séquence marquante." : "Disponible avec les positions du match."}</p>`;
  const ic = { filet: "↑", decal: "↕", trou: "↔" };
  const why = { filet: "les deux à moins de 4 m du filet", decal: "plus de 3 m d'écart en profondeur", trou: "plus de 6,5 m entre vous" };
  return `<div class="seqs">${seqs.map((q) => `<button class="seq" data-seek="${q.t0}"><span class="ic" style="--c:${q.kind === "filet" ? LIME : CORAL}">${ic[q.kind]}</span>
    <span class="grow"><b>${q.label}</b><span class="muted">${teamName(q.team)} · ${nf(q.t1 - q.t0)} s · ${why[q.kind]}</span></span><span class="tnum">${mmss(q.t0)}</span></button>`).join("")}</div>`;
}

// ---------- Physique ----------
function secPhysique() {
  const s = S.sel ?? me(), pl = playersOf(S.cur.stats), p = pl[s] || {}, d = S.der?.P[s];
  const c = d && d.debut && d.fin ? pctChange(d.fin, d.debut) : null;
  const mx = (f) => Math.max(...pl.map((q) => (q ? f(q) || 0 : 0)), 1e-9);
  return `<div class="sec"><h2>Physique</h2></div>${chips(s)}
    <div class="grid g4 tiles" style="margin-top:12px">
      ${tile("Distance", nf(p.distance_m), "m")}
      ${tile("Distance par minute", nf(p.distance_par_min_m), "m")}
      ${tile("Vitesse max", nf(p.vitesse_max_kmh, 1), "km/h")}
      ${tile("Accélérations", d ? nf(d.sprints) : "–", "> 14 km/h")}
    </div>
    ${S.cur.stats?.temps_de_jeu_s != null ? `<div class="grid g2 tiles" style="margin-top:12px">
      ${tile("Temps de jeu effectif", fmtDur(S.cur.stats.temps_de_jeu_s) || "–", "")}
      ${tile("Pauses entre les points", fmtDur(S.cur.stats.pauses_s) || "0 min", "")}</div>` : ""}
    ${posNote()}
    <div class="split" style="margin-top:14px">
      <div class="card"><div class="row" style="justify-content:space-between"><h3>Intensité minute par minute</h3><span class="muted">mètres par minute</span></div>
        ${d ? `<svg class="chart" id="intens" role="img" aria-label="Distance par minute"></svg>` : `<p class="muted" style="margin-top:10px">Disponible avec les positions du match.</p>`}</div>
      <div class="card"><h3>Début et fin de match</h3>
        ${d ? `<div class="hb" style="margin-top:14px">
          <span>1er tiers</span><span class="t"><i style="width:${100 * (d.debut || 0) / Math.max(d.debut || 0, d.fin || 0, 1)}%;--c:${colorOf(s)}"></i></span><b>${nf(d.debut)} m/min</b>
          <span>Dernier tiers</span><span class="t"><i style="width:${100 * (d.fin || 0) / Math.max(d.debut || 0, d.fin || 0, 1)}%;--c:${colorOf(s)}"></i></span><b>${nf(d.fin)} m/min</b></div>
          <p style="margin-top:12px;font-weight:600" class="${c == null ? "" : c >= -3 ? "up" : "down"}">${c == null ? "" : c >= 0 ? `+${nf(c)} % en fin de match` : `${nf(c)} % en fin de match`}</p>` : `<p class="muted">Disponible avec les positions du match.</p>`}
      </div></div>
    <div class="sec"><h2>Les 4 joueurs</h2></div>
    <div class="grid g2">
      <div class="card"><h3>Distance</h3><div class="hb" style="margin-top:12px">${[0, 1, 2, 3].map((k) => `<span>${esc(nameOf(k))}</span><span class="t"><i style="width:${100 * (pl[k]?.distance_m || 0) / mx((q) => q.distance_m)}%;--c:${colorOf(k)}"></i></span><b>${nf(pl[k]?.distance_m)} m</b>`).join("")}</div></div>
      <div class="card"><h3>Vitesse max</h3><div class="hb" style="margin-top:12px">${[0, 1, 2, 3].map((k) => `<span>${esc(nameOf(k))}</span><span class="t"><i style="width:${100 * (pl[k]?.vitesse_max_kmh || 0) / mx((q) => q.vitesse_max_kmh)}%;--c:${colorOf(k)}"></i></span><b>${nf(pl[k]?.vitesse_max_kmh, 1)} km/h</b>`).join("")}</div></div>
    </div>`;
}

// ---------- Vidéo (relecture 2D des positions) ----------
function secVideo() {
  return `<div class="sec"><h2>Relecture 2D</h2><span class="muted">positions mesurées</span></div>
    <div class="split">
      <div class="card" id="rcard" style="padding:12px">
        ${S.lite ? `<div class="court" id="rcourt"><div class="stage"><canvas id="rcv"></canvas></div></div>
        <div class="transport">
          <button class="play" id="rplay" aria-label="Lecture"><svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor"><path id="rico" d="M7 4v16l13-8z"/></svg></button>
          <input type="range" id="rpos" min="0" max="${Math.floor(S.lite.t[S.lite.t.length - 1])}" step="1" value="0" aria-label="Position dans le match">
          <span class="tnum" id="rtime">0:00</span>
          <button class="ghost" id="rspeed" style="min-width:52px;padding:0 8px">4×</button>
          <button class="ghost" id="rview" style="padding:0 10px">Vue dessus</button>
          <button class="ghost icon" id="rfull" aria-label="Plein écran"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 9V4h5m6 0h5v5M4 15v5h5m6 0h5v-5"/></svg></button>
        </div>
        <div class="legend" style="margin-top:8px">${[0, 1, 2, 3].map((k) => `<span><i class="dot" style="--c:${colorOf(k)}"></i>${esc(nameOf(k))}</span>`).join("")}</div>`
        : `<p class="muted center">${S.loadingPos ? "Chargement des positions…" : "Positions indisponibles pour ce match."}</p>`}
      </div>
      <div class="grid">
        <div class="card"><h3>Ta vidéo du match</h3>
          ${S.video && S.video.id === S.cur.id ? `<video id="rvid" src="${S.video.url}" controls playsinline style="width:100%;border-radius:10px;margin-top:10px;background:#000"></video>
            <label class="row muted" style="margin-top:8px;gap:8px"><input type="checkbox" id="rsync" ${RP.sync ? "checked" : ""} style="width:22px;min-height:22px"> Relecture 2D calée sur la vidéo</label>`
          : `<p class="muted" style="margin-top:6px">Ouvre le fichier vidéo du match : il est lu sur cet appareil, rien n'est envoyé. Les séquences ci-dessous t'y emmènent directement.</p>
            <label class="btn" style="margin-top:12px;display:inline-flex;align-items:center;border-radius:12px;min-height:44px;padding:0 16px;font-weight:600;cursor:pointer">Ouvrir la vidéo<input type="file" id="rfile" accept="video/*" class="hidden"></label>`}
          <p class="note">Meilleurs échanges automatiques et filtres par type de frappe : bientôt, avec la détection de balle.</p></div>
        <div>${noTeams() ? periodsHtml(S.cur, true) : `<h3 style="margin:4px 0 10px">Séquences à revoir</h3>${seqHtml(S.der?.seqs || []).replace('class="seqs"', 'class="seqs one"')}`}</div>
      </div></div>`;
}

// ====================================================================== //
// Dessins : terrain, carte de chaleur, relecture, graphiques
// ====================================================================== //
function courtGeom(cv, maxW, maxH) {
  const dpr = window.devicePixelRatio || 1;
  let w = cv.parentElement.clientWidth || 300;
  w = Math.min(w, maxW || w);
  let h = w * 2.08;
  if (maxH && h > maxH) { h = maxH; w = h / 2.08; }
  cv.style.width = w + "px"; cv.style.height = h + "px";
  cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr);
  const c = cv.getContext("2d"); c.setTransform(dpr, 0, 0, dpr, 0, 0);
  const pad = w * 0.06, cw = w - 2 * pad, ch = cw * 2;
  const oy = (h - ch) / 2;
  const m2p = (x, y) => [pad + x / COURT_W * cw, oy + (COURT_L - y) / COURT_L * ch];
  return { c, w, h, pad, cw, ch, oy, m2p };
}
function drawCourt(G) {
  const { c, pad, cw, ch, oy, m2p } = G;
  const gr = c.createLinearGradient(0, oy, 0, oy + ch); gr.addColorStop(0, "#1f5fae"); gr.addColorStop(0.5, "#2a74c9"); gr.addColorStop(1, "#1f5fae");
  c.fillStyle = gr; c.fillRect(pad, oy, cw, ch);
  c.strokeStyle = "rgba(255,255,255,.85)"; c.lineWidth = 2; c.strokeRect(pad, oy, cw, ch);
  c.lineWidth = 1.4;
  for (const yy of [NET_Y - SERVICE, NET_Y + SERVICE]) { const [a, b] = m2p(0, yy), [e] = m2p(COURT_W, yy); c.beginPath(); c.moveTo(a, b); c.lineTo(e, b); c.stroke(); }
  { const [x, y1] = m2p(5, NET_Y - SERVICE), [, y2] = m2p(5, NET_Y + SERVICE); c.beginPath(); c.moveTo(x, y1); c.lineTo(x, y2); c.stroke(); }
  { const [a, y] = m2p(-0.3, NET_Y), [b] = m2p(COURT_W + 0.3, NET_Y); c.strokeStyle = "#fff"; c.lineWidth = 3.5; c.beginPath(); c.moveTo(a, y); c.lineTo(b, y); c.stroke(); }
  c.strokeStyle = "rgba(160,210,255,.35)"; c.lineWidth = 3; c.strokeRect(pad - 4, oy - 4, cw + 8, ch + 8);
  c.fillStyle = "rgba(220,230,245,.55)"; c.font = "600 11px Inter, system-ui"; c.textAlign = "center";
  c.fillText("côté téléphone", pad + cw / 2, oy + ch + 18);
}
function drawHeat() {
  const cv = $("heat"); if (!cv || !S.der) return;
  const s = S.sel ?? me(), G = courtGeom(cv, 340), H = S.der.P[s].heat;
  drawCourt(G);
  // flou gaussien simple sur la grille 40 x 80
  let A = Float32Array.from(H);
  for (let pass = 0; pass < 3; pass++) {
    const B = new Float32Array(A.length);
    for (let y = 0; y < 80; y++) for (let x = 0; x < 40; x++) {
      let v = 0, wsum = 0;
      for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) {
        const xx = x + dx, yy = y + dy; if (xx < 0 || yy < 0 || xx >= 40 || yy >= 80) continue;
        const wt = (dx ? 1 : 2) * (dy ? 1 : 2); v += A[yy * 40 + xx] * wt; wsum += wt;
      }
      B[y * 40 + x] = v / wsum;
    }
    A = B;
  }
  let mx = 0; for (const v of A) mx = Math.max(mx, v);
  const off = document.createElement("canvas"); off.width = 40; off.height = 80;
  const oc = off.getContext("2d"), img = oc.createImageData(40, 80);
  const stops = [[0, [27, 130, 193]], [0.35, [32, 224, 220]], [0.65, [192, 250, 92]], [1, [255, 188, 82]]];
  const col = (k) => { for (let i = 1; i < stops.length; i++) if (k <= stops[i][0]) { const [a, ca] = stops[i - 1], [b, cb] = stops[i], f = (k - a) / (b - a); return ca.map((u, j) => u + (cb[j] - u) * f); } return stops[3][1]; };
  for (let y = 0; y < 80; y++) for (let x = 0; x < 40; x++) {
    const v = mx ? A[y * 40 + x] / mx : 0, k = Math.pow(v, 0.55), o = ((79 - y) * 40 + x) * 4;
    if (v < 0.025) continue;
    const [r, g, b] = col(k); img.data[o] = r; img.data[o + 1] = g; img.data[o + 2] = b; img.data[o + 3] = Math.round(255 * Math.min(0.92, 0.25 + k));
  }
  oc.putImageData(img, 0, 0);
  G.c.imageSmoothingEnabled = true; G.c.drawImage(off, G.pad, G.oy, G.cw, G.ch);
  // lignes par-dessus
  G.c.save(); G.c.globalAlpha = 0.55; G.c.strokeStyle = "#fff"; G.c.lineWidth = 1.2; G.c.strokeRect(G.pad, G.oy, G.cw, G.ch);
  const [a, y] = G.m2p(0, NET_Y), [b] = G.m2p(COURT_W, NET_Y); G.c.lineWidth = 3; G.c.beginPath(); G.c.moveTo(a, y); G.c.lineTo(b, y); G.c.stroke(); G.c.restore();
  // position moyenne (par moitié de terrain)
  const X = S.tr.x[s], Y = S.tr.y[s];
  for (const half of [-1, 1]) {
    let sx = 0, sy = 0, k = 0;
    for (let i = 0; i < X.length; i++) if (!Number.isNaN(X[i]) && Math.sign(Y[i] - NET_Y) === half) { sx += X[i]; sy += Y[i]; k++; }
    if (k < X.length * 0.08) continue;
    const [px, py] = G.m2p(sx / k, sy / k);
    G.c.beginPath(); G.c.arc(px, py, 7, 0, 7); G.c.fillStyle = "#fff"; G.c.fill(); G.c.lineWidth = 3; G.c.strokeStyle = "#0b1626"; G.c.stroke();
  }
}
async function heatImageFallback() {
  const box = $("heatimg"); if (!box || S.loadingPos || (DEMO && !S.cur?._isLocal)) return;
  const u = await api.url(S.cur.heatmap_path);
  if (u && $("heatimg")) $("heatimg").outerHTML = `<img src="${esc(u)}" alt="Cartes de chaleur des 4 joueurs" style="width:100%;border-radius:10px">`;
}

function drawIntensity() {
  const sv = $("intens"); if (!sv || !S.der) return;
  const s = S.sel ?? me(), data = S.der.P[s].perMin, W = sv.clientWidth || 320, H = 220, padL = 34, padB = 24, padT = 10;
  const mx = Math.max(...data.map((v) => v || 0), 1), step = mx > 60 ? 20 : 10, top = Math.ceil(mx / step) * step;
  const bw = (W - padL) / data.length;
  let g = "";
  for (let v = 0; v <= top; v += step) { const y = padT + (H - padT - padB) * (1 - v / top); g += `<line x1="${padL}" x2="${W}" y1="${y}" y2="${y}" stroke="#1e2a39"/><text x="${padL - 6}" y="${y + 4}" text-anchor="end" font-size="11" fill="#8596ab">${v}</text>`; }
  data.forEach((v, i) => {
    if (v == null) return;
    const h = (H - padT - padB) * v / top, x = padL + i * bw + bw * 0.15;
    g += `<rect x="${x}" y="${H - padB - h}" width="${Math.max(1, bw * 0.7)}" height="${h}" rx="${Math.min(3, bw * 0.3)}" fill="${colorOf(s)}" opacity="${0.55 + 0.45 * v / mx}"><title>${i + 1}e minute : ${nf(v)} m</title></rect>`;
  });
  const lab = data.length > 40 ? 15 : data.length > 16 ? 10 : 5;
  for (let i = 0; i < data.length; i += lab) g += `<text x="${padL + i * bw + bw / 2}" y="${H - 6}" text-anchor="middle" font-size="11" fill="#8596ab">${i} min</text>`;
  sv.setAttribute("viewBox", `0 0 ${W} ${H}`); sv.innerHTML = g;
}

// relecture animée
const RP = { t: 0, playing: false, speed: 4, raf: 0, last: 0, tilt: false, sync: true };
function stopReplay() { cancelAnimationFrame(RP.raf); RP.playing = false; }
function drawReplay() {
  const cv = $("rcv"); if (!cv || !S.lite) return;
  const full = $("rcard")?.classList.contains("full");
  const G = courtGeom(cv, full ? 9999 : 360, window.innerHeight * (full ? 0.72 : 0.6));
  drawCourt(G);
  const L = S.lite, n = L.t.length, i = clamp(bsearch(L.t, RP.t), 0, n - 1);
  const c = G.c;
  // partenaires reliés
  for (const [a, b] of [[0, 1], [2, 3]]) {
    if (Number.isNaN(L.x[a][i]) || Number.isNaN(L.x[b][i])) continue;
    const [x1, y1] = G.m2p(L.x[a][i], L.y[a][i]), [x2, y2] = G.m2p(L.x[b][i], L.y[b][i]);
    c.setLineDash([5, 5]); c.strokeStyle = "rgba(255,255,255,.4)"; c.lineWidth = 1.5; c.beginPath(); c.moveTo(x1, y1); c.lineTo(x2, y2); c.stroke(); c.setLineDash([]);
  }
  for (let s = 0; s < 4; s++) {
    const col = colorOf(s);
    // traînée des 3 dernières secondes
    c.strokeStyle = col; c.lineWidth = 2.5; c.lineCap = "round";
    for (let k = Math.max(0, i - 15); k < i; k++) {
      if (Number.isNaN(L.x[s][k]) || Number.isNaN(L.x[s][k + 1])) continue;
      const [a, b] = G.m2p(L.x[s][k], L.y[s][k]), [e, f] = G.m2p(L.x[s][k + 1], L.y[s][k + 1]);
      c.globalAlpha = 0.1 + 0.6 * (k - i + 15) / 15; c.beginPath(); c.moveTo(a, b); c.lineTo(e, f); c.stroke();
    }
    c.globalAlpha = 1;
    let j = i; while (j > 0 && Number.isNaN(L.x[s][j]) && i - j < 10) j--;
    if (Number.isNaN(L.x[s][j])) continue;
    const [px, py] = G.m2p(L.x[s][j], L.y[s][j]), r = Math.max(9, G.cw * 0.045);
    c.beginPath(); c.arc(px, py, r + 5, 0, 7); c.fillStyle = col + "33"; c.fill();
    c.beginPath(); c.arc(px, py, r, 0, 7); c.fillStyle = col; c.fill(); c.lineWidth = 2; c.strokeStyle = "#0b1626"; c.stroke();
    c.fillStyle = "#0b1626"; c.font = `700 ${Math.round(r * 0.95)}px Inter, system-ui`; c.textAlign = "center"; c.textBaseline = "middle";
    c.fillText(nameOf(s).slice(0, 1).toUpperCase(), px, py + 0.5);
  }
  const pos = $("rpos"); if (pos && document.activeElement !== pos) pos.value = Math.floor(RP.t);
  if ($("rtime")) $("rtime").textContent = `${mmss(RP.t)} / ${mmss(L.t[n - 1])}`;
}
function tick(ts) {
  if (!RP.playing) return;
  const dt = RP.last ? (ts - RP.last) / 1000 : 0; RP.last = ts;
  RP.t += dt * RP.speed;
  const end = S.lite.t[S.lite.t.length - 1];
  if (RP.t >= end) { RP.t = end; setPlaying(false); }
  drawReplay();
  RP.raf = requestAnimationFrame(tick);
}
function setPlaying(on) {
  RP.playing = on; RP.last = 0;
  if ($("rico")) $("rico").setAttribute("d", on ? "M6 4h4v16H6zM14 4h4v16h-4z" : "M7 4v16l13-8z");
  if ($("rplay")) $("rplay").setAttribute("aria-label", on ? "Pause" : "Lecture");
  cancelAnimationFrame(RP.raf);
  if (on) RP.raf = requestAnimationFrame(tick);
}
const tOff = () => (S.tr && S.tr.t.length ? S.tr.t[0] : 0);   // la relecture démarre à 0, la vidéo au temps réel
function bindVideo(seek) {
  if ($("rfile")) $("rfile").onchange = (e) => {
    const f = e.target.files[0]; if (!f) return;
    if (S.video) URL.revokeObjectURL(S.video.url);
    S.video = { id: S.cur.id, url: URL.createObjectURL(f) };
    renderBilan();
  };
  const v = $("rvid"); if (!v) return;
  if ($("rsync")) $("rsync").onchange = (e) => { RP.sync = e.target.checked; };
  const follow = () => { if (RP.sync && S.lite) { RP.t = clamp(v.currentTime - tOff(), 0, S.lite.t[S.lite.t.length - 1]); drawReplay(); } };
  v.addEventListener("timeupdate", follow); v.addEventListener("seeked", follow);
  v.addEventListener("play", () => { if (RP.sync) setPlaying(false); });
  if (seek != null) {
    const target = Math.max(0, seek - 2 + tOff());
    const go2 = () => { v.currentTime = target; v.play().catch(() => {}); };
    if (v.readyState >= 1) go2(); else v.addEventListener("loadedmetadata", go2, { once: true });
    v.scrollIntoView({ behavior: "smooth", block: "center" });
  }
}
function bindReplay() {
  const seek = S.seek; S.seek = null;
  if (seek != null) RP.t = Math.max(0, seek - 1);
  bindVideo(seek);
  if (!$("rcv")) return;
  $("rcourt").classList.toggle("tilt", RP.tilt);
  $("rview").textContent = RP.tilt ? "Vue dessus" : "Vue 3D";
  $("rspeed").textContent = RP.speed + "×";
  $("rplay").onclick = () => setPlaying(!RP.playing);
  $("rpos").oninput = (e) => { RP.t = +e.target.value; drawReplay(); };
  $("rspeed").onclick = () => { const L = [1, 2, 4, 8, 16]; RP.speed = L[(L.indexOf(RP.speed) + 1) % L.length]; $("rspeed").textContent = RP.speed + "×"; };
  $("rview").onclick = () => { RP.tilt = !RP.tilt; $("rcourt").classList.toggle("tilt", RP.tilt); $("rview").textContent = RP.tilt ? "Vue dessus" : "Vue 3D"; };
  $("rfull").onclick = () => { $("rcard").classList.toggle("full"); document.body.style.overflow = $("rcard").classList.contains("full") ? "hidden" : ""; drawReplay(); };
  drawReplay();
  if (seek != null && !$("rvid")) { setPlaying(true); $("rcard").scrollIntoView({ behavior: "smooth", block: "start" }); }
}

function afterRender(sec) {
  if ($("whoimgs")) { const m = S.cur; api.thumbs(m).then((th) => { if ($("whoimgs") && S.cur === m) $("whoimgs").innerHTML = th.map((u, k) => avatar(k, u, 44)).join(""); }).catch(() => {}); }
  if (sec === "resume" && $("radar")) {
    const s = S.sel ?? me();
    const other = S.cmp === "partenaire" ? partnerOf(s) : S.cmp === "adv1" ? (s >> 1 ? 0 : 2) : S.cmp === "adv2" ? (s >> 1 ? 1 : 3) : null;
    const a = skills(s), b = other == null ? null : skills(other);
    $("radar").innerHTML = a ? radarSvg(a, b, colorOf(s), other == null ? null : colorOf(other)) : "";
    $("cmp").onchange = (e) => { S.cmp = e.target.value; renderBilan(); };
  }
  if (sec === "placement") { drawHeat(); heatImageFallback(); }
  if (sec === "physique") drawIntensity();
  if (sec === "video") bindReplay();
}

// ====================================================================== //
// Onglet Progression
// ====================================================================== //
const METRICS = [
  { id: "dpm", label: "Distance / min", unit: "m", f: (p) => p?.distance_par_min_m, d: 0 },
  { id: "dist", label: "Distance", unit: "m", f: (p) => p?.distance_m, d: 0 },
  { id: "vmax", label: "Vitesse max", unit: "km/h", f: (p) => p?.vitesse_max_kmh, d: 1 },
  { id: "filet", label: "Temps au filet", unit: "%", f: (p) => p?.zones_pct?.volee, d: 0 },
  { id: "trans", label: "En transition", unit: "%", f: (p) => p?.zones_pct?.transition, d: 0, lowGood: true },
  { id: "align", label: "Alignés", unit: "%", f: (p, m, s) => teamsOf(m.stats)[s >> 1]?.temps_alignes_pct, d: 0 },
];
async function viewProgress() {
  if (!(await loadList()) || S.tab !== "progression") return;
  const done = S.matches.filter((m) => m.statut === "termine" && m.stats).sort((a, b) => new Date(a.created_at) - new Date(b.created_at));
  const M = METRICS.find((x) => x.id === S.metric) || METRICS[0];
  if (S.prof === undefined) S.prof = S.profils.find((p) => p.moi)?.id || null;
  const slotIn = (m) => S.prof ? infos(m).profils.indexOf(S.prof) : infos(m).moi;
  const pts = done.map((m) => { const s = slotIn(m); return { m, v: s < 0 ? null : M.f(playersOf(m.stats)[s], m, s) }; }).filter((x) => x.v != null);
  const who = `<div class="who" style="margin-bottom:12px"><button class="chip ${S.prof === null ? "on" : ""}" data-prof="">Moi (dans chaque match)</button>${S.profils.map((p) =>
    `<button class="chip ${S.prof === p.id ? "on" : ""}" data-prof="${esc(p.id)}">${esc(p.nom)}${p.moi ? " (moi)" : ""}</button>`).join("")}</div>`;
  if (!pts.length) {
    app.innerHTML = `<div class="mhead"><h1>Progression</h1></div>${who}<div class="card center"><p class="muted">${S.prof ? "Aucun match analysé pour ce joueur. Relie-le dans « Qui est qui ? » d'un match." : "Ta progression apparaîtra après ton premier match analysé."}</p></div>`;
    return;
  }
  const last = pts[pts.length - 1].v, avg = pts.reduce((a, x) => a + x.v, 0) / pts.length;
  const best = M.lowGood ? Math.min(...pts.map((x) => x.v)) : Math.max(...pts.map((x) => x.v));
  const prev = pts.length > 1 ? pts.slice(0, -1).reduce((a, x) => a + x.v, 0) / (pts.length - 1) : null;
  app.innerHTML = `<div class="mhead"><div><h1>Progression</h1><div class="meta"><span>${pts.length} match${pts.length > 1 ? "s" : ""} analysé${pts.length > 1 ? "s" : ""}</span><span>${S.prof ? esc(profName(S.prof)) : "joueur marqué « moi » dans chaque match"}</span></div></div></div>${who}
    <div class="subnav" style="position:static;margin-top:0">${METRICS.map((x) => `<button data-metric="${x.id}" class="${x.id === M.id ? "on" : ""}">${x.label}</button>`).join("")}</div>
    <div class="grid g3 tiles">
      ${tile("Dernier match", nf(last, M.d), M.unit, null, deltaHtml(last, prev, M.lowGood ? -1 : 1, M.unit === "%" ? "pts" : "%"))}
      ${tile("Meilleur", nf(best, M.d), M.unit)}
      ${tile("Moyenne", nf(avg, M.d), M.unit)}
    </div>
    <div class="card" style="margin-top:14px"><h3>${M.label} au fil des matchs</h3><svg class="chart" id="prog" role="img" aria-label="Évolution"></svg></div>
    <div class="sec"><h2>Détail</h2></div>
    <div class="mlist">${pts.slice().reverse().map(({ m, v }) => `<button class="mitem" data-bilan="${esc(m.id)}" style="grid-template-columns:minmax(0,1fr) auto">
      <div><div class="name">${esc(m.titre || m.fichier)}</div><div class="muted">${esc(fmtDate(m.created_at))}${infos(m).score ? " · " + esc(infos(m).score) : ""}</div></div>
      <b style="font-size:20px">${nf(v, M.d)} <small class="muted">${M.unit}</small></b></button>`).join("")}</div>`;
  const draw = () => {
    const sv = $("prog"); if (!sv) return;
    const W = sv.clientWidth || 320, H = 220, pl = 40, pr = 16, pt = 16, pb = 28;
    const vs = pts.map((x) => x.v), lo = Math.min(...vs), hi = Math.max(...vs), span = (hi - lo) || Math.max(1, hi * 0.1);
    const y0 = lo - span * 0.25, y1 = hi + span * 0.25;
    const X = (i) => pts.length === 1 ? (pl + W - pr) / 2 : pl + i * (W - pl - pr) / (pts.length - 1);
    const Y = (v) => pt + (H - pt - pb) * (1 - (v - y0) / (y1 - y0));
    let g = "";
    for (let k = 0; k <= 3; k++) { const v = y0 + (y1 - y0) * k / 3, y = Y(v); g += `<line x1="${pl}" x2="${W - pr}" y1="${y}" y2="${y}" stroke="#1e2a39"/><text x="${pl - 6}" y="${y + 4}" text-anchor="end" font-size="11" fill="#8596ab">${nf(v, M.d)}</text>`; }
    const path = pts.map((x, i) => `${i ? "L" : "M"}${X(i)},${Y(x.v)}`).join("");
    g += `<path d="${path}L${X(pts.length - 1)},${H - pb}L${X(0)},${H - pb}Z" fill="${LIME}" opacity=".08"/><path d="${path}" fill="none" stroke="${LIME}" stroke-width="2.5" stroke-linejoin="round"/>`;
    const every = Math.ceil(pts.length / Math.max(2, Math.floor(W / 80)));
    pts.forEach((x, i) => {
      g += `<circle cx="${X(i)}" cy="${Y(x.v)}" r="${i === pts.length - 1 ? 6 : 4}" fill="${i === pts.length - 1 ? LIME : "#0b1626"}" stroke="${LIME}" stroke-width="2"><title>${esc(fmtDate(x.m.created_at))} : ${nf(x.v, M.d)} ${M.unit}</title></circle>`;
      if (i % every === 0 || i === pts.length - 1) g += `<text x="${X(i)}" y="${H - 8}" text-anchor="middle" font-size="11" fill="#8596ab">${esc(new Date(x.m.created_at).toLocaleDateString("fr-FR", { day: "numeric", month: "numeric" }))}</text>`;
    });
    sv.setAttribute("viewBox", `0 0 ${W} ${H}`); sv.innerHTML = g;
  };
  draw();
}

// ====================================================================== //
// Envoi d'une vidéo du téléphone vers le PC (par morceaux, reprenable)
// ====================================================================== //
const CHUNK = 8 * 1024 * 1024;
const U = { job: null };
function uploadHtml() {
  const J = U.job; if (!J) return "";
  const pct = J.taille ? Math.floor(100 * J.recu / J.taille) : 0;
  const lab = { envoi: "Envoi en cours", pause: "En pause", erreur: "Envoi impossible", verif: "Le PC range la vidéo…", fini: "Vidéo reçue" }[J.state];
  return `<div class="card" style="margin-bottom:14px;display:grid;gap:8px">
    <div class="row" style="justify-content:space-between"><b class="name" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:70%">${esc(J.file.name)}</b><span class="muted">${fmtSize(J.taille)}</span></div>
    <div class="pbar" style="height:10px"><i style="width:${pct}%;background:${J.state === "fini" ? LIME : "var(--blue)"}"></i></div>
    <div class="row" style="justify-content:space-between"><span><b>${lab}</b> · ${pct} %${J.state === "envoi" && J.speed ? ` · ${nf(J.speed / 1e6, 1)} Mo/s` : ""}</span>
      <span class="row" style="gap:6px">${J.state === "envoi" ? `<button class="ghost" data-up="pause">Pause</button>` : ""}
      ${J.state === "pause" || J.state === "erreur" ? `<button class="btn" data-up="go">Reprendre</button>` : ""}
      ${J.state !== "fini" && J.state !== "verif" ? `<button class="ghost" data-up="stop">Annuler</button>` : `<button class="ghost" data-up="ok">OK</button>`}</span></div>
    ${J.msg ? `<p class="muted">${esc(J.msg)}</p>` : ""}
    ${J.state === "envoi" ? `<p class="note" style="margin:0">Garde cette page ouverte. Si la connexion coupe, l'envoi reprend où il en était.</p>` : ""}
    ${J.state === "fini" ? `<p class="muted">Le PC l'a rangée et préparée : elle apparaît dans la liste, à calibrer.</p>` : ""}</div>`;
}
function paintUpload() { const b = $("upbox"); if (b) b.innerHTML = uploadHtml(); }
async function startUpload(file) {
  if (U.job && (U.job.state === "envoi" || U.job.state === "verif")) return;
  const pc = await api.pc().catch(() => null);
  const key = `padel-up-${file.name}-${file.size}-${file.lastModified}`;
  U.job = { file, key, base: pc?.url, id: store.get(key, null), recu: 0, taille: file.size, state: "envoi", msg: "" };
  if (!pc || !pc.online) { U.job.state = "erreur"; U.job.msg = "Ton PC n'est pas joignable : vérifie qu'il est allumé et que Padel Radar tourne, puis touche Reprendre."; return paintUpload(); }
  paintUpload(); runUpload();
}
async function upReq(method, path, body, headers = {}) {
  const tok = await api.token();
  const r = await fetch(U.job.base + path, { method, body, headers: { Authorization: `Bearer ${tok}`, ...headers } });
  let j = null; try { j = await r.json(); } catch { /* pas de JSON */ }
  return { status: r.status, ok: r.ok, j };
}
async function runUpload() {
  const J = U.job; if (!J || J.running) return;
  J.running = true;
  let wake = null; try { wake = await navigator.wakeLock?.request("screen"); } catch { /* non disponible */ }
  let fails = 0;
  while (J.state === "envoi" && U.job === J) {
    try {
      if (DEMO) { await sleep(120); J.recu = Math.min(J.taille, J.recu + Math.max(CHUNK, J.taille / 40)); J.speed = 9e6; if (J.recu >= J.taille) J.state = "verif"; paintUpload(); continue; }
      if (!J.id) {
        const r = await upReq("POST", "/uploads", JSON.stringify({ nom: J.file.name, taille: J.taille, type: J.file.type }), { "Content-Type": "application/json" });
        if (!r.ok || !r.j?.id) throw new Error("création " + r.status);
        J.id = r.j.id; J.recu = r.j.recu || 0; J.checked = true; store.set(J.key, J.id);
      } else if (!J.checked) {
        const r = await upReq("GET", "/uploads/" + J.id);
        if (r.status === 404) { J.id = null; store.set(J.key, null); continue; }
        if (!r.ok) throw new Error("état " + r.status);
        J.recu = r.j?.recu || 0; J.checked = true;
      }
      if (J.recu >= J.taille) { J.state = "verif"; break; }
      const end = Math.min(J.taille, J.recu + CHUNK), t0 = performance.now();
      const r = await upReq("PUT", "/uploads/" + J.id, J.file.slice(J.recu, end),
        { "Content-Range": `bytes ${J.recu}-${end - 1}/${J.taille}`, "Content-Type": "application/octet-stream" });
      if (r.status === 409 && r.j?.recu != null) { J.recu = r.j.recu; continue; }
      if (r.status === 401) throw new Error("session expirée");
      if (!r.ok) throw new Error("envoi " + r.status);
      J.speed = (end - J.recu) / Math.max(0.001, (performance.now() - t0) / 1000);
      J.recu = r.j?.recu ?? end; fails = 0; J.msg = "";
    } catch (e) {
      fails++;
      const wait = Math.min(60, 2 ** fails);
      J.msg = `Connexion perdue (${e.message}). Nouvel essai dans ${wait} s…`;
      paintUpload();
      await sleep(wait * 1000);
      if (fails >= 10 && J.state === "envoi") { J.state = "pause"; J.msg = "Envoi en pause après plusieurs échecs. Touche Reprendre quand le réseau revient : il repartira où il en était."; }
      else if (J.state === "envoi") { J.checked = false; const pc = await api.pc().catch(() => null); if (pc?.url) J.base = pc.url; }
    }
    paintUpload();
  }
  if (J.state === "verif") {
    if (DEMO) { await sleep(800); api.addDemoMatch(J.file.name, J.taille); J.state = "fini"; }
    else {
      for (let k = 0; k < 100 && J.state === "verif"; k++) {
        try { const r = await upReq("GET", "/uploads/" + J.id); if (r.j?.termine) J.state = "fini"; } catch { /* on réessaie */ }
        if (J.state === "verif") await sleep(3000);
      }
      if (J.state === "verif") { J.state = "fini"; J.msg = "Le PC n'a pas encore confirmé ; la vidéo apparaîtra dans la liste dès qu'il l'aura rangée."; }
    }
    store.set(J.key, null);
    paintUpload();
    if (S.tab === "matchs") viewList();
  }
  J.running = false;
  try { wake?.release(); } catch { /* rien */ }
}
function uploadAction(a) {
  const J = U.job; if (!J) return;
  if (a === "pause") { J.state = "pause"; J.msg = ""; }
  if (a === "go") { J.state = "envoi"; J.msg = ""; J.checked = false; api.pc().then((pc) => { if (pc?.url) J.base = pc.url; runUpload(); }); }
  if (a === "stop" || a === "ok") U.job = null;
  paintUpload();
}
window.addEventListener("online", () => { if (U.job && U.job.state === "pause") uploadAction("go"); });
window.addEventListener("beforeunload", (e) => { if (U.job && U.job.state === "envoi") { e.preventDefault(); e.returnValue = ""; } });

// ====================================================================== //
// Boîtes de dialogue
// ====================================================================== //
function confirmDialog(title, text, okLabel, onOk) {
  const d = $("dlg");
  d.innerHTML = `<h2>${esc(title)}</h2><p class="muted" style="margin:12px 0 18px">${esc(text)}</p>
    <div class="row" style="justify-content:flex-end"><button class="ghost" id="dno">Annuler</button><button class="danger" id="dok">${esc(okLabel)}</button></div>`;
  d.showModal();
  $("dno").onclick = () => d.close();
  $("dok").onclick = async () => { d.close(); await onOk(); };
}
function avatar(s, url, size = 56, m = S.cur) {
  const c = colorOf(s, m), L = esc(infos(m).noms[s].slice(0, 1).toUpperCase());
  return `<span class="av" style="--c:${c};width:${size}px;height:${size}px">${url ? `<img src="${esc(url)}" alt="" onerror="this.remove()">` : ""}<b>${L}</b></span>`;
}
function editDialog(m) {
  const inf = infos(m), d = $("dlg");
  const opts = (s) => `<option value="">${esc((m.infos?.noms && m.infos.noms[s]) || `Non relié (J${s + 1})`)}</option>` +
    S.profils.map((p) => `<option value="${esc(p.id)}" ${inf.profils[s] === p.id ? "selected" : ""}>${esc(p.nom)}</option>`).join("") +
    `<option value="+">+ Nouveau joueur…</option>`;
  d.innerHTML = `<form id="ef" style="display:grid;gap:14px"><h2>Le match et ses joueurs</h2>
    <div class="grid g2" style="gap:10px">
      <label class="muted">Nom du match<input id="ft" value="${esc(m.titre || "")}" placeholder="${esc(m.fichier)}"></label>
      <label class="muted">Score<input id="fs" value="${esc(inf.score)}" placeholder="6-4 3-6 6-3"></label></div>
    <div><h3>Qui est qui ?</h3><p class="note" style="margin-top:4px">J1 et J2 sont l'équipe côté téléphone au début du match. Relie chaque joueur à un profil : ses stats le suivront de match en match.</p></div>
    ${[0, 1, 2, 3].map((s) => `<div class="pick">
      <span id="fav${s}">${avatar(s, null, 52, m)}</span>
      <div class="grow" style="display:grid;gap:6px"><span class="muted">J${s + 1} · ${s < 2 ? "équipe A" : "équipe B"}, ${s % 2 ? "droite" : "gauche"}</span>
        <select id="fp${s}" aria-label="Profil du joueur ${s + 1}">${opts(s)}</select>
        <input id="fn${s}" class="hidden" placeholder="Prénom du nouveau joueur" autocomplete="off"></div>
      <label class="me"><input type="radio" name="fm" value="${s}" ${s === inf.moi ? "checked" : ""}>moi</label></div>`).join("")}
    <p class="note" style="margin:0">${!DEMO && !m._isLocal && !m._hasInfosCol ? "En attendant la mise à jour de Supabase, ces réglages restent sur cet appareil." : ""}</p>
    <div class="row" style="justify-content:flex-end"><button class="ghost" type="button" id="fc">Annuler</button><button class="btn" type="submit">Enregistrer</button></div></form>`;
  d.showModal();
  api.thumbs(m).then((th) => th.forEach((u, s) => { if (u && $("fav" + s)) $("fav" + s).innerHTML = avatar(s, u, 52, m); })).catch(() => {});
  [0, 1, 2, 3].forEach((s) => { $("fp" + s).onchange = (e) => { const nw = e.target.value === "+"; $("fn" + s).classList.toggle("hidden", !nw); if (nw) $("fn" + s).focus(); }; });
  $("fc").onclick = () => d.close();
  $("ef").onsubmit = async (e) => {
    e.preventDefault();
    const titre = $("ft").value.trim(), moi = +(d.querySelector("input[name=fm]:checked")?.value ?? 0);
    const profils = [];
    for (let s = 0; s < 4; s++) {
      let v = $("fp" + s).value;
      if (v === "+") { const nom = $("fn" + s).value.trim(); v = nom ? (await api.addProfile(nom)).id : ""; }
      profils.push(v || null);
    }
    S.profils = await api.profiles().catch(() => S.profils);
    if (profils[moi] && !S.profils.some((p) => p.moi)) { await api.setMoi(profils[moi]); S.profils = await api.profiles().catch(() => S.profils); }
    const ni = { profils, noms: [0, 1, 2, 3].map((s) => profName(profils[s]) || (m.infos?.noms && m.infos.noms[s]) || `J${s + 1}`), moi, score: $("fs").value.trim() };
    if (titre !== (m.titre || "")) { await api.update(m.id, { titre: titre || null }); m.titre = titre || null; }
    await api.saveInfos(m, ni);
    const inList = S.matches.find((x) => x.id === m.id); if (inList) { inList.titre = m.titre; inList.infos = ni; }
    if (S.cur && S.cur.id === m.id) { S.cur.titre = m.titre; S.cur.infos = ni; S.sel = ni.moi; }
    d.close();
    if (S.tab === "bilan" && S.cur?.id === m.id) renderBilan(); else openMatch(m.id);
  };
}

// ====================================================================== //
// Événements
// ====================================================================== //
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-tab],[data-sec],[data-player],[data-open],[data-seek],[data-metric],[data-bilan],[data-prof],[data-up],[data-pick]");
  if (!b) return;
  if (b.dataset.pick) { const id = b.dataset.pick; S.picked.has(id) ? S.picked.delete(id) : S.picked.add(id); return viewList(); }
  if (b.dataset.prof !== undefined) { S.prof = b.dataset.prof || null; return viewProgress(); }
  if (b.dataset.up) return uploadAction(b.dataset.up);
  if (b.dataset.tab) return go(b.dataset.tab);
  if (b.dataset.open) return openMatch(b.dataset.open);
  if (b.dataset.bilan) { S.sec = "resume"; return go("bilan", { id: b.dataset.bilan }); }
  if (b.dataset.metric) { S.metric = b.dataset.metric; return viewProgress(); }
  if (b.dataset.seek) { S.seek = +b.dataset.seek; S.sec = "video"; renderBilan(); return; }
  if (b.dataset.sec) { S.sec = b.dataset.sec; renderBilan(); window.scrollTo({ top: 0, behavior: "smooth" }); return; }
  if (b.dataset.player) { S.sel = +b.dataset.player; renderBilan(); }
});
$("home").onclick = () => { S.sec = "resume"; go("bilan"); };
$("refresh").onclick = async () => {
  if (S.tab === "bilan" && S.cur) { const id = S.cur.id; S.cur = null; S.matches = []; viewBilan(id); }
  else go(S.tab);
};
$("logout").onclick = async () => { await api.logout(); S.cur = null; S.matches = []; viewLogin(); };
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && $("rcard")?.classList.contains("full")) { $("rcard").classList.remove("full"); document.body.style.overflow = ""; drawReplay(); }
});
let rsz = 0;
const ro = new ResizeObserver(() => { cancelAnimationFrame(rsz); rsz = requestAnimationFrame(() => {
  if (S.tab !== "bilan") return;
  if (S.sec === "placement") drawHeat(); if (S.sec === "physique") drawIntensity(); if (S.sec === "video") drawReplay();
}); });
ro.observe(app);
window.addEventListener("hashchange", () => { const h = location.hash.slice(1); if (TABS.some((t) => t.id === h) && h !== S.tab) go(h); });

async function start() {
  try { S.profils = await api.profiles(); } catch { S.profils = []; }
  const h = location.hash.slice(1);
  go(TABS.some((t) => t.id === h) ? h : "bilan");
}
(async () => {
  if (!DEMO && (!cfg.SUPABASE_URL || cfg.SUPABASE_URL.includes("xxxxxxxx"))) {
    app.innerHTML = `<div class="card">Configuration manquante : renseigne l'URL et la clé publique de Supabase dans docs/config.js.</div>`;
    return;
  }
  if (!(await api.session())) return viewLogin();
  start();
})();
}
