"""A repo is untrusted input: nothing in it may run code or let a tool read outside it."""
import os
import pickle
import shutil
from pathlib import Path

import pytest

from lodemap import state
from lodemap.engine import Engine

FIXTURE = Path(__file__).parent / "fixtures" / "sample"


@pytest.fixture()
def repo(tmp_path):
    dst = tmp_path / "work" / "sample"
    shutil.copytree(FIXTURE, dst)
    return dst


class Boom:
    """Unpickling this creates the marker file."""

    def __init__(self, marker):
        self.marker = marker

    def __reduce__(self):
        return (Path.touch, (Path(self.marker),))


def test_pickle_cache_shipped_with_a_repo_is_never_loaded(repo, tmp_path):
    marker = tmp_path / "pwned"
    for d in (repo / ".lodemap", repo / ".quarry", state.index_dir(repo)):  # in the repo and in our own data dir
        d.mkdir(exist_ok=True)
        (d / "bodies.pkl").write_bytes(pickle.dumps((3, Boom(str(marker)))))
    eng = Engine(str(repo), refresh_interval=0)
    assert "auth.py" in eng.ask("where is the token created")
    assert not marker.exists()


@pytest.mark.parametrize("junk", ["not json", '{"a.py": 1}', "[]", '[{"t": "x"}, [[1]]]', '[{}, [[1, 2, "q", {"t": "x"}, 3]]]'])
def test_corrupt_or_hostile_cache_rows_are_rebuilt(repo, junk):
    first = Engine(str(repo), refresh_interval=0)
    answer = first.ask("where is the token created")
    first.index.db.execute("UPDATE bodies SET data=?", (junk,))
    first.index.db.commit()
    first.index.db.close()
    eng = Engine(str(repo), refresh_interval=0)
    assert eng.ask("where is the token created") == answer


def test_cache_round_trip_gives_the_same_answer(repo):
    a = Engine(str(repo), refresh_interval=0)
    first = a.ask("where is the token created")
    assert a.index.db.execute("SELECT COUNT(*) FROM bodies").fetchone()[0] > 3
    assert not (state.index_dir(repo) / "bodies.json").exists()
    assert Engine(str(repo), refresh_interval=0).ask("where is the token created") == first


def test_show_and_outline_refuse_paths_outside_the_repo(repo, tmp_path):
    secret = tmp_path / "work" / "secret.txt"
    secret.write_text("TOP-SECRET-VALUE\n", encoding="utf-8")
    eng = Engine(str(repo), refresh_interval=0)
    for target in ("../secret.txt", "../secret.txt:1-1", "pkg/../../secret.txt", str(secret), str(secret) + ":1",
                   str(secret).replace("\\", "/")):
        assert "TOP-SECRET-VALUE" not in eng.show(target), target
        assert "TOP-SECRET-VALUE" not in eng.outline(target), target
    assert eng.index.file_lines("../secret.txt") == []
    assert eng.index.inside("pkg/auth.py") is not None


def test_symlink_out_of_the_repo_is_not_read(repo, tmp_path):
    secret = tmp_path / "work" / "secret.py"
    secret.write_text("SECRET = 'TOP-SECRET-VALUE'\n", encoding="utf-8")
    try:
        os.symlink(secret, repo / "pkg" / "link.py")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    eng = Engine(str(repo), refresh_interval=0)
    assert "TOP-SECRET-VALUE" not in eng.show("pkg/link.py")
