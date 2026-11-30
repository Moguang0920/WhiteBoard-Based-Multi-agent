from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from bb.mcp.manager import MCPManager, default_server_configs
from bb.mcp.spec import ToolSpec
from bb.servers.review_tools.models import (
    BanditRequest,
    BanditResult,
    FileSlice,
    FileSliceRequest,
    GitDiffRequest,
    GitDiffResult,
    RuffRequest,
    RuffResult,
)

ROOT = Path(__file__).resolve().parents[1]
DEMO_REPO = ROOT / "demo" / "repo"


async def test_review_tools_server_over_stdio():
    scratch = Path(tempfile.mkdtemp(prefix="bb_test_", dir=ROOT))
    sample = scratch / "sample.py"
    sample.write_text("import os\n\n\ndef f():\n    return 1\n", encoding="utf-8")
    manager = MCPManager(default_server_configs())
    await manager.start()
    try:
        assert "review-tools" in manager.server_ids, manager.startup_errors
        tools = {tool["name"] for tool in manager.tool_catalog["review-tools"]}
        assert {"git_diff", "ruff_check", "bandit_scan", "read_file_slice"} <= tools
        slice_spec = ToolSpec(
            name="read_file_slice",
            server="review-tools",
            tool="read_file_slice",
            input=FileSliceRequest,
            output=FileSlice,
        )
        chunk = await manager.call(slice_spec, FileSliceRequest(path=str(sample), start_line=1, end_line=10))
        assert isinstance(chunk, FileSlice)
        assert "import os" in chunk.content
        assert chunk.total_lines >= 5

        diff_spec = ToolSpec(
            name="git_diff",
            server="review-tools",
            tool="git_diff",
            input=GitDiffRequest,
            output=GitDiffResult,
        )
        diff = await manager.call(
            diff_spec,
            GitDiffRequest(repo=str(DEMO_REPO), base="demo-base", head="demo-head"),
        )
        assert isinstance(diff, GitDiffResult)
        assert "db.py" in diff.patch
        assert "config.py" in diff.files

        ruff_spec = ToolSpec(
            name="ruff_check",
            server="review-tools",
            tool="ruff_check",
            input=RuffRequest,
            output=RuffResult,
        )
        ruff = await manager.call(ruff_spec, RuffRequest(paths=[str(sample)]))
        assert isinstance(ruff, RuffResult)
        if ruff.installed:
            assert any(f.code.startswith("F") for f in ruff.findings)

        bandit_spec = ToolSpec(
            name="bandit_scan",
            server="review-tools",
            tool="bandit_scan",
            input=BanditRequest,
            output=BanditResult,
        )
        bandit = await manager.call(bandit_spec, BanditRequest(paths=[str(DEMO_REPO / "config.py")]))
        assert isinstance(bandit, BanditResult)
    finally:
        await manager.stop()
        shutil.rmtree(scratch, ignore_errors=True)