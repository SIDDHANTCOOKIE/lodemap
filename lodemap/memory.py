"""Cross-session memory, local and code-aware: a learned question -> location map, plus notes.

Episodes: every `ask` opens one. Later `show`/`outline`/`refs` calls in the same session
are evidence that the touched location answers that question (show is strong, outline and
refs are weak; locations the ask itself returned count more than ones found elsewhere).
Nothing is stored for an ask the agent never followed up on.

Recall: a new question is compared with stored ones by idf-weighted term overlap (idf from
the repo's own code, so code words count and filler does not), normalised to 0..1. Only
past questions above SIM_MIN contribute, so unrelated answers are unchanged. Entries decay
with age and are dropped once their file changed and the symbol no longer exists.

Everything lives in the per-user data dir (see state.py), or in $LODEMAP_MEMORY_DIR/memory.db.
Off by default; LODEMAP_MEMORY=1 turns it on.  usage: python -m lodemap.memory [--root DIR] list|clear [map|notes]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import state
from .ask import EXTRA_STOP
from .render import clip
from .search import tokens

SCHEMA = """
CREATE TABLE IF NOT EXISTS questions(id INTEGER PRIMARY KEY, text TEXT, toks TEXT, ts REAL, hashes TEXT);
CREATE TABLE IF NOT EXISTS evidence(qid INTEGER, path TEXT, qname TEXT, start INTEGER, end INTEGER,
  weight REAL, PRIMARY KEY(qid, path, qname));
CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, text TEXT, toks TEXT, paths TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS facts(id INTEGER PRIMARY KEY, ts REAL, request TEXT, toks TEXT, path TEXT, qname TEXT,
  start INTEGER, end INTEGER, sig TEXT, note TEXT, vec BLOB);
"""
FACT_SIM = 0.3              # a past request must be at least this similar before its locations are injected
FACT_LIMIT = 5
EMB_SIM = 0.70              # cosine (bge-small) at which a past request counts as related
EMB_MODEL = "BAAI/bge-small-en-v1.5"
TOP_DIRS = 3               # folders of the fresh top-3 files count as "the same area"
LOC = re.compile(r"([\w./\\-]+\.[A-Za-z]{1,5})(?:::([\w.:~<>$]+))?")
STRONG, WEAK = 1.0, 0.3     # show vs outline/refs
OFF_LIST = 0.7              # factor for locations the ask did not return
SIM_MIN = 0.3               # below this a past question adds nothing
SIM_FREE = 0.6              # from here on, boost files the fresh ranking missed entirely
NOTE_SIM_ASK = 0.45         # a note surfaces inside ask only above this (or tied to a top file)
HALF_LIFE = 30 * 86400
MAX_AGE = 180 * 86400
EPISODE_CALLS, EPISODE_SECS, OPEN_EPISODES = 25, 1800, 3
MAX_QUESTIONS = 2000


def enabled() -> bool:
    """Memory is experimental and off unless LODEMAP_MEMORY=1: in our own tests it has not yet been
    shown to reduce what a follow-up session costs (docs/memory-offline-check.md)."""
    return os.environ.get("LODEMAP_MEMORY", "0").strip().lower() in ("1", "true", "on", "yes")


def db_path(root: str | os.PathLike, create: bool = False) -> Path:
    """memory.db for this repository, in the per-user data dir (worktrees of one repo share it). With
    `create`, the folder is made and a memory.db left in the repo by an older version is copied over once."""
    if d := os.environ.get("LODEMAP_MEMORY_DIR"):
        return Path(d) / "memory.db"
    p = state.memory_dir(root, create=create) / "memory.db"
    if create:
        state.migrate_memory(root, p)
    return p


def terms(text: str) -> set[str]:
    return {t for t in tokens(text) if t not in EXTRA_STOP and len(t) > 1}


def core(text: str) -> str:
    """The request itself, without a surrounding prompt template (<request>/<issue> tags)."""
    for tag in ("request", "issue"):
        if f"<{tag}>" in text and f"</{tag}>" in text:
            return text.split(f"<{tag}>", 1)[1].split(f"</{tag}>", 1)[0].strip()
    return text


_embedder = None


def embed(texts: list[str]):
    """Unit-normalised local embeddings (bge-small via fastembed, ONNX; no API). None if unavailable/disabled."""
    global _embedder
    if os.environ.get("LODEMAP_EMBED", "1") == "0":
        return None
    try:
        if _embedder is None:
            from fastembed import TextEmbedding
            cache = Path(os.environ.get("LODEMAP_MODEL_DIR") or Path.home() / ".cache" / "lodemap" / "models")
            _embedder = TextEmbedding(EMB_MODEL, cache_dir=str(cache))
        import numpy as np  # only with the optional `embed` extra
        v = np.array(list(_embedder.embed(texts)), dtype=np.float32)
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)
    except Exception:
        _embedder = False if _embedder is None else _embedder
        return None


def _explanation(answer: str, path: str, qname: str) -> str:
    """The agent's own words about a location: answer lines (outside the ANSWER list) that mention it."""
    body = answer.rsplit("ANSWER:", 1)[0]
    keys = [k for k in (qname.split(".")[-1] if qname else "", path.rsplit("/", 1)[-1]) if len(k) > 2]
    for line in body.splitlines():
        if any(k in line for k in keys):
            text = re.sub(r"[*`#>]+", "", line).strip(" -•:")
            if len(text) > 20:
                return " ".join(text.split())[:240]
    return ""


