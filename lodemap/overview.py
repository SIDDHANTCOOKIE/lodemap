"""Repo overview for agents: architecture in under ~1k tokens.

`repo_map` / `area_map` summarise layout, entry points, hub symbols, module
purposes and cross-area dependencies. A reference is resolved to a definition
only when its name is defined exactly once (and is not a trivial name), so the
graph stays precise instead of name-collision noise. Everything is computed from
the existing SQLite index plus a few file heads; output is deterministic.
"""
from __future__ import annotations

import os
import re
import sqlite3
from collections import Counter, defaultdict
from itertools import zip_longest
from dataclasses import dataclass, field
from pathlib import Path

from . import state
from .render import clip, est_tokens

MAX_AREAS = 12          # stop splitting dominant directories past this many areas
SPLIT_SHARE = 0.2       # split an area holding more than this share of files
HUB_MAX_DEF_FILES = 1   # hubs must resolve: defined exactly once

# Names too generic to mean anything as a hub or as a resolved cross-file edge.
TRIVIAL = set("""
get set len init new main run call apply map filter find join test describe expect it
slice push pop add remove clear reset close open start stop read write emit next copy
parse format append update load save size empty data error info debug warn warning log
print toString equals hashCode valueOf length count value name id key type keys values
items entries then catch resolve reject dispose destroy create build handle process
execute invoke send receive connect disconnect free delete begin end has contains
isEmpty is_empty __init__ constructor default render setup teardown setUp tearDown
string str int float bool list dict tuple object array json text message result status
options config params args kwargs self this super wait sleep done fail cancel finish
register unregister listen subscribe unsubscribe notify on off once trigger dispatch
toJSON fromJSON toMap fromMap serialize deserialize encode decode check validate
assert assertEqual assertTrue equal sort reverse contains_key insert erase lock unlock
""".split())

LANG_FAMILY = {
    "python": "py", "javascript": "js", "typescript": "js", "tsx": "js",
    "c": "c", "cpp": "c", "kotlin": "jvm", "java": "jvm", "scala": "jvm",
}
LANG_SHORT = {"python": "py", "typescript": "ts", "javascript": "js", "kotlin": "kt",
              "csharp": "cs", "swift": "swift", "cpp": "cpp", "c": "c", "dart": "dart",
              "ruby": "rb", "rust": "rs", "go": "go", "java": "java", "tsx": "tsx", "php": "php"}
KIND_SHORT = {"function": "fn", "method": "meth", "class": "class", "interface": "iface",
              "constant": "const", "type": "type", "property": "prop", "module": "mod"}
API_FILES = {"__init__.py", "index.ts", "index.tsx", "index.js", "index.mjs", "mod.rs",
             "lib.rs", "Package.swift", "setup.py", "main.go"}
CLI_STEMS = {"cli", "__main__", "main", "server", "app", "cmd", "daemon"}
TEST_SEG = {"test", "tests", "__tests__", "spec", "specs", "testing", "e2e", "androidTest", "testkit"}
DEMO_SEG = {"example", "examples", "demo", "demos", "sample", "samples", "fixtures", "benchmarks"}
HEADER_EXT = {".h", ".hh", ".hpp", ".hxx"}


def is_test_path(path: str) -> bool:
    parts = path.split("/")
    base = parts[-1].lower()
    return bool(TEST_SEG & set(parts[:-1])) or base.startswith("test_") or \
        re.search(r"([._-](test|spec)|Tests?)\.[a-z]+$", parts[-1]) is not None


def _is_demo(path: str) -> bool:
    return bool(DEMO_SEG & set(path.split("/")[:-1]))


def _trivial(name: str) -> bool:
    return len(name) <= 2 or name in TRIVIAL or name.lstrip("_") in TRIVIAL


def _vendored(path: str) -> bool:
    """Tooling/vendored code (.yarn plugins, minified bundles): never part of the graph."""
    return any(seg.startswith(".") for seg in path.split("/")[:-1]) or ".min." in path


