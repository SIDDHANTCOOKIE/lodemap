"""lodemap install / uninstall / doctor: register the MCP server with coding agents, safely.

Safety rules: project scope by default (user-level config only with --global); merge into
the existing file, never replacing other servers or settings; copy the file to <file>.bak
before changing it; write atomically; idempotent; uninstall removes only the lodemap entry;
--dry-run prints the diff and writes nothing. A file that can't be parsed (JSONC comments,
odd TOML) is left untouched and the entry is printed for manual paste.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import sys
import tomllib
from dataclasses import dataclass
from json.decoder import scanstring
from pathlib import Path
from typing import Callable

NAME = "lodemap"


class InstallError(Exception):
    pass


# --- locations (resolved at call time so tests can monkeypatch HOME/USERPROFILE/APPDATA) ---
def home() -> Path:
    return Path(os.path.expanduser("~"))


def appdata() -> Path:
    return Path(os.environ.get("APPDATA") or home() / "AppData" / "Roaming")


def xdg() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or home() / ".config")


def vscode_user() -> Path:
    if sys.platform == "win32":
        return appdata() / "Code" / "User"
    if sys.platform == "darwin":
        return home() / "Library" / "Application Support" / "Code" / "User"
    return xdg() / "Code" / "User"


def _env_path(var: str, default: Callable[[], Path]) -> Path:
    return Path(os.environ[var]) if os.environ.get(var) else default()


# --- entry shapes ---
def std(c: list[str]) -> dict:
    return {"command": c[0], "args": c[1:]}


def typed(t: str, **extra) -> Callable[[list[str]], dict]:
    return lambda c: {"type": t, **std(c), **extra}


def local_array(c: list[str]) -> dict:  # opencode / kilo
    return {"type": "local", "command": c, "enabled": True}


@dataclass(frozen=True)
class Agent:
    name: str
    label: str
    project: tuple[str, ...]          # candidate files relative to the repo; first existing wins
    glob: Callable[[], Path] | None   # user-level file
    key: str                          # servers container key
    entry: Callable[[list[str]], dict]
    markers: tuple[str, ...] = ()     # repo paths that suggest the agent is used
    exe: tuple[str, ...] = ()         # executables on PATH
    home_marker: Callable[[], Path] | None = None
    note: str = ""


AGENTS: dict[str, Agent] = {a.name: a for a in [
    Agent("claude", "Claude Code", (".mcp.json",), lambda: home() / ".claude.json", "mcpServers",
          typed("stdio", alwaysLoad=True), (".mcp.json", ".claude", "CLAUDE.md"), ("claude",),
          note="Claude Code asks once to approve project servers from .mcp.json."),
    Agent("cursor", "Cursor", (".cursor/mcp.json",), lambda: home() / ".cursor" / "mcp.json", "mcpServers",
          typed("stdio"), (".cursor",), ("cursor",)),
    Agent("vscode", "VS Code (GitHub Copilot Chat)", (".vscode/mcp.json",), lambda: vscode_user() / "mcp.json",
          "servers", typed("stdio"), (".vscode",), ("code",)),
    Agent("copilot", "GitHub Copilot CLI", (".github/mcp.json",),
          lambda: _env_path("COPILOT_HOME", lambda: home() / ".copilot") / "mcp-config.json", "mcpServers",
          typed("local", tools=["*"]), (), ("copilot",), note="Copilot CLI loads project servers once the folder is trusted."),
    Agent("codex", "OpenAI Codex", (".codex/config.toml",),
          lambda: _env_path("CODEX_HOME", lambda: home() / ".codex") / "config.toml", "mcp_servers",
          std, (".codex",), ("codex",), note="Codex reads .codex/config.toml only in trusted projects."),
    Agent("gemini", "Gemini CLI", (".gemini/settings.json",), lambda: home() / ".gemini" / "settings.json",
          "mcpServers", std, (".gemini", "GEMINI.md"), ("gemini",)),
    Agent("windsurf", "Windsurf", (), lambda: home() / ".codeium" / "windsurf" / "mcp_config.json", "mcpServers",
          std, (), ("windsurf",), lambda: home() / ".codeium" / "windsurf"),
    Agent("opencode", "OpenCode", ("opencode.json", "opencode.jsonc"), lambda: xdg() / "opencode" / "opencode.json",
          "mcp", local_array, ("opencode.json", "opencode.jsonc", ".opencode"), ("opencode",)),
    Agent("kilo", "Kilo Code", ("kilo.jsonc", ".kilo/kilo.jsonc"), lambda: xdg() / "kilo" / "kilo.jsonc",
          "mcp", local_array, ("kilo.jsonc", ".kilo"), ("kilo",)),
    Agent("cline", "Cline", (),
          lambda: _env_path("CLINE_MCP_SETTINGS_PATH",
                            lambda: home() / ".cline" / "data" / "settings" / "cline_mcp_settings.json"),
          "mcpServers", lambda c: {**std(c), "disabled": False}, (), ("cline",), lambda: home() / ".cline"),
    Agent("roo", "Roo Code", (".roo/mcp.json",),
          lambda: vscode_user() / "globalStorage" / "rooveterinaryinc.roo-cline" / "settings" / "mcp_settings.json",
          "mcpServers", std, (".roo",)),
    Agent("kiro", "Kiro", (".kiro/settings/mcp.json",), lambda: home() / ".kiro" / "settings" / "mcp.json",
          "mcpServers", std, (".kiro",), ("kiro",)),
    Agent("droid", "Factory Droid", (".factory/mcp.json",), lambda: home() / ".factory" / "mcp.json",
          "mcpServers", typed("stdio"), (".factory",), ("droid",)),
    Agent("zed", "Zed", (".zed/settings.json",),
          lambda: (appdata() / "Zed" if sys.platform == "win32" else xdg() / "zed") / "settings.json",
          "context_servers", std, (".zed",), ("zed",)),
]}
MANUAL = {"jetbrains": "JetBrains AI Assistant / Junie"}
NAMES = [*AGENTS, *MANUAL]


def portable() -> bool:
    """True when a `lodemap` command is on PATH, so a config can name it without a machine-specific path."""
    return shutil.which(NAME) is not None


def server_command(root: Path | None, uvx: str | None = None) -> list[str]:
    """The command an agent runs to start the server.

    Project configs are often committed, so they must not carry this machine's paths: with `lodemap` on
    PATH (or --uvx) the command is the same for everyone and the server indexes its working directory,
    which is the project the agent opened. Without it we fall back to this interpreter and the repo's
    absolute path, and `install` says so. Global configs (root=None) never name a repo.
    """
    if uvx:
        return ["uvx", "--from", uvx, NAME, "serve"]
    if root is not None and portable():
        return [NAME, "serve"]
    return [sys.executable, "-m", "lodemap.server", *([str(root)] if root else [])]


def config_path(agent: Agent, root: Path, glob: bool) -> Path | None:
    if glob:
        return agent.glob() if agent.glob else None
    if not agent.project:
        return None
    return next((root / p for p in agent.project if (root / p).exists()), root / agent.project[0])


# --- reading / editing ---
def _read(path: Path) -> tuple[str | None, bool]:
    """Text with \\n line endings (None if missing), and whether the file used CRLF."""
    if not path.exists():
        return None, False
    raw = path.read_bytes().decode("utf-8-sig")
    return raw.replace("\r\n", "\n"), "\r\n" in raw


def _json_load(text: str | None, path: Path) -> dict:
    if not (text or "").strip():
        return {}
    try:
        data = json.loads(_blank(text))
    except ValueError as e:
        raise InstallError(f"{path} is not valid JSON ({e.msg}); left untouched") from None
    if not isinstance(data, dict):
        raise InstallError(f"{path}: top level is not an object; left untouched")
    return data


def _servers(data: dict, key: str, path: Path) -> dict:
    s = data.get(key, {})
    if not isinstance(s, dict):
        raise InstallError(f"{path}: '{key}' is not a table/object; left untouched")
    return s


def _unit(text: str | None) -> str:
    m = re.search(r"\n([ \t]+)\S", text or "")
    return "  " if not m else ("\t" if m.group(1)[0] == "\t" else " " * len(m.group(1)))


def _blank(text: str) -> str:
    """JSONC -> JSON of the same length: comments and trailing commas become spaces, so
    offsets found in the result are valid in the original text (edits keep comments)."""
    out, i, n, comma = list(text), 0, len(text), None
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            i, comma = j + 1, None
            continue
        if text.startswith("//", i) or text.startswith("/*", i):
            line = text[i + 1] == "/"
            j = text.find("\n" if line else "*/", i + 2)
            j = n if j < 0 else j + (0 if line else 2)
            out[i:j] = [ch if ch == "\n" else " " for ch in text[i:j]]
            i = j
            continue
        if c == ",":
            comma = i
        elif c in "}]":
            if comma is not None:
                out[comma] = " "
            comma = None
        elif not c.isspace():
            comma = None
        i += 1
    return "".join(out)


_WS = re.compile(r"\s*")


def _members(s: str, i: int) -> tuple[list[tuple[str, int, int, int]], int]:
    """(name, key_start, value_start, value_end) for the object at s[i] == '{', and its '}' index."""
    if s[i] != "{":
        raise ValueError("not an object")
    dec, out = json.JSONDecoder(), []
    i = _WS.match(s, i + 1).end()
    while s[i] != "}":
        if s[i] != '"':
            raise ValueError("bad key")
        k0 = i
        name, i = scanstring(s, i + 1)
        i = _WS.match(s, i).end()
        if s[i] != ":":
            raise ValueError("expected ':'")
        v0 = _WS.match(s, i + 1).end()
        _, i = dec.raw_decode(s, v0)
        out.append((name, k0, v0, i))
        i = _WS.match(s, i).end()
        if s[i] == ",":
            i = _WS.match(s, i + 1).end()
        elif s[i] != "}":
            raise ValueError("expected ',' or '}'")
    return out, i


def _splice(text: str, key: str, entry: dict | None, unit: str) -> str:
    """Insert, replace or remove only our member; every other byte stays as it was."""
    s = _blank(text)

    def dump(v, depth):
        return json.dumps(v, indent=unit, ensure_ascii=False).replace("\n", "\n" + unit * depth)

    def insert(members, open_, close, member, depth):
        if members:
            end = members[-1][3]
            eol = s.find("\n", end)
            if eol > 0 and not s[end:eol].strip():  # go after the last line's trailing comment/comma
                comma = "" if text[end:eol].lstrip().startswith(",") else ","
                return text[:end] + comma + text[end:eol] + "\n" + unit * depth + member + text[eol:]
            return text[:end] + ",\n" + unit * depth + member + text[end:]
        return text[:open_] + "{\n" + unit * depth + member + "\n" + unit * (depth - 1) + "}" + text[close + 1:]

    top = _WS.match(s).end()
    members, close = _members(s, top)
    box = next((m for m in reversed(members) if m[0] == key), None)
    if box is None:
        return insert(members, top, close, json.dumps(key) + ": " + dump({NAME: entry}, 1), 1)
    inner, iclose = _members(s, box[2])
    i = max((n for n, m in enumerate(inner) if m[0] == NAME), default=None)
    if entry is not None:
        if i is not None:
            return text[:inner[i][2]] + dump(entry, 2) + text[inner[i][3]:]
        return insert(inner, box[2], iclose, json.dumps(NAME) + ": " + dump(entry, 2), 2)
    _, k0, _, b = inner[i]
    a = s.rfind("\n", 0, k0) + 1
    whole = not s[a:k0].strip()             # our member starts its line: remove the whole line
    a = a if whole else k0
    j = _WS.match(s, b).end()
    b = j + 1 if s[j] == "," else b          # our separating comma
    while b < len(s) and s[b] in " \t":
        b += 1
    b += 1 if whole and s[b:b + 1] == "\n" else 0
    cuts = [(a, b)]
    if i == len(inner) - 1 and i > 0:        # removed the last member: drop the comma before it
        c = s.find(",", inner[i - 1][3])
        cuts.insert(0, (c, c + 1))
    for x, y in reversed(cuts):
        text = text[:x] + text[y:]
    return text


def _json_edit(text: str | None, path: Path, key: str, entry: dict | None) -> str | None:
    data = _json_load(text, path)
    servers = _servers(data, key, path)
    if servers.get(NAME) == entry or (entry is None and NAME not in servers):
        return text
    rest = {k: v for k, v in servers.items() if k != NAME}
    want = {**data, key: rest if entry is None else {**servers, NAME: entry}}
    unit = _unit(text)
    if (text or "").strip():
        try:  # surgical edit, verified by re-parsing
            new = _splice(text, key, entry, unit)
            if json.loads(_blank(new)) == want:
                return new
        except (ValueError, IndexError):
            pass
        if _blank(text) != text:
            raise InstallError(f"{path}: couldn't edit it without dropping its comments; left untouched")
    return json.dumps(want, indent=unit, ensure_ascii=False) + "\n"


def _tv(v) -> str:  # minimal TOML value writer (JSON string escapes are valid TOML basic strings)
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v)
    if isinstance(v, list):
        return "[" + ", ".join(_tv(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{json.dumps(k)} = {_tv(x)}" for k, x in v.items()) + " }"
    raise TypeError(v)


_TABLE = re.compile(r"""^\s*\[\[?\s*[\w"'.\- ]+\]\]?\s*(#.*)?$""")


def _toml_block(key: str, entry: dict) -> str:
    return f"[{key}.{NAME}]\n" + "".join(f"{k} = {_tv(v)}\n" for k, v in entry.items())


def _toml_edit(text: str | None, path: Path, key: str, entry: dict | None) -> str | None:
    try:
        data = tomllib.loads(text or "")
    except tomllib.TOMLDecodeError as e:
        raise InstallError(f"{path} is not valid TOML ({e}); left untouched") from None
    cur = _servers(data, key, path).get(NAME)
    if cur == entry:
        return text
    new = text or ""
    if cur is not None:  # drop our [mcp_servers.lodemap] table and its subtables, nothing else
        ours = re.compile(rf"""^\s*\[\s*{re.escape(key)}\s*\.\s*("{NAME}"|'{NAME}'|{NAME})\s*(\.[^\]]*)?\]""")
        out, held, skip = [], [], False
        for line in new.splitlines(keepends=True):
            if _TABLE.match(line):
                if not ours.match(line):  # comments just above the next table stay
                    while held and not held[0].strip() and (not out or not out[-1].strip()):
                        held.pop(0)
                    out += held
                held, skip = [], bool(ours.match(line))
            if not skip:
                out.append(line)
            elif not line.strip() or line.lstrip().startswith("#"):
                held.append(line)
            else:
                held = []
        new = "".join(out)
    new = new.rstrip("\n")
    if entry is not None:
        new += ("\n\n" if new.strip() else "") + _toml_block(key, entry)
    new = new.rstrip("\n") + "\n" if new.strip() else ""
    try:  # verify: only our entry changed
        after = tomllib.loads(new)
    except tomllib.TOMLDecodeError:
        after = None

    def rest(d: dict) -> dict:
        d = dict(d)
        d[key] = {k: v for k, v in d.get(key, {}).items() if k != NAME}
        return d
    if after is None or rest(after) != rest(data) or after.get(key, {}).get(NAME) != entry:
        raise InstallError(f"{path}: couldn't edit the lodemap table safely (inline or dotted-key "
                           "definition?); left untouched")
    return new


def _snippet(agent: Agent, entry: dict, toml: bool) -> str:
    return _toml_block(agent.key, entry) if toml else json.dumps({agent.key: {NAME: entry}}, indent=2)


def _apply(path: Path, old: str | None, new: str | None, crlf: bool, dry: bool, out) -> bool:
    """Write new over old (with backup); returns True if anything changed."""
    if new == old or new is None:
        return False
    if dry:
        out("".join(difflib.unified_diff((old or "").splitlines(True), new.splitlines(True),
                                         f"a/{path}" if old is not None else "/dev/null", f"b/{path}")).rstrip())
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    if old is not None:
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    tmp = path.with_name(path.name + ".lodemap-tmp")
    tmp.write_bytes((new.replace("\n", "\r\n") if crlf else new).encode("utf-8"))
    os.replace(tmp, path)
    return True


def _edit(agent: Agent, path: Path, entry: dict | None, dry: bool, out) -> bool:
    path = path.resolve() if path.is_symlink() else path  # keep dotfile symlinks intact
    toml = path.suffix == ".toml"
    old, crlf = _read(path)
    try:
        new = (_toml_edit if toml else _json_edit)(old, path, agent.key, entry)
    except InstallError as e:
        if entry is not None:
            raise InstallError(f"{e}. Add this by hand:\n{_snippet(agent, entry, toml)}") from None
        raise
    return _apply(path, old, new, crlf, dry, out)


# --- public API ---
def _manual(name: str, root: Path, glob: bool, uvx: str | None, out) -> None:
    c = server_command(None if glob else root, uvx)
    out(f"{MANUAL[name]}: Settings | Tools | AI Assistant | Model Context Protocol (MCP) > Add, paste the JSON "
        f"below and pick the level (project or global). Junie: Settings | Tools | Junie | MCP Settings.\n"
        + json.dumps({"mcpServers": {NAME: std(c)}}, indent=2))


def install(name: str, root: Path, glob: bool = False, dry_run: bool = False, uvx: str | None = None,
            out=print) -> bool:
    if name in MANUAL:
        _manual(name, root, glob, uvx, out)
        return False
    agent = AGENTS[name]
    path = config_path(agent, root, glob)
    if path is None:
        scope = "--global" if glob else "project scope"
        hint = "; use --global for the user-level config" if not glob else ""
        raise InstallError(f"{agent.label} has no {scope} config{hint}")
    command = server_command(None if glob else root, uvx)
    entry = agent.entry(command)
    existed = path.exists()
    changed = _edit(agent, path, entry, dry_run, out)
    verb = ("would update" if dry_run else "updated") if changed else "already up to date:"
    out(f"{agent.label}: {verb} {path}" + (f" (backup: {path.name}.bak)" if changed and existed and not dry_run else ""))
    if changed and agent.note:
        out(f"  note: {agent.note}")
    if changed and not glob and command[0] == sys.executable:
        out(f"  warning: `{NAME}` is not on PATH, so {path.name} names this machine's Python and folder. Do not "
            f"commit it; to get a config that works for everyone, install with `uv tool install {NAME}` or "
            f"`pipx install {NAME}` and run `{NAME} install` again.")
    return changed


def uninstall(name: str, root: Path, glob: bool = False, dry_run: bool = False, out=print) -> bool:
    if name in MANUAL:
        out(f"{MANUAL[name]}: remove 'lodemap' in Settings | Tools | AI Assistant | Model Context Protocol (MCP).")
        return False
    agent = AGENTS[name]
    path = config_path(agent, root, glob)
    changed = path is not None and path.exists() and _edit(agent, path, None, dry_run, out)
    out(f"{agent.label}: " + (f"{'would remove' if dry_run else 'removed'} lodemap from {path}" if changed
                              else "lodemap not configured" + (f" in {path}" if path else "")))
    return changed


def detect(root: Path) -> dict[str, list[str]]:
    """Agents that look present: repo markers, executables on PATH, user config dirs."""
    found: dict[str, list[str]] = {}
    for a in AGENTS.values():
        why = [f"{m}{'/' if (root / m).is_dir() else ''} in repo" for m in a.markers if (root / m).exists()]
        why += [f"{e} on PATH" for e in a.exe if shutil.which(e)]
        if a.home_marker and a.home_marker().exists():
            why.append(f"{a.home_marker()} exists")
        if why:
            found[a.name] = why
    if (root / ".idea").is_dir():
        found["jetbrains"] = [".idea/ in repo"]
    return found


def configured(root: Path) -> list[tuple[str, str, Path]]:
    """(agent, scope, path) for every config file that has a lodemap entry. Read-only."""
    res = []
    for a in AGENTS.values():
        for scope, glob in (("project", False), ("global", True)):
            p = config_path(a, root, glob)
            if not p or not p.is_file():
                continue
            try:
                text, _ = _read(p)
                data = tomllib.loads(text or "") if p.suffix == ".toml" else _json_load(text, p)
                if NAME in _servers(data, a.key, p):
                    res.append((a.name, scope, p))
            except (InstallError, ValueError, OSError):
                continue
    return res


def _confirm(question: str) -> bool:
    if not sys.stdin or not sys.stdin.isatty():
        return False
    try:
        return input(question + " [Y/n] ").strip().lower() in ("", "y", "yes")
    except EOFError:
        return False


def run(cmd: str, name: str | None, root: Path, glob: bool = False, dry_run: bool = False,
        uvx: str | None = None, out=print, yes: bool = False) -> int:
    root = root.resolve()
    if cmd == "install" and not uvx and re.search(r"[\\/]uv[\\/]cache[\\/]", sys.executable):
        out(f"warning: {sys.executable} lives in uv's cache and may be cleaned up; "
            "prefer `uv tool install` or pass --uvx SPEC")
    if name:
        names = [name]
    elif cmd == "install":
        found = detect(root)
        if not found:
            out(f"No agents detected in {root} or on PATH. Pass one: {', '.join(NAMES)}")
            return 1
        out("Detected: " + "; ".join(f"{n} ({', '.join(w)})" for n, w in found.items()))
        names = list(found)
        # Detection is a guess (a folder, a program on PATH): only write configs the user agreed to.
        if not (yes or dry_run or _confirm(f"Set up lodemap for {', '.join(names)}?")):
            out(f"Nothing written. Name one (`{NAME} install {names[0]}`) or pass --all to set up every detected agent.")
            return 1
    else:
        names = list(dict.fromkeys(n for n, s, _ in configured(root) if s == ("global" if glob else "project")))
        if not names:
            out("lodemap is not configured for any agent in this scope.")
            return 0
    rc = 0
    for n in names:
        try:
            if cmd == "install":
                if not name and n in AGENTS and config_path(AGENTS[n], root, glob) is None:
                    out(f"{AGENTS[n].label}: user-level only; run `lodemap install {n} --global`")
                    continue
                install(n, root, glob, dry_run, uvx, out)
            else:
                uninstall(n, root, glob, dry_run, out)
        except (InstallError, OSError) as e:
            out(f"{n}: {e}")
            rc = 1
    if cmd == "install" and not dry_run:
        rc |= _grammars(out)
        out("Restart the agent (or reload its MCP servers) to pick up lodemap.")
    return rc


def _grammars(out) -> int:
    """Fetch the tree-sitter grammars now, where a failure is visible, instead of during the first search."""
    from . import index
    need = index.missing_grammars()
    if not need:
        return 0
    out(f"Downloading {len(need)} tree-sitter grammars ({', '.join(need)}). This is the only download lodemap "
        "makes; your code never leaves your machine.")
    try:
        left = index.fetch_grammars()
    except Exception as e:  # noqa: BLE001 - offline, proxy, disk
        out(f"ERROR: could not download grammars: {e}")
        left = index.missing_grammars()
    if left:
        out(f"ERROR: no grammar for {', '.join(left)}. Files in those languages will not be indexed until "
            f"`{NAME} doctor` succeeds with a network connection.")
        return 1
    return 0


def doctor(root: Path, out=print) -> int:
    ok = True

    def check(good: bool, label: str, detail: str = "") -> None:
        nonlocal ok
        ok &= good
        out(f"[{'ok' if good else 'FAIL'}] {label}" + (f": {detail}" if detail else ""))

    check(sys.version_info >= (3, 11), "python >= 3.11", f"{sys.version.split()[0]} at {sys.executable}")
    try:
        from . import index
        langs = sorted({l for l in index.EXT_LANG.values() if l})
        check(_grammars(out) == 0, "tree-sitter grammars downloaded", f"in {index.tslp.cache_dir()}")
        bad = [l for l in langs if index._query(l) is None]
        check(index._query("python") is not None, "tree-sitter grammars load",
              f"{len(langs) - len(bad)}/{len(langs)} with tags queries" + (f" (none for {', '.join(bad)})" if bad else ""))
    except Exception as e:  # noqa: BLE001 - report anything
        check(False, "tree-sitter grammars", repr(e))
    try:
        tools = _probe_server()
        check({"ask", "find", "outline", "show", "refs"} <= set(tools), "MCP server starts", ", ".join(tools))
    except Exception as e:  # noqa: BLE001
        check(False, "MCP server starts", repr(e))
    conf = configured(root.resolve())
    out("Configured agents: " + ("; ".join(f"{n} ({s}: {p})" for n, s, p in conf) if conf
                                 else "none (run `lodemap install`)"))
    return 0 if ok else 1


def _probe_server(timeout: float = 60) -> list[str]:
    import tempfile

    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def go(repo: str) -> list[str]:
        params = StdioServerParameters(command=sys.executable, args=["-m", "lodemap.server", repo],
                                       env=dict(os.environ))
        with anyio.fail_after(timeout):
            async with stdio_client(params) as (r, w):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    return sorted(t.name for t in (await s.list_tools()).tools)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:  # empty repo: no side effects on the user's tree
        return anyio.run(go, d)