def ago(ts: float, now: float | None = None) -> str:
    s = max(0.0, (now or time.time()) - ts)
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            return f"{int(s // n)}{unit} ago"
    return "just now"


@dataclass
class Episode:
    question: str
    paths: set[str]
    ts: float = field(default_factory=time.time)
    calls: int = 0
    qid: int | None = None


@dataclass
class Recalled:
    """Best remembered location in one file, and the summed boost for that file."""
    path: str
    qname: str
    start: int
    end: int
    boost: float
    question: str
    ts: float
    sim: float

    def line(self, width: int = 125) -> str:
        loc = self.path + (f"::{self.qname}" if self.qname else "")
        head = f"remembered: {loc} (asked {ago(self.ts)}: \""
        room = max(12, width - len(head) - 2)
        return head + clip(" ".join(self.question.split()), room) + "\")"


class Memory:
    def __init__(self, root: str | os.PathLike, index=None):
        self.index = index
        p = db_path(root, create=True)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.path = p
        self.db = sqlite3.connect(p, check_same_thread=False, timeout=5)
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(facts)")}
        for col, typ in (("note", "TEXT"), ("vec", "BLOB")):  # stores made before notes/vectors
            if col not in cols:
                self.db.execute(f"ALTER TABLE facts ADD COLUMN {col} {typ}")
        self.episodes: list[Episode] = []
        self._rows: list[tuple] | None = None
        self._prune()

    # ---- recording ------------------------------------------------------
    def open_episode(self, question: str, paths: list[str]) -> None:
        self.episodes = (self.episodes + [Episode(question, set(paths))])[-OPEN_EPISODES:]

    def touch(self, path: str, qname: str, start: int, end: int, strong: bool) -> None:
        """A location was viewed: evidence for the open episodes it plausibly belongs to."""
        now = time.time()
        self.episodes = [e for e in self.episodes if e.calls < EPISODE_CALLS and now - e.ts < EPISODE_SECS]
        if not self.episodes:
            return
        base = STRONG if strong else WEAK
        for i, e in enumerate(self.episodes):
            current = i == len(self.episodes) - 1
            if path in e.paths:
                self._record(e, path, qname, start, end, base)
            elif current:
                self._record(e, path, qname, start, end, base * OFF_LIST)
        self.episodes[-1].calls += 1

    def _record(self, e: Episode, path: str, qname: str, start: int, end: int, w: float) -> None:
        db = self.db
        h = self.index.file_hash(path) if self.index else ""
        if e.qid is None:
            cur = db.execute("INSERT INTO questions(text, toks, ts, hashes) VALUES(?,?,?,?)",
                             (e.question, json.dumps(sorted(terms(e.question))), e.ts, "{}"))
            e.qid = cur.lastrowid
        hashes = json.loads(db.execute("SELECT hashes FROM questions WHERE id=?", (e.qid,)).fetchone()[0])
        hashes[path] = h
        db.execute("UPDATE questions SET hashes=? WHERE id=?", (json.dumps(hashes), e.qid))
        db.execute("INSERT INTO evidence VALUES(?,?,?,?,?,?) ON CONFLICT(qid, path, qname) DO UPDATE SET"
                   " weight=max(weight, excluded.weight), start=excluded.start, end=excluded.end",
                   (e.qid, path, qname, start, end, w))
        db.commit()
        self._rows = None

    # ---- recall ---------------------------------------------------------
    def _questions(self) -> list[tuple]:
        if self._rows is None:
            self._rows = [(qid, text, set(json.loads(toks)), ts, json.loads(hashes)) for qid, text, toks, ts, hashes
                          in self.db.execute("SELECT id, text, toks, ts, hashes FROM questions")]
        return self._rows

    @staticmethod
    def _weigher(idf: dict[str, float], docs: list[set[str]]):
        df = Counter(t for d in docs for t in d)
        default = 0.5 * max(idf.values(), default=2.0)
        return lambda t: idf.get(t, default) / (1 + math.log(max(1, df.get(t, 1))))

    @staticmethod
    def _sim(q: set[str], d: set[str], w) -> float:
        shared = q & d
        if not shared:
            return 0.0
        return sum(map(w, shared)) / math.sqrt(sum(map(w, q)) * sum(map(w, d)))

    def similar(self, question: str, idf: dict[str, float], min_sim: float = SIM_MIN) -> list[tuple[float, tuple]]:
        q = terms(question)
        rows = self._questions()
        if not q or not rows:
            return []
        w = self._weigher(idf, [r[2] for r in rows])
        now = time.time()
        out = []
        for r in rows:
            if now - r[3] > MAX_AGE:
                continue
            s = self._sim(q, r[2], w)
            if s >= min_sim:
                out.append((s, r))
        out.sort(key=lambda x: -x[0])
        return out

    def recall(self, question: str, idf: dict[str, float], top_paths: set[str] | list[str]) -> dict[str, Recalled]:
        """Files confirmed for similar past questions -> boost (weight x similarity x age decay).

        Below SIM_FREE a file is boosted only if the fresh ranking already has it in `top_paths`.
        """
        top = set(top_paths)
        now = time.time()
        best: dict[str, tuple[float, Recalled]] = {}
        total: Counter = Counter()
        for sim, (qid, text, _, ts, hashes) in self.similar(question, idf)[:10]:
            decay = 0.5 ** ((now - ts) / HALF_LIFE)
            for path, qname, start, end, weight in self._evidence(qid, hashes):
                if sim < SIM_FREE and path not in top:
                    continue
                b = weight * sim * decay
                total[path] += b
                if path not in best or b > best[path][0]:
                    best[path] = (b, Recalled(path, qname, start, end, 0.0, text, ts, sim))
        for path, (_, r) in best.items():
            r.boost = min(total[path], 1.5)
        return {p: r for p, (_, r) in best.items()}

    def _evidence(self, qid: int, hashes: dict[str, str]) -> list[tuple]:
        """Evidence rows for a question, revalidated against the current index."""
        rows = self.db.execute("SELECT path, qname, start, end, weight FROM evidence WHERE qid=?", (qid,)).fetchall()
        if self.index is None:
            return rows
        out, changed = [], False
        for path, qname, start, end, weight in rows:
            h = self.index.file_hash(path)
            if h and h == hashes.get(path):
                out.append((path, qname, start, end, weight))
                continue
            changed = True
            sym = self.index.db.execute(
                "SELECT s.start, s.end FROM symbols s JOIN files f ON f.id = s.file_id WHERE f.path=? AND s.qname=?"
                " ORDER BY s.depth LIMIT 1", (path, qname)).fetchone() if h and qname else None
            if not h or (qname and not sym):
                self.db.execute("DELETE FROM evidence WHERE qid=? AND path=? AND qname=?", (qid, path, qname))
                continue
            if sym:
                start, end = sym
            else:
                weight *= 0.5  # file-level evidence for an edited file
            self.db.execute("UPDATE evidence SET start=?, end=?, weight=? WHERE qid=? AND path=? AND qname=?",
                            (start, end, weight, qid, path, qname))
            hashes[path] = h
            out.append((path, qname, start, end, weight))
        if changed:
            self.db.execute("UPDATE questions SET hashes=? WHERE id=?", (json.dumps(hashes), qid))
            self.db.execute("DELETE FROM questions WHERE id=? AND NOT EXISTS (SELECT 1 FROM evidence WHERE qid=?)",
                            (qid, qid))
            self.db.commit()
            self._rows = None
        return out

    # ---- notes ----------------------------------------------------------
    def add_note(self, note: str, paths: list[str] | None = None) -> int:
        cur = self.db.execute("INSERT INTO notes(text, toks, paths, ts) VALUES(?,?,?,?)",
                              (note.strip(), json.dumps(sorted(terms(note + " " + " ".join(paths or [])))),
                               json.dumps(list(paths or [])), time.time()))
        self.db.commit()
        return cur.lastrowid

    def notes(self, query: str, idf: dict[str, float], top_paths: list[str] = (), limit: int = 2,
              min_sim: float = 0.15) -> list[tuple[float, str, list[str]]]:
        """Notes relevant to `query`; a note tied to one of `top_paths` gets a bonus."""
        rows = [(text, set(json.loads(toks)), json.loads(paths)) for text, toks, paths
                in self.db.execute("SELECT text, toks, paths FROM notes")]
        q = terms(query)
        if not rows or not q:
            return []
        w = self._weigher(idf, [r[1] for r in rows])
        top = set(top_paths)
        out = []
        for text, toks, paths in rows:
            s = self._sim(q, toks, w)
            if s and any(p in top or any(t.startswith(p.rstrip("/") + "/") for t in top) for p in paths):
                s += 0.3
            if s >= min_sim:
                out.append((s, text, paths))
        out.sort(key=lambda x: -x[0])
        return out[:limit]

    def note_line(self, query: str, idf: dict[str, float], top_paths: list[str]) -> str | None:
        hit = self.notes(query, idf, top_paths, limit=1, min_sim=NOTE_SIM_ASK)
        return "note: " + clip(" ".join(hit[0][1].split()), 115) if hit else None

    def recall_text(self, query: str, idf: dict[str, float]) -> str:
        lines = []
        for _, text, paths in self.notes(query, idf):
            lines.append("note: " + clip(" ".join(text.split()), 200) + (f" [{', '.join(paths)}]" if paths else ""))
        seen = set()
        for sim, (qid, text, _, ts, hashes) in self.similar(query, idf)[:3]:
            locs = sorted(self._evidence(qid, hashes), key=lambda r: -r[4])
            locs = [f"{p}::{qn}" if qn else p for p, qn, *_ in locs if (p, qn) not in seen][:3]
            seen.update(locs)
            if locs:
                lines.append(f"asked {ago(ts)}: \"{clip(' '.join(text.split()), 80)}\" -> " + ", ".join(locs))
        return "\n".join(lines) or "nothing remembered for that"

    # ---- facts: what a finished session confirmed (no LLM: parsed from its final answer) ----
    def capture(self, request: str, answer: str) -> int:
        """Store the file::function locations a session's final answer named, checked against the index."""
        if self.index is None:
            return 0
        tail = answer.rsplit("ANSWER:", 1)[-1]
        db, now, n, seen = self.db, time.time(), 0, set()
        request = core(request)
        toks = json.dumps(sorted(terms(request)))
        for raw_path, qname in LOC.findall(tail):
            path = raw_path.replace("\\", "/").lstrip("./")
            row = self.index.db.execute("SELECT id FROM files WHERE path=?", (path,)).fetchone()
            if not row or (path, qname) in seen:
                continue
            seen.add((path, qname))
            sym = None
            if qname:
                bare = qname.replace("::", ".").split(".")[-1]
                sym = self.index.db.execute(
                    "SELECT qname, start, end, sig FROM symbols WHERE file_id=? AND (qname=? OR name=?)"
                    " ORDER BY qname=? DESC LIMIT 1", (row[0], qname.replace("::", "."), bare,
                                                       qname.replace("::", "."))).fetchone()
            q, s, e, sig = sym if sym else (qname, 0, 0, "")
            note = _explanation(answer, path, q)
            vec = embed([f"{request}\n{note}"])
            db.execute("INSERT INTO facts(ts, request, toks, path, qname, start, end, sig, note, vec)"
                       " VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (now, request, toks, path, q, s, e, sig, note, vec[0].tobytes() if vec is not None else None))
            n += 1
            if n >= 8:
                break
        db.commit()
        return n

    def fact_block(self, query: str, idf: dict[str, float], top_paths: list[str] = (), limit: int = FACT_LIMIT) -> str:
        """Locations confirmed for related earlier requests, as a short block; empty when nothing is related.

        Related = similar wording, or the remembered file sits in the same folder as one of the files the
        fresh ranking puts on top for this request (follow-ups in one area rarely share their words)."""
        query = core(query)
        q = terms(query)
        rows = self.db.execute("SELECT ts, request, toks, path, qname, start, end, sig, note, vec FROM facts").fetchall()
        if not q or not rows:
            return ""
        docs = [set(json.loads(r[2])) | terms(r[3].rsplit(".", 1)[0].replace("/", " ")) | terms(r[4] or "")
                for r in rows]
        w = self._weigher(idf, docs)
        qv = embed([query])
        if qv is not None:
            import numpy as np  # present whenever embeddings are (optional `embed` extra)
        dirs = {p.rsplit("/", 1)[0] for p in top_paths[:TOP_DIRS]}
        scored = []
        for d, r in zip(docs, rows):
            lex = self._sim(q, d, w)
            sem = float(np.frombuffer(r[9], dtype=np.float32) @ qv[0]) if qv is not None and r[9] else 0.0
            near = r[3].rsplit("/", 1)[0] in dirs
            if lex >= FACT_SIM or sem >= EMB_SIM or near:
                scored.append((max(lex, sem) + (0.1 if near else 0.0), r))
        hits = sorted(scored, key=lambda x: -x[0])[:limit]
        if not hits:
            return ""
        lines = ["<lodemap-memory>", "Confirmed in earlier sessions for related requests:"]
        for s, (ts, request, _, path, qname, start, end, sig, note, _) in hits:
            loc = path + (f"::{qname}" if qname else "") + (f" L{start}-{end}" if start else "")
            lines.append(f"- {loc}: {clip(note, 160)}" if note else
                         f"- {loc}  (for: \"{clip(' '.join(request.split()), 70)}\", {ago(ts)})")
        lines.append("</lodemap-memory>")
        return "\n".join(lines) + "\n\n"

    # ---- housekeeping ---------------------------------------------------
    def _prune(self) -> None:
        cut = time.time() - MAX_AGE
        db = self.db
        old = db.execute("SELECT id FROM questions WHERE ts<? OR id NOT IN"
                         " (SELECT id FROM questions ORDER BY ts DESC LIMIT ?)", (cut, MAX_QUESTIONS)).fetchall()
        if old:
            db.executemany("DELETE FROM evidence WHERE qid=?", old)
            db.executemany("DELETE FROM questions WHERE id=?", old)
            db.commit()

    def clear(self, what: str = "all") -> None:
        if what in ("all", "map"):
            self.db.executescript("DELETE FROM evidence; DELETE FROM questions; DELETE FROM facts;")
        if what in ("all", "notes"):
            self.db.execute("DELETE FROM notes")
        self.db.commit()
        self._rows = None

    def listing(self) -> str:
        out = [f"memory: {self.path}"]
        for qid, text, ts in self.db.execute("SELECT id, text, ts FROM questions ORDER BY ts DESC"):
            ev = self.db.execute("SELECT path, qname, weight FROM evidence WHERE qid=? ORDER BY weight DESC", (qid,))
            locs = ", ".join(f"{p}{'::' + q if q else ''} ({w:.1f})" for p, q, w in ev)
            out.append(f"Q{qid} {ago(ts)}: {clip(' '.join(text.split()), 90)}\n    {locs}")
        for nid, text, paths, ts in self.db.execute("SELECT id, text, paths, ts FROM notes ORDER BY ts DESC"):
            p = json.loads(paths)
            out.append(f"N{nid} {ago(ts)}: {text}" + (f" [{', '.join(p)}]" if p else ""))
        return "\n".join(out) if len(out) > 1 else out[0] + "\n(empty)"


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="lodemap memory")
    ap.add_argument("--root", default=os.getcwd())
    ap.add_argument("cmd", choices=("list", "clear", "capture", "facts"))
    ap.add_argument("what", nargs="*", help="clear: all|map|notes; capture: REQUEST_FILE ANSWER_FILE; facts: QUERY_FILE")
    a = ap.parse_args(argv)
    if a.cmd in ("capture", "facts"):
        import sys
        from .engine import Engine
        eng = Engine(a.root, refresh_interval=0)
        idf = eng.asker().ai.fidf
        m = Memory(a.root, eng.index)
        read = lambda f: Path(f).read_text(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
        if a.cmd == "capture":
            print(m.capture(read(a.what[0]), read(a.what[1])))
        else:
            query = core(read(a.what[0]))
            top = [l.path for l in eng.asker().rank(query, limit=5)]
            print(m.fact_block(query, idf, top), end="")
        return
    a.what = (a.what or ["all"])[0]
    if not db_path(a.root, create=True).exists():
        print(f"no memory at {db_path(a.root)}")
        return
    m = Memory(a.root)
    if a.cmd == "list":
        import sys
        sys.stdout.reconfigure(encoding="utf-8")
        print(m.listing())
    else:
        m.clear(a.what)
        print(f"cleared {a.what} in {m.path}")


if __name__ == "__main__":
    main()
