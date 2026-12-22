import os
import shutil
import sys
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

FIXTURE = Path(__file__).parent / "fixtures" / "sample"
ROOT = Path(__file__).resolve().parents[1]


def test_mcp_server_lists_and_calls_tools(tmp_path):
    repo = tmp_path / "sample"
    shutil.copytree(FIXTURE, repo)

    async def go():
        params = StdioServerParameters(command=sys.executable, args=["-m", "lodemap.server", str(repo)],
                                       env={"PYTHONPATH": str(ROOT), "LODEMAP_HOME": os.environ["LODEMAP_HOME"]}, cwd=str(ROOT))
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                tools = await s.list_tools()
                names = sorted(t.name for t in tools.tools)
                res = await s.call_tool("find", {"query": "make_token"})
                return names, res.content[0].text

    names, text = anyio.run(go)
    assert names == ["ask", "find", "map", "outline", "refs", "show"]  # memory tools are listed only when it is on
    assert "pkg/auth.py" in text and "make_token" in text
