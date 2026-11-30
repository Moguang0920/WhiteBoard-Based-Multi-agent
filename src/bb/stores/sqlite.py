from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from ..artifacts import Artifact, model_class
from ..store import ConsumptionRecord
from ..visibility import visibility_from_json, visibility_to_json


class SQLiteStore:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._lock = threading.Lock()
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS artifacts (
              id TEXT PRIMARY KEY, run_id TEXT NOT NULL, type TEXT NOT NULL,
              produced_by TEXT NOT NULL, payload TEXT NOT NULL,
              tags TEXT NOT NULL, visibility TEXT NOT NULL, created_at TEXT NOT NULL
            )
            """
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_artifacts_run_type ON artifacts(run_id, type)")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS consumptions (
              run_id TEXT NOT NULL, agent TEXT NOT NULL, subscription_id TEXT NOT NULL,
              artifact_ids TEXT NOT NULL, decided_at TEXT NOT NULL
            )
            """
        )
        self._conn.commit()

    async def append(self, artifact: Artifact) -> None:
        await asyncio.to_thread(self._append_sync, artifact)

    def _append_sync(self, a: Artifact) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO artifacts VALUES (?,?,?,?,?,?,?,?)",
                (
                    a.id,
                    a.run_id,
                    a.type,
                    a.produced_by,
                    a.payload.model_dump_json(),
                    json.dumps(sorted(a.tags)),
                    json.dumps(visibility_to_json(a.visibility)),
                    a.created_at.isoformat(),
                ),
            )
            self._conn.commit()

    async def get(self, artifact_id: str) -> Artifact | None:
        return await asyncio.to_thread(self._get_sync, artifact_id)

    def _get_sync(self, artifact_id: str) -> Artifact | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
        return _row_to_artifact(row) if row else None

    async def query(
        self,
        *,
        run_id: str,
        types: set[str] | None = None,
        tags: set[str] | None = None,
        limit: int = 100,
    ) -> list[Artifact]:
        return await asyncio.to_thread(self._query_sync, run_id, types, tags, limit)

    def _query_sync(self, run_id: str, types, tags, limit: int) -> list[Artifact]:
        sql = "SELECT * FROM artifacts WHERE run_id = ?"
        params: list = [run_id]
        if types:
            placeholders = ",".join("?" for _ in types)
            sql += f" AND type IN ({placeholders})"
            params.extend(sorted(types))
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(max(limit, 1) * 4 if tags else limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        artifacts = [_row_to_artifact(r) for r in rows]
        if tags:
            artifacts = [a for a in artifacts if set(tags) & set(a.tags)][:limit]
        else:
            artifacts = artifacts[:limit]
        artifacts.reverse()
        return artifacts

    async def record_consumption(self, record: ConsumptionRecord) -> None:
        await asyncio.to_thread(self._record_consumption_sync, record)

    def _record_consumption_sync(self, r: ConsumptionRecord) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO consumptions VALUES (?,?,?,?,?)",
                (r.run_id, r.agent, r.subscription_id, json.dumps(r.artifact_ids), r.decided_at.isoformat()),
            )
            self._conn.commit()

    async def consumptions(self, run_id: str, agent: str | None = None) -> Sequence[ConsumptionRecord]:
        return await asyncio.to_thread(self._consumptions_sync, run_id, agent)

    def _consumptions_sync(self, run_id: str, agent: str | None) -> list[ConsumptionRecord]:
        sql = "SELECT * FROM consumptions WHERE run_id = ?"
        params: list = [run_id]
        if agent is not None:
            sql += " AND agent = ?"
            params.append(agent)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [
            ConsumptionRecord(
                run_id=r[0],
                agent=r[1],
                subscription_id=r[2],
                artifact_ids=json.loads(r[3]),
                decided_at=datetime.fromisoformat(r[4]),
            )
            for r in rows
        ]

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _row_to_artifact(row) -> Artifact:
    artifact_id, run_id, type_name, produced_by, payload_json, tags_json, vis_json, created_at = row
    cls = model_class(type_name)
    if cls is None:
        raise ValueError(f"cannot rehydrate artifact type {type_name!r}: model is not registered")
    payload = cls.model_validate_json(payload_json)
    return Artifact(
        id=artifact_id,
        type=type_name,
        payload=payload,
        produced_by=produced_by,
        run_id=run_id,
        tags=frozenset(json.loads(tags_json)),
        visibility=visibility_from_json(json.loads(vis_json)),
        created_at=datetime.fromisoformat(created_at),
    )