from __future__ import annotations

import asyncio

import pytest

from bb.errors import ToolContractError, ToolNotAllowed
from bb.mcp.manager import MCPManager, ServerConfig
from bb.mcp.spec import ToolSpec, validate_tool_args, validate_tool_result
from bb.servers.review_tools.models import GitDiffRequest, GitDiffResult


def _diff_spec() -> ToolSpec:
    return ToolSpec(
        name="git_diff",
        server="review-tools",
        tool="git_diff",
        input=GitDiffRequest,
        output=GitDiffResult,
    )


def test_tool_args_are_validated_before_leaving_the_board():
    import json

    spec = _diff_spec()
    args = validate_tool_args(spec, json.dumps({"repo": "x", "base": "a", "head": "b"}))
    assert isinstance(args, GitDiffRequest)
    assert args.max_chars == 60000
    with pytest.raises(ToolContractError):
        validate_tool_args(spec, {"repo": 123})
    with pytest.raises(ToolContractError):
        validate_tool_args(spec, "not-json")


def test_tool_results_are_validated_before_entering_context():
    spec = _diff_spec()
    result = validate_tool_result(spec, {"patch": "x", "files": ["a.py"]})
    assert isinstance(result, GitDiffResult)
    with pytest.raises(ToolContractError):
        validate_tool_result(spec, {"patch": "x", "files": "not-a-list"})


async def test_write_tools_are_denied_by_default():
    manager = MCPManager([])
    write_spec = ToolSpec(name="danger", server="review-tools", tool="danger", side_effect="write")
    with pytest.raises(ToolNotAllowed):
        await manager.call(write_spec, {})


async def test_unavailable_server_raises_clear_error():
    from bb.errors import MCPToolError

    manager = MCPManager([])
    spec = _diff_spec()
    with pytest.raises(MCPToolError):
        await manager.call(spec, GitDiffRequest(repo="."))


async def test_concurrent_start_connects_each_server_once(monkeypatch):
    connects: list[str] = []

    async def fake_connect(cfg):
        connects.append(cfg.id)
        await asyncio.sleep(0.01)

    manager = MCPManager([ServerConfig(id="fake")])
    monkeypatch.setattr(manager, "_connect", fake_connect)

    await asyncio.gather(manager.start(), manager.start(), manager.start())

    assert connects == ["fake"]
    assert manager._started is True