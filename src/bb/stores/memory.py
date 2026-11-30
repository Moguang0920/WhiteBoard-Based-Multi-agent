from __future__ import annotations

from collections.abc import Sequence

from ..artifacts import Artifact


class MemoryStore:
    def __init__(self) -> None:
        self._items: list[Artifact] = []
        self._by_id: dict[str, Artifact] = {}
        self._consumptions: list = []

    async def append(self, artifact: Artifact) -> None:
        self._items.append(artifact)
        self._by_id[artifact.id] = artifact

    async def get(self, artifact_id: str) -> Artifact | None:
        return self._by_id.get(artifact_id)

    async def query(
        self,
        *,
        run_id: str,
        types: set[str] | None = None,
        tags: set[str] | None = None,
        limit: int = 100,
    ) -> list[Artifact]:
        out = []
        for a in self._items:
            if a.run_id != run_id:
                continue
            if types is not None and a.type not in types:
                continue
            if tags is not None and not (set(tags) & set(a.tags)):
                continue
            out.append(a)
        return out[-limit:]

    async def record_consumption(self, record) -> None:
        self._consumptions.append(record)

    async def consumptions(self, run_id: str, agent: str | None = None) -> Sequence:
        return [
            r
            for r in self._consumptions
            if r.run_id == run_id and (agent is None or r.agent == agent)
        ]