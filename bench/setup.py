"""One-command setup of the benchmark on a fresh machine (Windows, macOS or Linux).

  python bench/setup.py            # venv + codectx, Graphify venv, every benchmark checkout
  python bench/setup.py --mem0     # also the Mem0 OSS venv (needed for the memory benchmark)
  python bench/setup.py --freeze   # (maintainers) rewrite bench/checkouts.json from bench/repos

Checkouts come from public GitHub repos at the exact commits recorded in bench/checkouts.json,
so both collaborators benchmark identical code. Safe to re-run: existing pieces are skipped.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
REPOS = Path(os.environ.get("LODEMAP_BENCH_REPOS") or HERE / "repos")
MANIFEST = HERE / "checkouts.json"
GRAPHIFY_VERSION = "0.9.93"
MEM0_PKGS = ["mem0ai[nlp]==2.2.1", "fastembed"]
BIN = "Scripts" if os.name == "nt" else "bin"


def sh(*cmd: str, cwd: Path | None = None, check: bool = True) -> str:
    print("+", " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=cwd, check=check, capture_output=True, text=True).stdout.strip()


def venv(path: Path, packages: list[str]) -> Path:
    py = path / BIN / ("python.exe" if os.name == "nt" else "python")
    if not py.exists():
        sh(sys.executable, "-m", "venv", str(path))
    sh(str(py), "-m", "pip", "install", "-q", "--upgrade", "pip")
    sh(str(py), "-m", "pip", "install", "-q", *packages)
    return py


def freeze() -> None:
    """Record url + commit of every checkout under bench/repos (run on the machine that made them)."""
    out = {}
    used = {json.loads(l)["repo"] for f in (HERE / "tasks").glob("*.jsonl")
            for l in f.read_text(encoding="utf-8").splitlines() if l.strip()}
    for d in sorted(p for p in REPOS.iterdir() if p.is_dir() and p.name in used):
        try:
            commit = sh("git", "-C", str(d), "rev-parse", "HEAD")
            url = sh("git", "-C", str(d), "config", "--get", "remote.origin.url", check=False)
            if not url.startswith("http"):  # worktree of a local mirror or clone: ask the common git dir
                common = Path(sh("git", "-C", str(d), "rev-parse", "--git-common-dir"))
                common = common if common.is_absolute() else (d / common).resolve()
                url = sh("git", "--git-dir", str(common), "config", "--get", "remote.origin.url", check=False)
            shallow = sh("git", "-C", str(d), "rev-parse", "--is-shallow-repository") == "true"
            out[d.name] = {"url": url, "commit": commit, "shallow": shallow}
        except subprocess.CalledProcessError as e:
            print(f"skip {d.name}: {e}", file=sys.stderr)
    MANIFEST.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {len(out)} checkouts to {MANIFEST}")


def checkouts() -> None:
    spec = json.loads(MANIFEST.read_text(encoding="utf-8"))
    mirrors = REPOS / "_mirrors"
    mirrors.mkdir(parents=True, exist_ok=True)
    for name, c in spec.items():
        dest = REPOS / name
        if dest.exists():
            continue
        if not c["url"].startswith("http"):
            print(f"skip {name}: no public url recorded", file=sys.stderr)
            continue
        mirror = mirrors / c["url"].rstrip("/").removesuffix(".git").split("github.com/")[-1].replace("/", "__")
        if not mirror.exists():
            sh("git", "clone", "--bare", "--filter=blob:none", c["url"], str(mirror))
        if sh("git", "--git-dir", str(mirror), "cat-file", "-t", c["commit"], check=False) != "commit":
            sh("git", "--git-dir", str(mirror), "fetch", "-q", "origin", c["commit"])
        sh("git", "--git-dir", str(mirror), "worktree", "add", "--detach", str(dest), c["commit"])
    print(f"{len(spec)} checkouts ready under {REPOS}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--freeze", action="store_true")
    ap.add_argument("--mem0", action="store_true")
    ap.add_argument("--no-checkouts", action="store_true")
    a = ap.parse_args()
    if a.freeze:
        return freeze()
    if sys.version_info < (3, 11):
        raise SystemExit("Python 3.11+ is required")
    sh("git", "--version")
    sh("claude", "--version")
    venv(ROOT / ".venv", ["-e", f"{ROOT}[dev,embed]"])
    venv(HERE / ".venv-graphify", [f"graphifyy=={GRAPHIFY_VERSION}"])
    if a.mem0:
        py = venv(HERE / ".venv-mem0", MEM0_PKGS)
        sh(str(py), "-m", "spacy", "download", "en_core_web_sm", check=False)
    if not a.no_checkouts:
        checkouts()
    py = ROOT / ".venv" / BIN / ("python.exe" if os.name == "nt" else "python")
    print(sh(str(py), "-m", "pytest", "-q", cwd=ROOT, check=False).splitlines()[-1])
    print("setup done. Next: python bench/run.py --help")


if __name__ == "__main__":
    main()
