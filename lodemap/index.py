"""Repository index: tree-sitter tags queries -> SQLite (symbols + name references).

The index is refreshed incrementally on every query (stat walk, re-parse only
changed files), so answers are never served from a stale graph.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import tree_sitter as ts
import tree_sitter_language_pack as tslp

from . import state

SKIP_DIRS = {
    ".git", ".hg", ".svn", ".lodemap", ".quarry", "node_modules", ".venv", "venv", "env",
    "__pycache__", "dist", "build", "target", "out", ".next", ".tox", ".mypy_cache",
    ".pytest_cache", "vendor", "third_party", "site-packages", ".idea", ".vscode",
}
EXT_LANG = {
    ".py": "python", ".pyi": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "tsx",
    ".go": "go", ".rs": "rust", ".java": "java",
    ".c": "c", ".h": None,  # .h is sniffed
    ".m": "objc", ".mm": "objc",
    ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".hpp": "cpp", ".hh": "cpp", ".hxx": "cpp",
    ".rb": "ruby", ".php": "php", ".cs": "csharp",
    ".kt": "kotlin", ".kts": "kotlin", ".swift": "swift", ".dart": "dart", ".scala": "scala",
}
CPP_MARKERS = (b"class ", b"namespace ", b"template<", b"template <", b"public:",
               b"private:", b"std::", b"::", b"#include <iostream>")
OBJC_MARKERS = re.compile(rb"^[ \t]*(@interface|@implementation|@protocol|#import)\b", re.M)
MAX_FILE_BYTES = 1_000_000
INDEX_VERSION = "6"  # bump when extraction changes; forces a full rebuild

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY, path TEXT UNIQUE, lang TEXT,
  mtime INTEGER, size INTEGER, hash TEXT);
CREATE TABLE IF NOT EXISTS symbols(id INTEGER PRIMARY KEY, file_id INTEGER, name TEXT,
  qname TEXT, kind TEXT, start INTEGER, end INTEGER, sig TEXT, doc TEXT, parent_id INTEGER, depth INTEGER);
CREATE TABLE IF NOT EXISTS refs(file_id INTEGER, name TEXT, line INTEGER, kind TEXT, from_sym INTEGER);
CREATE INDEX IF NOT EXISTS sym_name ON symbols(name);
CREATE INDEX IF NOT EXISTS sym_file ON symbols(file_id);
CREATE INDEX IF NOT EXISTS ref_name ON refs(name);
CREATE INDEX IF NOT EXISTS ref_from ON refs(from_sym);
CREATE INDEX IF NOT EXISTS ref_file ON refs(file_id);
"""


def lang_for(path: str, head: bytes) -> str | None:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".h":
        if OBJC_MARKERS.search(head):
            return "objc"
        return "cpp" if any(m in head for m in CPP_MARKERS) else "c"
    return EXT_LANG.get(ext)


MAX_WALK_FILES = 100_000   # cap for folders that are not git repos
WALK_INTERVAL = 10.0       # seconds between tree walks in a server for such folders
IGNORE_FILES = {".gitignore", ".gitattributes", ".gitmodules"}


class GrammarUnavailable(Exception):
    """The tree-sitter grammar for a language could not be loaded (not downloaded yet and no network)."""


def grammars() -> list[str]:
    """Every grammar lodemap can need."""
    return sorted({l for l in EXT_LANG.values() if l} | {"c", "cpp", "objc"})


def missing_grammars() -> list[str]:
    have = set(tslp.downloaded_languages())
    return [l for l in grammars() if l not in have]


def fetch_grammars() -> list[str]:
    """Download the grammars that are not on this machine yet. Returns the ones still missing; raises
    the language pack's error if the download itself fails."""
    need = missing_grammars()
    if need:
        tslp.download(need)
        failed_grammars.clear()
        _queries.clear()
    return missing_grammars()


failed_grammars: dict[str, str] = {}  # language -> why it could not be loaded, for this process
_queries: dict[str, ts.Query | None] = {}
QUERY_DIR = Path(__file__).parent / "queries"
C_FAMILY = ("c", "cpp", "objc")


