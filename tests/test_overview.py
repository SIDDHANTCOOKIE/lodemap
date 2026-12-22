import json
import re
import shutil
from pathlib import Path

import pytest

from lodemap.index import Index
from lodemap.overview import ReadOnlyIndex, area_map, assign_areas, build_graph, file_purpose, repo_map
from lodemap.render import est_tokens
from lodemap.viz import collapse, export_html

FIXTURE = Path(__file__).parent / "fixtures" / "sample"


@pytest.fixture()
def index(tmp_path):
    dst = tmp_path / "sample"
    shutil.copytree(FIXTURE, dst)
    ix = Index(dst)
    ix.refresh()
    return ix


def test_repo_map_under_budget_and_mentions_key_files(index):
    out = repo_map(index)
    assert est_tokens(out) <= 900
    assert out.startswith("sample: 5 files")
    for needle in ("pkg/", "web/", "native/", "pkg/auth.py", "Auth helpers."):
        assert needle in out
    assert "TokenStore class pkg/auth.py:5" in out  # hub with path:line
    small = repo_map(index, budget=60)
    assert est_tokens(small) <= 60 and small.startswith("sample:")


def test_repo_map_deterministic(index):
    assert repo_map(index) == repo_map(index)
    assert area_map(index, "pkg") == area_map(index, "pkg/")


def test_area_map_zooms_into_subdir(index):
    out = area_map(index, "pkg", budget=600)
    assert est_tokens(out) <= 600
    assert out.startswith("pkg: 2 files")
    assert "web/client.ts" not in out
    assert "no indexed files" in area_map(index, "nope")


def test_unique_name_resolution(index):
    g = build_graph(index)
    by_path = {p: f for f, p in g.paths.items()}
    api, auth = by_path["pkg/api.py"], by_path["pkg/auth.py"]
    assert g.edges[(api, auth)] >= 3  # TokenStore, login, revoke
    assert "make_token" in g.defs and "__init__" not in g.defs  # trivial names never resolve


def test_cross_area_deps(tmp_path):
    root = tmp_path / "r"
    (root / "core").mkdir(parents=True)
    (root / "app").mkdir()
    (root / "core" / "engine.py").write_text('"""Core engine."""\n\ndef compute_total(x):\n    return x\n')
    (root / "app" / "main.py").write_text("from core.engine import compute_total\n\n\n"
                                          "def main():\n    return compute_total(1)\n")
    ix = Index(root)
    ix.refresh()
    out = repo_map(ix)
    assert "app -> core 1" in out
    assert "main: app/main.py:4" in out
    assert "compute_total fn core/engine.py:3 <-1f" in out


def test_areas_split_dominant_dir():
    paths = [f"big/{c}/f{i}.py" for c in "abc" for i in range(10)] + ["small/x.py"]
    area = assign_areas(paths)
    assert area["big/a/f0.py"] == "big/a" and area["small/x.py"] == "small"


def test_file_purpose_skips_license(tmp_path):
    (tmp_path / "a.ts").write_text("// Copyright 2024 Foo\n// SPDX-License-Identifier: MIT\n\n"
                                   "/**\n * Token cache for the HTTP client. More text.\n */\nexport const x = 1;\n")
    assert file_purpose(tmp_path, "a.ts", "typescript") == (4, "Token cache for the HTTP client.")


def test_collapse_respects_max_nodes():
    paths = [f"d{i}/s{j}/f{k}.py" for i in range(5) for j in range(5) for k in range(5)]
    node = collapse(paths, 30)
    assert len(set(node.values())) <= 30
    assert len(set(collapse(paths, 1000).values())) == len(paths)


def test_export_html_self_contained(index, tmp_path):
    out = tmp_path / "out" / "graph.html"
    res = export_html(index, out)
    html = out.read_text("utf-8")
    data = json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>', html, re.S)
                      .group(1).replace("<\\/", "</"))
    keys = {n["k"] for n in data["nodes"]}
    assert {"pkg/auth.py", "pkg/api.py", "web/client.ts"} <= keys
    assert res["nodes"] == len(keys) and data["edges"]
    # No external fetches: no remote src/href, no CDN, no imports.
    assert not re.search(r'(src|href)\s*=\s*["\']?(https?:)?//', html)
    assert "http://" not in html and "https://" not in html
    assert "<script src" not in html and "@import" not in html
    report = (tmp_path / "out" / "report.md").read_text("utf-8")
    assert report.startswith("# sample: code map") and "graph.html" in report
    assert est_tokens(report) < 1600  # about one page


def test_export_html_deterministic(index, tmp_path):
    export_html(index, tmp_path / "a.html")
    export_html(index, tmp_path / "b.html")
    assert (tmp_path / "a.html").read_bytes() == (tmp_path / "b.html").read_bytes()


def test_read_only_index_never_writes(index):
    db = index.state_dir / "index.db"
    index.db.close()
    before = db.stat().st_mtime_ns
    ro = ReadOnlyIndex(index.root)
    assert "pkg/auth.py" in repo_map(ro)
    with pytest.raises(Exception):
        ro.db.execute("DELETE FROM files")
    assert db.stat().st_mtime_ns == before
