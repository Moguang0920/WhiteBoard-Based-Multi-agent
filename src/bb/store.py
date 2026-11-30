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


class BoardView:
    """Read-only, run-scoped, type-limited view over the blackboard.

    Engines receive this instead of the raw store. It exposes only the read
    surface (``query`` / ``get``), pins the run id, and restricts reads to the
    artifact types the agent has subscribed to. This makes "capability is
    defined by subscription" a mechanism instead of a convention (P0-1):
    an engine cannot append, record consumptions, read other runs, or read
    artifact types it never subscribed to.
    """

    def __init__(self, store: BlackboardStore, run_id: str, allowed_types: set[str]):
        self._store = store
        self._run_id = run_id
        self._allowed_types = frozenset(allowed_types)

    async def query(
        self,
        *,
        run_id: str,
        types: set[str] | None = None,
        tags: set[str] | None = None,
        limit: int = 100,
    ) -> list[Artifact]:
        if run_id != self._run_id:
            return []
        if types is None:
            types = self._allowed_types
        else:
            types = set(types) & self._allowed_types
        if not types:
            return []
        return await self._store.query(run_id=run_id, types=types, tags=tags, limit=limit)

    async def get(self, artifact_id: str) -> Artifact | None:
        artifact = await self._store.get(artifact_id)
        if artifact is None or artifact.run_id != self._run_id:
            return None
        if artifact.type not in self._allowed_types:
            return None
        return artifact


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