def _compile(language: ts.Language, src: str) -> ts.Query | None:
    if not src.strip():
        return None
    try:
        return ts.Query(language, src)
    except Exception:
        return None


def _query(lang: str) -> ts.Query | None:
    """Stock tags query plus lodemap/queries/<lang>.scm (patterns that fail to compile are dropped)."""
    if lang in failed_grammars:
        raise GrammarUnavailable(lang)
    if lang not in _queries:
        try:
            language = tslp.get_language(lang)
        except Exception as e:  # not downloaded and the download failed: remember, so each file does not retry
            failed_grammars[lang] = f"{type(e).__name__}: {e}"[:200]
            raise GrammarUnavailable(lang) from e
        stock = tslp.get_tags_query(lang) or ""
        src = stock
        if lang in ("typescript", "tsx"):
            # The TS tags query only adds TS-specific patterns on top of JavaScript's.
            src = (tslp.get_tags_query("javascript") or "") + "\n" + src
        extra_path = QUERY_DIR / f"{lang}.scm"
        extra = extra_path.read_text("utf-8") if extra_path.is_file() else ""
        q = _compile(language, src + "\n" + extra)
        if q is None and extra:
            ok = [b for b in re.split(r"\n\s*\n", extra) if _compile(language, b)]
            q = _compile(language, "\n".join([src, *ok]))
        _queries[lang] = q or _compile(language, stock)
    return _queries[lang]


@dataclass
class Sym:
    name: str
    kind: str
    start_byte: int
    end_byte: int
    start: int
    end: int
    sig: str
    doc: str = ""
    parent: int | None = None
    qname: str = ""
    depth: int = 0
    scope: str = ""  # C++ out-of-line qualifier: `A::B::f` -> "A.B"


_PY_SIG_END = re.compile(rb":\s*(#[^\n]*)?\n")


def _signature(src: bytes, node: ts.Node, lang: str) -> str:
    chunk = src[node.start_byte:min(node.end_byte, node.start_byte + 1200)]
    if lang == "python":
        m = _PY_SIG_END.search(chunk)
        if m:
            chunk = chunk[:m.start()]
        else:
            chunk = chunk.split(b"\n", 1)[0]
    elif lang in C_FAMILY and chunk[:1] in (b"#", b"@"):
        # Macros and ObjC @interface/@protocol: the first line only.
        chunk = chunk.split(b"\n", 1)[0].rstrip(b"\\ \t\r")
    else:
        cut = len(chunk)
        for tok in (b"{", b";", b"\n\n", b"=>"):
            i = chunk.find(tok)
            if 0 < i < cut:
                cut = i
        chunk = chunk[:cut]
    text = " ".join(chunk.decode("utf-8", "replace").split())
    return text[:160]


_PY_DOC = re.compile(rb"\A[^\n]*\n\s*[rRuUbB]{0,2}(\"\"\"|'''|\"|')(.*?)\1", re.S)
_COMMENT_LINE = re.compile(rb"^\s*(//+|/\*+|\*+/?|#+|--)\s?")


def _doc(src: bytes, node: ts.Node, lang: str, sig_len: int) -> str:
    """First docstring / leading comment text, used only for search (never printed)."""
    if lang == "python":
        body = src[node.start_byte:min(node.end_byte, node.start_byte + 2000)]
        m = _PY_SIG_END.search(body)
        m = _PY_DOC.match(body[m.start():]) if m else None
        raw = m.group(2) if m else b""
    else:
        before = src[max(0, node.start_byte - 1500):node.start_byte].split(b"\n")[:-1]
        lines = []
        for ln in reversed(before):
            if not _COMMENT_LINE.match(ln):
                break
            lines.append(_COMMENT_LINE.sub(b"", ln, count=1))
        raw = b" ".join(reversed(lines))
    return " ".join(raw.decode("utf-8", "replace").split())[:300]