def _specific(name: str) -> bool:
    """Distinctive enough to match across languages (e.g. Swift calling a C `rac_*`)."""
    return len(name) >= 8 and ("_" in name.strip("_") or re.search(r"[a-z][A-Z]", name) is not None)


class ReadOnlyIndex:
    """Open an existing index.db without writing anything (sqlite mode=ro)."""

    def __init__(self, root: str | os.PathLike):
        self.root = Path(root).resolve()
        self.state_dir = state.index_dir(self.root, create=False)
        uri = (self.state_dir / "index.db").as_uri() + "?mode=ro"
        self.db = sqlite3.connect(uri, uri=True, check_same_thread=False)


# ---- graph -------------------------------------------------------------------

@dataclass
class Graph:
    root: Path
    paths: dict[int, str]                      # file id -> path
    langs: dict[int, str | None]
    nsyms: Counter                              # file id -> symbol count
    syms: list[tuple]                           # (sid, fid, name, kind, start, depth)
    defs: dict[str, tuple[int, int, int, str]]  # resolvable name -> (sid, fid, line, kind)
    edges: Counter = field(default_factory=Counter)    # (src fid, dst fid) -> refs
    sym_in: Counter = field(default_factory=Counter)   # sid -> distinct referencing files
    file_in: dict = field(default_factory=lambda: defaultdict(set))  # dst fid -> src fids


def build_graph(index) -> Graph:
    db = index.db
    paths, langs = {}, {}
    for fid, path, lang in db.execute("SELECT id, path, lang FROM files ORDER BY path"):
        if not _vendored(path):
            paths[fid], langs[fid] = path, lang
    syms = [r for r in db.execute("SELECT id, file_id, name, kind, start, depth FROM symbols ORDER BY id")
            if r[1] in paths]
    nsyms: Counter = Counter()
    first: dict[str, tuple[int, int, int, str]] = {}
    ndefs: Counter = Counter()
    for sid, fid, name, kind, start, depth in syms:
        nsyms[fid] += 1
        ndefs[name] += 1
        first.setdefault(name, (sid, fid, start, kind))
    defs = {n: d for n, d in first.items() if ndefs[n] == 1 and not _trivial(n)}
    g = Graph(index.root, paths, langs, nsyms, syms, defs)
    for fid, name, c in db.execute("SELECT file_id, name, COUNT(*) FROM refs GROUP BY file_id, name"):
        d = defs.get(name)
        if d is None or d[1] == fid or fid not in paths:
            continue
        fa, fb = LANG_FAMILY.get(langs[fid] or "", langs[fid]), LANG_FAMILY.get(langs[d[1]] or "", langs[d[1]])
        # Across languages only FFI into C/C++ is real; parallel SDKs share API names.
        if fa != fb and not (fb == "c" and d[3] == "function" and _specific(name)):
            continue
        g.edges[(fid, d[1])] += c
        g.sym_in[d[0]] += 1
        g.file_in[d[1]].add(fid)
    return g


def assign_areas(paths: list[str], prefix: str = "") -> dict[str, str]:
    """Map path -> area: top-level dirs under `prefix`, splitting dominant ones."""
    rel = {p: p[len(prefix):] for p in paths}
    area = {p: (r.split("/", 1)[0] if "/" in r else ".") for p, r in rel.items()}
    frozen: set[str] = {"."}
    total = max(1, len(paths))
    while True:
        counts = Counter(area.values())
        if len(counts) >= MAX_AREAS:
            break
        cands = sorted((a for a in counts if a not in frozen and counts[a] > total * SPLIT_SHARE),
                       key=lambda a: (-counts[a], a))
        if not cands:
            break
        a = cands[0]
        members = [p for p in paths if area[p] == a]
        depth = a.count("/") + 1
        child = {p: "/".join(rel[p].split("/")[:depth + 1]) if rel[p].count("/") > depth else a for p in members}
        groups = set(child.values())
        if groups == {a} or len(counts) - 1 + len(groups) > MAX_AREAS + 4:
            frozen.add(a)
            continue
        area.update(child)
        if len(groups) == 1:  # single-child chain: descend, keep splitting later
            continue
        frozen.add(a)  # files directly in `a` stay there; never re-split it
    return area


