"""Long sessions, refresh from git status, grammars that are not there, and configs that work on any machine."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lodemap import engine as engine_mod
from lodemap import index as index_mod
from lodemap import install as ins
from lodemap import server
from lodemap.engine import Engine

FIXTURE = Path(__file__).parent / "fixtures" / "sample"
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
NEW = 'def reconcile_ledger_entries(batch):\n    """Match bank ledger entries against invoices."""\n    return batch\n'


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


# ---- session state ----------------------------------------------------------

class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_brake_starts_over_after_a_pause(repo):
    eng, clock = Engine(str(repo), refresh_interval=0), Clock()
    brake = server.Brake(eng, idle=120, clock=clock)
    for _ in range(server.LOOKUP_NUDGE):
        clock.t += 5
        assert brake("x") == "x"
    clock.t += 5
    assert brake("x").startswith(f"[lookup {server.LOOKUP_NUDGE + 1}:")
    for _ in range(server.LOOKUP_STOP):
        clock.t += 5
        out = brake("x")
    assert "stop searching" in out
    eng.show("TokenStore.issue")
    clock.t += 121  # the agent went quiet: a new request
    assert brake("x") == "x" and brake.calls == 1
    assert "make_token" in eng.show("TokenStore.issue")  # shown again, not "unchanged since shown"


def test_already_shown_notice_expires_and_never_repeats_twice(repo, monkeypatch):
    eng = Engine(str(repo), refresh_interval=0)
    assert "make_token" in eng.show("TokenStore.issue")
    assert "unchanged since shown earlier" in eng.show("TokenStore.issue")
    assert "make_token" in eng.show("TokenStore.issue")  # asked again: the agent really needs it
    assert "unchanged since shown earlier" in eng.show("TokenStore.issue")
    eng.show("TokenStore.issue")
    now = engine_mod.time.monotonic()
    monkeypatch.setattr(engine_mod.time, "monotonic", lambda: now + engine_mod.SHOWN_TTL + 1)
    assert "make_token" in eng.show("TokenStore.issue")  # long ago: context may have been compacted


# ---- refresh ----------------------------------------------------------------

def paths(index) -> set:
    return {p for (p,) in index.db.execute("SELECT path FROM files")}


def names(index) -> set:
    return {n for (n,) in index.db.execute("SELECT name FROM symbols")}


@needs_git
def test_refresh_follows_git_status_instead_of_walking(git_repo, monkeypatch):
    idx = index_mod.Index(git_repo)
    assert idx.refresh()["parsed"] > 3
    walks = []
    real = index_mod.list_files
    monkeypatch.setattr(index_mod, "list_files", lambda root: walks.append(1) or real(root))
    assert idx.refresh() == {"files": len(paths(idx)), "checked": 0, "parsed": 0, "removed": 0}

    (git_repo / "pkg" / "ledger.py").write_text(NEW)                               # untracked
    auth = git_repo / "pkg" / "auth.py"
    original = auth.read_bytes()
    auth.write_bytes(original + b"\ndef revoke_everything():\n    return None\n")  # modified
    st = idx.refresh()
    assert st["checked"] == 2 and st["parsed"] == 2
    assert {"reconcile_ledger_entries", "revoke_everything"} <= names(idx)

    auth.write_bytes(original)                                                    # back to HEAD: clean again
    (git_repo / "pkg" / "ledger.py").unlink()
    st = idx.refresh()
    assert st["parsed"] == 1 and st["removed"] == 1
    assert not {"reconcile_ledger_entries", "revoke_everything"} & names(idx)
    assert idx.refresh()["checked"] == 0 and not walks                             # nothing dirty, nothing to look at

    (git_repo / "web" / "extra.js").write_text("function brandNewWidget() { return 1 }\n")
    git(git_repo, "add", "-A")
    git(git_repo, "rm", "-q", "pkg/api.py")
    git(git_repo, "commit", "-qm", "more")
    idx.refresh()                                                                  # HEAD moved: every file again
    assert walks and "brandNewWidget" in names(idx) and "pkg/api.py" not in paths(idx)


@needs_git
def test_refresh_when_the_root_is_a_subfolder_of_the_repo(git_repo):
    idx = index_mod.Index(git_repo / "pkg")
    idx.refresh()
    assert "auth.py" in paths(idx) and not any(p.startswith("pkg/") or p.startswith("web/") for p in paths(idx))
    (git_repo / "pkg" / "ledger.py").write_text(NEW)
    (git_repo / "web" / "other.js").write_text("function outsideTheRoot() {}\n")
    assert idx.refresh()["parsed"] == 1
    assert "ledger.py" in paths(idx) and "outsideTheRoot" not in names(idx)


@needs_git
def test_newly_ignored_files_leave_the_index(git_repo):
    idx = index_mod.Index(git_repo)
    (git_repo / "pkg" / "ledger.py").write_text(NEW)
    idx.refresh()
    assert "pkg/ledger.py" in paths(idx)
    (git_repo / ".gitignore").write_text("ledger.py\n")
    idx.refresh()
    assert "pkg/ledger.py" not in paths(idx)


def test_folder_without_git_is_walked_but_not_on_every_call(repo, monkeypatch):
    idx = index_mod.Index(repo)
    assert idx._prefix is None and idx.refresh(2.0)["parsed"] > 3
    (repo / "pkg" / "ledger.py").write_text(NEW)
    assert idx.refresh(2.0) == {"skipped": True}
    now = index_mod.time.monotonic()
    monkeypatch.setattr(index_mod.time, "monotonic", lambda: now + 3)
    assert idx.refresh(2.0) == {"skipped": True}  # a walk costs more than git status: wait WALK_INTERVAL
    monkeypatch.setattr(index_mod.time, "monotonic", lambda: now + index_mod.WALK_INTERVAL + 1)
    assert idx.refresh(2.0)["parsed"] == 1
    assert Engine(str(repo), refresh_interval=0).index.refresh()["parsed"] == 0  # explicit refresh: never throttled


@pytest.mark.parametrize("use_git", [False, pytest.param(True, marks=needs_git)])
def test_symlinks_are_not_followed_out_of_the_repo(repo, tmp_path, use_git):
    secret = tmp_path / "outside.py"
    secret.write_text("def stolen_secret_function():\n    return 'key'\n")
    try:
        os.symlink(secret, repo / "pkg" / "link.py")
    except (OSError, NotImplementedError):
        pytest.skip("cannot create symlinks here")
    if use_git:
        git(repo, "init", "-q")
        git(repo, "add", "-A")
    idx = index_mod.Index(repo)
    idx.refresh()
    assert "stolen_secret_function" not in names(idx) and "pkg/link.py" not in paths(idx)


# ---- grammars ---------------------------------------------------------------

def test_missing_grammar_is_reported_and_retried(repo, monkeypatch):
    real = index_mod.tslp.get_language

    def offline(lang):
        if lang == "typescript":
            raise OSError("no network")
        return real(lang)

    monkeypatch.setattr(index_mod.tslp, "get_language", offline)
    monkeypatch.setattr(index_mod, "_queries", {})
    monkeypatch.setattr(index_mod, "failed_grammars", {})
    eng = Engine(str(repo), refresh_interval=0)
    out = eng.ask("where is the token created")
    assert "auth.py" in out and "no grammar for typescript" in out and "lodemap doctor" in out
    js = [p for p in paths(eng.index) if p.endswith(".ts")]
    assert js and not eng.index.db.execute(
        "SELECT COUNT(*) FROM symbols s JOIN files f ON f.id=s.file_id WHERE f.path=?", (js[0],)).fetchone()[0]
    eng.index.db.close()

    monkeypatch.setattr(index_mod.tslp, "get_language", real)  # the grammar arrived (lodemap doctor)
    monkeypatch.setattr(index_mod, "failed_grammars", {})
    monkeypatch.setattr(index_mod, "_queries", {})
    eng = Engine(str(repo), refresh_interval=0)
    assert "no grammar" not in eng.ask("where is the token created")
    assert eng.index.db.execute(
        "SELECT COUNT(*) FROM symbols s JOIN files f ON f.id=s.file_id WHERE f.path=?", (js[0],)).fetchone()[0]


def test_install_and_doctor_fail_loudly_when_grammars_cannot_be_fetched(monkeypatch):
    monkeypatch.setattr(index_mod, "missing_grammars", lambda: ["kotlin", "swift"])

    def no_network(names):
        raise OSError("connection refused")

    monkeypatch.setattr(index_mod.tslp, "download", no_network)
    lines = []
    assert ins._grammars(lines.append) == 1
    text = "\n".join(lines)
    assert "connection refused" in text and "kotlin, swift" in text and "never leaves your machine" in text
    monkeypatch.setattr(index_mod, "missing_grammars", lambda: [])
    assert ins._grammars(lines.append) == 0


# ---- install ----------------------------------------------------------------

@pytest.fixture()
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "AppData" / "Roaming").mkdir(parents=True)
    for var, val in (("HOME", home), ("USERPROFILE", home), ("APPDATA", home / "AppData" / "Roaming"),
                     ("XDG_CONFIG_HOME", home / ".config")):
        monkeypatch.setenv(var, str(val))
    return home


def test_project_config_has_no_machine_paths_when_lodemap_is_on_path(repo, fake_home, monkeypatch):
    monkeypatch.setattr(ins.shutil, "which", lambda n: "/usr/bin/lodemap" if n == "lodemap" else None)
    lines = []
    ins.install("claude", repo, out=lines.append)
    text = (repo / ".mcp.json").read_text()
    assert json.loads(text)["mcpServers"]["lodemap"]["command"] == "lodemap"
    assert json.loads(text)["mcpServers"]["lodemap"]["args"] == ["serve"]
    assert str(repo) not in text and repo.name not in text and sys.executable not in text
    assert not any("warning" in line for line in lines)
    ins.install("cursor", repo, uvx="lodemap", out=lines.append)
    assert str(repo) not in (repo / ".cursor" / "mcp.json").read_text()


def test_fallback_config_warns_that_it_is_tied_to_this_machine(repo, fake_home, monkeypatch):
    monkeypatch.setattr(ins.shutil, "which", lambda n: None)
    lines = []
    ins.install("claude", repo, out=lines.append)
    assert json.loads((repo / ".mcp.json").read_text())["mcpServers"]["lodemap"]["command"] == sys.executable
    assert any("warning" in line and "Do not commit" in line for line in lines)


def test_server_refuses_to_index_the_home_folder(fake_home, monkeypatch):
    monkeypatch.delenv("LODEMAP_ROOT", raising=False)
    monkeypatch.chdir(fake_home)
    monkeypatch.setattr(server, "build", lambda root: pytest.fail(f"indexed {root}"))
    with pytest.raises(SystemExit) as e:
        server.main([])
    assert "not a project folder" in str(e.value)