_SPECIFIERS = {"class_specifier", "struct_specifier", "union_specifier", "enum_specifier"}
_API_MACRO = re.compile(rb"\b[A-Z][A-Z0-9_]*(?:API|EXPORT|EXTERN|CALL)\b(?=[ \t]+[A-Za-z_])")  # RAC_API, JNICALL
_BARE_MACRO = re.compile(rb"^[ \t]*[A-Z][A-Z0-9_]*[ \t]*(?=\r?$)", re.M)  # NS_ASSUME_NONNULL_BEGIN etc.
_NS_ENUM = re.compile(rb"\btypedef[ \t]+(?:NS|CF)_(?:ENUM|OPTIONS|CLOSED_ENUM|ERROR_ENUM)"
                      rb"[ \t]*\([^,()\n]*,[ \t]*(\w+)[ \t]*\)")
_TEMPLATE_ARGS = re.compile(r"<.*>")


def _text(src: bytes, node: ts.Node) -> str:
    return src[node.start_byte:node.end_byte].decode("utf-8", "replace")


def _c_source(src: bytes, lang: str) -> bytes:
    """Blank macros that derail C-family grammars (`RAC_API int f();`, ObjC annotations) and
    turn NS_ENUM typedefs into plain enums. Byte offsets are kept, so nodes index `src`."""
    def api(m: re.Match) -> bytes:
        bol = src.rfind(b"\n", 0, m.start()) + 1
        return m.group() if src[bol:m.start()].lstrip().startswith(b"#") else b" " * len(m.group())

    out = _API_MACRO.sub(api, src)
    if lang == "objc":
        out = _BARE_MACRO.sub(lambda m: b" " * len(m.group()), out)
        out = _NS_ENUM.sub(lambda m: b"enum".ljust(m.start(1) - m.start()) + m.group(1)
                           + b" " * (m.end() - m.end(1)), out)
    return out


def _c_noise(node: ts.Node, def_nodes: set[tuple[int, int]]) -> bool:
    """Local `std::string s(x);` (parses as a prototype), or the struct inside a captured
    `typedef struct tag {...} name_t;` (one symbol: name_t)."""
    p = node.parent
    if node.type in _SPECIFIERS:
        return p is not None and p.type == "type_definition" and (p.start_byte, p.end_byte) in def_nodes
    if node.type not in ("declaration", "function_declarator"):
        return False
    while p is not None:
        if p.type == "compound_statement":
            return True
        p = p.parent
    return False


def _qualified(src: bytes, node: ts.Node) -> tuple[str, str]:
    """C++ `a::B<T>::f` -> ("f", "a.B")."""
    if node.type == "nested_namespace_specifier":
        *scope, name = _text(src, node).split("::")
        return name.strip(), ".".join(s.strip() for s in scope)
    scope = []
    while node.type == "qualified_identifier":
        s, name = node.child_by_field_name("scope"), node.child_by_field_name("name")
        # Error recovery turns `MACRO_API ret_t f(...)` into a "qualified" `ret_t f`: no `::`.
        if s is not None and name is not None and b"::" in src[s.end_byte:name.start_byte]:
            scope.append(_TEMPLATE_ARGS.sub("", _text(src, s)))
        if name is None:
            break
        node = name
    return _text(src, node), ".".join(scope)


