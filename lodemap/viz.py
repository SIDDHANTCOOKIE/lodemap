"""Shareable code map: one self-contained `graph.html` plus a one-page `report.md`.

Nodes are files, collapsed into directories until they fit `max_nodes`; edges are
cross-file references resolved by unique name (see overview.build_graph). The page
inlines its own force layout (vanilla JS + canvas): no network, no CDN, works offline.
"""
from __future__ import annotations

import heapq
import json
from collections import Counter, defaultdict
from pathlib import Path

from .overview import KIND_SHORT, LANG_SHORT, Graph, assign_areas, build_graph, summarize

PALETTE_SLOTS = 8   # categorical hues; further areas fold into "other"
NODE_SYMS = 8       # symbols listed per node in the side panel
SEARCH_NAMES = 30   # extra symbol names per node that the search box matches


def collapse(paths: list[str], max_nodes: int) -> dict[str, str]:
    """Map each file to a node key (the file, or 'dir/'), expanding big dirs first."""
    total: Counter = Counter()
    kids: dict[str, set[str]] = defaultdict(set)
    direct: Counter = Counter()
    for p in paths:
        parts = p.split("/")
        direct["/".join(parts[:-1])] += 1
        for k in range(len(parts) - 1):
            d = "/".join(parts[:k + 1])
            total[d] += 1
            kids["/".join(parts[:k])].add(d)
    expanded = {""}
    count = len(kids[""]) + direct[""]
    heap = [(-total[d], d) for d in kids[""]]
    heapq.heapify(heap)
    while heap:
        _, d = heapq.heappop(heap)
        grow = len(kids[d]) + direct[d] - 1
        if count + grow <= max_nodes:
            count += grow
            expanded.add(d)
            for c in kids[d]:
                heapq.heappush(heap, (-total[c], c))
    node: dict[str, str] = {}
    for p in paths:
        parts = p.split("/")
        node[p] = p
        for k in range(len(parts) - 1):
            d = "/".join(parts[:k + 1])
            if d not in expanded:
                node[p] = d + "/"
                break
    return node


def graph_data(g: Graph, max_nodes: int = 300) -> dict:
    fids = sorted(g.paths, key=g.paths.get)
    paths = [g.paths[f] for f in fids]
    area = assign_areas(paths)
    acount = Counter(area.values())
    areas = sorted(acount, key=lambda a: (-acount[a], a))
    slot = {a: (i + 1 if i < PALETTE_SLOTS else 0) for i, a in enumerate(areas)}
    node_of = collapse(paths, max_nodes)
    keys = sorted(set(node_of.values()))
    nid = {k: i for i, k in enumerate(keys)}
    members: dict[int, list[int]] = defaultdict(list)
    for f in fids:
        members[nid[node_of[g.paths[f]]]].append(f)
    fnode = {f: nid[node_of[g.paths[f]]] for f in fids}

    pri = {"class": 0, "interface": 1, "function": 2, "type": 3, "method": 4}
    cands: dict[int, list[tuple]] = defaultdict(list)
    for sid, fid, name, kind, start, depth in g.syms:
        if depth <= 1 and kind not in ("property", "variable"):
            cands[fnode[fid]].append((-g.sym_in.get(sid, 0), pri.get(kind, 5), g.paths[fid], start, name, kind))

    nodes = []
    for i, k in enumerate(keys):
        fs = members[i]
        acnt = Counter(area[g.paths[f]] for f in fs)
        a = min(acnt, key=lambda x: (-acnt[x], x))
        lc = Counter(g.langs[f] for f in fs if g.langs[f])
        lang = min(lc, key=lambda x: (-lc[x], x)) if lc else ""
        best = heapq.nsmallest(SEARCH_NAMES, cands[i])
        nodes.append({
            "k": k, "a": areas.index(a), "f": len(fs), "n": sum(g.nsyms[f] for f in fs),
            "l": LANG_SHORT.get(lang, lang),
            "s": [[c[4], KIND_SHORT.get(c[5], c[5]), f"{c[2]}:{c[3]}", -c[0]] for c in best[:NODE_SYMS]],
            # search text: member file names (for folders) plus more symbol names
            "q": " ".join(dict.fromkeys([g.paths[f].rsplit("/", 1)[-1] for f in fs if len(fs) > 1] +
                                        [c[4] for c in best[NODE_SYMS:]])),
        })
    ew: Counter = Counter()
    for (s, t), c in g.edges.items():
        a, b = fnode[s], fnode[t]
        if a != b:
            ew[(a, b)] += c
    cap = max(400, 4 * len(nodes))
    edges = [[a, b, w] for (a, b), w in sorted(ew.items(), key=lambda x: (-x[1], x[0]))[:cap]]
    return {"areas": [[a, slot[a], acount[a]] for a in areas], "nodes": nodes, "edges": edges,
            "dropped_edges": max(0, len(ew) - cap)}