# ---- file heads: purposes ------------------------------------------------------

_NOISE = re.compile(r"copyright|licen[cs]e|spdx|generated|do not edit|eslint|@ts-|prettier|"
                    r"swiftlint|ignore_for_file|clang-format|created by|all rights|-\*-|nolint|"
                    r"^\s*(@file|\\file)\b\s*\S*\s*$|^[\s=*/#-]*$", re.I)
_TAG = re.compile(r"^(@|\\)(brief|file|fileoverview|module|overview|description|summary)\s*", re.I)
_SKIP_CODE = re.compile(r"^\s*(#\s*(ifndef|define|pragma|if|endif)|package |library |'use strict'|"
                        r"\"use strict\"|from __future__|// swift-tools-version|@file:)")


def _sentence(text: str, n: int = 90) -> str:
    text = " ".join(text.split())
    m = re.search(r"(?<=[.!?])\s", text)
    return clip(text[:m.start()] if m and m.start() > 15 else text, n)


def file_purpose(root: Path, rel: str, lang: str | None) -> tuple[int, str] | None:
    """(line, first sentence) of the module docstring or leading comment, skipping license noise."""
    try:
        with open(root / rel, "rb") as fh:
            head = fh.read(4096).decode("utf-8", "replace")
    except OSError:
        return None
    lines = head.splitlines()
    base = rel.rsplit("/", 1)[-1]
    hash_comment = lang in ("python", "ruby")
    i, skipped = 0, 0
    while i < len(lines):
        ln = lines[i].strip()
        if not ln or ln.startswith("#!"):
            i += 1
            continue
        if lang == "python" and re.match(r"^[rRuU]?(\"\"\"|''')", ln):
            q = ln.lstrip("rRuU")[:3]
            body = ln.lstrip("rRuU")[3:]
            start, j = i + 1, i
            while q not in body and j + 1 < len(lines):
                j += 1
                body += " " + lines[j].strip()
            text = body.split(q, 1)[0]
            return (start, _sentence(text)) if text.strip() else None
        is_comment = ln.startswith("#") if hash_comment else ln.startswith(("//", "/*", "*"))
        if is_comment:
            start, block = i + 1, []
            while i < len(lines):
                s = lines[i].strip()
                if not (s.startswith("#") if hash_comment else s.startswith(("//", "/*", "*"))):
                    break
                s = re.sub(r"^(//+!?|/\*+!?|\*+/?|#+)\s?", "", s).replace("*/", "").strip()
                if s and base not in s and not _NOISE.search(s):
                    block.append(_TAG.sub("", s))
                elif block and not s:
                    break  # paragraph end
                i += 1
            text = " ".join(b for b in block if b)
            if len(text) >= 12:
                return start, _sentence(text)
            continue
        if _SKIP_CODE.match(ln) and skipped < 4:
            skipped += 1
            i += 1
            continue
        break
    return None


def readme_heading(root: Path, d: str) -> tuple[str, str] | None:
    """(readme path, first heading text) for directory `d` (relative, '' = root)."""
    for name in ("README.md", "readme.md", "Readme.md", "README.rst", "README"):
        rel = f"{d}/{name}" if d else name
        try:
            with open(root / rel, "rb") as fh:
                head = fh.read(4096).decode("utf-8", "replace")
        except OSError:
            continue
        for ln in head.splitlines():
            m = re.match(r"^\s*#\s+(.+?)\s*#*\s*$", ln) or re.search(r"<h1[^>]*>(.+?)</h1>", ln)
            if m:
                text = re.sub(r"<[^>]+>|!\[[^\]]*\]\([^)]*\)|\[([^\]]*)\]\([^)]*\)", r"\1", m.group(1)).strip()
                if text:
                    return rel, clip(text, 80)
        return None
    return None


