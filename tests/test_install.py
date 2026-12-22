import json
import sys
import tomllib
from pathlib import Path

import pytest

from lodemap import install as ins
from lodemap.cli import main


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    """Every test gets a fake home; nothing here may touch the real user's config."""
    home = tmp_path / "home"
    (home / "AppData" / "Roaming").mkdir(parents=True)
    for var, val in (("HOME", home), ("USERPROFILE", home), ("APPDATA", home / "AppData" / "Roaming"),
                     ("XDG_CONFIG_HOME", home / ".config")):
        monkeypatch.setenv(var, str(val))
    for var in ("CODEX_HOME", "COPILOT_HOME", "CLINE_MCP_SETTINGS_PATH"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(ins.shutil, "which", lambda name: None)
    assert ins.home() == home and ins.vscode_user().is_relative_to(home)
    (tmp_path / "repo").mkdir()
    return tmp_path


@pytest.fixture
def repo(sandbox):
    return sandbox / "repo"


def quiet(*a):
    pass


CURSOR = '{\n    "mcpServers": {\n        "other": {"command": "x", "args": []}\n    },\n    "keep": 1\n}\n'


def test_merge_keeps_other_servers_and_bytes(repo):
    p = repo / ".cursor" / "mcp.json"
    p.parent.mkdir()
    p.write_text(CURSOR)
    assert ins.install("cursor", repo, out=quiet)
    data = json.loads(p.read_text())
    assert data["keep"] == 1 and data["mcpServers"]["other"] == {"command": "x", "args": []}
    assert data["mcpServers"]["lodemap"] == {"type": "stdio", "command": sys.executable,
                                             "args": ["-m", "lodemap.server", str(repo)]}
    assert '"other": {"command": "x", "args": []},\n' in p.read_text()  # untouched formatting
    assert (repo / ".cursor" / "mcp.json.bak").read_text() == CURSOR


def test_idempotent_and_uninstall_restores_exactly(repo):
    p = repo / ".cursor" / "mcp.json"
    p.parent.mkdir()
    p.write_text(CURSOR)
    ins.install("cursor", repo, out=quiet)
    once = p.read_text()
    assert not ins.install("cursor", repo, out=quiet)
    assert p.read_text() == once
    assert ins.uninstall("cursor", repo, out=quiet)
    assert p.read_text() == CURSOR
    assert not ins.uninstall("cursor", repo, out=quiet)


def test_stale_entry_is_replaced_in_place(repo):
    p = repo / ".mcp.json"
    p.write_text('{"mcpServers": {"a": {}, "lodemap": {"command": "old"}, "b": {}}}')
    ins.install("claude", repo, out=quiet)
    servers = json.loads(p.read_text())["mcpServers"]
    assert list(servers) == ["a", "lodemap", "b"] and servers["lodemap"]["alwaysLoad"] is True


@pytest.mark.parametrize("servers", ['{"lodemap": {}, "a": 1}', '{"a": 1, "lodemap": {}, "b": 2}',
                                     '{"a": 1, "lodemap": {}}', '{"lodemap": {}}'])
def test_uninstall_removes_only_ours(repo, servers):
    p = repo / ".mcp.json"
    p.write_text('{"x": true, "mcpServers": %s}' % servers)
    ins.uninstall("claude", repo, out=quiet)
    data = json.loads(p.read_text())
    want = {k: v for k, v in json.loads(servers).items() if k != "lodemap"}
    assert data == {"x": True, "mcpServers": want}


def test_jsonc_comments_survive_round_trip(repo):
    p = repo / ".vscode" / "mcp.json"
    p.parent.mkdir()
    src = '// my servers\n{\n  "servers": {\n    /* keep */ "other": {"command": "x"}, // trailing\n  },\n}\n'
    p.write_text(src)
    ins.install("vscode", repo, out=quiet)
    text = p.read_text()
    assert "// my servers" in text and "/* keep */" in text and "// trailing" in text
    assert json.loads(ins._blank(text))["servers"]["lodemap"]["type"] == "stdio"
    ins.uninstall("vscode", repo, out=quiet)
    assert json.loads(ins._blank(p.read_text())) == json.loads(ins._blank(src))
    assert "// trailing" in p.read_text()


def test_unparseable_file_is_left_alone(repo):
    p = repo / ".mcp.json"
    p.write_text('{"mcpServers": {')
    with pytest.raises(ins.InstallError, match="by hand"):
        ins.install("claude", repo, out=quiet)
    assert p.read_text() == '{"mcpServers": {' and not (repo / ".mcp.json.bak").exists()


def test_dry_run_prints_diff_and_writes_nothing(repo):
    p = repo / ".cursor" / "mcp.json"
    p.parent.mkdir()
    p.write_text(CURSOR)
    lines = []
    assert ins.install("cursor", repo, dry_run=True, out=lines.append)
    diff = "\n".join(lines)
    assert diff.startswith("--- a/") and '+        "lodemap": {' in diff
    assert p.read_text() == CURSOR and not (repo / ".cursor" / "mcp.json.bak").exists()
    assert ins.install("gemini", repo, dry_run=True, out=quiet) and not (repo / ".gemini").exists()


def test_crlf_preserved(repo):
    p = repo / ".mcp.json"
    p.write_bytes(b'{\r\n  "mcpServers": {}\r\n}\r\n')
    ins.install("claude", repo, out=quiet)
    raw = p.read_bytes()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")


CODEX = '# my config\nmodel = "o3"\n\n[mcp_servers.other]\ncommand = "y"\nargs = ["1"]\n\n[profiles.x]\nmodel = "z"\n'


def test_codex_toml_merge_idempotent_uninstall(repo):
    p = repo / ".codex" / "config.toml"
    p.parent.mkdir()
    p.write_text(CODEX)
    ins.install("codex", repo, out=quiet)
    data = tomllib.loads(p.read_text())
    assert data["mcp_servers"]["lodemap"] == {"command": sys.executable, "args": ["-m", "lodemap.server", str(repo)]}
    assert data["mcp_servers"]["other"] == {"command": "y", "args": ["1"]} and data["profiles"]["x"]["model"] == "z"
    assert p.read_text().startswith(CODEX.rstrip("\n"))
    once = p.read_text()
    assert not ins.install("codex", repo, out=quiet) and p.read_text() == once
    ins.install("codex", repo, uvx="./lodemap", out=quiet)  # update replaces our table only
    data = tomllib.loads(p.read_text())
    assert data["mcp_servers"]["lodemap"]["command"] == "uvx" and p.read_text().count("[mcp_servers.lodemap]") == 1
    ins.uninstall("codex", repo, out=quiet)
    assert p.read_text() == CODEX


def test_codex_toml_removes_middle_table_keeps_neighbour_comments(repo):
    p = repo / ".codex" / "config.toml"
    p.parent.mkdir()
    p.write_text('[mcp_servers.lodemap]\ncommand = "old"\n\n[mcp_servers.lodemap.env]\nA = "1"\n\n'
                 '# profiles below\n[profiles.x]\nmodel = "z"\n')
    ins.uninstall("codex", repo, out=quiet)
    assert p.read_text() == '# profiles below\n[profiles.x]\nmodel = "z"\n'


def test_codex_global_and_unsafe_toml(repo, sandbox):
    ins.install("codex", repo, glob=True, out=quiet)
    p = sandbox / "home" / ".codex" / "config.toml"
    assert tomllib.loads(p.read_text())["mcp_servers"]["lodemap"]["args"] == ["-m", "lodemap.server"]
    p.write_text('[mcp_servers]\nlodemap.command = "z"\n')  # dotted keys: can't edit textually
    with pytest.raises(ins.InstallError):
        ins.install("codex", repo, glob=True, out=quiet)
    assert p.read_text() == '[mcp_servers]\nlodemap.command = "z"\n'


def test_project_scope_never_touches_home(repo, sandbox):
    before = sorted(p for p in (sandbox / "home").rglob("*"))
    for name in ("claude", "cursor", "vscode", "copilot", "codex", "gemini", "opencode", "kilo", "roo",
                 "kiro", "droid", "zed"):
        assert ins.install(name, repo, out=quiet), name
    assert sorted(p for p in (sandbox / "home").rglob("*")) == before
    assert json.loads((repo / "opencode.json").read_text())["mcp"]["lodemap"]["command"][1:3] == ["-m", "lodemap.server"]
    assert {n for n, s, _ in ins.configured(repo)} >= {"claude", "codex", "zed", "opencode"}


def test_global_only_agents_need_flag(repo, sandbox):
    with pytest.raises(ins.InstallError, match="--global"):
        ins.install("windsurf", repo, out=quiet)
    claude = sandbox / "home" / ".claude.json"
    claude.write_text('{"numStartups": 3, "projects": {"x": {"mcpServers": {}}}}')
    ins.install("windsurf", repo, glob=True, out=quiet)
    ins.install("claude", repo, glob=True, out=quiet)
    assert "lodemap" in json.loads((sandbox / "home/.codeium/windsurf/mcp_config.json").read_text())["mcpServers"]
    data = json.loads(claude.read_text())
    assert data["numStartups"] == 3 and data["projects"] == {"x": {"mcpServers": {}}}
    assert data["mcpServers"]["lodemap"]["alwaysLoad"] is True


def test_detection_and_auto_install(repo, monkeypatch):
    (repo / ".cursor").mkdir()
    (repo / ".idea").mkdir()
    monkeypatch.setattr(ins.shutil, "which", lambda n: f"/bin/{n}" if n in ("claude", "windsurf") else None)
    found = ins.detect(repo)
    assert set(found) == {"claude", "cursor", "windsurf", "jetbrains"}
    assert found["cursor"] == [".cursor/ in repo"] and found["claude"] == ["claude on PATH"]
    lines = []
    assert ins.run("install", None, repo, out=lines.append) == 1  # detection alone writes nothing
    assert not (repo / ".mcp.json").exists() and any("--all" in line for line in lines)
    assert ins.run("install", None, repo, out=lines.append, yes=True) == 0
    assert (repo / ".mcp.json").exists() and (repo / ".cursor" / "mcp.json").exists()
    assert any("--global" in line for line in lines)  # windsurf skipped, not written
    assert not (ins.home() / ".codeium").exists()
    assert ins.run("uninstall", None, repo, out=quiet) == 0
    assert ins.configured(repo) == []


def test_nothing_detected(repo):
    assert ins.run("install", None, repo, out=quiet) == 1


def test_cli(repo, capsys):
    with pytest.raises(SystemExit) as e:
        main(["install", "cursor", "--root", str(repo), "--dry-run"])
    assert e.value.code == 0 and "lodemap" in capsys.readouterr().out
    assert not (repo / ".cursor").exists()
    with pytest.raises(SystemExit) as e:
        main(["--root", str(repo), "install", "gemini"])
    assert e.value.code == 0 and (repo / ".gemini" / "settings.json").exists()
    with pytest.raises(SystemExit) as e:
        main(["--root", str(repo), "uninstall", "gemini"])
    assert e.value.code == 0 and "lodemap" not in (repo / ".gemini" / "settings.json").read_text()


def test_uvx_command():
    assert ins.server_command(Path("/r"), uvx="git+https://example.com/lodemap") == [
        "uvx", "--from", "git+https://example.com/lodemap", "lodemap", "serve"]
    assert ins.server_command(None)[-2:] == ["-m", "lodemap.server"]
