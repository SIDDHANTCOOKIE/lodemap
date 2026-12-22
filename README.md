# Lodemap

**Your AI coding agent finds the right code in fewer turns, and spends less getting there.**

![Same task, Graphify vs Lodemap: 238k tokens in 7 turns vs 189k in 6 turns](docs/media/race.svg)

Lodemap is a local code-context engine for AI coding agents: Claude Code, Cursor, Codex, Gemini CLI and 11 more. It indexes your repo on your machine. When the agent asks *"where is X handled?"*, Lodemap runs the whole search loop locally (keywords, symbols, callers and callees, ranking) and returns ranked `file::function` locations with the relevant code lines, in **one tool call** instead of a chain of grep → read → grep turns.

> **Measured in 640 real Claude Code sessions on code the model hasn't memorized** (80 tasks, 2 runs, 95% confidence intervals):
> - **vs plain Claude Code: 7% cheaper** (2–12%) and **15% fewer turns** (8–22%), with accuracy not measurably different.
> - **vs Graphify: 24% fewer tokens** (17–32%) and 12% fewer turns. The dollar cost is not measurably different across both repos: lower on one, about equal on the other.
>
> Lodemap ran with Grep, Glob and Read still available, the way you would run it. These sessions used an earlier build of the tool; the current release has not been re-measured yet.
>
> [Full benchmark report, including where Lodemap loses →](benchmarks/README.md)

![Cost per task: Graphify vs plain Claude Code vs Lodemap on two repos](docs/media/chart.svg)

| Repo (40 held-out tasks × 2 runs) | Graphify | Plain Claude Code | **Lodemap** |
|---|---|---|---|
| runanywhere-sdks (C++/Kotlin/Swift/Dart/TS): cost / tokens / right file first | 7.7¢ / 129k / 78% | 8.7¢ / 115k / 79% | **8.1¢ / 108k / 80%** |
| astral-sh/uv (Rust, post-cutoff fixes): cost / tokens / right file first | 5.6¢ / 105k / 80% | 4.7¢ / 74k / 85% | **4.3¢ / 69k / 81%** |

Cost is the mean per session at API list prices, as Claude Code reports it.

## Install

```sh
uv tool install git+https://github.com/SIDDHANTCOOKIE/lodemap   # or: pipx install git+https://github.com/SIDDHANTCOOKIE/lodemap
cd your-repo
lodemap install                 # detects your agents, asks, then configures them (project scope, safe merge, .bak backups)
lodemap doctor                  # checks that everything works
```

- **Install it as a tool** (`uv tool install` or `pipx install`) so `lodemap` is on your PATH. The project config then contains only `lodemap serve`, with no paths from your machine, and is safe to commit. Installed any other way, the config names your Python and folder, and `lodemap install` warns you not to commit it.
- **The one download:** `lodemap install` fetches the tree-sitter grammars for the supported languages and stops with an error if it can't. That is the only network request lodemap makes; your code never leaves your machine.

- **Specific agents:** run `lodemap install claude`, or `cursor`, `vscode`, `codex`, `gemini`, `windsurf`, `opencode`, `zed`, `cline`, `roo`, `kiro`, `copilot`, `kilo`, `droid` or `jetbrains`. Add `--global` for user-level config, `--all` to set up every detected agent without being asked, or `--dry-run` to see the diff first.
- **What it's like to use:** 100% local. No API key, no LLM indexing pass, no telemetry. It indexes about 2,000 files in roughly 30 seconds and keeps itself fresh as you edit.
- **Where it keeps its files:** in your user data folder (`%LOCALAPPDATA%\lodemap`, `~/Library/Application Support/lodemap` or `~/.local/share/lodemap`; override with `LODEMAP_HOME`). Nothing is written into your repo, and nothing but source code is read from it. `lodemap uninstall --purge` deletes what was stored for a repo, and `lodemap prune` clears entries for folders that no longer exist.

## What your agent gets

| Tool | What it returns |
|---|---|
| `ask` | The question in plain words → ranked `file::function Lx-y` with focused code excerpts and sibling functions; same-named copies across packages are grouped |
| `find` | Ranked symbols with signatures, plus callers (`by:`) and callees (`calls:`) |
| `show` | A symbol's or a range's source; big classes fold to member signatures; code already shown isn't repeated |
| `refs` | Call sites with the enclosing function; `depth=2` adds callers of those callers, for impact analysis |
| `outline` | Every signature in a file, or a directory's files with their top-level names |
| `map` | The repo's architecture in under 1k tokens: layout, entry points, hub symbols, cross-area dependencies |
| `remember` / `recall` | Local project notes and past answers. Experimental and off by default: set `LODEMAP_MEMORY=1` to turn it on |

- **Visual map:** `lodemap graph` writes an offline interactive `graph.html` of your repo.
- **From the terminal:** `lodemap ask "…"` works too.

## Why it costs less
- **What a session costs:** about 29k fixed tokens to start, then about 16–18k more for every extra turn, because the whole context is re-read each time.
- **Where the savings come from:** the cost is driven by **how many turns** the agent takes, not by how big each tool's output is.
- **What Lodemap does about it:** it returns exact locations and code in one call, so the agent rarely needs to re-read files to find anything. It also has a brake on long sessions.

## Languages
- **Full support:** Python, JavaScript/TypeScript/TSX, Go, Rust, Java, C, C++, Objective-C, Kotlin, Swift, Dart, Ruby, PHP, C# and Scala, via tree-sitter.
- **C/C++ headers:** export macros and out-of-line `Class::method` definitions are handled.

## Benchmark: rerun it yourself
Everything is in [`bench/`](bench/):
- task generators from real commit history;
- a headless Claude Code runner that records exact API token usage;
- official integrations for each rival (Graphify, Mem0 OSS, Supermemory self-hosted);
- a scorer, a paired bootstrap for the confidence intervals (`bench/bootstrap.py`) and raw results.

See [benchmarks/README.md](benchmarks/README.md).

## License
MIT