def parse_file(src: bytes, lang: str) -> tuple[list[Sym], list[tuple[str, int, str, int | None]]]:
    """Return (symbols, refs). refs are (name, line, kind, index-of-enclosing-symbol)."""
    q = _query(lang)
    if q is None:
        return [], []
    c_family = lang in C_FAMILY
    by_name = c_family or lang == "dart"  # one definition per @name node: the widest match wins
    tree = tslp.get_parser(lang).parse(_c_source(src, lang) if c_family else src)
    # C family: one definition per @name node (the widest match wins, ties go to the later
    # pattern). Elsewhere stock queries may tag an outer node, so the first match per node wins.
    defs: dict[tuple[int, int], tuple[int, int, str, ts.Node, ts.Node]] = {}
    raw_refs: list[tuple[str, int, str, int]] = []
    for pi, caps in ts.QueryCursor(q).matches(tree.root_node):
        names = caps.get("name")
        if not names:
            continue
        name_node = names[0]
        name = _text(src, name_node)
        if not name or len(name) > 200:
            continue
        for cap, nodes in caps.items():
            if cap.startswith("definition."):
                node = nodes[0]
                if node.type in _SPECIFIERS and node.child_by_field_name("body") is None:
                    break
                key = (name_node if by_name else node).byte_range
                cand = (node.end_byte - node.start_byte, pi, cap.split(".", 1)[1], name_node, node)
                if key not in defs or (by_name and cand[:2] > defs[key][:2]):
                    defs[key] = cand
                break
            if cap.startswith("reference."):
                raw_refs.append((name, name_node.start_point[0] + 1, cap.split(".", 1)[1],
                                 name_node.start_byte))
                break

    syms: list[Sym] = []
    seen_defs: set[tuple[int, int]] = set()
    def_nodes = {(d[4].start_byte, d[4].end_byte) for d in defs.values()}
    for key in sorted(defs):
        _, _, kind, name_node, node = defs[key]
        if (node.start_byte, node.end_byte) in seen_defs:
            continue
        if lang in C_FAMILY and _c_noise(node, def_nodes):
            continue
        seen_defs.add((node.start_byte, node.end_byte))
        name, scope = _qualified(src, name_node) if lang == "cpp" else (_text(src, name_node), "")
        if kind == "method" and name_node.type == "qualified_identifier" and not scope:
            kind = "function"
        sig = _signature(src, node, lang)
        last = node
        if lang == "dart" and node.next_named_sibling is not None and node.next_named_sibling.type == "function_body":
            last = node.next_named_sibling  # Dart keeps a method's body next to its signature, not inside it
        start = node.start_point[0] + 1
        end = max(start, last.end_point[0] + (1 if last.end_point[1] else 0))  # nodes ending in "\n"
        syms.append(Sym(name, kind, node.start_byte, last.end_byte, start, end, sig,
                        _doc(src, node, lang, len(sig)), scope=scope))

    # Nesting: parent = innermost enclosing definition.
    syms.sort(key=lambda s: (s.start_byte, -s.end_byte))
    stack: list[int] = []
    for i, s in enumerate(syms):
        while stack and syms[stack[-1]].end_byte < s.end_byte:
            stack.pop()
        s.parent = stack[-1] if stack else None
        s.depth = len(stack)
        outer = syms[s.parent].qname if s.parent is not None else ""
        s.qname = ".".join(p for p in (outer, s.scope, s.name) if p)
        stack.append(i)

    encl = _enclosing(syms, [r[3] for r in raw_refs])
    refs = [(name, line, kind, e) for (name, line, kind, _), e in zip(raw_refs, encl)]
    return syms, refs


def _enclosing(syms: list[Sym], positions: list[int]) -> list[int | None]:
    """Innermost non-constant definition containing each byte position (sweep, O(n log n))."""
    result: list[int | None] = [None] * len(positions)
    stack: list[int] = []
    si = 0
    for ri in sorted(range(len(positions)), key=positions.__getitem__):
        pos = positions[ri]
        while si < len(syms) and syms[si].start_byte <= pos:
            while stack and syms[stack[-1]].end_byte <= syms[si].start_byte:
                stack.pop()
            stack.append(si)
            si += 1
        while stack and syms[stack[-1]].end_byte <= pos:
            stack.pop()
        for j in reversed(stack):
            if syms[j].kind not in ("constant", "variable"):
                result[ri] = j
                break
    return result


def _git(root: Path, *args: str, timeout: float = 60) -> bytes | None:
    """stdout of a read-only git command, or None if it failed. GIT_OPTIONAL_LOCKS=0 keeps `git status`
    from taking the index lock, so it never collides with the user's own git commands."""
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=timeout,
                           env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def _wanted(rel: str) -> bool:
    return os.path.splitext(rel)[1].lower() in EXT_LANG and not (set(rel.split("/")[:-1]) & SKIP_DIRS)


