from __future__ import annotations

import pytest
from pydantic import BaseModel

from bb import Board, CallableEngine, artifact
from bb.artifacts import make_artifact, type_name_of
from bb.errors import ToolContractError
from bb.mcp.manager import MCPManager
from bb.mcp.spec import ToolSpec
from bb.servers.review_tools.models import BanditRequest, GitDiffRequest
from bb.store import BoardView
from bb.stores.memory import MemoryStore


@artifact(name="tb.Start")
class Start(BaseModel):
    n: int = 1


@artifact(name="tb.Flag")
class Flag(BaseModel):
    n: int = 1


@artifact(name="tb.Secret")
class Secret(BaseModel):
    value: str = "s"


# ---------------------------------------------------------------- P0-1


async def test_engine_receives_a_board_view_not_the_raw_store():
    observed: dict[str, bool] = {}

    async def probe(inputs, ctx):
        observed["is_view"] = type(ctx.store).__name__ == "BoardView"
        observed["has_append"] = hasattr(ctx.store, "append")
        observed["has_record_consumption"] = hasattr(ctx.store, "record_consumption")
        return [Flag()]

    async with Board(store="memory://", mcp_config=[]) as board:
        board.agent("probe").consumes(Start).publishes(Flag).engine(CallableEngine(probe))
        await board.run([Start()])

    assert observed["is_view"] is True
    assert observed["has_append"] is False
    assert observed["has_record_consumption"] is False


async def test_board_view_is_scoped_to_run_and_subscribed_types():
    store = MemoryStore()
    a = make_artifact(Start(n=1), produced_by="__input__", run_id="run1")
    b = make_artifact(Secret(), produced_by="x", run_id="run1")
    c = make_artifact(Start(n=2), produced_by="__input__", run_id="run2")
    for item in (a, b, c):
        await store.append(item)

    view = BoardView(store, "run1", {type_name_of(Start)})

    got = await view.query(run_id="run1")
    assert [x.id for x in got] == [a.id]

    # cross-run reads and unsubscribed types are invisible
    assert await view.query(run_id="run2") == []
    assert await view.query(run_id="run1", types={type_name_of(Secret)}) == []

    # get() enforces the same scope
    assert await view.get(a.id) is not None
    assert await view.get(b.id) is None
    assert await view.get(c.id) is None

    # the view exposes no write surface
    assert not hasattr(view, "append")
    assert not hasattr(view, "record_consumption")


# ---------------------------------------------------------------- P0-2


class _FakeSession:
    async def call_tool(self, tool, arguments=None):
        raise AssertionError("call_tool must not be reached: arguments should be rejected first")


async def test_mcp_manager_enforces_input_contract_before_transport():
    manager = MCPManager([])
    manager._sessions["srv"] = _FakeSession()
    spec = ToolSpec(name="git_diff", server="srv", tool="git_diff", input=GitDiffRequest)

    # a dict that violates the input contract is rejected
    with pytest.raises(ToolContractError):
        await manager.call(spec, {"repo": 123})

    # a BaseModel of the WRONG type is rejected too (this was the P0-2 hole)
    with pytest.raises(ToolContractError):
        await manager.call(spec, BanditRequest(paths=[]))


async def test_validate_tool_args_accepts_a_matching_model_instance():
    from bb.mcp.spec import validate_tool_args

    spec = ToolSpec(name="git_diff", server="srv", tool="git_diff", input=GitDiffRequest)
    args = GitDiffRequest(repo=".", base="a", head="b")
    assert validate_tool_args(spec, args) is args
