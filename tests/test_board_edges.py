from __future__ import annotations

import pytest
from pydantic import BaseModel

from bb import Board, CallableEngine, artifact
from bb.engines.llm import LLMEngine


@artifact(name="be.In")
class In(BaseModel):
    n: int = 1


@artifact(name="be.Out")
class Out(BaseModel):
    n: int = 0


@artifact(name="be.Other")
class Other(BaseModel):
    n: int = 0


async def test_output_outside_publish_types_becomes_a_failure():
    async with Board(store="memory://", mcp_config=[]) as board:
        board.agent("bad").consumes(In).publishes(Out).engine(
            CallableEngine(lambda inputs, ctx: [Other()])
        ).max_retries(0)
        report = await board.run([In()])

    assert report.status == "succeeded"
    assert len(report.failures) == 1
    assert report.failures[0].error_type == "EngineContractError"
    assert report.agents["bad"].failures == 1


async def test_non_basemodel_output_is_rejected():
    async with Board(store="memory://", mcp_config=[]) as board:
        board.agent("bad").consumes(In).publishes(Out).engine(
            CallableEngine(lambda inputs, ctx: ["not-a-model"])
        ).max_retries(0)
        report = await board.run([In()])

    assert report.failures[0].error_type == "EngineContractError"


async def test_retries_run_until_success():
    calls = {"n": 0}

    async def flaky(inputs, ctx):
        calls["n"] += 1
        if calls["n"] < 2:
            raise RuntimeError("transient")
        return [Out(n=1)]

    async with Board(store="memory://", mcp_config=[]) as board:
        board.agent("flaky").consumes(In).publishes(Out).engine(CallableEngine(flaky)).max_retries(1)
        report = await board.run([In()])

    assert report.status == "succeeded"
    assert calls["n"] == 2
    assert report.agents["flaky"].failures == 0


async def test_invoke_without_publish_does_not_touch_the_store():
    async with Board(store="memory://", mcp_config=[]) as board:
        board.agent("only").consumes(In).publishes(Out).engine(CallableEngine(lambda inputs, ctx: [Out(n=2)]))
        artifacts = await board.invoke("only", In(n=1))

        assert len(artifacts) == 1
        assert artifacts[0].produced_by == "only"
        assert artifacts[0].payload.n == 2
        assert board._active is None
        assert await board.store.query(run_id=artifacts[0].run_id) == []


def test_llm_engine_with_multiple_publish_types_fails_at_compile():
    board = Board(store="memory://", mcp_config=[])
    board.agent("multi").consumes(In).publishes(Out, Other).engine(LLMEngine())

    with pytest.raises(ValueError, match="exactly one publish type"):
        board.compile()