def list_files(root: Path) -> list[str]:
    out = _git(root, "ls-files", "-co", "--exclude-standard", "-z")
    if out is not None:
        paths = [p for p in out.decode("utf-8", "replace").split("\0") if p]
    else:
        paths = []
        for dirpath, dirnames, filenames in os.walk(root):  # does not follow directory symlinks
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
            rel = os.path.relpath(dirpath, root)
            for f in filenames:
                paths.append(f if rel == "." else f"{rel}/{f}".replace(os.sep, "/"))
            if len(paths) > MAX_WALK_FILES:  # a folder this big that is not a git repo: index what we have
                break
    return [p for p in paths if _wanted(p)]


class Index:
    def __init__(self, root: str | os.PathLike):
        self.root = Path(root).resolve()
        self.state_dir = state.index_dir(self.root)  # per-user data dir: nothing is written into the repo
        self.db = sqlite3.connect(self.state_dir / "index.db", check_same_thread=False, timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")  # one server per agent session is normal: readers never block
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        row = self.db.execute("SELECT v FROM meta WHERE k='version'").fetchone()
        if not row or row[0] != INDEX_VERSION:
            self.db.executescript("DROP TABLE IF EXISTS refs; DROP TABLE IF EXISTS symbols;"
                                  " DROP TABLE IF EXISTS files; DELETE FROM meta WHERE k IN ('head', 'dirty');" + SCHEMA)
            self.db.execute("INSERT OR REPLACE INTO meta VALUES('version', ?)", (INDEX_VERSION,))
        # Files whose grammar could not be loaded last time (hash '') are tried again by this process.
        self.db.execute("UPDATE files SET mtime=0 WHERE hash=''")
        self.db.commit()
        self.generation = self._stored_generation()  # bumped whenever the index content changes, by any process
        self._last_refresh = 0.0
        self._walked = False  # the first refresh of a process always looks at every file
        prefix = _git(self.root, "rev-parse", "--show-prefix", timeout=20)
        self._prefix = None if prefix is None else prefix.decode("utf-8", "replace").strip()  # None: not a git repo

    def _stored_generation(self) -> int:
        row = self.db.execute("SELECT v FROM meta WHERE k='generation'").fetchone()
        return int(row[0]) if row else 0

    def _meta(self, k: str) -> str | None:
        row = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return row[0] if row else None

    def _git_state(self) -> tuple[str, set[str]] | None:
        """(HEAD, paths that differ from HEAD: modified, deleted and untracked), or None when git can't say."""
        if self._prefix is None:
            return None
        head = _git(self.root, "rev-parse", "--verify", "-q", "HEAD", timeout=20)
        out = _git(self.root, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all", "--", ".")
        if out is None:
            return None
        dirty = set()
        for entry in out.decode("utf-8", "replace").split("\0"):
            path = entry[3:]  # "XY path", relative to the top of the worktree
            if path.startswith(self._prefix):
                dirty.add(path[len(self._prefix):])
        return (head or b"").decode().strip(), dirty

    def refresh(self, min_interval: float = 0.0) -> dict:
        """Bring the index up to date. In a git repo, after the first pass only the files git reports as
        changed (now or at the previous refresh) are looked at; every file is looked at again when HEAD
        moves or an ignore file changes. Elsewhere the tree is walked, at most every WALK_INTERVAL s."""
        if min_interval and self._prefix is None:
            min_interval = max(min_interval, WALK_INTERVAL)
        now = time.monotonic()
        if self._last_refresh and now - self._last_refresh < min_interval:
            return {"skipped": True}
        self._last_refresh = now
        git = self._git_state()
        full = True
        if git is not None:
            head, dirty = git
            before = set(json.loads(self._meta("dirty") or "[]"))
            touched = dirty | before
            full = (not self._walked or head != self._meta("head")
                    or any(p.rsplit("/", 1)[-1] in IGNORE_FILES for p in touched))
        check = list_files(self.root) if full else sorted(p for p in touched if _wanted(p))
        cur = self.db.cursor()
        stats = self._sync(cur, check, full)
        if git is not None and (head != self._meta("head") or dirty != before):
            cur.execute("INSERT OR REPLACE INTO meta VALUES('head', ?)", (head,))
            cur.execute("INSERT OR REPLACE INTO meta VALUES('dirty', ?)", (json.dumps(sorted(dirty)),))
        if stats["parsed"] or stats["removed"]:
            cur.execute("INSERT OR REPLACE INTO meta VALUES('generation', ?)", (str(self._stored_generation() + 1),))
        self.db.commit()
        self._walked = True
        self.generation = self._stored_generation()  # also picks up changes another server process indexed
        return stats

    def _sync(self, cur: sqlite3.Cursor, check: list[str], full: bool) -> dict:
        if full:
            known = {p: (fid, m, s, h) for fid, p, m, s, h in
                     self.db.execute("SELECT id, path, mtime, size, hash FROM files")}
        else:
            known = {}
            for rel in check:
                row = self.db.execute("SELECT id, mtime, size, hash FROM files WHERE path=?", (rel,)).fetchone()
                if row:
                    known[rel] = row
        stats = {"files": len(check) if full else None, "checked": len(check), "parsed": 0, "removed": 0}
        present = set()
        for rel in check:
            full_path = self.root / rel
            try:
                st = os.lstat(full_path)
            except OSError:
                continue
            # Regular files only: a symlink could point outside the repo, and its target is not this repo's code.
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE_BYTES:
                continue
            present.add(rel)
            old = known.get(rel)
            if old and old[1] == st.st_mtime_ns and old[2] == st.st_size:
                continue
            try:
                src = full_path.read_bytes()
            except OSError:
                continue
            h = hashlib.blake2b(src, digest_size=12).hexdigest()
            if old and old[3] == h:
                cur.execute("UPDATE files SET mtime=?, size=? WHERE id=?", (st.st_mtime_ns, st.st_size, old[0]))
                continue
            lang = lang_for(rel, src[:262144])
            syms, refs = [], []
            if lang:
                try:
                    syms, refs = parse_file(src, lang)
                except GrammarUnavailable:
                    h = ""  # not really indexed: a later process tries again once the grammar is there
                except Exception:
                    pass
            if old:
                self._delete_file(cur, old[0])
            cur.execute("INSERT INTO files(path, lang, mtime, size, hash) VALUES(?,?,?,?,?)",
                        (rel, lang, st.st_mtime_ns, st.st_size, h))
            fid = cur.lastrowid
            ids: list[int] = []
            for s in syms:
                parent_id = ids[s.parent] if s.parent is not None else None
                cur.execute(
                    "INSERT INTO symbols(file_id, name, qname, kind, start, end, sig, doc, parent_id, depth)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (fid, s.name, s.qname, s.kind, s.start, s.end, s.sig, s.doc, parent_id, s.depth))
                ids.append(cur.lastrowid)
            cur.executemany(
                "INSERT INTO refs(file_id, name, line, kind, from_sym) VALUES(?,?,?,?,?)",
                [(fid, n, ln, k, ids[e] if e is not None else None) for n, ln, k, e in refs])
            stats["parsed"] += 1
        gone = set(known) - present
        for rel in gone:
            self._delete_file(cur, known[rel][0])
        stats["removed"] = len(gone)
        if stats["files"] is None:
            stats["files"] = self.db.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        return stats

    @staticmethod
    def _delete_file(cur: sqlite3.Cursor, fid: int) -> None:
        cur.execute("DELETE FROM refs WHERE file_id=?", (fid,))
        cur.execute("DELETE FROM symbols WHERE file_id=?", (fid,))
        cur.execute("DELETE FROM files WHERE id=?", (fid,))

    def inside(self, rel: str) -> Path | None:
        """The real path of `rel` if it stays inside the repo root, else None ("..", absolute or drive
        paths, and symlinks that lead out of the repo are refused)."""
        try:
            p = (self.root / rel).resolve()
        except (OSError, ValueError):
            return None
        return p if p == self.root or self.root in p.parents else None

    def file_lines(self, rel: str) -> list[str]:
        p = self.inside(rel)
        if p is None:
            return []
        try:
            return p.read_text("utf-8", "replace").splitlines()
        except OSError:
            return []

    def file_hash(self, rel: str) -> str:
        row = self.db.execute("SELECT hash FROM files WHERE path=?", (rel,)).fetchone()
        return row[0] if row else ""