def report_md(index, g: Graph, html_name: str) -> str:
    s = summarize(index, g=g)
    name = g.root.name
    out = [f"# {name}: code map", "",
           s.title.split(": ", 1)[1] + f". Interactive graph: [{html_name}]({html_name}). "
           "Edges count references whose name is defined exactly once in the repo.", ""]
    acount = Counter(s.area.values())
    purpose = {d.rstrip("/"): t for d, t, _ in s.purposes}
    langs = defaultdict(Counter)
    for f in s.files:
        if g.langs[f]:
            langs[s.area[g.paths[f]]][g.langs[f]] += 1
    out += ["## Areas", "", "| area | files | main language | purpose |", "|---|---:|---|---|"]
    for a in sorted(acount, key=lambda a: (-acount[a], a))[:12]:
        lc = langs[a]
        lang = min(lc, key=lambda x: (-lc[x], x)) if lc else ""
        out.append(f"| `{a}` | {acount[a]} | {LANG_SHORT.get(lang, lang)} | {purpose.get(a, '')} |")
    if s.entries:
        out += ["", "## Entry points", ""] + [f"- {e}" for e in s.entries[:6]]
    if s.hubs:
        out += ["", "## Hub symbols", "", "Most widely used definitions, by number of referencing files.", ""]
        out += [f"{i}. `{n}` ({KIND_SHORT.get(k, k)}) at `{p}:{ln}`, used by {c} files"
                for i, (n, k, p, ln, c) in enumerate(s.hubs[:8], 1)]
    if s.key_files:
        out += ["", "## Key files", ""]
        out += [f"- `{p}`: used by {n} files, {m} symbols" + (f". {pur[1]}" if pur else "")
                for p, n, m, pur in s.key_files[:6]]
    pairs = sorted(((a, b, c) for a, ts, _ in s.deps for b, c in ts), key=lambda x: (-x[2], x[0], x[1]))
    if pairs:
        out += ["", "## Cross-area dependencies", ""]
        out += [f"- `{a}` calls into `{b}`: {c} refs" for a, b, c in pairs[:8]]
    return "\n".join(out) + "\n"


