import shutil
from pathlib import Path

import pytest

from lodemap.engine import Engine
from lodemap.index import lang_for
from lodemap.render import Item, est_tokens, pack

FIXTURE = Path(__file__).parent / "fixtures" / "sample"


@pytest.fixture()
def repo(tmp_path):
    dst = tmp_path / "sample"
    shutil.copytree(FIXTURE, dst)
    return dst


@pytest.fixture()
def eng(repo):
    return Engine(str(repo), refresh_interval=0)


def test_header_sniffing():
    assert lang_for("a.h", b"namespace x { class A {}; }") == "cpp"
    assert lang_for("a.h", b"struct buf { int len; };") == "c"


def test_index_symbols_and_qnames(eng):
    eng.index.refresh()
    q = {r[0] for r in eng.index.db.execute("SELECT qname FROM symbols")}
    assert {"TokenStore", "TokenStore.issue", "make_token", "login", "handle_login"} <= q
    assert "ApiClient" in q and "request" in q


def test_find_ranks_exact_name_first_with_line(eng):
    out = eng.find("make_token")
    lines = out.splitlines()
    assert lines[0] == "pkg/auth.py"  # file of the best hit comes first
    assert "  L18-19 def make_token(user)" in lines
    assert "by: TokenStore.issue" in out


def test_find_natural_language(eng):
    out = eng.find("where is logout handled")
    assert "handle_logout" in out.split("\n", 3)[1] + out


def test_refs_have_enclosing_symbol_and_code(eng):
    out = eng.refs("revoke")
    assert "pkg/api.py" in out
    assert "L10 handle_logout: store.revoke(token)" in out


def test_refs_depth2_lists_callers_of_callers(eng):
    out = eng.refs("make_token", depth=2)
    assert "TokenStore.issue <- login" in out


def test_show_symbol_and_dedupe(eng, repo):
    out = eng.show("TokenStore.issue")
    assert out.startswith("pkg/auth.py L9-12")
    assert "make_token(user)" in out
    again = eng.show("TokenStore.issue")
    assert "unchanged since shown earlier" in again
    assert "make_token" in eng.show("TokenStore.issue", fresh=True)
    # Editing the file invalidates the dedupe entry.
    f = repo / "pkg" / "auth.py"
    f.write_text(f.read_text().replace("return token", "return token  # issued"))
    assert "issued" in eng.show("pkg/auth.py:9-12")


def test_show_collapses_large_class(eng):
    out = eng.show("TokenStore", budget=25)
    assert "… L9-12" in out or "truncated" in out


def test_outline_file_and_dir(eng):
    out = eng.outline("pkg/auth.py")
    assert "L5-15 class TokenStore" in out and "  L9-12 def issue(self, user)" in out
    d = eng.outline(".")
    assert "auth.py: TokenStore, make_token, login" in d


def test_index_is_fresh_after_edit_and_delete(eng, repo):
    eng.find("login")
    (repo / "pkg" / "new_mod.py").write_text("def brand_new_helper():\n    pass\n")
    assert "brand_new_helper" in eng.find("brand_new_helper")
    (repo / "pkg" / "new_mod.py").unlink()
    assert "no symbols match" in eng.find("brand_new_helper")


def test_pack_respects_budget():
    items = [Item(f"f{i % 3}.py", i, "x" * 60) for i in range(200)]
    out = pack(items, 300)
    body = out.rsplit("\n", 1)[0]
    assert est_tokens(body) <= 300 + 5
    assert out.splitlines()[-1].startswith("+") and "page=2" in out
    assert "page=3" in pack(items, 300, page=2)


def test_ask_returns_ranked_locations_with_code(eng):
    out = eng.ask("When a user logs out the token must be revoked from the store")
    lines = out.splitlines()
    assert lines[0].startswith("Most likely locations")
    assert any("pkg/api.py::handle_logout" in l or "pkg/auth.py::TokenStore.revoke" in l for l in lines[1:4])
    assert any(l.strip().startswith(("9:", "10:", "14:", "15:")) for l in lines)  # numbered code excerpt


def test_refs_falls_back_to_text_matches_for_variables(eng):
    out = eng.refs("TOKEN_TTL")
    assert "text matches for TOKEN_TTL" in out and "pkg/auth.py" in out and "L2" in out


def test_ask_groups_same_named_copies_and_dedupes_excerpts(tmp_path):
    import shutil
    from lodemap.engine import Engine
    repo = tmp_path / "mono"
    for sdk in ("kotlin", "flutter"):
        d = repo / sdk / "transport"
        d.mkdir(parents=True)
        (d / "transport.py").write_text("def cancel_stream(req):\n    return 'cancelled stream ' + req\n")
    (repo / "core.py").write_text("def unrelated():\n    return 1\n")
    eng = Engine(str(repo), refresh_interval=0)
    out = eng.ask("map stream cancellation to a cancelled error")
    assert "transport.py" in out.splitlines()[1]
    assert sum("transport/transport.py" in l for l in out.splitlines()) >= 2  # both copies visible
    again = eng.ask("map stream cancellation to a cancelled error")
    assert "(code shown in an earlier ask)" in again


def test_text_search_finds_literals_with_enclosing_symbol(eng):
    out = eng.text("hash(user)")
    assert "pkg/auth.py" in out and "make_token" in out and "L19" in out
    assert "no text matches" in eng.text("definitely-not-in-repo-xyz")
