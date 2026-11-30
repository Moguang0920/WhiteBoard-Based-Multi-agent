from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from .artifacts import Artifact
from .store import BoardView


@dataclass
class RunContext:
    run_id: str
    store: BoardView | None
    tracer: Any
    state: Any
    mcp: Any
    default_model: str
    config: dict[str, Any] = field(default_factory=dict)
    agent_name: str = ""


class ContextProvider(Protocol):
    async def build(
        self,
        *,
        agent_name: str,
        trigger: Sequence[Artifact],
        store: Any,
        run_id: str,
    ) -> list[Artifact]: ...


class TriggeredContext:
    async def build(self, *, agent_name, trigger, store, run_id) -> list[Artifact]:
        return list(trigger)


class EmptyContext:
    async def build(self, *, agent_name, trigger, store, run_id) -> list[Artifact]:
        return []


class RecentContext:
    def __init__(self, limit: int = 10):
        self.limit = limit

    async def build(self, *, agent_name, trigger, store, run_id) -> list[Artifact]:
        result = list(trigger)
        seen = {a.id for a in result}
        try:
            recent = await store.query(run_id=run_id, limit=self.limit + len(result))
        except Exception:
            recent = []
        for a in recent:
            if a.id not in seen and len(result) < len(trigger) + self.limit:
                result.append(a)
                seen.add(a.id)
        return result