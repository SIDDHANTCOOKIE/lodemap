"""State lives in the per-user data dir: the repo is never written to and nothing but source is read from it."""
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from lodemap import memory as mem
from lodemap import state
from lodemap.cli import main as cli
from lodemap.engine import Engine

FIXTURE = Path(__file__).parent / "fixtures" / "sample"
Q = "where is the token created"
LEDGER_Q = "where are ledger entries reconciled"
git_missing = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.com",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)


@pytest.fixture()
def repo(tmp_path):
    dst = tmp_path / "work" / "sample"
    shutil.copytree(FIXTURE, dst)
    return dst


@pytest.fixture()
def git_repo(repo):
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    return repo


def listing(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.stat().st_mtime_ns for p in root.rglob("*") if ".git" not in p.parts}


def close(eng: Engine) -> None:
    eng.index.db.close()
    if eng.memory:
        eng.memory.db.close()


def test_nothing_is_written_into_the_repo(repo, lodemap_home):
    before = listing(repo)
    eng = Engine(str(repo), refresh_interval=0)
    assert "auth.py" in eng.ask(Q)
    eng.show("TokenStore.issue")
    eng.remember("tokens are issued in TokenStore.issue")
    assert listing(repo) == before
    assert (state.index_dir(repo) / "index.db").exists() and mem.db_path(repo).exists()
    assert lodemap_home in state.index_dir(repo).parents and lodemap_home in mem.db_path(repo).parents


def test_state_planted_in_the_repo_is_ignored(repo):
    for name in state.LEGACY_DIRS:
        (repo / name).mkdir()
        (repo / name / "index.db").write_bytes(b"not a database")
        (repo / name / "bodies.json").write_text('{"version": 3, "files": {"pkg/auth.py": ["h", {}, []]}}')
    assert "auth.py" in Engine(str(repo), refresh_interval=0).ask(Q)
    assert (repo / ".lodemap" / "index.db").read_bytes() == b"not a database"


def test_two_folders_with_the_same_name_do_not_share_state(tmp_path):
    a, b = tmp_path / "one" / "sample", tmp_path / "two" / "sample"
    assert state.index_dir(a) != state.index_dir(b) and state.memory_dir(a) != state.memory_dir(b)


@git_missing
def test_worktrees_share_memory_but_not_the_index(git_repo, tmp_path):
    wt = tmp_path / "wt"
    git(git_repo, "worktree", "add", "-q", str(wt), "-b", "side")
    assert state.memory_dir(wt) == state.memory_dir(git_repo)
    assert state.index_dir(wt) != state.index_dir(git_repo)
    assert state.memory_dir(git_repo / "pkg") != state.memory_dir(git_repo)  # paths differ under a sub-folder root
    Engine(str(git_repo), refresh_interval=0).remember("tokens are issued in TokenStore.issue")
    assert "TokenStore.issue" in Engine(str(wt), refresh_interval=0).recall("where are tokens issued")


def old_memory(repo: Path, folder: str = ".lodemap") -> Path:
    (repo / folder).mkdir(exist_ok=True)
    p = repo / folder / "memory.db"
    db = sqlite3.connect(p)
    db.executescript(mem.SCHEMA)
    db.execute("INSERT INTO notes(text, toks, paths, ts) VALUES('old note about billing', 'old note billing', '[]', 1)")
    db.commit()
    db.close()
    return p


@git_missing
@pytest.mark.parametrize("folder", state.LEGACY_DIRS)
def test_untracked_memory_from_an_older_version_is_migrated_once(git_repo, folder):
    old = old_memory(git_repo, folder)
    m = mem.Memory(git_repo)
    assert m.db.execute("SELECT text FROM notes").fetchall() == [("old note about billing",)]
    m.db.execute("DELETE FROM notes")
    m.db.commit()
    m.db.close()
    assert old.exists()  # left alone: the repo may be read-only
    again = mem.Memory(git_repo)
    assert again.db.execute("SELECT COUNT(*) FROM notes").fetchone() == (0,)  # not copied a second time


@git_missing
def test_memory_committed_to_a_repo_is_not_migrated(git_repo):
    old_memory(git_repo)
    git(git_repo, "add", "-f", ".lodemap/memory.db")
    git(git_repo, "commit", "-qm", "ship a memory file")
    assert mem.Memory(git_repo).db.execute("SELECT COUNT(*) FROM notes").fetchone() == (0,)


def test_memory_in_a_folder_that_is_not_a_git_repo_is_not_migrated(repo):
    old_memory(repo)
    assert mem.Memory(repo).db.execute("SELECT COUNT(*) FROM notes").fetchone() == (0,)


def test_two_servers_on_one_repo_stay_consistent(repo):
    a, b = Engine(str(repo), refresh_interval=0), Engine(str(repo), refresh_interval=0)
    assert "auth.py" in a.ask(Q) and "auth.py" in b.ask(Q)
    (repo / "pkg" / "ledger.py").write_text(
        'def reconcile_ledger_entries(batch):\n    """Match bank ledger entries against invoices."""\n'
        '    return [entry for entry in batch if entry.matched]\n', encoding="utf-8")
    assert "ledger.py" in a.ask(LEDGER_Q)  # a indexes the new file
    assert "ledger.py" in b.ask(LEDGER_Q)  # b finds nothing left to parse and still sees it
    assert b.index.generation == a.index.generation
    assert "reconcile_ledger_entries" in b.find("reconcile_ledger_entries")
    (repo / "pkg" / "ledger.py").unlink()
    assert "ledger.py" not in b.ask(LEDGER_Q)
    assert "ledger.py" not in a.ask(LEDGER_Q)


def test_purge_removes_this_repos_state_and_old_folders(repo, capsys):
    other = repo.parent / "other"
    shutil.copytree(FIXTURE, other)
    for r in (repo, other):
        eng = Engine(str(r), refresh_interval=0)
        eng.remember("a note")
        close(eng)
    (repo / ".quarry").mkdir()
    assert len(state.purge(repo, dry_run=True)) == 3 and state.index_dir(repo, create=False).exists()
    with pytest.raises(SystemExit):
        cli(["uninstall", "claude", "--root", str(repo), "--purge"])
    assert "deleted" in capsys.readouterr().out
    assert not state.index_dir(repo, create=False).exists() and not state.memory_dir(repo, create=False).exists()
    assert not (repo / ".quarry").exists() and (repo / "pkg" / "auth.py").exists()
    assert state.index_dir(other, create=False).exists() and mem.db_path(other).exists()


def test_prune_removes_only_state_for_folders_that_are_gone(repo, capsys):
    gone = repo.parent / "gone"
    shutil.copytree(FIXTURE, gone)
    for r in (repo, gone):
        eng = Engine(str(r), refresh_interval=0)
        eng.remember("a note")
        close(eng)
    kept, lost = state.index_dir(repo), state.index_dir(gone)
    shutil.rmtree(gone)
    assert set(state.prune(dry_run=True)) == {lost, state.memory_dir(gone, create=False)} and lost.exists()
    cli(["prune"])
    assert "2 stale entries" in capsys.readouterr().out
    assert not lost.exists() and kept.exists() and mem.db_path(repo).exists()


def test_home_follows_the_platform_when_not_overridden(monkeypatch, tmp_path):
    monkeypatch.delenv("LODEMAP_HOME")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert state.home().name == "lodemap"
    if os.name == "nt":
        assert state.home() == tmp_path / "local" / "lodemap"
