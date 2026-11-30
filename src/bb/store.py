from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from .artifacts import Artifact


@dataclass(frozen=True)
class ConsumptionRecord:
    run_id: str
    agent: str
    subscription_id: str
    artifact_ids: list[str]
    decided_at: datetime


class BlackboardStore(Protocol):
    async def append(self, artifact: Artifact) -> None: ...

    async def get(self, artifact_id: str) -> Artifact | None: ...

    async def query(
        self,
        *,
        run_id: str,
        types: set[str] | None = None,
        tags: set[str] | None = None,
        limit: int = 100,
    ) -> list[Artifact]: ...

    async def record_consumption(self, record: ConsumptionRecord) -> None: ...

    async def consumptions(
        self, run_id: str, agent: str | None = None
    ) -> Sequence[ConsumptionRecord]: ...


def resolve_store(uri: str | None):
    from pathlib import Path

    from .stores.memory import MemoryStore
    from .stores.sqlite import SQLiteStore

    if uri is None:
        uri = "sqlite://.bb/blackboard.db"
    if uri in ("memory://", ":memory:"):
        return MemoryStore()
    if uri.startswith("sqlite://"):
        path = uri[len("sqlite://") :]
        return SQLiteStore(Path(path))
    if uri.endswith(".db") or uri.endswith(".sqlite") or uri.endswith(".sqlite3"):
        return SQLiteStore(Path(uri))
    raise ValueError(f"unsupported store uri: {uri}")