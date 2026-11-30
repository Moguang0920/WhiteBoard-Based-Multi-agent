"""Minimal blackboard demo: no LLM, no MCP, pure in-process engines.

Run with:
    uv run python examples/minimal_board.py
"""

import asyncio

from pydantic import BaseModel

from bb import Board, CallableEngine, artifact


@artifact(name="example.Note")
class Note(BaseModel):
    text: str


@artifact(name="example.Upper")
class Upper(BaseModel):
    text: str


@artifact(name="example.Redacted")
class Redacted(BaseModel):
    text: str


async def main() -> None:
    board = Board(store="memory://", mcp_config=[])

    board.agent("upper").description("uppercase a note").consumes(Note).publishes(Upper).engine(
        CallableEngine(lambda inputs, ctx: [Upper(text=inputs[0].payload.text.upper())])
    )
    board.agent("redact").description("hide digits").consumes(Upper).publishes(Redacted).engine(
        CallableEngine(
            lambda inputs, ctx: [Redacted(text="".join("*" if c.isdigit() else c for c in inputs[0].payload.text))]
        )
    )

    async with board:
        report = await board.run([Note(text="hello blackboard 2026")])
        print(f"run {report.run_id}: {report.status}, steps={report.steps}, artifacts={report.artifacts}")
        for artifact_ in await board.store.query(run_id=report.run_id, types={"example.Redacted"}):
            print("final text:", artifact_.payload.text)
        for line in board.explain_untriggered("upper"):
            print("explain:", line)


if __name__ == "__main__":
    asyncio.run(main())