def export_html(index, out_path, max_nodes: int = 300) -> dict:
    """Write a self-contained interactive graph to `out_path` and `report.md` next to it."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    g = build_graph(index)
    data = graph_data(g, max_nodes)
    data["title"] = g.root.name
    data["stats"] = {"files": len(g.paths), "symbols": len(g.syms), "edges": sum(g.edges.values())}
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    title = g.root.name.replace("&", "&amp;").replace("<", "&lt;")
    html = _TEMPLATE.replace("__TITLE__", title).replace("__DATA__", payload)
    out.write_text(html, encoding="utf-8", newline="\n")
    report = out.with_name("report.md")
    report.write_text(report_md(index, g, out.name), encoding="utf-8", newline="\n")
    return {"html": str(out), "report": str(report), "nodes": len(data["nodes"]), "edges": len(data["edges"])}


_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__ code map</title>
<style>
:root {
  color-scheme: light;
  --bg: #fcfcfb; --panel: #ffffff; --ink: #0b0b0b; --ink2: #52514e; --muted: #8a8984;
  --line: #e4e3df; --edge: 82, 81, 78; --hi: #2a78d6; --chip: #f1f0ed;
  --s0: #a3a29c; --s1: #2a78d6; --s2: #eb6834; --s3: #1baf7a; --s4: #eda100;
  --s5: #e87ba4; --s6: #008300; --s7: #6250d6; --s8: #e34948;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --bg: #1a1a19; --panel: #222221; --ink: #f0efec; --ink2: #c3c2b7; --muted: #8f8e88;
    --line: #353533; --edge: 195, 194, 183; --hi: #3987e5; --chip: #2c2c2a;
    --s0: #6b6a66; --s1: #3987e5; --s2: #d95926; --s3: #199e70; --s4: #c98500;
    --s5: #d55181; --s6: #008300; --s7: #9085e9; --s8: #e66767;
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --bg: #1a1a19; --panel: #222221; --ink: #f0efec; --ink2: #c3c2b7; --muted: #8f8e88;
  --line: #353533; --edge: 195, 194, 183; --hi: #3987e5; --chip: #2c2c2a;
  --s0: #6b6a66; --s1: #3987e5; --s2: #d95926; --s3: #199e70; --s4: #c98500;
  --s5: #d55181; --s6: #008300; --s7: #9085e9; --s8: #e66767;
}
* { box-sizing: border-box; }
html, body { margin: 0; height: 100%; }
body { background: var(--bg); color: var(--ink); font: 13px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif;
  display: grid; grid-template-rows: auto 1fr; overflow: hidden; }
header { display: flex; gap: 12px; align-items: center; padding: 10px 16px; border-bottom: 1px solid var(--line);
  background: var(--panel); flex-wrap: wrap; }
header h1 { font-size: 15px; margin: 0; font-weight: 650; letter-spacing: -0.01em; }
header .stats { color: var(--ink2); font-variant-numeric: tabular-nums; }
header .grow { flex: 1; }
input[type=search] { width: 240px; max-width: 100%; padding: 6px 10px; border-radius: 8px; border: 1px solid var(--line);
  background: var(--bg); color: var(--ink); font: inherit; }
button { font: inherit; color: var(--ink); background: var(--chip); border: 1px solid var(--line); border-radius: 8px;
  padding: 5px 10px; cursor: pointer; }
button:hover { border-color: var(--muted); }
#hits { color: var(--muted); min-width: 64px; font-variant-numeric: tabular-nums; }
main { position: relative; display: grid; grid-template-columns: 1fr 340px; min-height: 0; }
#stage { position: relative; min-width: 0; min-height: 0; }
canvas { display: block; width: 100%; height: 100%; cursor: grab; touch-action: none; }
canvas.drag { cursor: grabbing; }
aside { border-left: 1px solid var(--line); background: var(--panel); overflow: auto; padding: 14px 16px; }
aside h2 { font-size: 14px; margin: 0 0 4px; word-break: break-all; }
aside h3 { font-size: 11px; text-transform: uppercase; letter-spacing: .06em; color: var(--muted); margin: 16px 0 6px; }
aside .meta { color: var(--ink2); }
aside ol, aside ul { margin: 0; padding: 0; list-style: none; }
aside li { padding: 3px 0; border-bottom: 1px solid var(--line); display: flex; gap: 8px; align-items: baseline; }
aside li .nm { font-weight: 600; word-break: break-all; }
aside li .loc { color: var(--ink2); font: 11.5px ui-monospace, "Cascadia Mono", Consolas, monospace; word-break: break-all; }
aside li .num { margin-left: auto; color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; }
aside li.link { cursor: pointer; }
aside li.link:hover .nm { color: var(--hi); }
.sym { flex-direction: column; gap: 0 !important; }
.sym .row { display: flex; gap: 8px; width: 100%; }
.dot { width: 10px; height: 10px; border-radius: 50%; flex: none; display: inline-block; transform: translateY(1px); }
#legend { position: absolute; left: 12px; bottom: 12px; background: var(--panel); border: 1px solid var(--line);
  border-radius: 10px; padding: 8px 10px; max-width: min(360px, calc(100% - 24px)); display: flex; flex-wrap: wrap; gap: 4px 12px; }
#legend span { display: inline-flex; gap: 6px; align-items: center; color: var(--ink2); cursor: default; white-space: nowrap; }
#tip { position: absolute; pointer-events: none; background: var(--panel); border: 1px solid var(--line); border-radius: 8px;
  padding: 6px 9px; box-shadow: 0 4px 16px rgba(0,0,0,.12); display: none; max-width: 360px; word-break: break-all; }
#tip b { display: block; }
#tip .meta { color: var(--ink2); }
.hint { color: var(--muted); }
kbd { font: 11px ui-monospace, Consolas, monospace; border: 1px solid var(--line); border-radius: 4px; padding: 0 4px; }
@media (max-width: 760px) {
  main { grid-template-columns: 1fr; grid-template-rows: 1fr 42%; }
  aside { border-left: 0; border-top: 1px solid var(--line); }
  input[type=search] { width: 100%; }
  header .grow { display: none; }
}
</style>
</head>
<body>
<header>
  <h1>__TITLE__</h1>
  <span class="stats" id="stats"></span>
  <span class="grow"></span>
  <input type="search" id="q" placeholder="Search files or symbols" aria-label="Search files or symbols">
  <span id="hits"></span>
  <button id="fit" title="Fit graph to view">Fit</button>
  <button id="theme" title="Toggle light/dark theme">Theme</button>
</header>
<main>
  <div id="stage">
    <canvas id="cv" aria-label="Dependency graph of the repository"></canvas>
    <div id="legend"></div>
    <div id="tip"></div>
  </div>
  <aside id="panel"></aside>
</main>
<script type="application/json" id="data">__DATA__</script>
<script>
(function () {
"use strict";
const D = JSON.parse(document.getElementById("data").textContent);
const nodes = D.nodes, edges = D.edges, N = nodes.length;
const cv = document.getElementById("cv"), ctx = cv.getContext("2d");
const stage = document.getElementById("stage"), tip = document.getElementById("tip");
const panel = document.getElementById("panel"), qbox = document.getElementById("q");
const fmt = (n) => n.toLocaleString("en-US");
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));

document.getElementById("stats").textContent =
  fmt(D.stats.files) + " files · " + fmt(D.stats.symbols) + " symbols · " + N + " nodes · " + edges.length + " links";

// ---- theme ---------------------------------------------------------------
let C = {};
function readTheme() {
  const cs = getComputedStyle(document.documentElement);
  const v = (n) => cs.getPropertyValue(n).trim();
  C = {bg: v("--bg"), ink: v("--ink"), ink2: v("--ink2"), muted: v("--muted"), edge: v("--edge"), hi: v("--hi"), s: []};
  for (let i = 0; i <= 8; i++) C.s.push(v("--s" + i));
}
function isDark() {
  const t = document.documentElement.dataset.theme;
  return t ? t === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
}
try { const t = localStorage.getItem("lodemap-theme"); if (t) document.documentElement.dataset.theme = t; } catch (e) {}
document.getElementById("theme").onclick = () => {
  const t = isDark() ? "light" : "dark";
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem("lodemap-theme", t); } catch (e) {}
  readTheme(); legend(); draw();
};
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => { readTheme(); legend(); draw(); });
readTheme();

// ---- graph state ---------------------------------------------------------
const areaSlot = D.areas.map((a) => a[1]);
const color = (i) => C.s[areaSlot[nodes[i].a]];
const X = new Float64Array(N), Y = new Float64Array(N), VX = new Float64Array(N), VY = new Float64Array(N);
const R = new Float64Array(N), fixed = new Uint8Array(N);
const sizes = nodes.map((n) => n.n).sort((a, b) => a - b);
const refN = Math.max(1, sizes[Math.floor(0.95 * (sizes.length - 1))] || 1);  // p95, so one giant node does not shrink the rest
const wmax = Math.max(1, ...edges.map((e) => e[2]));
const adj = Array.from({length: N}, () => []);
const inW = new Float64Array(N), outW = new Float64Array(N);
edges.forEach((e, k) => { adj[e[0]].push(k); adj[e[1]].push(k); outW[e[0]] += e[2]; inW[e[1]] += e[2]; });
for (let i = 0; i < N; i++) R[i] = Math.min(26, 3.5 + 13 * Math.sqrt(nodes[i].n / refN));
// Always-labelled nodes: the biggest by symbols plus links.
const labelled = new Set(nodes.map((n, i) => [i, n.n + inW[i] + outW[i]]).sort((a, b) => b[1] - a[1] || a[0] - b[0])
  .slice(0, Math.min(24, N)).map((x) => x[0]));
for (const n of nodes) n.lk = (n.k + " " + n.s.map((s) => s[0]).join(" ") + " " + n.q).toLowerCase();
const short = (k) => { const p = k.replace(/\/$/, "").split("/"); return p[p.length - 1] + (k.endsWith("/") ? "/" : ""); };

// Seed: areas on a ring, members on a golden-angle spiral around their area centre (deterministic).
const nA = D.areas.length, ring = 140 + 26 * Math.sqrt(N);
const ax = [], ay = [], seen = new Array(nA).fill(0);
for (let a = 0; a < nA; a++) { const t = 2 * Math.PI * a / nA; ax.push(nA > 1 ? ring * Math.cos(t) : 0); ay.push(nA > 1 ? ring * Math.sin(t) : 0); }
for (let i = 0; i < N; i++) {
  const a = nodes[i].a, k = seen[a]++, r = 14 * Math.sqrt(k + 1), t = k * 2.39996;
  X[i] = ax[a] + r * Math.cos(t); Y[i] = ay[a] + r * Math.sin(t);
}

// ---- force layout (O(n^2) repulsion is fine for a few hundred nodes) -----------
let alpha = 1;
function tick() {
  for (let i = 0; i < N; i++) {
    for (let j = i + 1; j < N; j++) {
      let dx = X[j] - X[i], dy = Y[j] - Y[i], d2 = dx * dx + dy * dy;
      if (d2 > 250000) continue;
      if (d2 < 1) { dx = (i % 7) - 3 + 0.5; dy = (j % 5) - 2 + 0.5; d2 = dx * dx + dy * dy; }
      const d = Math.sqrt(d2), min = R[i] + R[j] + 4;
      let f = 520 * alpha / d2;
      if (d < min) f += 0.5 * (min - d) / d;
      const fx = dx * f, fy = dy * f;
      VX[i] -= fx; VY[i] -= fy; VX[j] += fx; VY[j] += fy;
    }
  }
  for (const [s, t, w] of edges) {
    const dx = X[t] - X[s], dy = Y[t] - Y[s], d = Math.sqrt(dx * dx + dy * dy) || 1;
    const L = 46 + R[s] + R[t], k = (0.015 + 0.05 * Math.log1p(w) / Math.log1p(wmax)) * alpha;
    const f = (d - L) / d * k, fx = dx * f, fy = dy * f;
    VX[s] += fx; VY[s] += fy; VX[t] -= fx; VY[t] -= fy;
  }
  for (let i = 0; i < N; i++) {
    const a = nodes[i].a, gk = (adj[i].length ? 0.008 : 0.03) * alpha;
    VX[i] += ((ax[a] * 0.35) - X[i]) * gk;
    VY[i] += ((ay[a] * 0.35) - Y[i]) * gk;
    if (fixed[i]) { VX[i] = VY[i] = 0; continue; }
    VX[i] *= 0.62; VY[i] *= 0.62;
    X[i] += Math.max(-30, Math.min(30, VX[i])); Y[i] += Math.max(-30, Math.min(30, VY[i]));
  }
  alpha *= 0.982;
}

// ---- view ------------------------------------------------------------------
let W = 0, H = 0, dpr = 1, k = 1, tx = 0, ty = 0, userView = false;
function resize() {
  const r = stage.getBoundingClientRect();
  dpr = window.devicePixelRatio || 1; W = r.width; H = r.height;
  cv.width = Math.max(1, Math.round(W * dpr)); cv.height = Math.max(1, Math.round(H * dpr));
  if (!userView) fit(); draw();
}
function fit() {
  if (!N) return;
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (let i = 0; i < N; i++) { x0 = Math.min(x0, X[i] - R[i]); x1 = Math.max(x1, X[i] + R[i]); y0 = Math.min(y0, Y[i] - R[i]); y1 = Math.max(y1, Y[i] + R[i]); }
  const pad = 30;
  k = Math.min((W - 2 * pad) / Math.max(1, x1 - x0), (H - 2 * pad) / Math.max(1, y1 - y0), 3);
  tx = W / 2 - k * (x0 + x1) / 2; ty = H / 2 - k * (y0 + y1) / 2;
}
const toWorld = (sx, sy) => [(sx - tx) / k, (sy - ty) / k];

let hover = -1, sel = -1, query = "", hits = null, dimArea = -1;
function focusSet() {
  const c = hover >= 0 ? hover : sel;
  if (c < 0) return null;
  const s = new Set([c]);
  for (const e of adj[c]) { s.add(edges[e][0]); s.add(edges[e][1]); }
  return s;
}
function draw() {
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = C.bg; ctx.fillRect(0, 0, W, H);
  ctx.setTransform(dpr * k, 0, 0, dpr * k, dpr * tx, dpr * ty);
  const fs = focusSet(), c = hover >= 0 ? hover : sel;
  for (let e = 0; e < edges.length; e++) {
    const [s, t, w] = edges[e], wn = Math.log1p(w) / Math.log1p(wmax);
    const on = c >= 0 && (s === c || t === c);
    if (c >= 0 && !on) { ctx.strokeStyle = "rgba(" + C.edge + ",0.04)"; }
    else if (on) { ctx.strokeStyle = C.hi; }
    else { ctx.strokeStyle = "rgba(" + C.edge + "," + (0.07 + 0.3 * wn).toFixed(3) + ")"; }
    ctx.lineWidth = (on ? 1.2 + 2.4 * wn : 0.6 + 1.8 * wn) / k;
    ctx.beginPath(); ctx.moveTo(X[s], Y[s]); ctx.lineTo(X[t], Y[t]); ctx.stroke();
    if (on && k > 0.5) {  // arrowhead at the callee
      const dx = X[t] - X[s], dy = Y[t] - Y[s], d = Math.hypot(dx, dy) || 1, ux = dx / d, uy = dy / d;
      const px = X[t] - ux * (R[t] + 2), py = Y[t] - uy * (R[t] + 2), a = 6 / k;
      ctx.fillStyle = C.hi; ctx.beginPath(); ctx.moveTo(px, py);
      ctx.lineTo(px - ux * a - uy * a * 0.6, py - uy * a + ux * a * 0.6);
      ctx.lineTo(px - ux * a + uy * a * 0.6, py - uy * a - ux * a * 0.6); ctx.fill();
    }
  }
  for (let i = 0; i < N; i++) {
    const faded = (fs && !fs.has(i)) || (hits && !hits.has(i)) || (dimArea >= 0 && nodes[i].a !== dimArea);
    ctx.globalAlpha = faded ? 0.16 : 1;
    ctx.beginPath(); ctx.arc(X[i], Y[i], R[i], 0, 2 * Math.PI);
    ctx.fillStyle = color(i); ctx.fill();
    ctx.lineWidth = 2 / k; ctx.strokeStyle = C.bg; ctx.stroke();
    if (nodes[i].k.endsWith("/")) {  // directories: inner ring
      ctx.lineWidth = 1.2 / k; ctx.strokeStyle = C.bg; ctx.beginPath();
      ctx.arc(X[i], Y[i], Math.max(1, R[i] - 3.5 / k), 0, 2 * Math.PI); ctx.stroke();
    }
    if (i === sel || (hits && hits.has(i))) {
      ctx.lineWidth = 2 / k; ctx.strokeStyle = C.ink; ctx.beginPath();
      ctx.arc(X[i], Y[i], R[i] + 3 / k, 0, 2 * Math.PI); ctx.stroke();
    }
  }
  ctx.globalAlpha = 1;
  ctx.font = (11.5 / k) + "px system-ui, sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "top";
  ctx.lineJoin = "round";
  for (let i = 0; i < N; i++) {
    const big = R[i] * k > 14 || labelled.has(i), inFocus = fs && fs.has(i), hit = hits && hits.has(i) && hits.size <= 40;
    if (!(big && !fs && !hits) && !inFocus && !hit && i !== sel) continue;
    const lab = short(nodes[i].k), y = Y[i] + R[i] + 3 / k;
    ctx.lineWidth = 3 / k; ctx.strokeStyle = C.bg; ctx.strokeText(lab, X[i], y);
    ctx.fillStyle = i === c ? C.ink : C.ink2; ctx.fillText(lab, X[i], y);
  }
}

let raf = 0;
function loop() {
  raf = 0;
  if (alpha > 0.008) {
    tick(); tick();
    if (!userView) fit();
    draw();
    raf = requestAnimationFrame(loop);
  } else draw();
}
function reheat(a) { alpha = Math.max(alpha, a); if (!raf) raf = requestAnimationFrame(loop); }

// ---- interaction -------------------------------------------------------------
function pick(sx, sy) {
  const [wx, wy] = toWorld(sx, sy);
  let best = -1, bd = Infinity;
  for (let i = 0; i < N; i++) {
    const d = Math.hypot(X[i] - wx, Y[i] - wy);
    if (d < R[i] + 5 / k && d < bd) { bd = d; best = i; }
  }
  return best;
}
const ptrs = new Map();
let drag = null, pinch = null;
cv.addEventListener("pointerdown", (ev) => {
  cv.setPointerCapture(ev.pointerId);
  ptrs.set(ev.pointerId, [ev.offsetX, ev.offsetY]);
  if (ptrs.size === 2) {
    const [a, b] = [...ptrs.values()];
    pinch = {d: Math.hypot(a[0] - b[0], a[1] - b[1]), k, cx: (a[0] + b[0]) / 2, cy: (a[1] + b[1]) / 2};
    drag = null; return;
  }
  const i = pick(ev.offsetX, ev.offsetY);
  drag = {i, x: ev.offsetX, y: ev.offsetY, tx, ty, moved: false};
  cv.classList.add("drag");
});
cv.addEventListener("pointermove", (ev) => {
  if (ptrs.has(ev.pointerId)) ptrs.set(ev.pointerId, [ev.offsetX, ev.offsetY]);
  if (pinch && ptrs.size === 2) {
    const [a, b] = [...ptrs.values()], d = Math.hypot(a[0] - b[0], a[1] - b[1]);
    zoomAt(pinch.cx, pinch.cy, pinch.k * d / pinch.d / k); return;
  }
  if (drag) {
    const dx = ev.offsetX - drag.x, dy = ev.offsetY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
    if (!drag.moved) return;
    userView = true;
    if (drag.i >= 0) {
      const [wx, wy] = toWorld(ev.offsetX, ev.offsetY);
      X[drag.i] = wx; Y[drag.i] = wy; fixed[drag.i] = 1; reheat(0.12);
    } else { tx = drag.tx + dx; ty = drag.ty + dy; }
    hideTip(); draw(); return;
  }
  const i = pick(ev.offsetX, ev.offsetY);
  if (i !== hover) { hover = i; draw(); }
  if (i >= 0) showTip(i, ev.offsetX, ev.offsetY); else hideTip();
  cv.style.cursor = i >= 0 ? "pointer" : "";
});
function endPtr(ev) {
  ptrs.delete(ev.pointerId);
  if (ptrs.size < 2) pinch = null;
  if (drag && !drag.moved) select(drag.i);
  if (drag && drag.i >= 0) fixed[drag.i] = 0;
  drag = null; cv.classList.remove("drag");
}
cv.addEventListener("pointerup", endPtr);
cv.addEventListener("pointercancel", endPtr);
cv.addEventListener("pointerleave", () => { if (!drag) { hover = -1; hideTip(); draw(); } });
function zoomAt(sx, sy, f) {
  const nk = Math.max(0.05, Math.min(12, k * f)); f = nk / k;
  tx = sx - (sx - tx) * f; ty = sy - (sy - ty) * f; k = nk; userView = true; draw();
}
cv.addEventListener("wheel", (ev) => { ev.preventDefault(); zoomAt(ev.offsetX, ev.offsetY, Math.exp(-ev.deltaY * 0.0015)); }, {passive: false});
document.getElementById("fit").onclick = () => { userView = false; fit(); draw(); };
window.addEventListener("resize", resize);

function showTip(i, x, y) {
  const n = nodes[i];
  tip.innerHTML = "<b>" + esc(n.k) + "</b><span class='meta'>" + esc(D.areas[n.a][0]) + " · " +
    (n.f > 1 ? fmt(n.f) + " files · " : "") + fmt(n.n) + " symbols · " + fmt(outW[i]) + " out / " + fmt(inW[i]) + " in</span>";
  tip.style.display = "block";
  const tw = tip.offsetWidth, th = tip.offsetHeight;
  tip.style.left = Math.min(x + 14, W - tw - 8) + "px";
  tip.style.top = (y + 14 + th > H ? y - th - 10 : y + 14) + "px";
}
function hideTip() { tip.style.display = "none"; }

function centerOn(i) {
  const nk = Math.max(k, 1.4);
  k = nk; tx = W / 2 - k * X[i]; ty = H / 2 - k * Y[i]; userView = true;
}
function neighbours(i, dir) {
  const m = new Map();
  for (const e of adj[i]) {
    const [s, t, w] = edges[e];
    if (dir === "out" && s === i) m.set(t, (m.get(t) || 0) + w);
    if (dir === "in" && t === i) m.set(s, (m.get(s) || 0) + w);
  }
  return [...m.entries()].sort((a, b) => b[1] - a[1] || a[0] - b[0]).slice(0, 10);
}
function dot(i) { return "<span class='dot' style='background:" + color(i) + "'></span>"; }
function linkList(title, arr) {
  if (!arr.length) return "";
  return "<h3>" + title + "</h3><ul>" + arr.map(([j, w]) =>
    "<li class='link' data-i='" + j + "'>" + dot(j) + "<span class='nm'>" + esc(nodes[j].k) + "</span><span class='num'>" + fmt(w) + "</span></li>").join("") + "</ul>";
}
function select(i) {
  sel = i; draw();
  if (i < 0) { home(); return; }
  const n = nodes[i];
  let h = "<h2>" + esc(n.k) + "</h2><div class='meta'>" + dot(i) + " " + esc(D.areas[n.a][0]) + " · " +
    (n.f > 1 ? fmt(n.f) + " files · " : "") + fmt(n.n) + " symbols" + (n.l ? " · " + esc(n.l) : "") + "</div>";
  if (n.s.length) {
    h += "<h3>Top symbols</h3><ol>" + n.s.map((s) =>
      "<li class='sym'><span class='row'><span class='nm'>" + esc(s[0]) + "</span><span class='num'>" + esc(s[1]) +
      (s[3] ? " · " + fmt(s[3]) + " files" : "") + "</span></span><span class='loc'>" + esc(s[2]) + "</span></li>").join("") + "</ol>";
  }
  h += linkList("Calls into (refs)", neighbours(i, "out")) + linkList("Called by (refs)", neighbours(i, "in"));
  h += "<p class='hint'><a href='#' id='back'>Back to overview</a></p>";
  panel.innerHTML = h;
  document.getElementById("back").onclick = (ev) => { ev.preventDefault(); select(-1); };
}
panel.addEventListener("click", (ev) => {
  const li = ev.target.closest("li.link");
  if (li) { const j = +li.dataset.i; select(j); centerOn(j); draw(); }
});
function home() {
  const deg = nodes.map((_, i) => [i, inW[i]]).filter((x) => x[1] > 0).sort((a, b) => b[1] - a[1] || a[0] - b[0]).slice(0, 10);
  panel.innerHTML = "<h2>Code map</h2><div class='meta'>Nodes are files (or folders, when the repo is large), sized by symbol count and coloured by area. " +
    "Links are cross-file references whose name is defined exactly once.</div>" +
    linkList("Most depended-on", deg) +
    "<h3>Areas</h3><ul>" + D.areas.map((a, j) => "<li>" + "<span class='dot' style='background:" + C.s[a[1]] + "'></span><span class='nm'>" + esc(a[0]) +
      "</span><span class='num'>" + fmt(a[2]) + " files</span></li>").join("") + "</ul>" +
    "<p class='hint'>Click a node for its symbols. Drag to pan, scroll or pinch to zoom, drag a node to move it. " +
    "<kbd>/</kbd> searches, <kbd>Enter</kbd> jumps to the first hit, <kbd>Esc</kbd> clears.</p>";
}
function legend() {
  const el = document.getElementById("legend");
  const shown = D.areas.filter((a) => a[1] > 0);
  const other = D.areas.length - shown.length;
  el.innerHTML = shown.map((a) => "<span data-a='" + D.areas.indexOf(a) + "'><i class='dot' style='background:" + C.s[a[1]] + "'></i>" + esc(a[0]) + "</span>").join("") +
    (other ? "<span><i class='dot' style='background:" + C.s[0] + "'></i>other (" + other + ")</span>" : "");
}
document.getElementById("legend").addEventListener("pointerover", (ev) => {
  const s = ev.target.closest("span[data-a]"); const a = s ? +s.dataset.a : -1;
  if (a !== dimArea) { dimArea = a; draw(); }
});
document.getElementById("legend").addEventListener("pointerleave", () => { dimArea = -1; draw(); });

qbox.addEventListener("input", () => {
  query = qbox.value.trim().toLowerCase();
  hits = query ? new Set(nodes.map((n, i) => n.lk.includes(query) ? i : -1).filter((i) => i >= 0)) : null;
  document.getElementById("hits").textContent = hits ? hits.size + " match" + (hits.size === 1 ? "" : "es") : "";
  draw();
});
qbox.addEventListener("keydown", (ev) => {
  if (ev.key === "Enter" && hits && hits.size) {
    // best hit: exact basename, then most symbols
    const arr = [...hits].sort((a, b) => (short(nodes[b].k).toLowerCase().startsWith(query) - short(nodes[a].k).toLowerCase().startsWith(query)) || nodes[b].n - nodes[a].n);
    select(arr[0]); centerOn(arr[0]); draw();
  }
  if (ev.key === "Escape") { qbox.value = ""; qbox.dispatchEvent(new Event("input")); qbox.blur(); }
});
document.addEventListener("keydown", (ev) => {
  if (ev.key === "/" && document.activeElement !== qbox) { ev.preventDefault(); qbox.focus(); }
  if (ev.key === "Escape" && document.activeElement !== qbox) select(-1);
});

legend(); home(); resize();
raf = requestAnimationFrame(loop);
})();
</script>
</body>
</html>
"""
