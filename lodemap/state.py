"""Where lodemap keeps its files: a per-user data directory, never the repository.

A repository is untrusted input (anyone can clone one), so nothing is loaded from it but source
code, and nothing is written into it. Layout:

  <home>/index/<name>-<hash>/    index.db, bodies.json   one per indexed folder (each worktree has its own)
  <home>/memory/<name>-<hash>/   memory.db               one per repository (worktrees share it)

<home> is $LODEMAP_HOME, else %LOCALAPPDATA%\\lodemap, ~/Library/Application Support/lodemap or
$XDG_DATA_HOME/lodemap. Each entry holds an `origin` file naming the folder it belongs to, so
entries for folders that no longer exist can be pruned.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

LEGACY_DIRS = (".lodemap", ".quarry")  # state folders older versions created inside the repo


def home() -> Path:
    if d := os.environ.get("LODEMAP_HOME"):
        return Path(d)
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "lodemap"


def _entry(kind: str, key: Path, suffix: str = "") -> Path:
    ident = os.path.normcase(str(key)) + suffix
    digest = hashlib.blake2b(ident.encode("utf-8", "surrogatepass"), digest_size=8).hexdigest()
    name = "".join(c if c.isalnum() or c in "-_." else "_" for c in key.name)[:40] or "root"
    return home() / kind / f"{name}-{digest}"


def _make(d: Path, origin: Path) -> Path:
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    mark = d / "origin"
    if not mark.exists():
        mark.write_text(str(origin), encoding="utf-8")
    return d


def index_dir(root: str | os.PathLike, create: bool = True) -> Path:
    root = Path(root).resolve()
    d = _entry("index", root)
    return _make(d, root) if create else d


def git_common_dir(root: Path) -> tuple[Path, str] | None:
    """(the repository's shared .git directory, root's path inside its worktree), found by reading
    files only. Linked worktrees of one repository resolve to the same directory."""
    root = Path(root).resolve()
    for top in (root, *root.parents):
        dot = top / ".git"
        try:
            if dot.is_dir():
                common = dot
            elif dot.is_file():
                text = dot.read_text("utf-8", "replace").strip()
                if not text.startswith("gitdir:"):
                    return None
                gitdir = (top / text[7:].strip()).resolve()
                cd = gitdir / "commondir"
                common = (gitdir / cd.read_text("utf-8", "replace").strip()).resolve() if cd.is_file() else gitdir
            else:
                continue
        except OSError:
            return None
        return common.resolve(), root.relative_to(top).as_posix()
    return None


def memory_dir(root: str | os.PathLike, create: bool = True) -> Path:
    root = Path(root).resolve()
    found = git_common_dir(root)
    if found:
        common, sub = found
        origin = common.parent if common.name == ".git" else common
        d = _entry("memory", origin, "" if sub == "." else "|" + sub)
    else:
        origin = root
        d = _entry("memory", root)
    return _make(d, origin) if create else d


def _tracked(root: Path, rel: str) -> bool:
    """True unless git says `rel` is not a tracked file. A tracked file came with the repository."""
    try:
        r = subprocess.run(["git", "-C", str(root), "ls-files", "--error-unmatch", "--", rel],
                           capture_output=True, timeout=20, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    except (OSError, subprocess.SubprocessError):
        return True
    return r.returncode == 0


def migrate_memory(root: str | os.PathLike, dest: Path) -> bool:
    """Copy a memory.db that an older version left inside the repo to `dest`, once.

    Only a file git does not track is taken: that one was written on this machine. A tracked one, or
    one in a folder that is not a git repository, may have come with the code and is ignored. The old
    file is left where it is (the repo may be read-only); `uninstall --purge` removes it.
    """
    root = Path(root).resolve()
    if dest.exists() or git_common_dir(root) is None:
        return False
    for name in LEGACY_DIRS:
        old = root / name / "memory.db"
        if not old.is_file() or _tracked(root, f"{name}/memory.db"):
            continue
        tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
        try:
            src = sqlite3.connect(old.as_uri() + "?mode=ro", uri=True)
            dst = sqlite3.connect(tmp)
            try:
                src.backup(dst)
            finally:
                src.close()
                dst.close()
            os.replace(tmp, dest)
            return True
        except (sqlite3.Error, OSError):
            try:
                tmp.unlink()
            except OSError:
                pass
    return False


def purge(root: str | os.PathLike, dry_run: bool = False) -> list[Path]:
    """Delete everything lodemap stored for `root`: its index, its memory and old in-repo state folders."""
    root = Path(root).resolve()
    targets = [index_dir(root, create=False), memory_dir(root, create=False)]
    targets += [root / name for name in LEGACY_DIRS]
    done = []
    for d in targets:
        if d.is_dir() and not d.is_symlink():
            if not dry_run:
                shutil.rmtree(d, ignore_errors=True)
            done.append(d)
    return done


def prune(dry_run: bool = False) -> list[Path]:
    """Delete entries whose folder no longer exists (deleted repos, removed worktrees, temp checkouts)."""
    done = []
    for kind in ("index", "memory"):
        base = home() / kind
        if not base.is_dir():
            continue
        for d in sorted(base.iterdir()):
            try:
                origin = Path((d / "origin").read_text(encoding="utf-8").strip())
            except OSError:
                continue  # not ours to judge
            if not origin.exists():
                if not dry_run:
                    shutil.rmtree(d, ignore_errors=True)
                done.append(d)
    return done
