import pytest


@pytest.fixture(autouse=True)
def lodemap_home(tmp_path_factory, monkeypatch):
    """Every test gets its own data dir, so tests never touch the real per-user one."""
    home = tmp_path_factory.mktemp("lodemap-home")
    monkeypatch.setenv("LODEMAP_HOME", str(home))
    monkeypatch.setenv("LODEMAP_MEMORY", "1")  # off by default in the product; most tests exercise it
    monkeypatch.delenv("LODEMAP_MEMORY_DIR", raising=False)
    return home
