from __future__ import annotations

import pytest
from pydantic import BaseModel

from bb.artifacts import (
    AgentFailed,
    artifact,
    make_artifact,
    model_class,
    type_name_of,
)
from bb.visibility import Private, Public, visibility_from_json, visibility_to_json


@artifact(name="ac.Ping")
class Ping(BaseModel):
    value: int = 0


def test_registered_type_is_discoverable():
    assert model_class("ac.Ping") is Ping
    assert type_name_of(Ping) == "ac.Ping"
    assert Ping.__artifact_type__ == "ac.Ping"


def test_registered_type_roundtrips_through_json():
    ping = Ping(value=3)
    restored = Ping.model_validate_json(ping.model_dump_json())
    assert restored == ping


def test_agent_failed_is_registered_and_roundtrips():
    assert model_class("bb.AgentFailed") is AgentFailed
    failed = AgentFailed(agent="x", error_type="E", message="m", input_ids=["a1"])
    assert AgentFailed.model_validate_json(failed.model_dump_json()) == failed


def test_type_name_of_rejects_unregistered_class():
    class Loose(BaseModel):
        x: int = 0

    with pytest.raises(ValueError, match="not registered"):
        type_name_of(Loose)


def test_registering_the_same_name_twice_is_rejected():
    @artifact(name="ac.Duplicate")
    class First(BaseModel):
        x: int = 0

    class Second(BaseModel):
        x: int = 0

    assert First.__artifact_type__ == "ac.Duplicate"
    with pytest.raises(ValueError, match="already registered"):
        artifact(name="ac.Duplicate")(Second)


def test_make_artifact_defaults_to_public_and_no_tags():
    a = make_artifact(Ping(value=1), produced_by="tester", run_id="r1")
    assert a.type == "ac.Ping"
    assert a.produced_by == "tester"
    assert a.run_id == "r1"
    assert a.tags == frozenset()
    assert isinstance(a.visibility, Public)
    assert a.id.startswith("art_")


def test_private_visibility_survives_json_roundtrip():
    vis = Private(frozenset({"a", "b"}))
    assert visibility_from_json(visibility_to_json(vis)) == vis
    assert visibility_from_json({"kind": "public"}) == Public()