# ---- the map -------------------------------------------------------------------

@dataclass
class Summary:
    """Ranked facts shared by repo_map, area_map and the HTML report."""
    title: str
    files: list[int]
    area: dict[str, str]
    layout: list[str]
    purposes: list[tuple]      # (dir/, text, source path:line)
    entries: list[str]
    hubs: list[tuple]          # (name, kind, path, line, nfiles)
    key_files: list[tuple]     # (path, nfiles_in, nsyms, purpose)
    deps: list[tuple]          # (src area, [(dst area, refs), ...], total)
    langs: Counter


def _norm(index, path: str) -> str:
    p = path.strip().replace("\\", "/")
    root = str(index.root).replace("\\", "/")
    if p.lower().startswith(root.lower()):
        p = p[len(root):]
    p = p.strip("/")
    while p.startswith("./"):
        p = p[2:]
    return "" if p == "." else p


def _wrap(head: str, entries: list[str], width: int = 118) -> list[str]:
    lines, cur = [], head
    for e in entries:
        if cur != head and len(cur) + len(e) + 2 > width:
            lines.append(cur)
            cur = head + " " + e
        else:
            cur = cur + (", " if cur != head else " ") + e
    if cur != head:
        lines.append(cur)
    return lines


def summarize(index, prefix: str = "", g: Graph | None = None) -> Summary:
    g = g or build_graph(index)
    root = g.root
    fids = [f for f, p in g.paths.items() if p.startswith(prefix)]
    inside = set(fids)
    paths = [g.paths[f] for f in fids]
    area = assign_areas(paths, prefix)
    langs = Counter(g.langs[f] for f in fids if g.langs[f])
    lang_of = {g.paths[f]: g.langs[f] for f in fids}

    # layout: one line per top-level dir under prefix, children inline
    def dom(ps: list[str]) -> str:
        c = Counter(lang_of[p] for p in ps if lang_of[p])
        if not c:
            return "-"
        (l1, n1), = c.most_common(1)
        return LANG_SHORT.get(l1, l1) + ("+" if n1 < 0.8 * len(ps) else "")

    tops: dict[str, list[str]] = defaultdict(list)
    for p in paths:
        r = p[len(prefix):]
        tops[r.split("/", 1)[0] + "/" if "/" in r else "."].append(p)
    layout = []
    for t in sorted(tops, key=lambda t: (-len(tops[t]), t)):
        ps = tops[t]
        if t == ".":
            layout.append(f"./ {len(ps)} files: " + ", ".join(sorted(p[len(prefix):] for p in ps)[:6]))
            continue
        tl = dom(ps)
        kids: dict[str, list[str]] = defaultdict(list)
        for p in ps:
            r = p[len(prefix) + len(t):]
            kids[r.split("/", 1)[0] + "/" if "/" in r else "(files)"].append(p)
        parts = []
        for k in sorted(kids, key=lambda k: (-len(kids[k]), k)):
            kl = dom(kids[k])
            parts.append(f"{k} {len(kids[k])}" + ("" if kl == tl else f" {kl}"))
        line = f"{prefix}{t} {len(ps)} {tl}"
        layout.append(line + (": " + ", ".join(parts[:10]) + (f" +{len(parts) - 10}" if len(parts) > 10 else "")
                              if len(kids) > 1 or "(files)" not in kids else ""))

    # entry points
    mains = sorted(((g.paths[fid], start) for sid, fid, name, kind, start, depth in g.syms
                    if name == "main" and fid in inside and kind in ("function", "method")
                    and not is_test_path(g.paths[fid])),
                   key=lambda x: (_is_demo(x[0]), x[0].count("/"), x[0]))
    nin = {f: len(g.file_in.get(f, ())) for f in fids}

    def rank(p_f):
        p, f = p_f
        return (_is_demo(p), p.count("/"), -nin[f], p)
    by_path = {g.paths[f]: f for f in fids}
    cli = sorted(((p, f) for p, f in by_path.items() if not is_test_path(p) and
                  (Path(p).stem in CLI_STEMS or ("/cli/" in f"/{p}" and p.endswith("__init__.py")))), key=rank)
    api = sorted(((p, f) for p, f in by_path.items() if not is_test_path(p) and p.rsplit("/", 1)[-1] in API_FILES
                  and Path(p).stem not in CLI_STEMS), key=rank)
    groups: dict[str, list[str]] = defaultdict(list)
    for p, ln in mains:
        groups[p.rsplit("/", 1)[0] + "/" if "/" in p else ""].append(f"{p}:{ln}")
    # groups keep rank order (dicts preserve insertion); 3+ mains in one dir collapse to one entry
    main_items = [m[0] if len(m) < 3 else f"{d}* x{len(m)} (e.g. {m[0].rsplit('/', 1)[-1]})"
                  for d, m in groups.items()]
    cats = [_wrap("main:", main_items[:10]), _wrap("cli/server:", [p for p, _ in cli[:10]]),
            _wrap("api roots:", [p for p, _ in api[:14]] + ([f"+{len(api) - 14} more"] if len(api) > 14 else []))]
    entries = [ln for row in zip_longest(*cats) for ln in row if ln]

    # hub symbols: resolved defs inside prefix, most distinct referencing files
    hubs = []
    for sid, fid, name, kind, start, depth in g.syms:
        if fid in inside and sid in g.sym_in and kind not in ("property", "variable") \
                and g.defs.get(name, (None,))[0] == sid and not is_test_path(g.paths[fid]):
            hubs.append((name, kind, g.paths[fid], start, g.sym_in[sid]))
    hubs.sort(key=lambda h: (_is_demo(h[2]), -h[4], h[2], h[3]))
    hubs = hubs[:40]

    # key files: most distinct files resolving into them
    kf = sorted((f for f in fids if nin[f] and not is_test_path(g.paths[f])),
                key=lambda f: (_is_demo(g.paths[f]), -nin[f], g.paths[f]))[:16]
    key_files = []
    for f in kf:
        pur = file_purpose(root, g.paths[f], g.langs[f])
        key_files.append((g.paths[f], nin[f], g.nsyms[f], pur))

    # purposes: README heading for each area dir, else docstring of its most-used file
    purposes = []
    acount = Counter(area.values())
    for a in sorted(acount, key=lambda a: (-acount[a], a)):
        d = prefix.rstrip("/") if a == "." else prefix + a
        rh = readme_heading(root, d) if a != "." else None  # the root/prefix README is in the title
        if rh:
            purposes.append((d + "/", rh[1], f"{rh[0]}:1"))
            continue
        members = sorted((f for f in fids if area[g.paths[f]] == a and not is_test_path(g.paths[f])),
                         key=lambda f: (g.paths[f].rsplit("/", 1)[-1] not in API_FILES, -nin[f], g.paths[f]))
        for f in members[:3]:
            pur = file_purpose(root, g.paths[f], g.langs[f])
            if pur:
                purposes.append(((d + "/") if d else "./", pur[1], f"{g.paths[f]}:{pur[0]}"))
                break

    # cross-area deps; outside the prefix, bucket by the global area
    outer = assign_areas(list(g.paths.values())) if prefix else area
    def lab(p: str) -> str:
        if p.startswith(prefix):
            a = area[p]
            return a if prefix == "" else ("./" if a == "." else a)
        return "^" + outer[p]
    dep: dict[str, Counter] = defaultdict(Counter)
    for (s, t), c in g.edges.items():
        ps, pt = g.paths[s], g.paths[t]
        if s not in inside and t not in inside:
            continue
        la, lb = lab(ps), lab(pt)
        if la != lb:
            dep[la][lb] += c
    deps = sorted(((a, sorted(cs.items(), key=lambda x: (-x[1], x[0])), sum(cs.values())) for a, cs in dep.items()),
                  key=lambda d: (-d[2], d[0]))

    name = root.name if not prefix else prefix.rstrip("/")
    rh = readme_heading(root, prefix.rstrip("/"))
    title = f"{name}: {len(fids)} files, {sum(g.nsyms[f] for f in fids)} symbols; " + \
        " ".join(f"{LANG_SHORT.get(l, l)} {n}" for l, n in sorted(langs.items(), key=lambda x: (-x[1], x[0]))[:7])
    if rh:
        title += f" | {rh[1]}"
    return Summary(title, fids, area, layout, purposes, entries, hubs, key_files, deps, langs)


