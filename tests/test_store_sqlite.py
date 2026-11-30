from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel

from bb.artifacts import Artifact, artifact
from bb.store import ConsumptionRecord
from bb.stores.sqlite import SQLiteStore
from bb.visibility import Private


@artifact(name="ts.Item")
class Item(BaseModel):
    n: int = 0


def _store(tmp_path) -> SQLiteStore:
    return SQLiteStore(tmp_path / "board.db")


async def test_append_and_get_preserve_all_fields(tmp_path):
    store = _store(tmp_path)
    try:
        a = Artifact(
            id="art_1",
            type="ts.Item",
            payload=Item(n=5),
            produced_by="x",
            run_id="r1",
            tags=frozenset({"keep"}),
            visibility=Private(frozenset({"x"})),
        )
        await store.append(a)

        got = await store.get("art_1")
        assert got is not None
        assert got.payload == Item(n=5)
        assert got.tags == frozenset({"keep"})
        assert got.visibility == Private(frozenset({"x"}))
        assert got.produced_by == "x"
    finally:
        store.close()


async def test_query_is_run_scoped_and_returns_time_order(tmp_path):
    store = _store(tmp_path)
    try:
        base = datetime.now(UTC)
        a1 = Artifact(
            id="a1",
            type="ts.Item",
            payload=Item(n=1),
            produced_by="x",
            run_id="r1",
            created_at=base,
        )
        a2 = Artifact(
            id="a2",
            type="ts.Item",
            payload=Item(n=2),
            produced_by="x",
            run_id="r1",
            created_at=base + timedelta(seconds=1),
        )
        other = Artifact(
            id="z1",
            type="ts.Item",
            payload=Item(n=3),
            produced_by="x",
            run_id="r2",
            created_at=base,
        )
        for item in (a1, a2, other):
            await store.append(item)

        rows = await store.query(run_id="r1")
        assert [r.id for r in rows] == ["a1", "a2"]
        assert [r.id for r in await store.query(run_id="r2")] == ["z1"]
        assert await store.query(run_id="missing") == []
    finally:
        store.close()


async def test_query_filters_by_type_and_tag(tmp_path):
    store = _store(tmp_path)
    try:
        tagged = Artifact(
            id="t1",
            type="ts.Item",
            payload=Item(),
            produced_by="x",
            run_id="r1",
            tags=frozenset({"keep"}),
        )
        plain = Artifact(
            id="t2",
            type="ts.Item",
            payload=Item(),
            produced_by="x",
            run_id="r1",
        )
        await store.append(tagged)
        await store.append(plain)

        assert [r.id for r in await store.query(run_id="r1", types={"ts.Item"})] == ["t1", "t2"]
        assert await store.query(run_id="r1", types={"ts.Other"}) == []
        assert [r.id for r in await store.query(run_id="r1", tags={"keep"})] == ["t1"]
    finally:
        store.close()


async def test_consumptions_are_recorded_per_agent(tmp_path):
    store = _store(tmp_path)
    try:
        record = ConsumptionRecord(
            run_id="r1",
            agent="scanner",
            subscription_id="sub_1",
            artifact_ids=["a1"],
            decided_at=datetime.now(UTC),
        )
        await store.record_consumption(record)

        got = await store.consumptions("r1")
        assert len(got) == 1
        assert got[0].agent == "scanner"
        assert got[0].artifact_ids == ["a1"]
        assert await store.consumptions("r1", agent="other") == []
        assert await store.consumptions("missing") == []
    finally:
        store.close()


async def test_unknown_type_cannot_be_rehydrated(tmp_path):
    store = _store(tmp_path)
    try:
        await store.append(
            Artifact(id="u1", type="nope.Missing", payload=Item(), produced_by="x", run_id="r1")
        )
        with pytest.raises(ValueError, match="not registered"):
            await store.get("u1")
    finally:
        store.close()