def _fit(header: list[str], sections: list[tuple[str, list[str], int]], budget: int) -> str:
    """Weighted round-robin of lines across sections (rank order inside each) under the budget."""
    cost = lambda s: (len(s) + 1) / 3.2  # noqa: E731  (matches render.est_tokens)
    used = 1 + sum(cost(h) for h in header)
    take = [0] * len(sections)
    live = [i for i, (_, ls, _) in enumerate(sections) if ls]
    for i in live:
        used += cost(sections[i][0])
    while live:
        nxt = []
        for i in live:
            _, ls, weight = sections[i]
            for _ in range(weight):
                if take[i] == len(ls) or used + cost(ls[take[i]]) > budget:
                    break
                used += cost(ls[take[i]])
                take[i] += 1
            # A line that does not fit now never will: the budget only shrinks.
            if take[i] < len(ls) and used + cost(ls[take[i]]) <= budget:
                nxt.append(i)
        live = nxt
    out = list(header)
    for (title, ls, _), n in zip(sections, take):
        if n:
            out.append(title)
            out.extend(" " + ln for ln in ls[:n])
    text = "\n".join(out)
    while est_tokens(text) > budget and len(out) > 1:
        out.pop()
        text = "\n".join(out)
    return text


def _sections(s: Summary, prefix: str) -> list[tuple[str, list[str], int]]:
    hubs = [f"{n} {KIND_SHORT.get(k, k)} {p}:{ln} <-{c}f" for n, k, p, ln, c in s.hubs]
    keys = [f"{p} <-{n}f {m}sym" + (f" - {pur[1]}" if pur else "") for p, n, m, pur in s.key_files]
    deps = []
    for a, targets, total in s.deps:
        deps.append(f"{a} -> " + ", ".join(f"{b} {c}" for b, c in targets[:5]) +
                    (f" +{len(targets) - 5}" if len(targets) > 5 else ""))
    return [
        ("layout (dir files lang: subdirs):", s.layout, 1),
        ("entry points:", s.entries, 1),
        ("hubs (resolved symbol, path:line, <-N referencing files):", hubs, 2),
        ("purposes:", [f"{d}: {t} ({src})" for d, t, src in s.purposes], 1),
        ("key files (<-N files use it):", keys, 1),
        ("deps (area -> area: resolved refs" + ("; ^ = outside" if prefix else "") + "):", deps, 1),
    ]


def repo_map(index, budget: int = 900) -> str:
    """Architecture overview for an agent, under `budget` tokens."""
    s = summarize(index)
    if not s.files:
        return "index is empty; run a query first so the index is built"
    return _fit([s.title], _sections(s, ""), budget)


def area_map(index, path: str, budget: int = 600) -> str:
    """Same as repo_map, zoomed into the subdirectory `path`."""
    rel = _norm(index, path)
    if not rel:
        return repo_map(index, budget)
    prefix = rel.rstrip("/") + "/"
    s = summarize(index, prefix)
    if not s.files:
        return f"no indexed files under {rel!r}"
    return _fit([s.title], _sections(s, prefix), budget)

